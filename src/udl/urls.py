"""Udemy URL parsing."""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlsplit, urlunsplit

from .errors import UdlError

_COURSE_RE = re.compile(
    r"^https?://(?P<host>[^/]+)/course/(?P<slug>[^/?#]+)",
    re.IGNORECASE,
)


def build_lecture_url(course_url: str, lecture_id: int) -> str:
    """Build the single-lecture URL understood by yt-dlp's UdemyIE.

    Udemy serves the old-style lecture path directly under the course slug,
    without the ``/course/`` segment::

        https://www.udemy.com/<slug>/learn/v4/t/lecture/<id>

    Keeping ``/course/`` makes yt-dlp match ``UdemyCourseIE`` instead and treat
    the URL as a playlist, which downloads the first course video.
    """
    parts = urlsplit(course_url.rstrip("/"))
    path = parts.path
    marker = "/course/"
    if marker in path:
        slug = path.split(marker, 1)[1].split("/", 1)[0]
        path = f"/{slug}"
    else:
        path = path.rstrip("/")
    return urlunsplit(
        (
            parts.scheme or "https",
            parts.netloc,
            f"{path}/learn/v4/t/lecture/{lecture_id}",
            "",
            "",
        )
    )


@dataclass(frozen=True)
class CourseRef:
    host: str
    slug: str
    url: str

    @property
    def base_url(self) -> str:
        return f"https://{self.host}"

    @property
    def referer(self) -> str:
        return self.url

    def lecture_url(self, lecture_id: int) -> str:
        return build_lecture_url(self.url, lecture_id)


def parse_course_url(value: str) -> CourseRef:
    raw = (value or "").strip()
    if not raw:
        raise UdlError("URL corso vuoto")
    if not re.match(r"^https?://", raw, re.IGNORECASE):
        raw = "https://" + raw
    match = _COURSE_RE.match(raw)
    if not match:
        raise UdlError(
            "URL non riconosciuto. Esempio: https://www.udemy.com/course/nome-corso/"
        )
    host = match.group("host").lower()
    if host != "udemy.com" and not host.endswith(".udemy.com"):
        raise UdlError(f"Host non Udemy: {host}")
    slug = match.group("slug")
    return CourseRef(host=host, slug=slug, url=f"https://{host}/course/{slug}/")
