from __future__ import annotations

from udl.utils import (
    dedupe,
    find_existing_video,
    human_size,
    safe_suffix,
    sanitize_filename,
)


def test_sanitize_removes_reserved_characters():
    assert sanitize_filename('A/B: C? "D" <E> | F*') == "A_B_ C_ _D_ _E_ _ F_"


def test_sanitize_empty_and_long():
    assert sanitize_filename("   ") == "untitled"
    assert sanitize_filename("x" * 300, max_length=10) == "x" * 10
    assert sanitize_filename("name.  ") == "name"


def test_sanitize_windows_reserved_names():
    assert sanitize_filename("CON") == "_CON"
    assert sanitize_filename("con.txt") == "_con.txt"
    assert sanitize_filename("LPT9.log") == "_LPT9.log"
    assert sanitize_filename("COM10.txt") == "COM10.txt"
    assert sanitize_filename("console.txt") == "console.txt"


def test_safe_suffix():
    assert safe_suffix("file.zip") == ".zip"
    assert safe_suffix(None) == ".bin"
    assert safe_suffix("file.thisiswaytoolongextension") == ".bin"


def test_find_existing_video(tmp_path):
    stem = tmp_path / "001 - Lesson"
    assert find_existing_video(stem) is None
    video = stem.with_suffix(".mkv")
    video.write_bytes(b"x")
    assert find_existing_video(stem) == video


def test_find_existing_video_accepts_alternative_extension(tmp_path):
    expected = tmp_path / "001 - Lesson.mp4"
    video = tmp_path / "001 - Lesson.mkv"
    video.write_bytes(b"x")
    assert find_existing_video(expected) == video


def test_human_size_and_dedupe():
    assert human_size(0) == "0 B"
    assert human_size(1536) == "1.5 KB"
    assert dedupe(["a", "b", "a", ""]) == ["a", "b"]
