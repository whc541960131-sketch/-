"""Local listing review, pricing and export rules for the collection workbench."""
from __future__ import annotations

import difflib
import hashlib
import json
import re
import sqlite3
from contextlib import closing
from datetime import datetime
from decimal import Decimal, InvalidOperation, ROUND_CEILING
from pathlib import Path

STATUSES = ("草稿", "待导出", "已导出", "在线", "已下架", "被回收", "AG 验证待处理")
ATTRIBUTES = ("series", "style", "color", "material", "hardware")
FIELD_LABELS = dict(zip(ATTRIBUTES, ("系列", "包型", "颜色", "材质", "五金")))
FIELDS = ("title", "batch", "exchange_rate", "tax_rate", "platform_fee", "margin",
          "price_usd", *ATTRIBUTES, "status", "defect", "photo_order")
PHOTO_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}


def number(value):
    try:
        n = Decimal(str(value).replace(",", "").strip())
        return n if n.is_finite() else None
    except (InvalidOperation, ValueError):
        return None


def pricing(record, purchase):
    cost = number(purchase)
    cost = cost + 700 if cost is not None and cost > 0 else None
    batch = number(record.get("batch")) or 0
    rule = "v35" if 1 <= batch <= 12 else "手动利润率" if batch >= 13 else ""
    margin = Decimal(28) if rule == "v35" else number(record.get("margin"))
    exchange = number(record.get("exchange_rate"))
    tax = number(record.get("tax_rate"))
    fee = number(record.get("platform_fee"))
    sale = number(record.get("price_usd"))
    target = actual = None
    if cost is not None and exchange and exchange > 0 and tax is not None and fee is not None and tax >= 0 and fee >= 0:
        deduction = Decimal(".13") * (1 + tax / 100) + fee / 100
        if margin is not None and 0 <= margin < 100 and deduction + margin / 100 < 1:
            target = int((cost / exchange / (1 - deduction - margin / 100)).to_integral_value(rounding=ROUND_CEILING))
        if sale and sale > 0:
            actual = round(float((1 - deduction - cost / exchange / sale) * 100), 2)
    return dict(cost=str(cost) if cost is not None else None, rule=rule, target=target, actual=actual,
                low_margin=actual is not None and margin is not None and Decimal(str(actual)) < margin)


def review(brand, record, available, purchase, other_titles):
    errors, warnings, title_errors = [], [], []
    title = str(record.get("title") or "").strip()
    if not title or len(title) >= 80:
        title_errors.append("标题需为 1–79 个字符")
    if not re.search(r"\bAUTH$", title, re.I):
        title_errors.append("标题须以 AUTH 收尾")
    prohibited = re.findall(
        r"\b(?:vintage|used|mini|pre[- ]?owned|mint|excellent|condition|size|cm|mm|inches|\d+(?:\.\d+)?(?:cm|mm))\b|[,，]|\b[A-Z]{1,4}\d{4,}\b",
        title, re.I,
    )
    if prohibited:
        title_errors.append("标题禁用内容：" + "、".join(dict.fromkeys(prohibited)))
    folded = title.casefold()
    if brand.casefold() not in folded and not (brand == "爱马仕" and re.search(r"herm[eè]s", folded)) and not (brand == "LV" and "louis vuitton" in folded):
        title_errors.append("标题缺少品牌")
    positions = {}
    for name in ATTRIBUTES:
        value = str(record.get(name) or "").strip()
        if not value or len(value) > 18:
            errors.append(FIELD_LABELS[name] + "必填且最多 18 字符")
        elif value.casefold() not in folded:
            title_errors.append("标题缺少" + FIELD_LABELS[name])
        else:
            positions[name] = folded.index(value.casefold())
    if "hardware" in positions and "style" in positions and positions["hardware"] > positions["style"]:
        title_errors.append("五金须放在包型之前")
    if title and any(difflib.SequenceMatcher(None, folded, other.casefold()).ratio() >= .9 for other in other_titles):
        warnings.append("标题与库内商品高度相似")
    errors.extend(title_errors)
    photos = record.get("photo_order") or []
    if len(photos) < 6 or len(photos) > 20:
        errors.append("请选择 6–20 张商品照片")
    if not record.get("photos_verified"):
        errors.append("请复核首图和发票／内码图")
    if len(set(photos)) != len(photos) or any(photo not in available for photo in photos):
        errors.append("图片有重复、已排除或已不存在")
    if 6 <= len(photos) <= 20 and all(photo in available for photo in photos):
        checksums = set()
        for photo in photos:
            if re.search(r"发票|内码|invoice|serial.?code", Path(photo).stem, re.I):
                errors.append("请剔除发票或内码图片：" + photo)
                continue
            try:
                with available[photo].open("rb") as stream:
                    digest = hashlib.file_digest(stream, "sha256").digest()
            except OSError:
                errors.append("图片无法读取：" + photo)
                continue
            if digest in checksums:
                errors.append("图片内容完全重复：" + photo)
            checksums.add(digest)
    batch = number(record.get("batch"))
    if batch is None or batch < 1 or batch != batch.to_integral_value():
        errors.append("请填写有效批次号")
    sale = number(record.get("price_usd"))
    if sale is None or sale <= 0 or sale != sale.to_integral_value():
        errors.append("美元售价必须是正整数")
    price = pricing(record, purchase)
    if price["target"] is None:
        errors.append("定价参数不完整，需录入汇率、税率、平台费及适用利润率")
    if price["low_margin"]:
        warnings.append("售价低于目标利润率")
    if record.get("defect"):
        warnings.append("商品已标记瑕疵")
    return {"errors": errors, "warnings": warnings, "title_errors": title_errors,
            "title_length": len(title), "pricing": price}


class ListingStore:
    def __init__(self, root: Path):
        self.path = root / ".listing.sqlite3"

    def connect(self):
        db = sqlite3.connect(self.path, timeout=12)
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE IF NOT EXISTS listings (
                brand TEXT NOT NULL, product TEXT NOT NULL, sku INTEGER UNIQUE NOT NULL,
                revision INTEGER NOT NULL DEFAULT 0, fields TEXT NOT NULL DEFAULT '{}',
                PRIMARY KEY (brand, product)
            );
            CREATE TABLE IF NOT EXISTS listing_audit (
                id INTEGER PRIMARY KEY, at TEXT, brand TEXT, product TEXT, action TEXT, details TEXT
            );
        """)
        return db

    def list(self, brand, ids):
        with closing(self.connect()) as db, db:
            rows = {row["product"]: row for row in db.execute("SELECT * FROM listings WHERE brand=?", (brand,))}
            missing = sorted(item for item in ids if item not in rows)
            if missing:
                db.execute("BEGIN IMMEDIATE")
                counter = db.execute("SELECT COALESCE(MAX(sku),1367) FROM listings").fetchone()[0]
                for item in missing:
                    if db.execute("SELECT 1 FROM listings WHERE brand=? AND product=?", (brand, item)).fetchone():
                        continue
                    counter += 1
                    db.execute("INSERT INTO listings (brand,product,sku) VALUES (?,?,?)", (brand,item,counter))
                rows = {row["product"]: row for row in db.execute("SELECT * FROM listings WHERE brand=?", (brand,))}
        return {item: self.format(rows[item]) for item in ids if item in rows}

    @staticmethod
    def format(row):
        return {**json.loads(row["fields"]), "sku": f"WHC-{row['sku']}", "revision": row["revision"],
                "account": "2 店 - echluxury", "condition": "AB VERY GOOD"}

    def save(self, brand, product, fields, revision):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM listings WHERE brand=? AND product=?", (brand,product)).fetchone()
            if row is None or row["revision"] != revision:
                return None
            db.execute("UPDATE listings SET fields=?,revision=revision+1 WHERE brand=? AND product=?",
                       (json.dumps(fields, ensure_ascii=False),brand,product))
            self.audit(db, brand, product, "保存审核", json.dumps(fields, ensure_ascii=False))
            return self.format(db.execute("SELECT * FROM listings WHERE brand=? AND product=?", (brand,product)).fetchone())

    def other_titles(self, brand, product):
        with closing(self.connect()) as db:
            return [json.loads(row["fields"]).get("title") for row in
                    db.execute("SELECT fields FROM listings WHERE NOT(brand=? AND product=?)", (brand,product))
                    if json.loads(row["fields"]).get("title")]

    @staticmethod
    def audit(db, brand, product, action, detail=""):
        db.execute("INSERT INTO listing_audit(at,brand,product,action,details) VALUES (?,?,?,?,?)",
                   (datetime.now().isoformat(timespec="seconds"),brand,product,action,detail))
