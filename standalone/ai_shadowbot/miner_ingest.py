from __future__ import annotations

import json
import mimetypes
import os
import re
import time
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from io import BytesIO
from threading import Lock

import httpx
from PIL import Image, ImageOps


ENDPOINT = "https://gpt.example.invalid/next/api/miner-ingest/sourcing"
RECEIPT = "luxlist-receipt.json"
EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
UPLOAD_LOCK = Lock()


class IngestError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def load_token():
    token = os.environ.get("LUXLIST_INGEST_TOKEN")
    if not token:
        config = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "ai-shadowbot" / "luxlist-ingest.json"
        try:
            credentials = json.loads(config.read_text(encoding="utf-8-sig"))
            if credentials.get("endpoint") == ENDPOINT:
                token = credentials.get("token")
        except (OSError, ValueError, AttributeError):
            pass
    if not isinstance(token, str) or not token.strip():
        raise IngestError("未配置 LuxList 回传密钥", 503)
    return token.strip()


def product_form(folder, brand, metadata, photos, contact):
    if contact is None:
        contact = ""
    if not isinstance(contact, str):
        raise IngestError("商家手机号格式无效")
    contact = contact.strip()
    if contact and not re.fullmatch(r"1[3-9][0-9]{9}", contact):
        raise IngestError("如填写商家手机号，请使用已核验的 11 位中国大陆手机号")
    title = str(metadata.get("title") or folder.name.partition(" ")[2] or folder.name).strip()
    seller = str(metadata.get("store") or "").strip() or "店铺未记录"
    quote = None
    if metadata.get("price"):
        try:
            price = Decimal(str(metadata["price"]).replace(",", "").lstrip("¥￥ ").strip())
            if price.is_finite() and price > 0:
                quote = float(price)
        except InvalidOperation:
            pass
    if quote is not None and quote == float("inf"):
        quote = None
    product = dict(title=title, category="bag", seller=seller, brand=brand, quote=quote)
    if contact:
        product["contact"] = contact
    order = {name: index for index, name in enumerate(metadata.get("photo_order") or [])}
    gallery = [path for _, path in sorted(
        ((name.split("/", 1)[1], path) for name, path in photos.items() if name.startswith("03-图文/")),
        key=lambda pair: (order.get(pair[0], len(order)), pair[0]),
    )]
    details = sorted(path for name, path in photos.items() if name.startswith("04-细节图/"))
    info = sorted(path for path in folder.iterdir() if path.is_file() and path.resolve() == path
                  and path.suffix.lower() in EXTENSIONS and path.name.startswith(("01-商品信息.", "02-整页截图.")))
    if not gallery or not info:
        raise IngestError("需要至少一张实拍主图和一张商品信息截图")
    # Prefer the full-page screenshot and reserve space for the first detail photo.
    screenshot = next((path for path in info if path.name.startswith("02-整页截图.")), info[0])
    parts = [("main", gallery[0]), ("information", screenshot)]
    first_detail = details[:1]
    extras = [
        *(("gallery", path) for path in gallery[1:]),
        *(("detail", path) for path in details[1:]),
        *(("information", path) for path in info if path != screenshot),
    ]
    parts.extend(extras[:28 - len(first_detail)])
    if first_detail:
        detail_start = next((i for i, (field, _) in enumerate(parts) if field == "detail"), len(parts))
        parts.insert(detail_start, ("detail", first_detail[0]))
    sizes = [path.stat().st_size for _, path in parts]
    file_limit = 10_000_000
    total_limit = 60_000_000
    budget = total_limit // len(parts) if sum(min(size, file_limit) for size in sizes) > total_limit else file_limit
    files = [(field, upload_image(path, size, budget)) for (field, path), size in zip(parts, sizes)]
    return {"product": json.dumps(product, ensure_ascii=False)}, files


def upload_image(path: Path, size: int, budget: int):
    if not size:
        raise IngestError(f"商品含有空图片：{path.name}")
    if size <= budget:
        return path.name, path.read_bytes(), mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    try:
        with Image.open(path) as original:
            image = ImageOps.exif_transpose(original).convert("RGB")
        while True:
            for quality in (92, 85, 76, 65):
                output = BytesIO()
                image.save(output, format="JPEG", quality=quality)
                if output.tell() <= budget:
                    return path.stem + ".jpg", output.getvalue(), "image/jpeg"
            if max(image.size) <= 256:
                break
            image = image.resize(tuple(max(1, round(length * 0.8)) for length in image.size), Image.Resampling.LANCZOS)
    except (OSError, ValueError, Image.DecompressionBombError):
        raise IngestError(f"无法读取超限图片：{path.name}") from None
    raise IngestError(f"图片压缩后仍超限：{path.name}")


def upload(folder, brand, metadata, photos, contact):
    receipt_path = folder / RECEIPT
    with UPLOAD_LOCK:
        if receipt_path.is_symlink():
            raise IngestError("商品回执路径无效")
        if receipt_path.is_file():
            try:
                receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
                if isinstance(receipt.get("id"), str) and receipt["id"]:
                    return {**receipt, "alreadySent": True}
            except (ValueError, AttributeError):
                pass
        token = load_token()
        data, files = product_form(folder, brand, metadata, photos, contact)
        with httpx.Client(timeout=35, follow_redirects=False) as client:
            for attempt in range(3):
                try:
                    response = client.post(ENDPOINT, headers={"Authorization": "Bearer " + token}, data=data, files=files)
                except httpx.TransportError:
                    if attempt == 2:
                        raise IngestError("连接 LuxList 超时或失败，请稍后重试", 502) from None
                    time.sleep(2 ** attempt)
                    continue
                if response.status_code == 200:
                    break
                if response.status_code == 429:
                    retry = response.headers.get("Retry-After", "3")
                    try:
                        delay = max(0, float(retry))
                    except ValueError:
                        from email.utils import parsedate_to_datetime
                        try:
                            delay = max(0, (parsedate_to_datetime(retry) - datetime.now(timezone.utc)).total_seconds())
                        except (ValueError, TypeError):
                            delay = 3
                    if attempt == 2 or delay > 30:
                        raise IngestError("LuxList 正在限流，请按服务端等待时间稍后重试", 429)
                    time.sleep(delay)
                    continue
                if response.status_code >= 500 and attempt < 2:
                    time.sleep(2 ** attempt)
                    continue
                errors = {400: "LuxList 拒绝了商品资料，请检查手机号和图片", 401: "LuxList 回传密钥无效",
                          409: "该商品在 LuxList 已被移除"}
                raise IngestError(errors.get(response.status_code, "LuxList 暂时无法入库"), 502)
        try:
            receipt = response.json()
            if not isinstance(receipt.get("id"), str) or not receipt["id"] or type(receipt.get("imageCount")) is not int:
                raise ValueError
        except (ValueError, AttributeError):
            raise IngestError("LuxList 未返回有效入库回执，请重试确认", 502) from None
        receipt = {key: receipt[key] for key in ("id", "imageCount")}
        receipt["sentAt"] = datetime.now(timezone.utc).isoformat()
        temporary = folder / (RECEIPT + ".tmp")
        temporary.write_text(json.dumps(receipt, ensure_ascii=False), encoding="utf-8")
        temporary.replace(receipt_path)
        return receipt
