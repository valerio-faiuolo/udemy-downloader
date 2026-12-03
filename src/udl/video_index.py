"""Per-course index of downloaded videos and exact-duplicate handling."""

from __future__ import annotations

import json
import os
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .utils import file_sha256, hardlink_file, is_video_file, same_inode

if TYPE_CHECKING:
    from .manifest import Lecture

INDEX_FILENAME = "_videos.json"
INDEX_VERSION = 1


def _stored_path(path: Path, course_dir: Path) -> str:
    try:
        return path.resolve().relative_to(course_dir.resolve()).as_posix()
    except ValueError:
        return str(path.resolve())


def _absolute_path(value: str, course_dir: Path) -> Path:
    path = Path(value)
    return path.resolve() if path.is_absolute() else (course_dir / path).resolve()


@dataclass
class IndexEntry:
    path: Path
    sha256: str
    size: int
    mtime_ns: int
    lecture_id: int | None = None
    video_key: str | None = None
    quality: str | None = None

    def to_dict(self, course_dir: Path) -> dict[str, Any]:
        return {
            "path": _stored_path(self.path, course_dir),
            "sha256": self.sha256,
            "size": self.size,
            "mtime_ns": self.mtime_ns,
            "lecture_id": self.lecture_id,
            "video_key": self.video_key,
            "quality": self.quality,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any], course_dir: Path) -> IndexEntry | None:
        try:
            return cls(
                path=_absolute_path(str(payload["path"]), course_dir),
                sha256=str(payload["sha256"]),
                size=int(payload["size"]),
                mtime_ns=int(payload.get("mtime_ns", 0)),
                lecture_id=_optional_int(payload.get("lecture_id")),
                video_key=_optional_str(payload.get("video_key")),
                quality=_optional_str(payload.get("quality")),
            )
        except (KeyError, TypeError, ValueError):
            return None


@dataclass
class DuplicateGroup:
    sha256: str
    size: int
    paths: list[Path] = field(default_factory=list)


@dataclass
class BackfillResult:
    canonical: Path
    duplicates: list[Path]
    sha256: str
    size: int
    linked: bool


@dataclass
class RecordResult:
    duplicate_of: Path | None
    sha256: str
    size: int


class VideoIndex:
    """Hashed inventory of the videos already present in one course folder."""

    def __init__(self, course_dir: Path):
        self.course_dir = course_dir.resolve()
        self.entries: list[IndexEntry] = []
        self.loaded = self._load()

    @property
    def path(self) -> Path:
        return self.course_dir / INDEX_FILENAME

    def _load(self) -> bool:
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        if not isinstance(payload, dict) or payload.get("version") != INDEX_VERSION:
            return False
        videos = payload.get("videos")
        if not isinstance(videos, list):
            return False
        self.entries = [
            entry
            for item in videos
            if isinstance(item, dict)
            if (entry := IndexEntry.from_dict(item, self.course_dir)) is not None
        ]
        return True

    def save(self) -> None:
        self.course_dir.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": INDEX_VERSION,
            "videos": [entry.to_dict(self.course_dir) for entry in self.entries],
        }
        temp = self.path.with_suffix(".tmp")
        temp.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        os.replace(temp, self.path)

    def find_by_lecture(self, lecture_id: int) -> IndexEntry | None:
        for entry in reversed(self.entries):
            if entry.lecture_id == lecture_id and entry.path.exists():
                return entry
        return None

    def find_by_key(self, video_key: str, quality: str | None) -> IndexEntry | None:
        for entry in reversed(self.entries):
            if (
                entry.video_key == video_key
                and entry.quality == quality
                and entry.path.exists()
            ):
                return entry
        return None

    def find_by_hash(self, digest: str) -> IndexEntry | None:
        for entry in self.entries:
            if entry.sha256 == digest and entry.path.exists():
                return entry
        return None

    def find_by_path(self, path: Path) -> IndexEntry | None:
        resolved = path.resolve()
        for entry in reversed(self.entries):
            if entry.path.resolve() == resolved:
                return entry
        return None

    def record(
        self,
        path: Path,
        *,
        lecture_id: int | None = None,
        video_key: str | None = None,
        quality: str | None = None,
        link: bool = True,
    ) -> RecordResult:
        """Hash a finished file, optionally hardlink an existing copy, and persist."""
        path = path.resolve()
        stat = path.stat()
        previous = self.find_by_path(path)
        if (
            previous is not None
            and previous.sha256
            and previous.size == stat.st_size
            and previous.mtime_ns == stat.st_mtime_ns
        ):
            digest = previous.sha256
        else:
            digest = file_sha256(path)

        prior = self.find_by_hash(digest)
        duplicate_of: Path | None = None
        if (
            prior is not None
            and prior.path.resolve() != path
            and not same_inode(prior.path, path)
        ):
            duplicate_of = prior.path
            if link:
                hardlink_file(prior.path, path)

        if (
            previous is not None
            and duplicate_of is None
            and previous.sha256 == digest
            and previous.lecture_id == lecture_id
            and previous.video_key == video_key
            and previous.quality == quality
        ):
            return RecordResult(duplicate_of=None, sha256=digest, size=previous.size)

        self.entries = [
            entry for entry in self.entries if entry.path.resolve() != path
        ]
        final_stat = path.stat()
        self.entries.append(
            IndexEntry(
                path=path,
                sha256=digest,
                size=final_stat.st_size,
                mtime_ns=final_stat.st_mtime_ns,
                lecture_id=lecture_id,
                video_key=video_key,
                quality=quality,
            )
        )
        self.save()
        return RecordResult(duplicate_of=duplicate_of, sha256=digest, size=final_stat.st_size)

    def backfill(
        self,
        lectures: Iterable[Lecture],
        *,
        link: bool = True,
    ) -> list[BackfillResult]:
        """Inventory existing videos and hardlink exact duplicates.

        The returned groups are also used by the CLI report. Without ``link``
        the files are only reported, never modified.
        """
        expected: dict[Path, Lecture] = {}
        for lecture in lectures:
            if lecture.is_video:
                stem = lecture.video_path(self.course_dir).with_suffix("").resolve()
                expected[stem] = lecture

        entries: list[IndexEntry] = []
        for path in sorted(
            (candidate for candidate in self.course_dir.rglob("*") if is_video_file(candidate)),
            key=lambda item: item.as_posix(),
        ):
            stat = path.stat()
            if stat.st_size == 0:
                continue
            lecture = expected.get(path.with_suffix("").resolve())
            entries.append(
                IndexEntry(
                    path=path.resolve(),
                    sha256=file_sha256(path),
                    size=stat.st_size,
                    mtime_ns=stat.st_mtime_ns,
                    lecture_id=lecture.id if lecture else None,
                    video_key=lecture.video_key if lecture else None,
                    quality=None,
                )
            )

        groups: dict[tuple[int, str], list[IndexEntry]] = {}
        for entry in entries:
            groups.setdefault((entry.size, entry.sha256), []).append(entry)

        results: list[BackfillResult] = []
        for group in groups.values():
            if len(group) < 2:
                continue
            canonical = group[0]
            duplicates: list[Path] = []
            linked = link
            for duplicate in group[1:]:
                duplicates.append(duplicate.path)
                if link and not same_inode(canonical.path, duplicate.path):
                    linked = hardlink_file(canonical.path, duplicate.path) and linked
                if duplicate.path.exists():
                    duplicate_stat = duplicate.path.stat()
                    duplicate.size = duplicate_stat.st_size
                    duplicate.mtime_ns = duplicate_stat.st_mtime_ns
            results.append(
                BackfillResult(
                    canonical=canonical.path,
                    duplicates=duplicates,
                    sha256=canonical.sha256,
                    size=canonical.size,
                    linked=linked,
                )
            )

        self.entries = entries
        self.save()
        return results


def scan_duplicate_groups(course_dir: Path) -> list[DuplicateGroup]:
    """Return groups of byte-identical videos, comparing size before hashing."""
    by_size: dict[int, list[Path]] = {}
    for path in sorted(
        (candidate for candidate in course_dir.rglob("*") if is_video_file(candidate)),
        key=lambda item: item.as_posix(),
    ):
        size = path.stat().st_size
        if size == 0:
            continue
        by_size.setdefault(size, []).append(path.resolve())

    groups: list[DuplicateGroup] = []
    for size, paths in by_size.items():
        if len(paths) < 2:
            continue
        by_hash: dict[str, list[Path]] = {}
        for path in paths:
            by_hash.setdefault(file_sha256(path), []).append(path)
        for digest, matches in by_hash.items():
            if len(matches) > 1:
                groups.append(DuplicateGroup(sha256=digest, size=size, paths=matches))
    return groups


def apply_hardlinks(groups: Iterable[DuplicateGroup]) -> int:
    """Hardlink every duplicate in each group to its first path."""
    linked = 0
    for group in groups:
        canonical = group.paths[0]
        for duplicate in group.paths[1:]:
            if same_inode(canonical, duplicate) or hardlink_file(canonical, duplicate):
                linked += 1
    return linked


def _optional_int(value: Any) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _optional_str(value: Any) -> str | None:
    return str(value) if value is not None else None
