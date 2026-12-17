from pathlib import Path

PHOTO_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
PHOTO_SECTIONS = ("03-图文", "04-细节图")


def photo_label(folder: Path, photo: Path) -> str:
    relative = photo.relative_to(folder)
    if len(relative.parts) > 1:
        return relative.as_posix()
    for section in PHOTO_SECTIONS:
        for separator in ("-", "_", " "):
            prefix = section + separator
            if relative.name.startswith(prefix):
                return section + "/" + relative.name[len(prefix):]
    return relative.name


def flatten_photos(folder: Path) -> None:
    """Verify the archive path while preserving photo folders and their original names."""
    if not folder.is_dir():
        raise FileNotFoundError(folder)
