import argparse
import hmac
import json
import mimetypes
import msvcrt
import os
import re
import subprocess
import threading
import time
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit
from uuid import uuid4

import httpx

from ai_shadowbot.luxlist_sync import SyncQueue
from ai_shadowbot.market_collector import BRAND_LABELS, MarketCollector
from archive_backfill import ArchiveBackfill
from console import CollectionConsole, ConsoleError
from heartbeat import CollectorHeartbeat, load_plans
import sold_history_4201 as sold_history

class CollectorService:
    recovery_delays = (20, 60, 180)

    def __init__(self, root, adb, queue, collector=MarketCollector):
        self.root = root
        self.adb = adb
        self.queue = queue
        self.collector = collector
        self.lock = threading.RLock()
        self.running = {}
        self.progress = {}
        self.pause_generations = {}
        self.last_progress = {}
        self.stalled = set()
        self.boot_generation = uuid4().hex
        self.halt = threading.Event()
        self.last_heartbeat = None
        self.delivery_mode = "local"
        self.upgrading = False
        self.backfill = ArchiveBackfill(self)
        self.sold_stop = None
        self.sold_step = ""
        self.sold_last_day = None
        self.sold_retry_at = 0
        with queue.db() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS collection_recovery (
                task TEXT PRIMARY KEY, attempts INTEGER NOT NULL, due REAL NOT NULL,
                archived INTEGER NOT NULL, message TEXT NOT NULL)''')

    def sold_status(self):
        enabled = (self.delivery_mode == "production" and self.queue.device_id == sold_history.COMPUTER)
        directory = self.root / "sold-history-4201"
        return dict(enabled=enabled, running=self.sold_stop is not None, step=self.sold_step,
                    sent=sum(1 for _ in directory.glob("*.sent")),
                    pending=sum(1 for _ in directory.glob("*.json")))

    def start_sold(self):
        with self.lock:
            if not self.sold_status()["enabled"]:
                raise ValueError("已售补采仅在电脑 A 的生产采集台开放")
            if self.upgrading or self.sold_stop is not None:
                raise ValueError("采集台正在更新或已开始补采")
            if any(row[0] == sold_history.SERIAL for row in self.running.values()):
                raise ValueError("4201 正在执行普通采集，请先暂停该任务")
            if self.sold_legacy_running():
                raise ValueError("4201 的旧补采还在运行")
            if not any(row["serial"] == sold_history.SERIAL and row["state"] == "device" for row in self.devices()):
                raise ValueError("4201 未连接或未授权")
            (self.root / "sold-history-paused-day").unlink(missing_ok=True)
            stop = self.sold_stop = threading.Event()
            self.sold_last_day = sold_history.beijing_today()
            self.sold_retry_at = time.monotonic() + 900
            self.sold_step = "正在核对历史商品入口"
            threading.Thread(target=self.collect_sold,args=(stop,),daemon=True).start()
        return {"accepted":True}

    def sold_legacy_running(self):
        # The earlier supervised run was a separate Python process on this PC.
        result = subprocess.run(["powershell.exe","-NoProfile","-NonInteractive","-Command",
            "$p=Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" -ErrorAction Stop;"
            "if($p | Where-Object {$_.CommandLine -match 'sold_history_4201\\.py.*capture_4201\\.py'}){exit 3}"],
            timeout=12,capture_output=True,creationflags=subprocess.CREATE_NO_WINDOW)
        if result.returncode not in (0,3):
            raise ValueError("无法核对 4201 的旧补采进程")
        return result.returncode == 3

    def schedule_sold(self):
        if not self.sold_status()["enabled"]:
            return
        day = sold_history.beijing_today()
        if self.upgrading or self.sold_stop is not None or (
                self.sold_last_day == day and self.sold_retry_at > time.monotonic()):
            return
        pause = self.root / "sold-history-paused-day"
        if pause.exists() and pause.read_text(encoding="utf-8").strip() == day.isoformat():
            return
        try:
            self.start_sold()
        except (ValueError,OSError,subprocess.SubprocessError) as error:
            self.sold_step = str(error)[:160]
            self.sold_last_day = day
            self.sold_retry_at = time.monotonic() + 120

    def resume_after_upgrade(self):
        marker = self.root / "resume-after-upgrade.json"
        if not marker.is_file():
            return
        pending = []
        for task in json.loads(marker.read_text(encoding="utf-8-sig")):
            if any(row["id"] == task and row["state"] == "paused" and not
                   (row["serial"] == sold_history.SERIAL and self.sold_status()["enabled"]) for row in self.tasks()):
                try:
                    self.resume(task)
                except (OSError,ValueError,subprocess.SubprocessError):
                    pending.append(task)
        if pending:
            marker.write_text(json.dumps(pending), encoding="utf-8")
        else:
            marker.unlink()

    def collect_sold(self,stop):
        def status(step, _):
            self.sold_step = step

        worker = self.collector(sold_history.SERIAL,self.root,should_stop=stop.is_set,report_progress=status)
        worker.command[0] = self.adb
        try:
            if sold_history.collect(worker,self.root / "sold-history-4201",self.queue.token):
                self.sold_retry_at = float("inf")
        except InterruptedError:
            self.sold_step = "已暂停，下次从已确认记录继续"
        except Exception as error:
            self.sold_step = str(error)[:160]
        finally:
            with self.lock:
                self.sold_stop = None

    def devices(self):
        result = subprocess.run([self.adb, "devices", "-l"], capture_output=True,
                                text=True, timeout=8, check=True, creationflags=subprocess.CREATE_NO_WINDOW)
        devices = []
        for line in result.stdout.splitlines()[1:]:
            fields = line.split()
            if len(fields) < 2 or fields[1] not in {"device", "offline", "unauthorized"}:
                continue
            model = next((v[6:] for v in fields[2:] if v.startswith("model:")), "")
            devices.append(dict(serial=fields[0], state=fields[1], model=model.replace("_", " ")))
        return devices

    def tasks(self):
        with self.lock, self.queue.db() as db:
            rows = db.execute("""SELECT t.id,t.closed,t.started,c.workflow AS brand,c.serial,c.target,c.today_only
                FROM tasks t JOIN checkpoints c ON c.task=t.id
                ORDER BY t.closed,t.started DESC LIMIT 100""").fetchall()
            pending = {row["task"]: f'自动续跑待重试（{row["attempts"]}/{len(self.recovery_delays)}） · {row["message"]}'
                       for row in db.execute("SELECT * FROM collection_recovery WHERE attempts>0")}
            return [dict(row, archived=self.queue.archived_count(row["id"]),
                         state="running" if row["id"] in self.running else "completed" if row["closed"] else "paused",
                         **self.progress.get(row["id"], {"step": pending.get(row["id"], "")})) for row in rows]

    def deliveries(self):
        with self.queue.db() as db:
            rows = db.execute("""SELECT j.task,j.product,j.kind,j.state,j.attempts,j.receipt
              FROM jobs j WHERE j.kind IN ('archive','upload','save') ORDER BY j.rowid DESC LIMIT 180""")
            return [dict(row, receipt=json.loads(row["receipt"]) if row["receipt"] else None) for row in rows]

    def start(self, serial, brand, target, today_only, resume_id=None, automatic=False):
        if not isinstance(serial, str) or not re.fullmatch(r"[A-Za-z0-9._:\-]{1,128}", serial):
            raise ValueError("设备编号无效")
        if not isinstance(brand, str) or brand not in BRAND_LABELS:
            raise ValueError("请选择支持的品牌")
        if type(target) is not int or not 0 <= target <= 500 or type(today_only) is not bool:
            raise ValueError("采集件数须为 0–500，并且今日更新须为布尔值")
        if not any(device["serial"] == serial and device["state"] == "device" for device in self.devices()):
            raise ValueError("设备未连接或尚未授权 USB 调试")
        with self.lock:
            if self.upgrading:
                raise ValueError("采集工作台正在更新")
            if serial == sold_history.SERIAL and self.sold_status()["enabled"]:
                raise ValueError("4201 专用于箱包和珠宝的奢当家已售采集")
            if any(record[0] == serial for record in self.running.values()):
                raise ValueError("此设备已有运行任务")
            if any(record[1] == brand for record in self.running.values()):
                raise ValueError("这个品牌已有运行任务")
            checkpoints = self.queue.open_checkpoints()
            if any(row["serial"] == serial and row["task"] != resume_id for row in checkpoints):
                raise ValueError("此设备有未完成任务，请从原任务继续")
            binding = json.dumps([serial, brand], ensure_ascii=False)
            task = self.queue.start_task(binding, (brand, serial, target, today_only), expected_task=resume_id)
            stop = threading.Event()
            with self.queue.db() as db:
                if automatic and not db.execute("SELECT 1 FROM collection_recovery WHERE task=? AND due<=?",
                                                (task, time.time())).fetchone():
                    raise ValueError("自动续跑已取消或尚未到期")
                if not automatic:
                    db.execute("DELETE FROM collection_recovery WHERE task=?", (task,))
                db.execute("INSERT OR IGNORE INTO collection_recovery VALUES (?,0,0,-1,'')", (task,))
            self.running[task] = (serial, brand, stop)
            self.pause_generations[task] = uuid4().hex
            self.progress[task] = {"step": "正在连接手机"}
            self.last_progress[task] = time.monotonic()
            threading.Thread(target=self.collect, args=(task, serial, brand, target, today_only, stop),
                             daemon=True).start()
        return task

    def collect(self, task, serial, brand, target, today_only, stop):
        def update(step, completed):
            with self.lock:
                self.progress[task] = {"step": step, "completed": completed}
                self.last_progress[task] = time.monotonic()
        worker = None
        try:
            worker = self.collector(serial, self.root / "archives", should_stop=stop.is_set,
                                    brand=brand, report_progress=update)
            worker.command[0] = self.adb
            worker.sync_queue, worker.sync_task = self.queue, task
            completed = self.queue.archived_count(task)
            # Reapply the task's filters after restart. Existing archives determine where to continue.
            result = worker.run(target, resume_market=False, today_only=today_only, completed_before=completed)
            self.queue.finish_task(task)
            with self.queue.db() as db:
                db.execute("DELETE FROM collection_recovery WHERE task=?", (task,))
            update(result or "已完成", self.queue.archived_count(task))
        except InterruptedError:
            if task in self.stalled:
                self.collection_failed(task, "采集步骤长时间无进展", worker, True)
            else:
                update("已暂停，可从原任务继续", self.queue.archived_count(task))
        except Exception as error:
            message = str(error)[:500]
            retryable = any(part in message for part in (
                "等待商品详情超时", "相册未出现新增文件", "未能确认写入稳定", "device offline",
                "no devices", "读取手机相册失败", "无法回到商品列表顶部",
                "整页截图失败",
            )) and not stop.is_set()
            self.collection_failed(task, message, worker, retryable)
        finally:
            with self.lock:
                self.running.pop(task, None)
                self.last_progress.pop(task, None)
                self.stalled.discard(task)

    def collection_failed(self, task, message, worker, retryable):
        archived = self.queue.archived_count(task)
        retry_state = "manual"
        with self.lock, self.queue.db() as db:
            previous = db.execute("SELECT * FROM collection_recovery WHERE task=?", (task,)).fetchone()
            attempts = previous["attempts"] if previous and previous["archived"] == archived else 0
            if retryable and previous and attempts < len(self.recovery_delays):
                delay = self.recovery_delays[attempts]
                db.execute("UPDATE collection_recovery SET attempts=?,due=?,archived=?,message=? WHERE task=?",
                           (attempts+1, time.time()+delay, archived, message, task))
                step = f"自动续跑待重试（{attempts+1}/{len(self.recovery_delays)}） · {message}"
                retry_state = "scheduled"
            else:
                db.execute("DELETE FROM collection_recovery WHERE task=?", (task,))
                step = f"需人工处理 · {message}" if retryable else message
            self.progress[task] = {"step": step, "completed": archived}
        self.queue.report_failure(task, message, getattr(worker, "sync_product", None), retry_state=retry_state)

    def supervise(self):
        with self.lock, self.queue.db() as db:
            if self.upgrading:
                return
            for task, (_, _, stop) in self.running.items():
                if not stop.is_set() and time.monotonic()-self.last_progress[task] >= 300:
                    self.stalled.add(task)
                    stop.set()
                    self.progress[task]["step"] = "采集步骤长时间无进展，正在保存断点"
            due = [row["task"] for row in db.execute(
                "SELECT r.task FROM collection_recovery r JOIN tasks t ON t.id=r.task WHERE t.closed=0 AND r.due<=?",
                (time.time(),)) if row["task"] not in self.running]
        for task in due:
            try:
                self.resume(task, automatic=True)
            except (OSError, ValueError, subprocess.SubprocessError):
                continue

    def supervise_loop(self):
        while not self.halt.wait(10):
            try:
                self.supervise()
            except (OSError, subprocess.SubprocessError):
                continue

    def pause(self, task):
        with self.lock:
            if task not in self.running:
                raise ValueError("该任务当前未运行")
            with self.queue.db() as db:
                db.execute("DELETE FROM collection_recovery WHERE task=?", (task,))
            self.stalled.discard(task)
            self.running[task][2].set()

    def resume_token(self, task):
        with self.lock:
            return task + ":" + self.pause_generations.get(task, self.boot_generation)

    def resume(self, task, expected_token=None, automatic=False):
        with self.lock:
            if expected_token is not None and expected_token != self.resume_token(task):
                raise ValueError("暂停位置已变化，请重新下发")
            checkpoint = next((row for row in self.queue.open_checkpoints() if row["task"] == task), None)
            if checkpoint is None:
                raise ValueError("找不到该未完成任务")
            return self.start(checkpoint["serial"], checkpoint["workflow"], checkpoint["target"],
                          bool(checkpoint["today_only"]), resume_id=task, automatic=automatic)

    def deliver(self):
        with httpx.Client(timeout=60, follow_redirects=False, trust_env=False) as client:
            while not self.halt.is_set():
                if not self.queue.process_one(client, local_only=not self.queue.base_url):
                    self.halt.wait(0.4)

    def report(self, heartbeat):
        with httpx.Client(timeout=15, follow_redirects=False, trust_env=False) as client:
            while not self.halt.is_set():
                try:
                    heartbeat.tick(client)
                except (httpx.HTTPError, ValueError):
                    self.last_heartbeat = "发送失败"
                else:
                    self.last_heartbeat = "已发送"
                    self.resume_after_upgrade()
                    self.schedule_sold()
                self.halt.wait(20)


class LocalServer(ThreadingHTTPServer):
    def __init__(self, port, service, version="test"):
        super().__init__(("127.0.0.1", port), CollectorHandler)
        self.service = service
        self.version = version
        self.console = CollectionConsole(service)
        self.origin = "http://127.0.0.1:" + str(self.server_port)


class CollectorHandler(BaseHTTPRequestHandler):
    def prepare_upgrade(self):
        token = os.environ.get("LUXLIST_LOCAL_UPGRADE_TOKEN", "")
        if not token or not hmac.compare_digest(self.headers.get("X-LuxList-Upgrade", ""), token):
            self.respond(403, {"error": "更新验证失败"})
            return
        service = self.server.service
        coordinated = int(self.headers.get("Content-Length", "0")) > 0 and self.body().get("pauseRunning") is True
        with service.lock:
            if service.running or service.sold_stop is not None:
                if not coordinated:
                    self.respond(409, {"error": "正在采集，等当前任务结束或暂停后再更新。"})
                    return
                if not service.upgrading:
                    marker = service.root / "resume-after-upgrade.json"
                    previous = json.loads(marker.read_text(encoding="utf-8-sig")) if marker.is_file() else []
                    staged = marker.with_suffix(".tmp")
                    staged.write_text(json.dumps(list(dict.fromkeys([*previous,*service.running]))),encoding="utf-8")
                    staged.replace(marker)
                    if service.sold_stop is not None:
                        service.sold_stop.set()
                    service.upgrading = True
                    for _,_,stop in service.running.values():
                        stop.set()
                self.respond(202, {"accepted":False,"pausing":True})
                return
            service.upgrading = True
            service.halt.set()
        self.respond(200, {"accepted": True})
        self.server.shutdown()

    def respond(self, status, data, content_type="application/json", disposition=None):
        message = json.dumps(data, ensure_ascii=False).encode() if content_type == "application/json" else data
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(message)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if disposition:
            self.send_header("Content-Disposition", disposition)
        self.send_header("Content-Security-Policy", "frame-ancestors 'none'; default-src 'self'; "
                         "style-src 'self' 'unsafe-inline'; script-src 'self'; "
                         "img-src 'self' blob: data:; worker-src 'self' blob:")
        self.end_headers()
        self.wfile.write(message)

    def body(self):
        size = int(self.headers.get("Content-Length", 0))
        if self.headers.get_content_type() != "application/json" or not 0 < size <= 65536:
            raise ValueError("请求格式错误")
        content = json.loads(self.rfile.read(size))
        if not isinstance(content, dict):
            raise ValueError("请求格式错误")
        return content

    def read_console(self, path, parts):
        console = self.server.console
        ui = Path(__file__).with_name("collector-ui")
        if path in {"/", "/templates", "/editor/templates"}:
            return (ui / "index.html").read_bytes(), "text/html; charset=utf-8"
        if path == "/workbench-background.png":
            return (ui / "workbench-background.png").read_bytes(), "image/png"
        if len(parts) == 2 and parts[0] == "assets" and re.fullmatch(r"index-[A-Za-z0-9_-]+\.(js|css)", parts[1]):
            file = ui / "assets" / parts[1]
            if file.is_file():
                return file.read_bytes(), mimetypes.guess_type(file.name)[0] or "application/octet-stream"
        if path == "/api/templates":
            return console.templates()
        if path == "/api/workflows":
            return [dict(id=key, name=console.name(brand)) for key, brand in console.keys.items()]
        if len(parts) == 3 and parts[:2] == ["api", "workflows"]:
            return console.workflow(parts[2])
        if len(parts) == 3 and parts[:2] == ["api", "templates"]:
            brand = console.brand(parts[2])
            return {**console.workflow(parts[2]), "name": console.name(brand)}
        if path == "/api/workflow-runs/active":
            return console.active()
        if path == "/api/workbench/devices":
            return console.devices()
        if path == "/workbench":
            return console.gallery(parse_qs(urlsplit(self.path).query).get("brand", ["爱马仕"])[0])
        if len(parts) >= 5 and parts[:2] == ["workbench", "images"]:
            file, media = console.image(parts[2], parts[3], "/".join(parts[4:]))
            return file.read_bytes(), media
        if len(parts) == 4 and parts[:3] == ["api", "workbench", "trash"]:
            folder = console.group(parts[3], trash=True)
            return {"items": sorted((p.name for p in folder.iterdir() if p.is_dir()), reverse=True)
                    if folder.is_dir() else []}
        if len(parts) == 5 and parts[:3] == ["api", "workbench", "devices"] and parts[4] == "storage":
            return console.phone(parts[3])
        raise ConsoleError("找不到请求", 404)

    def write_console(self, parts):
        console = self.server.console
        if len(parts) == 4 and parts[:2] == ["api", "workflows"]:
            if parts[2] == "from-template":
                console.brand(parts[3])
                return {"id": parts[3]}
            if parts[3] == "execute":
                return console.execute(parts[2], parse_qs(urlsplit(self.path).query))
            if parts[3] == "stop":
                return console.stop(parts[2])
        if len(parts) == 5 and parts[:2] == ["api", "workbench"]:
            if parts[2] == "transmit":
                return console.transfer(parts[3], parts[4])
            if parts[2] == "listing":
                return console.listing(parts[3], parts[4], self.body())
            if parts[2] == "devices" and parts[4] == "clean-archived":
                return console.phone(parts[3], cleanup=True)
        if len(parts) == 3 and parts[:2] == ["api", "workbench"]:
            body = self.body()
            if parts[2] == "delete-products":
                return console.recycle(body.get("brand"), body.get("ids"))
            if parts[2] == "restore-product":
                return console.restore(body.get("brand"), body.get("id"))
        raise ConsoleError("找不到请求", 404)

    def dispatch(self, writable=False):
        if self.headers.get("Host") != "127.0.0.1:" + str(self.server.server_port) or (
            writable and self.headers.get("Origin") != self.server.origin
        ):
            self.respond(403, {"error": "该请求只能从本机工作台发起"})
            return
        service = self.server.service
        path = urlsplit(self.path).path
        parts = [unquote(part) for part in path.strip("/").split("/")]
        try:
            if not writable:
                if path in {"/diagnostics", "/workbench.js"}:
                    file, content = ("workbench.html", "text/html; charset=utf-8") if path == "/diagnostics" else (
                        "workbench.js", "text/javascript")
                    self.respond(200, Path(__file__).with_name(file).read_bytes(), content)
                    return
                if path == "/api/health":
                    result = dict(service="luxlist-collector", protocol=1, version=self.server.version,
                                  remoteDelivery=bool(service.queue.base_url), mode=service.delivery_mode,
                                  heartbeat=service.last_heartbeat)
                elif path == "/api/tasks":
                    result = {"tasks": service.tasks()}
                elif path == "/api/delivery":
                    result = {"deliveries": service.deliveries()}
                elif path == "/api/backfill":
                    result = service.backfill.status()
                elif path == "/api/sold-4201":
                    result = service.sold_status()
                elif path == "/api/plans":
                    result = {"plans": load_plans(service.root / "collector-plans.json"), "brands": list(BRAND_LABELS)}
                else:
                    result = self.read_console(path, parts)
            else:
                if path == "/api/update/prepare":
                    return self.prepare_upgrade()
                if path == "/api/backfill":
                    result = service.backfill.start(self.body())
                elif path == "/api/sold-4201":
                    body = self.body()
                    if body.get("action") == "pause":
                        with service.lock:
                            (service.root / "sold-history-paused-day").write_text(
                                sold_history.beijing_today().isoformat(),encoding="utf-8")
                            if service.sold_stop is not None:
                                service.sold_stop.set()
                        result = {"accepted":True}
                    elif body.get("action") == "start":
                        result = service.start_sold()
                    else:
                        raise ValueError("已售补采操作无效")
                elif path == "/api/plans":
                    body = self.body()
                    serial = body.pop("serial", None)
                    if not any(device["serial"] == serial and device["state"] == "device" for device in service.devices()):
                        raise ValueError("请选择已连接的手机")
                    plan_file = service.root / "collector-plans.json"
                    with service.lock:
                        plans = load_plans(plan_file)
                        plans[serial] = body
                        staging = plan_file.with_suffix(".tmp")
                        staging.write_text(json.dumps(plans, ensure_ascii=False), encoding="utf-8")
                        load_plans(staging)
                        staging.replace(plan_file)
                    result = {"saved": True}
                elif path == "/api/tasks/start":
                    body = self.body()
                    result = {"taskId": service.start(body.get("serial"), body.get("brand"), body.get("target"),
                                                      body.get("todayOnly", False))}
                elif path == "/api/tasks/pause":
                    body = self.body()
                    service.pause(body.get("taskId"))
                    result = {"accepted": True}
                elif path == "/api/tasks/resume":
                    body = self.body()
                    result = {"taskId": service.resume(body.get("taskId"))}
                else:
                    result = self.write_console(parts)
            if isinstance(result, tuple):
                self.respond(200, *result)
            else:
                self.respond(200, result)
        except ConsoleError as error:
            self.respond(error.status, {"detail": str(error), "error": str(error)})
        except (TypeError, ValueError) as error:
            self.respond(400, {"detail": str(error), "error": str(error)})
        except (OSError, subprocess.SubprocessError, IndexError):
            self.respond(503, {"error": "暂时无法读取本机采集状态"})

    def do_GET(self):
        self.dispatch()

    def do_POST(self):
        self.dispatch(writable=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--adb", required=True)
    parser.add_argument("--service-version", required=True)
    config = parser.parse_args()
    production = os.environ.get("LUXLIST_COLLECTOR_PRODUCTION_URL", "").rstrip("/")
    test = os.environ.get("LUXLIST_COLLECTOR_TEST_URL", "").rstrip("/")
    if production and test:
        parser.error("生产和测试回传需要独立启动")
    destination = production or test
    token = os.environ.get("LUXLIST_INGEST_TOKEN" if production else "LUXLIST_COLLECTOR_TEST_TOKEN", "")
    mode = "production" if production else "test"
    device = os.environ.get("COMPUTERNAME", "local-collector")
    if production and (production != "https://collector.example.invalid/next/api/miner-ingest/v2" or
                       device not in {"REDACTED_COMPUTER", "REDACTED_COMPUTER"}):
        parser.error("生产采集电脑或生产地址未匹配")
    if destination and (not token or not (
        production or destination == "https://gpt.example.invalid/next-test/api/miner-ingest"
        or re.fullmatch(r"http://127\.0\.0\.1:[0-9]+/[a-zA-Z0-9/_-]*", destination)
    )):
        parser.error("回传凭证或地址不符合当前环境")
    if production:
        config.data = config.data / "production"
    config.data.mkdir(parents=True, exist_ok=True)
    with (config.data / "service.lock").open("a+b") as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            parser.error("此采集数据目录已有服务在运行")
        queue = SyncQueue(config.data / ("production-queue.sqlite3" if production else "test-queue.sqlite3"),
                          destination, token, product_path="/products", device_id=device)
        service = CollectorService(config.data, config.adb, queue)
        service.delivery_mode = mode if destination else "local"
        with LocalServer(config.port, service, config.service_version) as server:
            delivery = threading.Thread(target=service.deliver, daemon=True)
            delivery.start()
            service.backfill.resume()
            if destination:
                heartbeat = CollectorHeartbeat(service, device, mode, config.data / "collector-plans.json")
                threading.Thread(target=service.report, args=(heartbeat,), daemon=True).start()
            if production:
                threading.Thread(target=service.supervise_loop, daemon=True).start()
            try:
                server.serve_forever()
            finally:
                service.halt.set()
                if service.upgrading:
                    delivery.join()


if __name__ == "__main__":
    main()
