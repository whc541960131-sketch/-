import hashlib
import json
import re
import threading
from datetime import date
from pathlib import Path

from ai_shadowbot.luxlist_sync import save_metadata, upload_form
from ai_shadowbot.market_collector import BRAND_LABELS
from ai_shadowbot.miner_ingest import IngestError


class ArchiveBackfill:
    def __init__(self, service):
        self.service = service
        self.config = service.root / "historical-backfill.json"
        self.summary = service.root / "historical-backfill-summary.json"
        self.mutex = threading.Lock()
        self.thread = None
        self.progress = json.loads(self.summary.read_text(encoding="utf-8")) if self.summary.is_file() else {}

    def start(self, body):
        if self.service.delivery_mode != "production":
            raise ValueError("旧归档补传只在生产工作台运行")
        folder, day, limit = body.get("folder"), body.get("date"), body.get("limit")
        if not isinstance(folder, str) or not re.match(r"^[A-Za-z]:[\\/]", folder):
            raise ValueError("请选择本机的归档目录")
        root = Path(folder).resolve(strict=True)
        if not root.is_dir() or root == root.parent:
            raise ValueError("请选择采集工作台或箱包目录")
        if not isinstance(day, str) or date.fromisoformat(day).isoformat() != day:
            raise ValueError("请选择有效采集日期")
        if type(limit) is not int or not 0 <= limit <= 10000:
            raise ValueError("补传数量无效，填 0 表示整批")
        root = (root / "箱包").resolve() if (root / "箱包").is_dir() else root
        self.launch({"folder": str(root), "date": day, "limit": limit})
        return self.status()

    def launch(self, spec, *, persist=True):
        with self.mutex:
            if self.thread is not None and self.thread.is_alive():
                raise ValueError("当前已有历史归档补传在运行")
            if persist:
                save_metadata(self.config, spec)
            self.progress = {**spec, "state": "scanning", "found": 0, "queued": 0,
                             "alreadyTracked": 0, "review": 0}
            self.thread = threading.Thread(target=self.run, args=(spec,), daemon=True)
            self.thread.start()

    def resume(self):
        if self.service.delivery_mode == "production" and self.config.is_file():
            self.launch(json.loads(self.config.read_text(encoding="utf-8")), persist=False)

    def status(self):
        with self.mutex:
            result = dict(self.progress)
        if result.get("taskId"):
            with self.service.queue.db() as db:
                stats = db.execute("""SELECT
                    count(*) FILTER (WHERE s.state='sent' AND json_extract(s.receipt,'$.matchedExisting') IS NOT 1) AS saved,
                    count(*) FILTER (WHERE s.state='sent' AND json_extract(s.receipt,'$.matchedExisting') IS 1) AS matched,
                    count(*) FILTER (WHERE (u.state='failed' OR s.state='failed')) AS failed,
                    count(*) FILTER (WHERE s.state='pending' AND u.state!='failed') AS pending
                    FROM archives a JOIN jobs u ON u.id=a.upload_job JOIN jobs s ON s.id=a.save_job
                    WHERE a.task=?""", (result["taskId"],)).fetchone()
            result.update(dict(stats))
        return result

    def run(self, spec):
        root = Path(spec["folder"])
        queue = self.service.queue
        day = spec["date"].replace("-", "")
        report = self.service.root / ("historical-" + day + "-review.jsonl")
        try:
            task = queue.start_task("historical-backfill:" + json.dumps([str(root).casefold(), day, spec["limit"]]))
            self.progress.update(taskId=task, state="queuing")
            candidates = (p for p in sorted(root.glob("*/*/product.json"))
                          if re.match(r"^"+day+r"[-_ ]", p.parent.name))
            with report.open("a", encoding="utf-8") as needs_review:
                for details in candidates:
                    if self.service.halt.is_set():
                        return
                    self.progress["found"] += 1
                    folder = details.parent.resolve()
                    if details != folder / "product.json" or not folder.is_relative_to(root):
                        continue
                    with queue.db() as db:
                        row = db.execute("SELECT task FROM archives WHERE folder=?", (str(folder),)).fetchone()
                    if row:
                        if row["task"] == task:
                            self.progress["queued"] += 1
                        else:
                            self.progress["alreadyTracked"] += 1
                        if spec["limit"] and self.progress["queued"] >= spec["limit"]:
                            break
                        continue
                    while self.status().get("pending", 0) >= 10:
                        if self.service.halt.wait(2):
                            return
                    try:
                        metadata = json.loads(details.read_text(encoding="utf-8-sig"))
                        if not isinstance(metadata, dict) or not str(metadata.get("title") or "").strip():
                            raise ValueError("缺少商品原标题")
                        brand = folder.parent.name
                        if brand not in BRAND_LABELS:
                            raise ValueError("归档品牌待核对")
                        form, photos = upload_form(folder, brand, metadata)
                        main = next(content for role, (_, content, _) in photos if role == "main")
                        source = "legacy-archive:" + hashlib.sha256(main).hexdigest()
                        with queue.db() as db:
                            claimed = db.execute("SELECT folder FROM archives WHERE product=?", (source,)).fetchone()
                        if claimed:
                            raise ValueError("本机已有相同主图的历史记录")
                        if metadata.get("price") and not metadata.get("currency"):
                            metadata = {**metadata, "price": json.loads(form["product"]).get("quote"), "currency": "CNY"}
                        queue.enqueue(folder, brand, {**metadata, "taskId": task, "sourceProductId": source})
                        self.progress["queued"] += 1
                    except (OSError, ValueError, IngestError, StopIteration) as error:
                        self.progress["review"] += 1
                        needs_review.write(json.dumps({"folder": str(folder), "reason": str(error)}, ensure_ascii=False)+"\n")
                        needs_review.flush()
                    if spec["limit"] and self.progress["queued"] >= spec["limit"]:
                        break
            self.progress["state"] = "queued"
            save_metadata(self.summary, self.progress)
            if self.config.is_file():
                self.config.unlink()
        except (OSError, ValueError) as error:
            self.progress.update(state="failed", error=str(error))
