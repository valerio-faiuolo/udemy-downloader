from __future__ import annotations

import json
import stat

import pytest

from udl.api import UdemyAPI, load_cache, save_cache
from udl.errors import ApiError, AuthError

COURSE = {"id": 7, "title": "API Course", "url": "https://www.udemy.com/course/api/"}


class FakeSession:
    def __init__(self, handler, *, has_token: bool = False):
        self.handler = handler
        self.has_token = has_token
        self.calls: list[tuple[str, dict | None]] = []

    def get_json(self, url, *, params=None, **kwargs):
        self.calls.append((url, params))
        return self.handler(url, params)


def test_curriculum_falls_back_to_public():
    def handler(url, params):
        if "cached-subscriber" in url:
            raise ApiError("forbidden", status=403)
        return {"results": [{"_class": "chapter", "title": "Public"}], "next": None}

    api = UdemyAPI(FakeSession(handler))
    result = api.curriculum(7)
    assert result.source == "public"
    assert result.items[0]["title"] == "Public"


def test_curriculum_paginates():
    def handler(url, params):
        if "page=2" in url:
            return {"results": [{"_class": "lecture", "id": 2}], "next": None}
        return {
            "results": [{"_class": "lecture", "id": 1}],
            "next": "https://www.udemy.com/api-2.0/courses/7/cached-subscriber-curriculum-items/?page=2",
        }

    api = UdemyAPI(FakeSession(handler))
    result = api.curriculum(7, public_fallback=False)
    assert [item["id"] for item in result.items] == [1, 2]
    assert result.source == "subscriber"


def test_curriculum_does_not_fallback_on_other_errors():
    def handler(url, params):
        raise ApiError("server", status=500)

    api = UdemyAPI(FakeSession(handler))
    try:
        api.curriculum(7)
    except ApiError as exc:
        assert exc.status == 500
    else:
        raise AssertionError("expected ApiError")


def test_curriculum_anonymous_auth_error_falls_back_to_public():
    def handler(url, params):
        if "cached-subscriber" in url:
            raise AuthError("not logged in")
        return {"results": [{"_class": "chapter", "title": "Public"}], "next": None}

    session = FakeSession(handler)
    result = UdemyAPI(session).curriculum(7)

    assert result.source == "public"
    assert result.items[0]["title"] == "Public"


def test_curriculum_authenticated_auth_error_is_not_hidden():
    def handler(url, params):
        raise AuthError("sessione scaduta")

    session = FakeSession(handler, has_token=True)

    with pytest.raises(AuthError, match="sessione scaduta"):
        UdemyAPI(session).curriculum(7)


def test_save_cache_uses_private_permissions(tmp_path):
    cache_dir = tmp_path / "cache"
    path = cache_dir / "www.udemy.com_7.json"

    save_cache(path, course=COURSE, items=[], source="public")

    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(cache_dir.stat().st_mode) == 0o700


def test_load_cache_repairs_old_permissions(tmp_path):
    path = tmp_path / "cache.json"
    path.write_text(json.dumps({"course": COURSE, "items": [], "source": "public"}))
    path.chmod(0o644)

    payload = load_cache(path)

    assert payload is not None
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
