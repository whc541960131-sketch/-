from pathlib import Path

PHOTO_SECTIONS = ("03-图文", "04-细节图")
PHOTO_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp"}


def photo_label(folder: Path, photo: Path) -> str:
    relative = photo.relative_to(folder)
    if len(relative.parts) == 1:
        for section in PHOTO_SECTIONS:
            prefix = section + "-"
            if photo.name.startswith(prefix):
                return section + "/" + photo.name[len(prefix):]
    return relative.as_posix()


def flatten_photos(folder: Path) -> int:
    moved = 0
    for section in PHOTO_SECTIONS:
        source = folder / section
        if not source.is_dir() or source.is_symlink() or source.resolve() != source:
            continue
        for photo in source.iterdir():
            if not photo.is_file() or photo.is_symlink() or photo.suffix.lower() not in PHOTO_EXTENSIONS:
                continue
            target = folder / f"{section}-{photo.name}"
            if target.exists() or target.is_symlink():
                continue
            photo.rename(target)
            moved += 1
        if not any(source.iterdir()):
            source.rmdir()
    return moved
