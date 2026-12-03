"""Small helpers used across the project."""

from __future__ import annotations

import contextlib
import hashlib
import os
import re
import shutil
from pathlib import Path
from typing import Any

_INVALID_FILENAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_WHITESPACE = re.compile(r"\s+")
VIDEO_SUFFIXES = {".mp4", ".mkv", ".webm", ".mov", ".m4v", ".avi"}
_WINDOWS_RESERVED = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{index}" for index in range(1, 10)),
    *(f"LPT{index}" for index in range(1, 10)),
}


def sanitize_filename(name: str | None, *, max_length: int = 150, fallback: str = "untitled") -> str:
    """Return a filename safe on Linux, macOS and Windows."""
    value = (name or "").strip()
    value = _INVALID_FILENAME.sub("_", value)
    value = _WHITESPACE.sub(" ", value).strip(" .")
    if not value:
        value = fallback
    if value.split(".", 1)[0].upper() in _WINDOWS_RESERVED:
        value = f"_{value}"
    if len(value) > max_length:
        value = value[:max_length].rstrip(" .")
    return value or fallback


def safe_suffix(filename: str | None, default: str = ".bin") -> str:
    if not filename:
        return default
    suffix = Path(filename).suffix
    if not suffix or len(suffix) > 12:
        return default
    suffix = re.sub(r"[^A-Za-z0-9.]", "", suffix)
    return suffix or default


def human_size(size: float | None) -> str:
    if size is None:
        return "?"
    value = float(size)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= 1024
    return f"{value:.1f} TB"


def find_existing_video(stem: Path) -> Path | None:
    """Find an already downloaded non-empty video next to the expected stem."""
    if (
        stem.suffix.lower() in VIDEO_SUFFIXES
        and stem.exists()
        and stem.stat().st_size > 0
    ):
        return stem
    parent = stem.parent
    if not parent.exists():
        return None
    base = stem.with_suffix("") if stem.suffix.lower() in VIDEO_SUFFIXES else stem
    pattern = f"{base.name}.*"
    for candidate in sorted(parent.glob(pattern)):
        if (
            candidate.is_file()
            and candidate.suffix.lower() in VIDEO_SUFFIXES
            and candidate.stat().st_size > 0
        ):
            return candidate
    return None


def is_video_file(path: Path) -> bool:
    return path.is_file() and path.suffix.lower() in VIDEO_SUFFIXES


def file_sha256(path: Path, chunk_size: int = 1024 * 1024) -> str:
    """Return the SHA-256 digest of a file without loading it into memory."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(chunk_size):
            digest.update(chunk)
    return digest.hexdigest()


def same_inode(first: Path, second: Path) -> bool:
    try:
        return os.path.samefile(first, second)
    except OSError:
        return False


def hardlink_file(source: Path, target: Path) -> bool:
    """Replace ``target`` with a hardlink to ``source``.

    Returns ``True`` only when the two paths end up sharing an inode.
    Existing target content is left untouched when linking fails.
    """
    source = source.resolve()
    target = target.resolve()
    if source == target or same_inode(source, target):
        return True
    if not source.is_file():
        return False

    temp = target.with_name(f".{target.name}.udl-link-{os.getpid()}")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(FileNotFoundError):
            temp.unlink()
        os.link(source, temp)
        os.replace(temp, target)
        return True
    except OSError:
        with contextlib.suppress(OSError):
            temp.unlink()
        return False


def hardlink_or_copy(source: Path, target: Path) -> bool:
    """Hardlink, falling back to a copy across filesystems."""
    if hardlink_file(source, target):
        return True
    source = source.resolve()
    target = target.resolve()
    temp = target.with_name(f".{target.name}.udl-copy-{os.getpid()}")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(FileNotFoundError):
            temp.unlink()
        shutil.copy2(source, temp)
        os.replace(temp, target)
        return True
    except OSError:
        with contextlib.suppress(OSError):
            temp.unlink()
        return False


def iter_urls(value: Any) -> list[str]:
    """Flatten the several shapes Udemy uses for URL maps and lists."""
    urls: list[str] = []

    def add(item: Any) -> None:
        if isinstance(item, str):
            if item.startswith(("http://", "https://")):
                urls.append(item)
        elif isinstance(item, dict):
            for key in ("file", "url", "src"):
                if isinstance(item.get(key), str):
                    urls.append(item[key])
        elif isinstance(item, list):
            for entry in item:
                add(entry)

    if isinstance(value, dict):
        for entry in value.values():
            add(entry)
    else:
        add(value)
    return dedupe(urls)


def dedupe(items: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        if item and item not in seen:
            seen.add(item)
            result.append(item)
    return result
