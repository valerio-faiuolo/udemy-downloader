from __future__ import annotations

import os
from pathlib import Path

from udl.manifest import build_manifest
from udl.utils import file_sha256, hardlink_file, same_inode
from udl.video_index import VideoIndex, apply_hardlinks, scan_duplicate_groups

COURSE = {"id": 1, "title": "Course", "url": "https://www.udemy.com/course/test/"}
ITEMS = [
    {"_class": "chapter", "id": 1, "title": "Section"},
    {
        "_class": "lecture",
        "id": 10,
        "title": "First",
        "asset": {"id": 100, "asset_type": "Video"},
    },
    {
        "_class": "lecture",
        "id": 11,
        "title": "Second",
        "asset": {"id": 101, "asset_type": "Video"},
    },
]


def _lectures():
    return build_manifest(COURSE, ITEMS).video_lectures


def test_file_sha256_and_hardlink(tmp_path: Path):
    first = tmp_path / "first.mp4"
    second = tmp_path / "second.mp4"
    first.write_bytes(b"same video")
    second.write_bytes(b"same video")

    assert file_sha256(first) == file_sha256(second)
    assert hardlink_file(first, second)
    assert same_inode(first, second)
    assert second.read_bytes() == b"same video"


def test_backfill_indexes_and_hardlinks_duplicates(tmp_path: Path):
    lectures = _lectures()
    first = lectures[0].video_path(tmp_path)
    second = lectures[1].video_path(tmp_path)
    first.parent.mkdir(parents=True)
    first.write_bytes(b"same video")
    second.write_bytes(b"same video")

    index = VideoIndex(tmp_path)
    assert not index.loaded
    groups = index.backfill(lectures)

    assert len(groups) == 1
    assert groups[0].canonical == first.resolve()
    assert groups[0].duplicates == [second.resolve()]
    assert same_inode(first, second)
    assert index.path.exists()
    assert index.find_by_lecture(10) is not None
    assert index.find_by_key("asset:100", None) is not None

    reloaded = VideoIndex(tmp_path)
    assert reloaded.loaded
    assert len(reloaded.entries) == 2


def test_backfill_report_mode_does_not_modify_files(tmp_path: Path):
    lectures = _lectures()
    first = lectures[0].video_path(tmp_path)
    second = lectures[1].video_path(tmp_path)
    first.parent.mkdir(parents=True)
    first.write_bytes(b"same video")
    second.write_bytes(b"same video")

    groups = VideoIndex(tmp_path).backfill(lectures, link=False)

    assert len(groups) == 1
    assert groups[0].linked is False
    assert not same_inode(first, second)


def test_record_detects_duplicate_and_keeps_lecture_mapping(tmp_path: Path):
    first = tmp_path / "a.mp4"
    second = tmp_path / "b.mp4"
    first.write_bytes(b"same")
    second.write_bytes(b"same")
    index = VideoIndex(tmp_path)

    first_result = index.record(
        first,
        lecture_id=1,
        video_key="asset:1",
        quality="1080",
    )
    second_result = index.record(
        second,
        lecture_id=2,
        video_key="asset:2",
        quality="1080",
    )

    assert first_result.duplicate_of is None
    assert second_result.duplicate_of == first.resolve()
    assert same_inode(first, second)
    assert index.find_by_lecture(2).path == second.resolve()
    assert index.find_by_key("asset:1", "1080").path == first.resolve()


def test_scan_duplicate_groups_and_apply_hardlinks(tmp_path: Path):
    first = tmp_path / "one.mp4"
    second = tmp_path / "two.mkv"
    other = tmp_path / "other.mp4"
    first.write_bytes(b"same")
    second.write_bytes(b"same")
    other.write_bytes(b"different")

    groups = scan_duplicate_groups(tmp_path)
    assert len(groups) == 1
    assert set(groups[0].paths) == {first.resolve(), second.resolve()}

    assert apply_hardlinks(groups) == 1
    assert same_inode(first, second)
    assert not same_inode(first, other)


def test_corrupt_index_is_rebuilt(tmp_path: Path):
    (tmp_path / "_videos.json").write_text("{not json", encoding="utf-8")
    index = VideoIndex(tmp_path)
    assert not index.loaded
    assert index.entries == []

    video = tmp_path / "video.mp4"
    video.write_bytes(b"x")
    index.record(video, lecture_id=1)
    assert VideoIndex(tmp_path).loaded


def test_record_updates_changed_file_at_same_path(tmp_path: Path):
    path = tmp_path / "video.mp4"
    path.write_bytes(b"old")
    index = VideoIndex(tmp_path)
    index.record(path, lecture_id=1)

    path.write_bytes(b"new")
    os.utime(path, None)
    result = index.record(path, lecture_id=1)

    assert result.duplicate_of is None
    assert index.find_by_path(path).sha256 == file_sha256(path)
