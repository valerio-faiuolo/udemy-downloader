from __future__ import annotations

import io
from types import SimpleNamespace

import pytest
from rich.console import Console
from typer.testing import CliRunner

from udl.api import Curriculum
from udl.auth import AuthOptions
from udl.cli import _cache_usable, _load_course, _print_manifest, app
from udl.manifest import build_manifest
from udl.urls import parse_course_url
from udl.utils import same_inode

COURSE = {
    "id": 42,
    "title": "Test Course",
    "url": "https://www.udemy.com/course/test/",
}
ITEMS = [
    {"_class": "chapter", "id": 1, "title": "A rather long section name"},
    {
        "_class": "lecture",
        "id": 10,
        "title": "Long title that keeps every column visible",
        "asset": {"asset_type": "Video"},
        "supplementary_assets": [{"id": 20, "asset_type": "File", "title": "Extra"}],
    },
]


@pytest.mark.parametrize(
    ("source", "has_token", "expected"),
    [
        ("public", False, True),
        ("public", True, False),
        ("subscriber", True, True),
        ("subscriber", False, False),
        ("unknown", True, False),
        (None, False, False),
    ],
)
def test_cache_usable_matches_auth_state(source, has_token, expected):
    cached = {"source": source} if source is not None else {}
    session = SimpleNamespace(has_token=has_token)

    assert _cache_usable(cached, session) is expected


def test_load_course_ignores_public_cache_for_authenticated_session(tmp_path, monkeypatch):
    ref = parse_course_url("https://www.udemy.com/course/test/")
    session = SimpleNamespace(has_token=True, base_url=ref.base_url, close=lambda: None)
    public_cache = {
        "course": COURSE,
        "items": [{"_class": "chapter", "title": "Public"}],
        "source": "public",
    }

    monkeypatch.setattr("udl.cli._cache_dir", lambda: tmp_path)
    monkeypatch.setattr("udl.cli.make_session", lambda *args, **kwargs: session)
    monkeypatch.setattr("udl.cli.load_cache", lambda path: public_cache)
    monkeypatch.setattr("udl.cli.UdemyAPI.course", lambda self, slug: COURSE)
    monkeypatch.setattr(
        "udl.cli.UdemyAPI.curriculum",
        lambda self, course_id: Curriculum(
            items=[{"_class": "chapter", "title": "Subscriber"}],
            source="subscriber",
        ),
    )

    _, _, _, items, source = _load_course(
        ref,
        AuthOptions(browser="brave"),
        refresh=False,
        allow_anonymous=False,
    )

    assert source == "subscriber"
    assert items[0]["title"] == "Subscriber"


def test_print_manifest_keeps_all_columns_at_80_columns(monkeypatch):
    buffer = io.StringIO()
    test_console = Console(file=buffer, width=80, force_terminal=False, color_system=None)
    monkeypatch.setattr("udl.cli.console", test_console)

    _print_manifest(build_manifest(COURSE, ITEMS))
    output = buffer.getvalue()

    for header in ("Sezione", "#", "Tipo", "Titolo", "Extra"):
        assert header in output
    assert "Long" in output
    assert "visible" in output
    assert "+1" in output


def test_verify_duplicates_reports_and_hardlinks(tmp_path, monkeypatch):
    buffer = io.StringIO()
    test_console = Console(file=buffer, width=100, force_terminal=False, color_system=None)
    monkeypatch.setattr("udl.cli.console", test_console)

    first = tmp_path / "first.mp4"
    second = tmp_path / "second.mp4"
    first.write_bytes(b"same video")
    second.write_bytes(b"same video")

    runner = CliRunner()
    result = runner.invoke(app, ["verify-duplicates", str(tmp_path)])
    assert result.exit_code == 0
    assert "Video duplicati" in buffer.getvalue()
    assert "first.mp4" in buffer.getvalue()
    assert not same_inode(first, second)

    result = runner.invoke(app, ["verify-duplicates", str(tmp_path), "--apply"])
    assert result.exit_code == 0
    assert same_inode(first, second)
