import hashlib
import json
import re
from pathlib import Path
from datetime import datetime, timezone
from subprocess import SubprocessError
from uuid import UUID

from ai_shadowbot.market_collector import BRAND_LABELS
from sold_history_4201 import SERIAL as SOLD_HISTORY_SERIAL


class CollectorHeartbeat:
    def __init__(self, service, device_id, mode, plans):
        self.service, self.device_id, self.mode, self.plans = service, device_id, mode, plans
        self.fixed_plans = {}
        with service.queue.db() as db:
            db.execute("UPDATE control_receipts SET state='failed' WHERE state='claimed'")

    @staticmethod
    def phone_id(serial):
        return "phone-" + hashlib.sha256(serial.encode()).hexdigest()[:24]

    def snapshot(self):
        phones, targets = [], {}
        tasks = self.service.tasks()
        plans = load_plans(self.plans) if isinstance(self.plans, Path) else self.plans
        for device in self.service.devices()[:64]:
            serial = device["serial"]
            phone_id = self.phone_id(serial)
            phone = dict(id=phone_id, label=(device["model"] + " · " + serial[-4:]).strip()[:80],
                         environment=self.mode, state="online" if device["state"] == "device" else (
                             "offline" if device["state"] == "offline" else "error"))
            task = next((row for row in tasks if row["serial"] == serial and not row["closed"]), None)
            sold = self.service.sold_status() if serial == SOLD_HISTORY_SERIAL else None
            if sold and sold["enabled"] and phone["state"] == "online":
                phone.update(brand="奢当家已售",state="running",collected=sold["sent"],stage=sold["step"][:160])
                if not sold["running"]:
                    phone["state"] = "online"
                    plan_key = "sold-history-" + self.service.boot_generation
                    phone["startPlan"] = plan_key
                    targets[phone_id, "start", plan_key] = {"soldHistory": True}
            elif task and phone["state"] == "online":
                phone.update(brand=task["brand"], state=task["state"], collected=task["archived"])
                if task.get("step"):
                    phone["stage"] = task["step"][:160]
                if task["state"] == "paused" and self.mode == "production":
                    checkpoint = self.service.resume_token(task["id"])
                    phone["resumeCheckpoint"] = checkpoint
                    targets[phone_id, "resume", checkpoint] = task["id"]
            elif not task and phone["state"] == "online" and self.mode == "production":
                previous = next((row for row in tasks if row["serial"] == serial), None)
                if previous and previous.get("step", "").startswith("今日可采商品已扫完"):
                    phone["stage"] = previous["step"][:160]
                plan = self.fixed_plans.get(phone_id, plans.get(serial)) if serial != SOLD_HISTORY_SERIAL else None
                if plan:
                    plan_key = "plan-" + hashlib.sha256(json.dumps([serial, plan], sort_keys=True).encode()).hexdigest()
                    phone.update(startPlan=plan_key, brand=plan["brand"])
                    targets[phone_id, "start", plan_key] = {**plan, "serial": serial}
            if sold and sold["step"] and not sold["running"] and phone["state"] in {"online","paused"}:
                phone["stage"] = sold["step"][:160]
            phones.append(phone)
        return phones, targets

    def apply(self, command, targets):
        try:
            command_id = str(UUID(command["commandId"]))
            expires = datetime.fromisoformat(command["expiresAt"].replace("Z", "+00:00"))
            action, checkpoint = command["action"], command["checkpoint"]
            target = targets.get((command["phoneId"], action, checkpoint))
        except (AttributeError, KeyError, TypeError, ValueError):
            return
        if target is None or expires.tzinfo is None or expires <= datetime.now(timezone.utc):
            return
        with self.service.queue.db() as db:
            claimed = db.execute("INSERT OR IGNORE INTO control_receipts VALUES (?,?,'claimed')",
                                 (command_id, checkpoint)).rowcount
        if not claimed:
            return
        try:
            if action == "resume":
                self.service.resume(target, expected_token=checkpoint)
            elif target.get("soldHistory"):
                self.service.start_sold()
            else:
                self.service.start(target["serial"], target["brand"], target["count"], target["todayOnly"])
        except (ValueError, OSError, SubprocessError):
            state = "failed"
        else:
            state = "resumed"
        with self.service.queue.db() as db:
            db.execute("UPDATE control_receipts SET state=? WHERE id=?", (state, command_id))

    def tick(self, client):
        try:
            phones, targets = self.snapshot()
        except (OSError, SubprocessError):
            phones, targets = None, {}
        with self.service.queue.db() as db:
            receipts = [dict(commandId=row["id"], state=row["state"]) for row in db.execute(
                "SELECT id,state FROM control_receipts WHERE state IN ('resumed','failed') LIMIT 64")]
        body = dict(deviceId=self.device_id, resumeResults=receipts)
        if phones is not None:
            body["phones"] = phones
            if self.mode == "production":
                body["includeFixedBrands"] = True
        queue = self.service.queue
        response = client.post(queue.base_url + "/heartbeat", json=body,
                               headers={"Authorization": "Bearer " + queue.token, "X-Collector-Device": self.device_id})
        response.raise_for_status()
        receipt = response.json()
        if not isinstance(receipt, dict) or receipt.get("accepted") is not True:
            return
        if phones is not None and isinstance(receipt.get("fixedBrands"), list):
            reported_ids = {phone["id"] for phone in phones}
            fixed_plans = {}
            for row in receipt["fixedBrands"]:
                if not isinstance(row, dict) or not isinstance(row.get("phoneId"), str) or row["phoneId"] not in reported_ids:
                    continue
                plan = row.get("plan")
                if (isinstance(plan, dict) and set(plan) == {"brand", "count", "todayOnly"}
                        and isinstance(plan["brand"], str) and plan["brand"] in BRAND_LABELS
                        and plan["brand"] == row.get("fixedBrand")
                        and type(plan["count"]) is int and 1 <= plan["count"] <= 500
                        and type(plan["todayOnly"]) is bool):
                    fixed_plans[row["phoneId"]] = plan
            self.fixed_plans = fixed_plans
        with queue.db() as db:
            db.executemany("UPDATE control_receipts SET state='reported' WHERE id=?",
                           [(row["commandId"],) for row in receipts])
        commands = receipt.get("commands")
        if self.mode == "production" and isinstance(commands, list):
            for command in commands[:64]:
                self.apply(command, targets)


def load_plans(path):
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("手机采集计划格式不正确")
    for serial, plan in data.items():
        if (not re.fullmatch(r"[A-Za-z0-9._:\-]{1,128}", serial) or not isinstance(plan, dict)
                or set(plan) != {"brand", "count", "todayOnly"} or plan["brand"] not in BRAND_LABELS
                or type(plan["count"]) is not int or not 1 <= plan["count"] <= 500
                or type(plan["todayOnly"]) is not bool):
            raise ValueError("手机采集计划包含无效字段")
    return data
