from __future__ import annotations

import json
import mimetypes
import re
from decimal import Decimal, InvalidOperation
from pathlib import Path
from io import BytesIO
from PIL import Image, ImageOps


EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}


class IngestError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def product_form(folder, brand, metadata, photos, contact, *, original=False):
    if contact is None:
        contact = ""
    if not isinstance(contact, str):
        raise IngestError("商家手机号格式无效")
    contact = contact.strip()
    if contact and not re.fullmatch(r"1[3-9][0-9]{9}", contact):
        raise IngestError("如填写商家手机号，请使用已核验的 11 位中国大陆手机号")
    title = str(metadata.get("title") or folder.name.partition(" ")[2] or folder.name).strip()
    seller = str(metadata.get("store") or "").strip()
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
    long_only = metadata.get("longScreenshotOnly") is True
    if long_only:
        info = [path for path in info if path.name.startswith("02-整页截图.")]
    if not gallery or not info:
        if long_only:
            raise IngestError("需要至少一张实拍主图和一张整页长截图")
        raise IngestError("需要至少一张实拍主图和一张商品信息截图")
    # Prefer the full-page screenshot and reserve space for the first detail photo.
    screenshot = next((path for path in info if path.name.startswith("02-整页截图.")), info[0])
    parts = [("main", gallery[0]), ("information", screenshot)]
    first_detail = details[:1]
    extras = [
        *(("gallery", path) for path in gallery[1:]),
        *(("detail", path) for path in details[1:]),
        *(("information", path) for path in info if path != screenshot and not long_only),
    ]
    parts.extend(extras[:28 - len(first_detail)])
    if first_detail:
        detail_start = next((i for i, (field, _) in enumerate(parts) if field == "detail"), len(parts))
        parts.insert(detail_start, ("detail", first_detail[0]))
    sizes = [path.stat().st_size for _, path in parts]
    file_limit = 10_000_000
    total_limit = 60_000_000
    budget = total_limit // len(parts) if sum(min(size, file_limit) for size in sizes) > total_limit else file_limit
    files = [(field, upload_image(path, size, size if original else budget)) for (field, path), size in zip(parts, sizes)]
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


