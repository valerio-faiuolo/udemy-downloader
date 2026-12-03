from __future__ import annotations

import os
from pathlib import Path

from udl.auth import AuthOptions
from udl.manifest import build_manifest
from udl.utils import same_inode
from udl.video import VideoOptions, build_command, download_lecture, format_selector
from udl.video_index import VideoIndex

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
    assert "https://www.udemy.com/test/learn/v4/t/lecture/10" in cmd
    assert "https://www.udemy.com/course/test/learn/lecture/10" not in cmd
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


def test_download_overwrite_unlinks_hardlinked_video_first(tmp_path: Path, monkeypatch):
    lecture = _lecture()
    expected = lecture.video_path(tmp_path)
    expected.parent.mkdir(parents=True)
    expected.write_bytes(b"old video")
    backup = expected.with_name("backup.mp4")
    os.link(expected, backup)

    def fake_run(cmd, on_progress=None):
        assert not expected.exists()
        expected.write_bytes(b"new video")
        return 0, ""

    monkeypatch.setattr("udl.video.run_command", fake_run)
    options = VideoOptions(auth=AuthOptions(browser="brave"), overwrite=True)

    result = download_lecture(lecture, tmp_path, options)

    assert result.status == "downloaded"
    assert result.path == expected
    assert expected.read_bytes() == b"new video"
    assert backup.read_bytes() == b"old video"
    assert not same_inode(expected, backup)


def _two_video_lectures(*, same_asset: bool):
    first_asset = {"id": 100, "asset_type": "Video"}
    second_asset = {"id": 100 if same_asset else 101, "asset_type": "Video"}
    items = [
        {"_class": "chapter", "id": 1, "title": "Section"},
        {"_class": "lecture", "id": 10, "title": "First", "asset": first_asset},
        {"_class": "lecture", "id": 11, "title": "Second", "asset": second_asset},
    ]
    return build_manifest(COURSE, items).video_lectures


def test_download_skip_duplicate_asset_key_without_network(tmp_path: Path, monkeypatch):
    first, second = _two_video_lectures(same_asset=True)
    first_path = first.video_path(tmp_path)
    first_path.parent.mkdir(parents=True)
    first_path.write_bytes(b"same video")

    index = VideoIndex(tmp_path)
    index.record(first_path, lecture_id=first.id, video_key=first.video_key, quality="1080")
    monkeypatch.setattr(
        "udl.video.run_command",
        lambda cmd, on_progress=None: (_ for _ in ()).throw(AssertionError("must not run")),
    )

    result = download_lecture(
        second,
        tmp_path,
        VideoOptions(auth=AuthOptions(browser="brave"), quality="1080"),
        index=index,
    )

    expected = second.video_path(tmp_path)
    assert result.status == "duplicate"
    assert result.path == expected
    assert same_inode(first_path, expected)


def test_download_skip_lecture_id_after_title_change(tmp_path: Path, monkeypatch):
    lecture = build_manifest(
        COURSE,
        [
            {"_class": "chapter", "id": 1, "title": "Section"},
            {"_class": "lecture", "id": 10, "title": "Old title", "asset": {"id": 100, "asset_type": "Video"}},
        ],
    ).video_lectures[0]
    old_path = lecture.video_path(tmp_path)
    old_path.parent.mkdir(parents=True)
    old_path.write_bytes(b"video")

    index = VideoIndex(tmp_path)
    index.record(old_path, lecture_id=10, video_key="asset:100", quality="1080")

    renamed = build_manifest(
        COURSE,
        [
            {"_class": "chapter", "id": 1, "title": "Section"},
            {"_class": "lecture", "id": 10, "title": "New title", "asset": {"id": 100, "asset_type": "Video"}},
        ],
    ).video_lectures[0]
    monkeypatch.setattr(
        "udl.video.run_command",
        lambda cmd, on_progress=None: (_ for _ in ()).throw(AssertionError("must not run")),
    )

    result = download_lecture(
        renamed,
        tmp_path,
        VideoOptions(auth=AuthOptions(browser="brave")),
        index=index,
    )

    assert result.status == "skipped"
    assert result.path == old_path


def test_download_detects_hash_duplicate_after_download(tmp_path: Path, monkeypatch):
    first, second = _two_video_lectures(same_asset=False)
    first_path = first.video_path(tmp_path)
    first_path.parent.mkdir(parents=True)
    first_path.write_bytes(b"same video")

    index = VideoIndex(tmp_path)
    index.record(first_path, lecture_id=first.id, video_key=first.video_key, quality="1080")
    expected = second.video_path(tmp_path)

    def fake_run(cmd, on_progress=None):
        expected.write_bytes(b"same video")
        return 0, ""

    monkeypatch.setattr("udl.video.run_command", fake_run)

    result = download_lecture(
        second,
        tmp_path,
        VideoOptions(auth=AuthOptions(browser="brave"), quality="1080"),
        index=index,
    )

    assert result.status == "duplicate"
    assert result.canonical == first_path
    assert result.path == expected
    assert same_inode(first_path, expected)
    assert index.find_by_path(expected).sha256 == index.find_by_path(first_path).sha256


def test_download_report_policy_keeps_separate_copy(tmp_path: Path, monkeypatch):
    first, second = _two_video_lectures(same_asset=False)
    first_path = first.video_path(tmp_path)
    first_path.parent.mkdir(parents=True)
    first_path.write_bytes(b"same video")

    index = VideoIndex(tmp_path)
    index.record(first_path, lecture_id=first.id, video_key=first.video_key, quality="1080")
    expected = second.video_path(tmp_path)

    def fake_run(cmd, on_progress=None):
        expected.write_bytes(b"same video")
        return 0, ""

    monkeypatch.setattr("udl.video.run_command", fake_run)

    result = download_lecture(
        second,
        tmp_path,
        VideoOptions(auth=AuthOptions(browser="brave"), quality="1080", dedupe="report"),
        index=index,
    )

    assert result.status == "duplicate"
    assert result.canonical == first_path
    assert not same_inode(first_path, expected)
