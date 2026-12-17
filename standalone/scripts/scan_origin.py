"""Scan collected product photos for readable country-of-origin stamps."""
import json
import re
import shutil
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import cv2
import numpy as np
from rapidocr_onnxruntime import RapidOCR

ROOT = Path("D:/采集工作台/箱包")
TARGET = ROOT / "带有产地标的"
CHECKPOINT = TARGET / ".scan-checkpoint.json"
STATUS = Path(__file__).resolve().parents[1] / "ai_shadowbot/frontend/dist/assets/origin-scan.json"
SECTIONS = ("03-图文", "04-细节图")
ORIGIN = re.compile(r"MADE\s*IN\s*(ITALY|FRANCE|SPAIN|GERMANY|SWITZERLAND|ENGLAND|UNITED\s*KINGDOM|USA|JAPAN|CHINA|PORTUGAL|VIETNAM|ROMANIA|TURKEY|MOROCCO|INDIA|KOREA|TUNISIA|BELGIUM|SCOTLAND)\b|原产地[:： ]*(意大利|法国|西班牙|中国|日本|德国)", re.I)
LOCAL = threading.local()
cv2.setNumThreads(1)


def scan(folder):
    if not hasattr(LOCAL, "ocr"):
        LOCAL.ocr = RapidOCR(intra_op_num_threads=1, inter_op_num_threads=1)
    photos = [path for path in folder.rglob("*")
              if path.is_file() and path.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp"}
              and (path.parent.name in SECTIONS or path.name.startswith(tuple(x + "-" for x in SECTIONS)))]
    for path in sorted(photos, key=lambda item: ("04-" not in str(item), str(item))):
        image = cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_COLOR)
        if image is None:
            continue
        h, w = image.shape[:2]
        if max(h, w) > 1280:
            scale = 1280 / max(h, w)
            image = cv2.resize(image, (round(w * scale), round(h * scale)), interpolation=cv2.INTER_AREA)
        rows, _ = LOCAL.ocr(image)
        words = [str(row[1]).strip() for row in (rows or []) if float(row[2]) >= .78]
        if any(ORIGIN.search(line) for line in words + [f"{a} {b}" for a, b in zip(words, words[1:])]):
            return True
    return False


def save(path, data):
    if not path.parent.is_dir():
        return
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    temp.replace(path)


def main():
    TARGET.mkdir(exist_ok=True)
    checked = set(json.loads(CHECKPOINT.read_text(encoding="utf-8"))) if CHECKPOINT.is_file() else set()
    folders = {p.relative_to(ROOT).as_posix(): p for brand in ("CHANEL", "LV", "DIOR", "FENDI")
               for p in (ROOT / brand).glob("*") if not p.name.startswith(".") and (p / "product.json").is_file()}
    matches = {key for key in folders if (TARGET / key / "product.json").is_file()}
    checked = (checked & folders.keys()) | matches
    failures = 0

    def report(done=False, stopped=False):
        save(CHECKPOINT, sorted(checked))
        save(STATUS, dict(checked=len(checked), total=len(folders), matches=len(matches), done=done, stopped=stopped))
        print(len(checked), len(folders), len(matches), failures, flush=True)

    report()
    try:
        with ThreadPoolExecutor(max_workers=6) as pool:
            work = {pool.submit(scan, path): key for key, path in folders.items() if key not in checked}
            for future in as_completed(work):
                key = work[future]
                try:
                    if future.result():
                        target = TARGET / key
                        shutil.copytree(folders[key], target, dirs_exist_ok=True)
                        matches.add(key)
                    checked.add(key)
                except Exception as error:
                    failures += 1
                    print(key, type(error).__name__, str(error), flush=True)
                report()
    finally:
        report(done=len(checked) == len(folders), stopped=len(checked) != len(folders))


if __name__ == "__main__":
    main()
