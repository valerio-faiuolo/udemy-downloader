"""Thin client for the (unofficial) Udemy API v2.0."""

from __future__ import annotations

import contextlib
import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote

from .auth import UdemySession
from .errors import ApiError, AuthError

COURSE_FIELDS = "id,title,url,headline,image_240x135,description,is_paid,locale"
CURRICULUM_FIELDS = {
    "fields[chapter]": "title,object_index,sort_order",
    "fields[lecture]": "title,object_index,sort_order,asset,supplementary_assets,is_published",
    "fields[quiz]": "title,object_index,sort_order",
    "fields[practice]": "title,object_index,sort_order",
    "fields[asset]": (
        "id,asset_type,title,body,filename,download_urls,external_url,"
        "stream_urls,captions,media_license_token,media_sources"
    ),
}
ASSET_FIELDS = (
    "asset_type,title,body,filename,download_urls,external_url,"
    "stream_urls,captions,data,media_license_token,media_sources"
)
SUPPLEMENTARY_FIELDS = "asset_type,title,filename,download_urls,external_url"


@dataclass
class Curriculum:
    items: list[dict[str, Any]]
    source: str  # subscriber | public


class UdemyAPI:
    def __init__(self, session: UdemySession):
        self.session = session

    # ---------------------------------------------------------------- course

    def course(self, slug: str) -> dict[str, Any]:
        slug = quote(slug, safe="")
        payload = self.session.get_json(
            f"/api-2.0/courses/{slug}/",
            params={"fields[course]": COURSE_FIELDS},
        )
        if not isinstance(payload, dict) or "id" not in payload:
            raise ApiError(f"Risposta inattesa per il corso {slug}")
        return payload

    # ------------------------------------------------------------ curriculum

    def curriculum(self, course_id: int, *, public_fallback: bool = True) -> Curriculum:
        try:
            items = self._paginate(
                f"/api-2.0/courses/{course_id}/cached-subscriber-curriculum-items/",
                params={"page_size": 1000, **CURRICULUM_FIELDS},
            )
            return Curriculum(items=items, source="subscriber")
        except (ApiError, AuthError) as exc:
            if not public_fallback:
                raise
            # An authenticated subscriber endpoint may fail because the account
            # does not own the course or the session expired: falling back to
            # the public curriculum would silently lose asset details.
            if getattr(self.session, "has_token", False):
                raise
            if isinstance(exc, ApiError) and exc.status not in (400, 403, 404):
                raise
            items = self._paginate(
                f"/api-2.0/courses/{course_id}/public-curriculum-items/",
                params={"page_size": 1000, **CURRICULUM_FIELDS},
            )
            return Curriculum(items=items, source="public")

    def _paginate(self, path: str, *, params: dict[str, Any]) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        url: str | None = path
        current_params: dict[str, Any] | None = params
        while url:
            try:
                payload = self.session.get_json(url, params=current_params)
            except ApiError as exc:
                if exc.status == 400 and current_params and current_params.get("page_size") == 1000:
                    current_params = {**current_params, "page_size": 200}
                    continue
                raise
            if isinstance(payload, list):
                results.extend(payload)
                break
            batch = payload.get("results") or []
            results.extend(batch)
            url = payload.get("next")
            current_params = None
        return results

    # ----------------------------------------------------------------- assets

    def asset(self, asset_id: int) -> dict[str, Any]:
        payload = self.session.get_json(
            f"/api-2.0/assets/{asset_id}/",
            params={"fields[asset]": ASSET_FIELDS},
        )
        return payload if isinstance(payload, dict) else {}

    def supplementary_asset(self, course_id: int, lecture_id: int, asset_id: int) -> dict[str, Any]:
        payload = self.session.get_json(
            f"/api-2.0/users/me/subscribed-courses/{course_id}/lectures/{lecture_id}"
            f"/supplementary-assets/{asset_id}/",
            params={"fields[asset]": SUPPLEMENTARY_FIELDS},
        )
        return payload if isinstance(payload, dict) else {}


# --------------------------------------------------------------------- cache


def cache_file(cache_dir: Path, host: str, course_id: int) -> Path:
    return cache_dir / f"{host.replace(':', '_')}_{course_id}.json"


def load_cache(path: Path, *, max_age_seconds: int = 86400) -> dict[str, Any] | None:
    if not path.exists():
        return None
    # Older releases wrote world-readable caches containing license tokens.
    with contextlib.suppress(OSError):
        path.chmod(0o600)
    try:
        if time.time() - path.stat().st_mtime > max_age_seconds:
            return None
        with path.open(encoding="utf-8") as handle:
            payload = json.load(handle)
        if isinstance(payload, dict) and "course" in payload and "items" in payload:
            return payload
    except (OSError, ValueError):
        return None
    return None


def save_cache(path: Path, *, course: dict[str, Any], items: list[dict[str, Any]], source: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with contextlib.suppress(OSError):
        path.parent.chmod(0o700)
    temp = path.with_suffix(".tmp")
    payload = {"course": course, "items": items, "source": source}
    with temp.open("w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False)
    with contextlib.suppress(OSError):
        temp.chmod(0o600)
    temp.replace(path)
