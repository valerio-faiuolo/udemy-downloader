from __future__ import annotations

from pathlib import Path

from udl.auth import AuthOptions
from udl.manifest import build_manifest
from udl.video import VideoOptions, build_command, download_lecture, format_selector

COURSE = {"id": 1, "title": "Course", "url": "https://www.udemy.com/course/test/"}
ITEMS = [
    {"_class": "chapter", "id": 1, "title": "Section"},
    {"_class": "lecture", "id": 10, "title": "Hello 100%", "asset": {"asset_type": "Video"}},
]


def _lecture():
    return build_manifest(COURSE, ITEMS).video_lectures[0]


def test_format_selector():
    assert format_selector("best") == "bv*+ba/b"
    assert "height<=720" in format_selector("720")
    assert format_selector("nonsense") == "bv*+ba/b"


def test_build_command_browser_cookies(tmp_path: Path):
    options = VideoOptions(
        auth=AuthOptions(browser="brave", profile="Default"),
        quality="720",
        subs="en,it",
        referer="https://www.udemy.com/course/test/",
    )
    cmd = build_command(_lecture(), tmp_path / "001 - Hello 100%", options)
    joined = " ".join(cmd)
    assert "--cookies-from-browser" in cmd
    assert "brave:Default" in cmd
    assert "--impersonate" in cmd
    assert "chrome" in cmd
    assert "--sub-langs" in cmd
    assert "en,it" in cmd
    assert "--write-subs" in cmd
    assert "https://www.udemy.com/course/test/learn/lecture/10" in cmd
    # literal % in titles must be escaped for yt-dlp's output template
    output_index = cmd.index("-o") + 1
    assert "100%%" in cmd[output_index]
    assert cmd[output_index].endswith(".%(ext)s")
    assert "height<=720" in joined


def test_build_command_cookie_file_and_no_subs(tmp_path: Path):
    options = VideoOptions(
        auth=AuthOptions(browser=None, cookies_file=tmp_path / "cookies.txt"),
        subs="none",
        impersonate=None,
    )
    cmd = build_command(_lecture(), tmp_path / "out", options)
    assert "--cookies" in cmd
    assert str(tmp_path / "cookies.txt") in cmd
    assert "--write-subs" not in cmd
    assert "--impersonate" not in cmd


def test_download_lecture_detects_drm(tmp_path: Path, monkeypatch):
    options = VideoOptions(auth=AuthOptions(browser="brave"))
    monkeypatch.setattr(
        "udl.video.run_command",
        lambda cmd, on_progress=None: (1, "ERROR: This video is DRM protected"),
    )
    result = download_lecture(_lecture(), tmp_path, options)
    assert result.status == "drm"
    assert "DRM" in result.message


def test_download_lecture_fails_without_output(tmp_path: Path, monkeypatch):
    options = VideoOptions(auth=AuthOptions(browser="brave"))
    monkeypatch.setattr("udl.video.run_command", lambda cmd, on_progress=None: (0, ""))
    result = download_lecture(_lecture(), tmp_path, options)
    assert result.status == "failed"
    assert "senza produrre" in result.message


def test_download_lecture_skips_existing(tmp_path: Path, monkeypatch):
    lecture = _lecture()
    expected = lecture.video_path(tmp_path)
    expected.parent.mkdir(parents=True)
    expected.write_bytes(b"video")
    monkeypatch.setattr(
        "udl.video.run_command",
        lambda cmd, on_progress=None: (_ for _ in ()).throw(AssertionError("must not run")),
    )
    result = download_lecture(lecture, tmp_path, VideoOptions(auth=AuthOptions(browser="brave")))
    assert result.status == "skipped"
    assert result.path == expected
