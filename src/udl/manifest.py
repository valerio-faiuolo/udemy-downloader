"""Course manifest: chapters, lectures and downloadable assets."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from .urls import build_lecture_url
from .utils import iter_urls, sanitize_filename

VIDEO_TYPES = {"video", "videomashup", "video_mashup"}
ARTICLE_TYPES = {"article"}
QUIZ_TYPES = {"quiz", "practice", "practice-test", "practicetest"}


@dataclass
class Asset:
    id: int | None = None
    asset_type: str = "unknown"
    title: str | None = None
    body: str | None = None
    filename: str | None = None
    download_urls: dict[str, Any] = field(default_factory=dict)
    external_url: str | None = None
    stream_urls: dict[str, Any] = field(default_factory=dict)
    captions: list[dict[str, Any]] = field(default_factory=list)
    media_license_token: str | None = None
    media_sources: list[dict[str, Any]] = field(default_factory=list)
    data: dict[str, Any] = field(default_factory=dict)
    raw: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> Asset | None:
        if not isinstance(data, dict) or not data:
            return None
        asset_type = data.get("asset_type") or data.get("assetType") or "unknown"
        sources = data.get("media_sources") or []
        return cls(
            id=_int_or_none(data.get("id")),
            asset_type=str(asset_type).lower(),
            title=data.get("title"),
            body=data.get("body"),
            filename=data.get("filename"),
            download_urls=data.get("download_urls") or {},
            external_url=data.get("external_url"),
            stream_urls=data.get("stream_urls") or {},
            captions=data.get("captions") or [],
            media_license_token=data.get("media_license_token"),
            media_sources=[entry for entry in sources if isinstance(entry, dict)],
            data=data.get("data") or {},
            raw=data,
        )

    @property
    def is_video(self) -> bool:
        return self.asset_type in VIDEO_TYPES

    @property
    def is_article(self) -> bool:
        return self.asset_type in ARTICLE_TYPES

    @property
    def drm_hint(self) -> bool:
        return bool(
            self.data.get("course_is_drmed")
            or self.data.get("courseIsDrmed")
            or self.raw.get("course_is_drmed")
            or self.media_license_token
        )

    @property
    def is_drm(self) -> bool:
        return self.is_video and self.drm_hint

    def dash_url(self) -> str | None:
        """DASH manifest declared by the asset, if any."""
        for entry in self.media_sources:
            kind = str(entry.get("type") or entry.get("format") or entry.get("protocol") or "").lower()
            url = entry.get("src") or entry.get("url") or entry.get("file")
            if not isinstance(url, str):
                continue
            if "dash" in kind or url.split("?")[0].lower().endswith(".mpd"):
                return url
        for url in iter_urls(self.stream_urls):
            if url.split("?")[0].lower().endswith(".mpd"):
                return url
        return None

    @property
    def video_key(self) -> str | None:
        """Stable identity for a video asset, when Udemy exposes one."""
        if self.id is not None:
            return f"asset:{self.id}"
        for candidate in (self.dash_url(), *iter_urls(self.stream_urls), *iter_urls(self.download_urls)):
            normalized = _normalize_url(candidate)
            if normalized:
                return f"url:{normalized}"
        return None


@dataclass
class Supplementary:
    id: int | None = None
    asset_type: str = "file"
    title: str | None = None
    filename: str | None = None
    download_urls: dict[str, Any] = field(default_factory=dict)
    external_url: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Supplementary:
        asset_type = data.get("asset_type") or data.get("assetType") or "file"
        return cls(
            id=_int_or_none(data.get("id")),
            asset_type=str(asset_type).lower(),
            title=data.get("title"),
            filename=data.get("filename"),
            download_urls=data.get("download_urls") or {},
            external_url=data.get("external_url"),
            raw=data,
        )


@dataclass
class Lecture:
    id: int
    title: str
    kind: str
    chapter_index: int
    chapter_title: str
    index: int
    object_index: int | None = None
    sort_order: int | None = None
    asset: Asset | None = None
    supplementary: list[Supplementary] = field(default_factory=list)
    is_published: bool = True
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def asset_type(self) -> str:
        if self.asset is not None:
            return self.asset.asset_type
        return self.kind

    @property
    def is_video(self) -> bool:
        return self.asset is not None and self.asset.is_video

    @property
    def is_article(self) -> bool:
        return self.asset is not None and self.asset.is_article

    @property
    def is_quiz(self) -> bool:
        return self.kind in QUIZ_TYPES or self.asset_type in QUIZ_TYPES

    @property
    def drm_hint(self) -> bool:
        return bool(self.asset and self.asset.drm_hint)

    @property
    def is_drm(self) -> bool:
        return bool(self.asset and self.asset.is_drm)

    @property
    def video_key(self) -> str | None:
        return self.asset.video_key if self.asset is not None else None

    def chapter_dirname(self) -> str:
        return f"{self.chapter_index:02d} - {sanitize_filename(self.chapter_title, fallback='Sezione')}"

    def stem(self) -> str:
        return f"{self.index:03d} - {sanitize_filename(self.title, fallback=f'Lezione {self.id}')}"

    def chapter_dir(self, course_dir: Path) -> Path:
        return course_dir / self.chapter_dirname()

    def lecture_path(self, course_dir: Path) -> Path:
        return self.chapter_dir(course_dir) / self.stem()

    def video_path(self, course_dir: Path) -> Path:
        path = self.lecture_path(course_dir)
        return path.with_name(path.name + ".mp4")

    def article_path(self, course_dir: Path) -> Path:
        path = self.lecture_path(course_dir)
        return path.with_name(path.name + ".html")

    def links_path(self, course_dir: Path) -> Path:
        return self.lecture_path(course_dir).with_name(f"{self.stem()} - links.txt")

    def quiz_path(self, course_dir: Path) -> Path:
        return self.lecture_path(course_dir).with_name(f"{self.stem()} - quiz.json")

    def attachments_dir(self, course_dir: Path) -> Path:
        return self.lecture_path(course_dir).with_name(f"{self.stem()} - files")

    def lecture_url(self, course_url: str) -> str:
        return build_lecture_url(course_url, self.id)


@dataclass
class Chapter:
    index: int
    title: str
    lectures: list[Lecture] = field(default_factory=list)


@dataclass
class CourseManifest:
    course_id: int
    title: str
    url: str
    host: str
    source: str
    chapters: list[Chapter] = field(default_factory=list)
    raw_course: dict[str, Any] = field(default_factory=dict)

    @property
    def lectures(self) -> list[Lecture]:
        return [lecture for chapter in self.chapters for lecture in chapter.lectures]

    @property
    def video_lectures(self) -> list[Lecture]:
        return [lecture for lecture in self.lectures if lecture.is_video]

    @property
    def counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for lecture in self.lectures:
            key = "video" if lecture.is_video else lecture.asset_type
            counts[key] = counts.get(key, 0) + 1
        return counts

    def to_dict(self) -> dict[str, Any]:
        return {
            "course": {
                "id": self.course_id,
                "title": self.title,
                "url": self.url,
                "host": self.host,
                "source": self.source,
            },
            "counts": self.counts,
            "chapters": [
                {
                    "index": chapter.index,
                    "title": chapter.title,
                    "lectures": [
                        {
                            "id": lecture.id,
                            "title": lecture.title,
                            "kind": lecture.kind,
                            "asset_type": lecture.asset_type,
                            "asset_id": lecture.asset.id if lecture.asset else None,
                            "video_key": lecture.video_key,
                            "index": lecture.index,
                            "is_video": lecture.is_video,
                            "drm_hint": lecture.drm_hint,
                            "supplementary_assets": len(lecture.supplementary),
                        }
                        for lecture in chapter.lectures
                    ],
                }
                for chapter in self.chapters
            ],
        }


def build_manifest(course: dict[str, Any], items: list[dict[str, Any]], source: str = "subscriber") -> CourseManifest:
    course_id = _int_or_none(course.get("id"))
    if course_id is None:
        raise ValueError("course id mancante")

    manifest = CourseManifest(
        course_id=course_id,
        title=course.get("title") or "Udemy course",
        url=course.get("url") or "",
        host="",
        source=source,
        raw_course=course,
    )

    current: Chapter | None = None
    for item in items:
        clazz = str(item.get("_class") or "").lower()
        if clazz == "chapter":
            current = Chapter(
                index=len(manifest.chapters) + 1,
                title=item.get("title") or f"Sezione {len(manifest.chapters) + 1}",
            )
            manifest.chapters.append(current)
            continue

        if clazz not in {"lecture", "quiz", "practice", "practice-test", "practicetest"}:
            continue

        if current is None:
            current = Chapter(index=1, title="Introduzione")
            manifest.chapters.append(current)

        asset = Asset.from_dict(item.get("asset")) if clazz == "lecture" else None
        supplementary = [
            Supplementary.from_dict(entry)
            for entry in (item.get("supplementary_assets") or [])
            if isinstance(entry, dict)
        ]
        lecture = Lecture(
            id=_int_or_none(item.get("id")) or 0,
            title=item.get("title") or f"Lezione {len(current.lectures) + 1}",
            kind=clazz,
            chapter_index=current.index,
            chapter_title=current.title,
            index=len(current.lectures) + 1,
            object_index=_int_or_none(item.get("object_index")),
            sort_order=_int_or_none(item.get("sort_order")),
            asset=asset,
            supplementary=supplementary,
            is_published=_as_bool(item.get("is_published", True)),
            raw=item,
        )
        current.lectures.append(lecture)

    return manifest


def _normalize_url(url: str | None) -> str | None:
    if not url:
        return None
    parts = urlsplit(url)
    if not parts.scheme or not parts.netloc:
        return None
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path, "", ""))


def _as_bool(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().lower() not in {"false", "0", "no", "off", ""}
    return bool(value)


def _int_or_none(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
