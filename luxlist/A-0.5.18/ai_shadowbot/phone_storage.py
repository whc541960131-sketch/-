from __future__ import annotations

from collections import defaultdict
import hashlib
from pathlib import Path
import re
import shlex

from ai_shadowbot.archive_photos import PHOTO_EXTENSIONS, PHOTO_SECTIONS, photo_label
from ai_shadowbot.market_collector import BRAND_LABELS, PHOTO_DIRECTORY, MarketCollector


def storage_bytes(device: str):
    result = MarketCollector(device, Path()).adb("shell", "df -k /sdcard")
    columns = result.decode("utf-8").splitlines()[-1].split()
    return {"total": int(columns[-5]) * 1024, "free": int(columns[-3]) * 1024}


def archive_photo_hashes(root: Path, sizes: set[int]):
    hashes = defaultdict(set)
    for brand in BRAND_LABELS:
        group = root / "箱包" / brand
        if group.resolve() != group:
            continue
        for folder in group.glob("*"):
            if (folder.name.startswith(".") or not folder.is_dir() or folder.resolve() != folder
                    or not (folder / "product.json").is_file()):
                continue
            for path in folder.rglob("*"):
                if (path.suffix.lower() not in PHOTO_EXTENSIONS or not path.is_file()
                        or path.resolve() != path or photo_label(folder, path).partition("/")[0] not in PHOTO_SECTIONS):
                    continue
                size = path.stat().st_size
                if size not in sizes:
                    continue
                with path.open("rb") as file:
                    hashes[size].add(hashlib.file_digest(file, "sha256").hexdigest())
    return hashes


def clean_archived_photos(collector: MarketCollector, root: Path):
    snapshot = collector.photo_snapshot()
    files = [(name, int(stamp[0])) for name, stamp in snapshot.items()
             if name and not any(char in name for char in ("/", "\\", "\n", "\r", "\x00")) and int(stamp[0]) > 0]
    hashes = archive_photo_hashes(root.resolve(), {size for _, size in files})
    candidates = [(name, size) for name, size in files if size in hashes]
    removed = reclaimed = 0
    for start in range(0, len(candidates), 32):
        batch = candidates[start:start + 32]
        remote_paths = [PHOTO_DIRECTORY + "/" + name for name, _ in batch]
        command = "sha256sum -- " + " ".join(map(shlex.quote, remote_paths)) + " 2>/dev/null || true"
        output = collector.adb("shell", command).decode("utf-8", errors="replace")
        digests = {}
        for line in output.splitlines():
            if match := re.fullmatch(r"([0-9a-f]{64}) [ *](.*)", line):
                digests[match[2]] = match[1]
        checks = []
        for index, ((_, size), remote) in enumerate(zip(batch, remote_paths)):
            digest = digests.get(remote)
            if digest not in hashes[size]:
                continue
            quoted = shlex.quote(remote)
            checks.append(
                f'if [ "$(sha256sum -- {quoted} 2>/dev/null | cut -d " " -f 1)" = {digest} ] '
                f'&& rm -- {quoted}; then echo {index}; fi'
            )
        if not checks:
            continue
        result = collector.adb("shell", "; ".join(checks)).decode("ascii", errors="replace")
        for index in {int(value) for value in result.split() if value.isdecimal()}:
            if index < len(batch):
                removed += 1
                reclaimed += batch[index][1]
    return {"removed": removed, "reclaimed": reclaimed, "unmatched": len(files) - removed}
