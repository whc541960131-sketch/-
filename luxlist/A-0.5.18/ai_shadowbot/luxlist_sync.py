from __future__ import annotations

import base64
import hashlib
import json
import os
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from ai_shadowbot.archive_photos import PHOTO_EXTENSIONS, PHOTO_SECTIONS, flatten_photos, photo_label


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def stable_id(value):
    return hashlib.sha256(encoded(value).encode()).hexdigest()


def product_id(metadata):
    if metadata.get("sourceProductId"):
        return metadata["sourceProductId"]
    platform_id = str(metadata.get("platformProductId") or "").strip()
    if platform_id:
        return "platform:" + platform_id
    try:
        url = urlsplit(str(metadata.get("sourceUrl") or ""))
    except ValueError:
        url = urlsplit("")
    if url.scheme in {"http", "https"} and url.hostname and url.path not in {"", "/"}:
        canonical = urlunsplit((url.scheme, url.netloc.lower(), url.path.rstrip("/"), url.query, ""))
        return "url:" + stable_id(canonical)
    return "archive:" + uuid.uuid4().hex


def save_metadata(path, metadata):
    tmp = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    tmp.write_text(encoded(metadata), encoding="utf-8")
    tmp.replace(path)


def upload_form(folder, brand, metadata):
    from ai_shadowbot.miner_ingest import product_form

    return product_form(folder, brand, metadata, archive_photos(folder), None, original=True)


def product_fields(brand, metadata):
    fields = {key: metadata[key] for key in (
        "title", "description", "condition", "specifications", "sourceUrl", "platformProductId",
    ) if metadata.get(key) is not None}
    fields.update(brand=brand, merchantName=metadata.get("store") or None)
    if metadata.get("price") not in (None, ""):
        fields["price"] = {"amount": str(metadata["price"]).replace(",", ""), "currency": metadata.get("currency")}
    return fields


def content_fingerprint(brand, metadata, files):
    return stable_id([product_fields(brand, metadata), [
        [role, name, hashlib.sha256(content).hexdigest()] for role, (name, content, _) in files
    ]])


def distinct_upload_images(files):
    main = next((hashlib.sha256(content).digest() for role, (_, content, _) in files if role == "main"), None)
    seen = {main}
    # Preserve the required information screenshot if the same bytes appear elsewhere.
    information = next((index for index, (role, (_, content, _)) in enumerate(files)
                        if role == "information" and hashlib.sha256(content).digest() != main), None)
    if main is None or information is None:
        raise DeliveryError("missing_distinct_screenshot", "缺少与实拍主图不同的商品信息截图", False)
    screenshot = hashlib.sha256(files[information][1][1]).digest()
    seen.add(screenshot)
    selected = []
    for index, (role, part) in enumerate(files):
        digest = hashlib.sha256(part[1]).digest()
        if role == "main" or index == information or digest not in seen:
            selected.append((role, part))
            seen.add(digest)
    return selected


def archive_photos(folder):
    photos = {}
    candidates = [*folder.iterdir(), *(p for section in PHOTO_SECTIONS for p in (folder / section).glob("*"))]
    for path in candidates:
        if path.is_file() and path.resolve() == path and path.suffix.lower() in PHOTO_EXTENSIONS:
            label = photo_label(folder, path)
            if label.partition("/")[0] in PHOTO_SECTIONS:
                photos[label] = path
    return photos


class DeliveryError(Exception):
    def __init__(self, code, message, retryable=True):
        super().__init__(message)
        self.code, self.retryable = code, retryable


class SyncQueue:
    def __init__(self, database, base_url, token, retry_delay=2, product_path="/products/upsert",
                 device_id=None):
        self.product_path = product_path
        self.device_id = device_id
        self.database = Path(database)
        self.database.parent.mkdir(parents=True, exist_ok=True)
        self.base_url, self.token, self.retry_delay = base_url.rstrip("/"), token, retry_delay
        self.cooldown_until = 0
        with self.db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS tasks (
                    id TEXT PRIMARY KEY, binding TEXT NOT NULL, started TEXT NOT NULL,
                    closed INTEGER NOT NULL DEFAULT 0, sequence INTEGER NOT NULL DEFAULT 0
                );
                CREATE UNIQUE INDEX IF NOT EXISTS open_binding ON tasks(binding) WHERE closed=0;
                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY, task TEXT NOT NULL, product TEXT, kind TEXT NOT NULL,
                    body TEXT NOT NULL, parent TEXT, attempts INTEGER NOT NULL DEFAULT 0,
                    due REAL NOT NULL DEFAULT 0, state TEXT NOT NULL DEFAULT 'pending', receipt TEXT
                );
                CREATE TABLE IF NOT EXISTS attempts (
                    id INTEGER PRIMARY KEY, job TEXT NOT NULL, task TEXT NOT NULL,
                    stage TEXT NOT NULL, at TEXT NOT NULL, outcome TEXT NOT NULL, detail TEXT
                );
                CREATE TABLE IF NOT EXISTS archives (
                    folder TEXT PRIMARY KEY, task TEXT NOT NULL, product TEXT NOT NULL,
                    revision INTEGER NOT NULL, fingerprint TEXT NOT NULL, upload_job TEXT NOT NULL,
                    save_job TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS product_revisions (
                    product TEXT PRIMARY KEY, version INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS checkpoints (
                    task TEXT PRIMARY KEY REFERENCES tasks(id), workflow TEXT NOT NULL,
                    serial TEXT NOT NULL, target INTEGER NOT NULL, today_only INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS control_receipts (
                    id TEXT PRIMARY KEY, task TEXT NOT NULL, state TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS queue_migrations (name TEXT PRIMARY KEY);
            """)
            if self.base_url == "https://collector.example.invalid/next/api/miner-ingest/v2":
                applied = db.execute("INSERT OR IGNORE INTO queue_migrations VALUES ('repair-direct-image-errors')").rowcount
                if applied:
                    db.execute("""UPDATE jobs SET state='pending',due=0
                        WHERE kind='upload' AND state='failed' AND EXISTS (
                          SELECT 1 FROM attempts a WHERE a.id=(SELECT max(b.id) FROM attempts b WHERE b.job=jobs.id)
                          AND a.detail IN ('HTTP 400','HTTP 422')
                        )""")

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.database, timeout=15)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def start_task(self, binding, checkpoint=None, expected_task=None):
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT id FROM tasks WHERE binding=? AND closed=0", (binding,)).fetchone()
            if expected_task is not None and (not row or row["id"] != expected_task):
                raise ValueError("原采集任务的断点已变化")
            if row:
                task = row["id"]
            else:
                task = "task-" + uuid.uuid4().hex
                db.execute("INSERT INTO tasks(id,binding,started) VALUES (?,?,?)", (task, binding, utc_now()))
                self.event(db, task, "task.started")
            if checkpoint is not None:
                db.execute("INSERT INTO checkpoints VALUES (?,?,?,?,?) ON CONFLICT(task) DO NOTHING",
                           (task, *checkpoint))
            return task

    def open_checkpoints(self):
        with self.db() as db:
            return [dict(row) for row in db.execute("""
                SELECT c.* FROM checkpoints c JOIN tasks t ON t.id=c.task
                WHERE t.closed=0 ORDER BY t.started DESC
            """)]

    def finish_task(self, task, status="task.completed"):
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            if self.product_path != "/products":
                self.event(db, task, status)
            db.execute("UPDATE tasks SET closed=1 WHERE id=?", (task,))

    def archived_count(self, task):
        with self.db() as db:
            jobs = db.execute(
                "SELECT product, body, state FROM jobs WHERE task=? AND kind='archive'", (task,)
            ).fetchall()
        return len({
            job["product"] for job in jobs
            if job["state"]=="sent" or Path(json.loads(job["body"])["folder"]).is_dir()
        })

    def report_failure(self, task, message, product=None, retry_state="manual"):
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            self.event(db, task, "stage.failed", product, stage="collect", errorCode="collection_failed",
                       errorMessage=message[:500], attempt=1, retryState=retry_state, nextRetryAt=None)

    def event(self, db, task, status, product=None, parent=None, **extra):
        sequence = db.execute("UPDATE tasks SET sequence=sequence+1 WHERE id=? RETURNING sequence",
                              (task,)).fetchone()[0]
        event_id = "evt-" + stable_id([task, sequence])
        body = dict(taskId=task, eventId=event_id, sequence=sequence, status=status,
                    occurredAt=utc_now(), source="shedangjia", **extra)
        if product:
            body["sourceProductId"] = product
        self.add_job(db, event_id, task, product, "event", body, parent)
        return event_id

    @staticmethod
    def add_job(db, key, task, product, kind, body, parent=None):
        db.execute("INSERT INTO jobs(id,task,product,kind,body,parent) VALUES (?,?,?,?,?,?)",
                   (key, task, product, kind, encoded(body), parent))

    def recognize(self, task, metadata):
        product = product_id(metadata)
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                "SELECT id FROM jobs WHERE task=? AND product=? AND json_extract(body,'$.status')='product.recognized'",
                (task, product)).fetchone()
            if not existing:
                self.event(db, task, "product.recognized", product)
        return product

    def stage_archive(self, pending, folder, brand, metadata):
        pending, folder = pending.resolve(), folder.resolve()
        task, product = metadata["taskId"], metadata["sourceProductId"]
        key = "archive-" + stable_id([task, str(folder)])
        with self.db() as db:
            self.add_job(db, key, task, product, "archive",
                         dict(pending=str(pending), folder=str(folder), brand=brand, metadata=metadata))
        try:
            pending.rename(folder)
        except FileNotFoundError:
            if not folder.is_dir():
                raise

    def enqueue(self, folder, brand, metadata):
        folder = folder.resolve()
        task, product = metadata["taskId"], metadata["sourceProductId"]
        _, files = upload_form(folder, brand, metadata)
        fingerprint = content_fingerprint(brand, metadata, files)
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            previous = db.execute("SELECT * FROM archives WHERE folder=?", (str(folder),)).fetchone()
            if previous and previous["fingerprint"] == fingerprint:
                return previous["save_job"]
            revision = db.execute("""
                INSERT INTO product_revisions VALUES (?,1)
                ON CONFLICT(product) DO UPDATE SET version=version+1 RETURNING version
            """, (product,)).fetchone()[0]
            upload = "upload-" + stable_id([product, revision])
            save = "save-" + stable_id([product, revision])
            self.add_job(db, upload, task, product, "upload",
                         dict(folder=str(folder), brand=brand, metadata=metadata, revision=revision, fingerprint=fingerprint))
            self.add_job(db, save, task, product, "save", dict(upload=upload, revision=revision), upload)
            db.execute("""INSERT OR REPLACE INTO archives
                          (folder,task,product,revision,fingerprint,upload_job,save_job) VALUES (?,?,?,?,?,?,?)""",
                       (str(folder), task, product, revision, fingerprint, upload, save))
        return save

    def status(self, folder):
        with self.db() as db:
            row = db.execute("""SELECT u.state AS uploaded,u.receipt AS upload,a.task,a.product,a.revision,
                               s.state AS saved,s.receipt AS save FROM archives a
                               JOIN jobs u ON u.id=a.upload_job JOIN jobs s ON s.id=a.save_job
                               WHERE a.folder=?""", (str(folder.resolve()),)).fetchone()
        if not row:
            return None
        result = dict(taskId=row["task"], sourceProductId=row["product"], revision=row["revision"],
                      imagesUploaded=row["uploaded"] == "sent", saved=row["saved"] == "sent")
        if row["save"]:
            result.update({key: value for key, value in json.loads(row["save"]).items()
                           if key in {"productId", "savedAt"}})
        return result

    def attempts(self, task):
        with self.db() as db:
            return [dict(row) for row in db.execute("SELECT * FROM attempts WHERE task=? ORDER BY id", (task,))]

    def request(self, client, path, key, **kwargs):
        import httpx

        headers = {"Authorization": "Bearer " + self.token, "Idempotency-Key": key}
        if self.device_id:
            headers["X-Collector-Device"] = self.device_id
        try:
            response = client.post(self.base_url + path, headers=headers, **kwargs)
        except httpx.TransportError as exc:
            raise DeliveryError("transport", type(exc).__name__) from exc
        if not response.is_success:
            status = response.status_code
            message = f"HTTP {status}"
            try:
                detail = response.json().get("error")
                if isinstance(detail, str) and detail and len(detail) <= 250:
                    message += " · " + detail
            except (ValueError, AttributeError):
                pass
            error = DeliveryError(f"http_{status}", message,
                                  response.status_code in {408, 429} or response.status_code >= 500)
            retry_after = response.headers.get("Retry-After", "")
            error.delay = int(retry_after) if retry_after.isdigit() else 0
            if status == 429:
                self.cooldown_until = max(self.cooldown_until, time.time() + max(error.delay, 5))
            raise error
        try:
            result = response.json()
            if isinstance(result, dict):
                return result
        except ValueError:
            pass
        raise DeliveryError("invalid_receipt", "响应缺少可识别的 JSON 回执")

    def direct_upload(self, client, key, data, files):
        import httpx

        payload = {
            "taskId": data["taskId"], "sourceProductId": data["sourceProductId"],
            "revision": int(data["revision"]), "product": json.loads(data["product"]),
            "images": [
                {"name": name[-160:], "role": role, "sha": hashlib.sha256(content).hexdigest(),
                 "md5": base64.b64encode(hashlib.md5(content).digest()).decode("ascii"),
                 "size": len(content), "mime": mime}
                for role, (name, content, mime) in files
            ],
        }
        try:
            prepared = self.request(client, "/sourcing-direct", key, json={**payload, "phase": "prepare"})
        except DeliveryError as error:
            if error.code == "http_404":
                return self.request(client, "/sourcing", key, data=data, files=files)
            raise
        uploads = prepared.get("uploads")
        if not isinstance(uploads, list) or len(uploads) != len(files):
            raise DeliveryError("oss_plan_invalid", "OSS 直传计划缺少图片")
        for expected, upload, (_, (_, content, _)) in zip(payload["images"], uploads, files):
            if not isinstance(upload, dict) or upload.get("sha") != expected["sha"]:
                raise DeliveryError("oss_plan_invalid", "OSS 直传计划与原图不一致")
            url, headers = upload.get("url"), upload.get("headers")
            try:
                address = urlsplit(url) if isinstance(url, str) else urlsplit("")
                domain = address.hostname or ""
                valid_host = address.scheme == "https" and not address.username and not address.password and (
                    address.port in (None, 443) and domain.endswith(".aliyuncs.com")
                    and ".oss-" in domain and "-internal." not in domain
                )
            except ValueError:
                valid_host = False
            expected_headers = {
                "content-type": expected["mime"], "content-md5": expected["md5"],
                "content-length": str(expected["size"]), "x-oss-object-acl": "private",
                "x-oss-forbid-overwrite": "true",
            }
            if not valid_host or headers != expected_headers:
                raise DeliveryError("oss_plan_invalid", "OSS 上传地址或校验头无效")
            try:
                result = client.put(url, headers=headers, content=content, follow_redirects=False)
            except httpx.TransportError as error:
                raise DeliveryError("oss_transport", type(error).__name__) from error
            if not result.is_success and result.status_code != 409:
                raise DeliveryError("oss_http_" + str(result.status_code),
                                    "OSS 上传返回 HTTP " + str(result.status_code),
                                    result.status_code in {403, 408, 429} or result.status_code >= 500)
        return self.request(client, "/sourcing-direct", key, json={**payload, "phase": "complete"})

    def deliver(self, client, job):
        body = json.loads(job["body"])
        key, task, product = job["id"], job["task"], job["product"]
        if job["kind"] == "archive":
            pending, folder = Path(body["pending"]), Path(body["folder"])
            if not folder.exists():
                try:
                    pending.rename(folder)
                except FileNotFoundError:
                    if not folder.is_dir():
                        raise
            flatten_photos(folder)
            self.enqueue(folder, body["brand"], body["metadata"])
            return {"archived": True}
        if job["kind"] == "event":
            receipt = self.request(client, "/events", key, json=body)
            if receipt.get("eventId") != key or not (receipt.get("accepted") is True or receipt.get("duplicate") is True):
                raise DeliveryError("event_unconfirmed", "服务端未确认事件")
            return receipt
        if job["kind"] == "upload":
            folder = Path(body["folder"])
            data, files = upload_form(folder, body["brand"], body["metadata"])
            if content_fingerprint(body["brand"], body["metadata"], files) != body["fingerprint"]:
                raise DeliveryError("archive_changed", "原图已变化，请提交新的资料版本", False)
            data.update(taskId=task, sourceProductId=product, revision=str(body["revision"]))
            if self.base_url == "https://collector.example.invalid/next/api/miner-ingest/v2":
                files = distinct_upload_images(files)
                receipt = self.direct_upload(client, key, data, files)
            else:
                receipt = self.request(client, "/sourcing", key, data=data, files=files)
            assets = receipt.get("assets")
            roles = [item.get("role") for item in assets if isinstance(item, dict)] if isinstance(assets, list) else []
            if (not isinstance(receipt.get("id"), str) or not receipt["id"]
                    or type(receipt.get("imageCount")) is not int or receipt["imageCount"] != len(files)
                    or roles != [role for role, _ in files]
                    or not all(isinstance(item.get("ref"), str) and item["ref"] for item in assets)):
                raise DeliveryError("upload_unconfirmed", "服务端未确认有序原图引用")
            return receipt
        with self.db() as db:
            upload = db.execute("SELECT body,receipt FROM jobs WHERE id=?", (body["upload"],)).fetchone()
        incoming = json.loads(upload["body"])
        assets = json.loads(upload["receipt"])["assets"]
        receipt = self.request(client, self.product_path, key, json=dict(
            taskId=task, sourceProductId=product, source="shedangjia", revision=body["revision"],
            product=product_fields(incoming["brand"], incoming["metadata"]), images=assets))
        if not (receipt.get("saved") is True and isinstance(receipt.get("productId"), str)
                and receipt["productId"] and isinstance(receipt.get("savedAt"), str) and receipt["savedAt"]):
            raise DeliveryError("save_unconfirmed", "未收到产品库保存确认")
        return receipt

    def process_one(self, client, task=None, local_only=False):
        from ai_shadowbot.miner_ingest import IngestError

        local_only = local_only or time.time() < self.cooldown_until
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            job = db.execute("""SELECT j.* FROM jobs j LEFT JOIN jobs p ON p.id=j.parent
                WHERE j.state='pending' AND j.due<=? AND (
                    j.parent IS NULL OR p.state='sent' OR
                    (j.kind='save' AND p.kind='event' AND EXISTS (
                        SELECT 1 FROM jobs u WHERE u.id=json_extract(j.body,'$.upload')
                          AND u.kind='upload' AND u.state='sent'
                    ))
                )
                  AND (? IS NULL OR j.task=?)
                  AND (?=0 OR j.kind='archive')
                ORDER BY j.rowid LIMIT 1""", (time.time(), task, task, local_only)).fetchone()
            if not job:
                return False
            db.execute("UPDATE jobs SET due=? WHERE id=?", (time.time()+120, job["id"]))
        count = job["attempts"] + 1
        stage = {"archive":"collect", "upload":"upload", "save":"ingest", "event":"event"}[job["kind"]]
        try:
            receipt = self.deliver(client, job)
        except (DeliveryError, IngestError, OSError) as error:
            retry = error.retryable if isinstance(error, DeliveryError) else isinstance(error, OSError)
            detail = str(error)[:500]
            delay = max(min(300, self.retry_delay * 2 ** min(count-1, 8)), getattr(error, "delay", 0))
            next_at = time.time() + delay
            with self.db() as db:
                db.execute("BEGIN IMMEDIATE")
                db.execute("UPDATE jobs SET state=?,attempts=?,due=? WHERE id=?",
                           ("pending" if retry else "failed", count, next_at, job["id"]))
                db.execute("INSERT INTO attempts(job,task,stage,at,outcome,detail) VALUES (?,?,?,?,?,?)",
                           (job["id"],job["task"],stage,utc_now(),"retry" if retry else "failed",detail))
                if stage != "event":
                    self.event(db, job["task"], "stage.failed", job["product"], stage=stage,
                               errorCode=getattr(error, "code", "local_error"), errorMessage=detail, attempt=count,
                               retryState="scheduled" if retry else "manual",
                               nextRetryAt=datetime.fromtimestamp(next_at, timezone.utc).isoformat() if retry else None)
        else:
            with self.db() as db:
                db.execute("BEGIN IMMEDIATE")
                db.execute("UPDATE jobs SET state='sent',attempts=?,receipt=? WHERE id=?",
                           (count, encoded(receipt), job["id"]))
                db.execute("INSERT INTO attempts(job,task,stage,at,outcome) VALUES (?,?,?,?,?)",
                           (job["id"],job["task"],stage,utc_now(),"accepted"))
                if stage == "upload":
                    self.event(db, job["task"], "images.uploaded", job["product"],
                               imageCount=receipt["imageCount"],
                               revision=json.loads(job["body"])["revision"])
        return True

    def run_worker(self, stop, task=None):
        import httpx

        with httpx.Client(timeout=25, follow_redirects=False, trust_env=False) as client:
            while not stop.is_set():
                if not self.process_one(client, task=task):
                    stop.wait(1)


def configured_queue():
    production = os.environ.get("LUXLIST_SYNC_PRODUCTION_URL")
    if production:
        if production.rstrip("/") not in {
            "https://collector.example.invalid/next/api/miner-ingest/v2",
            "https://gpt.example.invalid/next/api/miner-ingest/v2",
        }:
            raise ValueError("Unexpected LuxList production destination")
        if os.environ.get("LUXLIST_SYNC_TEST_URL"):
            raise ValueError("Run production sync in a separate collector process")
        database = os.environ.get("LUXLIST_SYNC_PRODUCTION_DB")
        token = os.environ.get("LUXLIST_INGEST_TOKEN")
        if not database or not token:
            raise ValueError("Production requires a dedicated queue and bearer token")
        if os.environ.get("LUXLIST_SYNC_TEST_DB") and Path(database).resolve() == Path(
                os.environ["LUXLIST_SYNC_TEST_DB"]).resolve():
            raise ValueError("Do not reuse the test queue for production")
        device_id = os.environ.get("COMPUTERNAME")
        expected_device = os.environ.get("LUXLIST_COLLECTOR_DEVICE", device_id)
        if device_id not in {"REDACTED_COMPUTER", "REDACTED_COMPUTER"} or device_id != expected_device:
            raise ValueError("Production collector device identity does not match the configured machine")
        return SyncQueue(database, production, token, product_path="/products", device_id=device_id)
    base = os.environ.get("LUXLIST_SYNC_TEST_URL", "")
    if not base:
        return None
    url = urlsplit(base)
    remote_test = base.rstrip("/") == "https://gpt.example.invalid/next-test/api/miner-ingest"
    if not remote_test and (url.scheme != "http" or url.hostname not in {"127.0.0.1", "::1", "localhost"}
                            or url.username or url.query or url.fragment):
        raise ValueError("Only a loopback mock or the approved LuxList test address is supported")
    token = os.environ.get("LUXLIST_INGEST_TOKEN" if remote_test else "LUXLIST_SYNC_TEST_TOKEN")
    database = os.environ.get("LUXLIST_SYNC_TEST_DB")
    if not token or not database:
        raise ValueError("Local sync requires a separate test token and database")
    return SyncQueue(database, base, token, product_path="/products" if remote_test else "/products/upsert")
