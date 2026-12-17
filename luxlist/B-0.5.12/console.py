import csv
import io
import json
import mimetypes
import re
import subprocess
import time
import zipfile
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

from ai_shadowbot.archive_photos import PHOTO_EXTENSIONS, photo_label
from ai_shadowbot.listing_workbench import ATTRIBUTES, FIELDS, STATUSES, ListingStore, pricing, review
from ai_shadowbot.market_collector import BRAND_LABELS, MarketCollector
from ai_shadowbot.phone_storage import clean_archived_photos


class ConsoleError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


class CollectionConsole:
    def __init__(self, service):
        self.service = service
        self.root = (service.root / "archives").resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.listings = ListingStore(self.root)
        self.keys = {"collect-" + key: brand for key, brand in zip(
            ("hermes", "chanel", "lv", "dior", "fendi", "miumiu", "balenciaga", "bulgari", "bv", "gucci"),
            ("爱马仕", "CHANEL", "LV", "DIOR", "FENDI", "MIUMIU", "巴黎世家", "宝格丽", "BV", "GUCCI"),
        )}

    def brand(self, key):
        if key not in self.keys:
            raise ConsoleError("找不到采集任务", 404)
        return self.keys[key]

    @staticmethod
    def name(brand):
        return ("Hermes" if brand == "爱马仕" else brand) + "采集"

    def templates(self):
        return [dict(id=key, name=self.name(brand), description="奢当家同行市场商品采集",
                     category="采集", tags=[], author="LuxList", usage_count=0)
                for key, brand in self.keys.items()]

    def assigned_device(self, key, brand):
        fixed = {'DIOR': 'REDACTED_DEVICE_1', '爱马仕': 'REDACTED_DEVICE_2', 'GUCCI': 'REDACTED_DEVICE_3', 'BV': 'REDACTED_DEVICE_4', 'FENDI': 'REDACTED_DEVICE_5', 'MIUMIU': 'REDACTED_DEVICE_6'}
        if brand in fixed:
            return fixed[brand]
        tasks = self.service.tasks()
        existing = next((row["serial"] for row in tasks if row["brand"] == brand and not row["closed"]), None)
        if existing:
            return existing
        online = sorted(phone["serial"] for phone in self.service.devices() if phone["state"] == "device")
        return online[list(self.keys).index(key) % len(online)] if online else ""

    def workflow(self, key):
        brand = self.brand(key)
        return dict(id=key, name=self.name(brand), flow_json={"nodes": [
            {"id": "capture", "type": "atomic", "position": {"x": 120, "y": 100}, "data": {
                "label": self.name(brand), "params": {
                    "atomic_action": "adb_collect_market", "device": self.assigned_device(key, brand), "brand": brand,
                }
            }}
        ], "edges": []})

    def active(self):
        by_brand = {brand: key for key, brand in self.keys.items()}
        tasks = self.service.tasks()
        running = {by_brand[task["brand"]]: {"step": task.get("step", "正在启动"), "completed": task["archived"]}
                   for task in tasks if task["state"] == "running" and task["brand"] in by_brand}
        return dict(ids=list(running), today_only_supported=True, progress=running)

    def execute(self, key, query):
        brand = self.brand(key)
        resume = query.get("resume_market") == ["true"]
        if query.get("mode") != ["real"]:
            raise ConsoleError("此入口用于真实手机采集")
        if resume:
            matching = next((row for row in self.service.tasks()
                             if row["brand"] == brand and row["state"] == "paused"), None)
            if matching is None:
                raise ConsoleError("该品牌没有未完成的采集任务", 409)
            task = self.service.resume(matching["id"])
        else:
            count = int(query.get("count", ["0"])[0])
            task = self.service.start(self.assigned_device(key, brand), brand, count,
                                      query.get("today_only") == ["true"])
        while True:
            with self.service.lock:
                if task not in self.service.running:
                    break
            time.sleep(.3)
        result = next(row for row in self.service.tasks() if row["id"] == task)
        complete = result["state"] == "completed"
        detail = result.get("step", "")
        stopped = detail.startswith("已暂停")
        return {"taskId": task, "execution": dict(success=complete, final_state="DONE" if complete else (
            "ABORTED" if stopped else "FAILED"), node_logs=[] if complete else [{"error": detail}])}

    def stop(self, key):
        brand = self.brand(key)
        task = next((row["id"] for row in self.service.tasks()
                    if row["brand"] == brand and row["state"] == "running"), None)
        if task:
            self.service.pause(task)
        return {"stopping": bool(task)}

    def devices(self):
        devices = self.service.devices()
        today = datetime.now().strftime("%Y%m%d-")
        count = sum(folder.is_dir() for brand in BRAND_LABELS
                    for folder in self.group(brand).glob(today + "*"))
        return {"devices": devices, "online": [p["serial"] for p in devices if p["state"] == "device"],
                "today": count}

    def phone(self, serial, cleanup=False):
        if not any(p["serial"] == serial and p["state"] == "device" for p in self.service.devices()):
            raise ConsoleError("手机未连接", 404)
        if not cleanup:
            result = subprocess.run([self.service.adb, "-s", serial, "shell", "df -k /sdcard"], capture_output=True,
                                    text=True, timeout=6, check=True, creationflags=subprocess.CREATE_NO_WINDOW)
            fields = result.stdout.splitlines()[-1].split()
            return {"total": int(fields[-5]) * 1024, "free": int(fields[-3]) * 1024}
        with self.service.lock:
            if any(row[0] == serial for row in self.service.running.values()):
                raise ConsoleError("采集期间无法清理手机图片", 409)
            worker = MarketCollector(serial, self.root)
            worker.command[0] = self.service.adb
            return clean_archived_photos(worker, self.root)

    def group(self, brand, trash=False):
        if brand not in BRAND_LABELS:
            raise ConsoleError("品牌不存在", 404)
        group = self.root / (".回收站" if trash else "箱包") / brand
        if group.resolve() != group:
            raise ConsoleError("商品目录无效", 404)
        return group

    def product(self, brand, name, trash=False):
        if not name or name.startswith(".") or any(character in name for character in "/\\:"):
            raise ConsoleError("商品目录无效", 404)
        folder = self.group(brand, trash) / name
        if folder.resolve() != folder or not folder.is_dir():
            raise ConsoleError("商品不存在", 404)
        return folder

    @staticmethod
    def metadata(folder):
        try:
            data = json.loads((folder / "product.json").read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise ConsoleError("商品资料不可读取", 409) from error
        if not isinstance(data, dict):
            raise ConsoleError("商品资料格式无效", 409)
        return data

    @staticmethod
    def photos(folder):
        return {photo_label(folder, path): path for path in folder.rglob("*")
                if path.is_file() and path.resolve() == path and path.suffix.lower() in PHOTO_EXTENSIONS
                and not any(part.startswith(".") for part in path.relative_to(folder).parts)}

    def gallery(self, brand):
        group = self.group(brand)
        rows = []
        for folder in sorted(group.iterdir(), reverse=True) if group.exists() else ():
            if folder.name.startswith(".") or folder.resolve() != folder or not folder.is_dir():
                continue
            try:
                data = self.metadata(folder)
            except ConsoleError:
                continue
            photos = self.photos(folder)
            good = [label for label in photos if label.startswith("03-图文/")]
            if not good:
                continue
            order = {name: rank for rank, name in enumerate(data.get("photo_order") or [])}
            images = {label: "/workbench/images/" + quote(brand, safe="") + "/" +
                      quote(photos[label].relative_to(group).as_posix(), safe="/")
                      for label in sorted(photos, key=lambda name: (
                          name.partition("/")[0], order.get(name.partition("/")[2], len(order)), name))}
            cover = next(images[label] for label in images if label.startswith("03-图文/"))
            receipt = self.service.queue.status(folder)
            saved = bool(receipt and receipt["saved"])
            status = "已入库" if saved else "图片已回传" if receipt and receipt["imagesUploaded"] else "待回传"
            rows.append(dict(id=folder.name, title=data.get("title") or folder.name, store=data.get("store") or "",
                             price=data.get("price"), cover=cover, images=[
                                 dict(url=url, label=label) for label, url in images.items()
                             ], transmitted=saved, syncStatus=status, syncReceipt=receipt))
        listings = self.listings.list(brand, [row["id"] for row in rows])
        for row in rows:
            row["listing"] = listings[row["id"]]
            row["costing"] = pricing(row["listing"], row["price"])
        return {"products": rows}

    def image(self, brand, name, label):
        folder = self.product(brand, name)
        photos = self.photos(folder)
        photo = photos.get(label)
        if photo is None:
            photo = next((p for p in photos.values() if p.relative_to(folder).as_posix() == label), None)
        if photo is None:
            raise ConsoleError("找不到这张商品图片", 404)
        return photo, mimetypes.guess_type(photo.name)[0] or "application/octet-stream"

    def transfer(self, brand, name):
        folder = self.product(brand, name)
        data = self.metadata(folder)
        if not (data.get("taskId") and data.get("sourceProductId")):
            raise ConsoleError("此商品需要先导入原任务和商品标识", 409)
        receipt = self.service.queue.status(folder)
        if not receipt or not receipt["saved"]:
            self.service.queue.enqueue(folder, brand, data)
            return {"queued": True}
        return {"queued": False, **receipt}

    def recycle(self, brand, keys):
        if not isinstance(keys, list) or not 1 <= len(keys) <= 50 or any(not isinstance(k, str) for k in keys):
            raise ConsoleError("请选择 1 至 50 件商品")
        folders = [self.product(brand, key) for key in dict.fromkeys(keys)]
        deleted, failed = [], []
        for folder in folders:
            status = self.service.queue.status(folder)
            if status and not status["saved"]:
                failed.append(folder.name)
                continue
            target = self.group(brand, trash=True)
            target.mkdir(parents=True, exist_ok=True)
            try:
                folder.rename(target / folder.name)
                deleted.append(folder.name)
            except OSError:
                failed.append(folder.name)
        return {"deleted": deleted, "failed": failed}

    def restore(self, brand, name):
        source = self.product(brand, name, trash=True)
        target = self.group(brand) / source.name
        if target.exists():
            raise ConsoleError("已存在同名商品", 409)
        target.parent.mkdir(parents=True, exist_ok=True)
        source.rename(target)
        return {"success": True}

    def listing(self, brand, name, body):
        folder = self.product(brand, name)
        draft, mode = body.get("fields"), body.get("mode", "review")
        if not isinstance(draft, dict) or mode not in {"review", "save", "export"}:
            raise ConsoleError("审核资料无效")
        fields = {key: draft[key] for key in FIELDS if key in draft}
        order = fields.get("photo_order", [])
        if (not isinstance(order, list) or len(order) > 100 or any(not isinstance(item, str) for item in order)
                or any(not isinstance(value, (str, int, float, bool, type(None)))
                       for key, value in fields.items() if key != "photo_order")):
            raise ConsoleError("审核字段或图片顺序无效")
        fields["photos_verified"] = draft.get("photos_verified") is True
        fields["status"] = fields.get("status") if fields.get("status") in STATUSES else "草稿"
        listing = self.listings.list(brand, [name])[name]
        record = {**listing, **fields}
        photos = self.photos(folder)
        report = review(brand, record, photos, self.metadata(folder).get("price"), self.listings.other_titles(brand, name))
        if mode == "review":
            return {"listing": record, "report": report}
        if body.get("revision") != listing["revision"]:
            raise ConsoleError("商品已被修改，请重新打开", 409)
        if mode == "export":
            if report["errors"]:
                raise ConsoleError("请先完成商品审核", 422)
            payload = self.export_listing(brand, record, photos, order)
            fields["status"] = "已导出"
        saved = self.listings.save(brand, name, fields, listing["revision"])
        if saved is None:
            raise ConsoleError("商品已被修改，请重新打开", 409)
        return payload if mode == "export" else {"listing": saved, "report": report}

    @staticmethod
    def export_listing(brand, record, photos, order):
        def cell(value):
            text = "" if value is None else str(value)
            return "'" + text if text.lstrip().startswith(("=", "+", "-", "@")) else text
        if not all(label in photos for label in order):
            raise ConsoleError("图片发生变化，请重新预检", 409)
        content = io.StringIO(newline="")
        writer = csv.writer(content)
        names = [f"images/{i:02d}{photos[label].suffix}" for i, label in enumerate(order, 1)]
        writer.writerow(["SKU", "Title", "Brand", *ATTRIBUTES, "Price USD", "Condition", "Account", "Batch", "Images"])
        writer.writerow([cell(value) for value in [record["sku"], record["title"], brand,
                        *(record.get(field) for field in ATTRIBUTES), record["price_usd"],
                        record["condition"], record["account"], record["batch"], "|".join(names)]])
        blob = io.BytesIO()
        with zipfile.ZipFile(blob, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("listing-review.csv", content.getvalue().encode("utf-8-sig"))
            for label, filename in zip(order, names):
                archive.write(photos[label], filename)
        return blob.getvalue(), "application/zip", 'attachment; filename="listing-review.zip"'
