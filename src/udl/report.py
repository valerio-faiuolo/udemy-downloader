"""Download report."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .assets import ResourceResult
from .manifest import Lecture
from .video import VideoResult


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


@dataclass
class CourseReport:
    course_id: int
    course_title: str
    course_url: str
    started_at: str = field(default_factory=_now)
    finished_at: str | None = None
    videos: dict[str, int] = field(
        default_factory=lambda: {
            "downloaded": 0,
            "decrypted": 0,
            "skipped": 0,
            "duplicate": 0,
            "drm": 0,
            "failed": 0,
        }
    )
    resources: dict[str, dict[str, int]] = field(default_factory=dict)
    drm_lectures: list[dict[str, Any]] = field(default_factory=list)
    drm_decrypted: list[dict[str, Any]] = field(default_factory=list)
    duplicates: list[dict[str, Any]] = field(default_factory=list)
    failed: list[dict[str, Any]] = field(default_factory=list)
    links: list[dict[str, str]] = field(default_factory=list)

    def add_video(self, lecture: Lecture, result: VideoResult) -> None:
        status = result.status if result.status in self.videos else "failed"
        self.videos[status] += 1
        if status == "drm":
            self.drm_lectures.append(
                {
                    "chapter": lecture.chapter_title,
                    "title": lecture.title,
                    "lecture_id": lecture.id,
                    "url": f"{self.course_url.rstrip('/')}/learn/lecture/{lecture.id}",
                    "message": result.message,
                }
            )
        elif status == "decrypted":
            self.drm_decrypted.append(
                {
                    "chapter": lecture.chapter_title,
                    "title": lecture.title,
                    "lecture_id": lecture.id,
                    "path": str(result.path) if result.path else None,
                }
            )
        elif status == "duplicate":
            self.duplicates.append(
                {
                    "chapter": lecture.chapter_title,
                    "title": lecture.title,
                    "lecture_id": lecture.id,
                    "path": str(result.path) if result.path else None,
                    "canonical": str(result.canonical) if result.canonical else None,
                    "message": result.message,
                    "reason": result.reason or "sha256",
                }
            )
        elif status == "failed":
            self.failed.append(
                {
                    "type": "video",
                    "chapter": lecture.chapter_title,
                    "title": lecture.title,
                    "lecture_id": lecture.id,
                    "message": result.message,
                }
            )

    def add_duplicate_group(
        self,
        canonical: Path | str,
        duplicates: list[Path | str],
        *,
        reason: str = "sha256",
        linked: bool = True,
    ) -> None:
        if not duplicates:
            return
        self.duplicates.append(
            {
                "canonical": str(canonical),
                "duplicates": [str(path) for path in duplicates],
                "reason": reason,
                "linked": linked,
            }
        )

    def add_resource(self, lecture: Lecture, result: ResourceResult) -> None:
        kind = result.kind or "resource"
        bucket = self.resources.setdefault(kind, {"downloaded": 0, "skipped": 0, "failed": 0})
        status = result.status if result.status in bucket else "failed"
        bucket[status] += 1
        if status == "failed":
            self.failed.append(
                {
                    "type": kind,
                    "chapter": lecture.chapter_title,
                    "title": lecture.title,
                    "lecture_id": lecture.id,
                    "message": result.message,
                }
            )

    def add_links(self, lecture: Lecture, links: list[tuple[str, str]]) -> None:
        for title, url in links:
            entry = {
                "chapter": lecture.chapter_title,
                "lecture": lecture.title,
                "title": title,
                "url": url,
            }
            if entry not in self.links:
                self.links.append(entry)

    def finish(self) -> None:
        self.finished_at = _now()

    def as_dict(self) -> dict[str, Any]:
        return {
            "course": {
                "id": self.course_id,
                "title": self.course_title,
                "url": self.course_url,
            },
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "videos": self.videos,
            "resources": self.resources,
            "drm_lectures": self.drm_lectures,
            "drm_decrypted": self.drm_decrypted,
            "duplicates": self.duplicates,
            "failed": self.failed,
            "links": self.links,
        }

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix(".tmp")
        temp.write_text(
            json.dumps(self.as_dict(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        temp.replace(path)

    def save_links_markdown(self, path: Path) -> None:
        if not self.links:
            return
        lines = [f"# Link esterni — {self.course_title}", ""]
        current_chapter = None
        for entry in self.links:
            if entry["chapter"] != current_chapter:
                current_chapter = entry["chapter"]
                lines.extend(["", f"## {current_chapter}", ""])
            lines.append(f"- **{entry['lecture']}** — [{entry['title']}]({entry['url']})")
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
