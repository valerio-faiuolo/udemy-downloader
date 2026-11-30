"""Udemy URL parsing."""

from __future__ import annotations

import re
from dataclasses import dataclass

from .errors import UdlError

_COURSE_RE = re.compile(
    r"^https?://(?P<host>[^/]+)/course/(?P<slug>[^/?#]+)",
    re.IGNORECASE,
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
        return f"{self.base_url}/course/{self.slug}/learn/lecture/{lecture_id}"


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
