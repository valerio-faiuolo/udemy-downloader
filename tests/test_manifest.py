from __future__ import annotations

from pathlib import Path

from udl.manifest import build_manifest

COURSE = {"id": 42, "title": "Test / Course", "url": "https://www.udemy.com/course/test/"}

ITEMS = [
    {"_class": "chapter", "id": 1, "title": "Getting Started", "object_index": 1},
    {
        "_class": "lecture",
        "id": 10,
        "title": "Welcome",
        "object_index": 1,
        "asset": {
            "id": 100,
            "asset_type": "Video",
            "download_urls": {"Video": [{"file": "https://cdn/video.mp4"}]},
            "captions": [{"url": "https://cdn/en.vtt", "locale": {"locale": "en"}}],
        },
        "supplementary_assets": [
            {
                "id": 200,
                "asset_type": "File",
                "filename": "starter.zip",
                "download_urls": {"File": [{"file": "https://cdn/starter.zip"}]},
            }
        ],
    },
    {
        "_class": "lecture",
        "id": 11,
        "title": "Read me",
        "object_index": 2,
        "asset": {"id": 101, "asset_type": "Article", "body": "<p>Hello</p>"},
    },
    {"_class": "quiz", "id": 12, "title": "Quiz 1", "object_index": 3},
    {"_class": "chapter", "id": 2, "title": "Advanced", "object_index": 2},
    {
        "_class": "lecture",
        "id": 13,
        "title": "Deep dive",
        "object_index": 1,
        "asset": {"id": 102, "asset_type": "E-Book", "filename": "book.pdf"},
    },
]


def test_build_manifest_order_and_counts():
    manifest = build_manifest(COURSE, ITEMS, source="subscriber")
    assert manifest.course_id == 42
    assert [c.title for c in manifest.chapters] == ["Getting Started", "Advanced"]
    assert [lec.title for lec in manifest.chapters[0].lectures] == [
        "Welcome",
        "Read me",
        "Quiz 1",
    ]
    assert manifest.chapters[1].lectures[0].index == 1
    assert manifest.video_lectures[0].title == "Welcome"
    assert manifest.lectures[2].is_quiz
    assert manifest.counts["video"] == 1
    assert manifest.counts["article"] == 1
    assert manifest.counts["quiz"] == 1
    assert manifest.counts["e-book"] == 1


def test_lecture_paths_are_sanitized(tmp_path: Path):
    manifest = build_manifest(COURSE, ITEMS)
    lecture = manifest.video_lectures[0]
    assert lecture.chapter_dirname() == "01 - Getting Started"
    assert lecture.stem() == "001 - Welcome"
    assert lecture.video_path(tmp_path) == tmp_path / "01 - Getting Started" / "001 - Welcome.mp4"
    assert lecture.article_path(tmp_path).suffix == ".html"
    assert lecture.attachments_dir(tmp_path).name == "001 - Welcome - files"


def test_hls_media_sources_without_license_are_not_drm():
    manifest = build_manifest(
        COURSE,
        [
            {
                "_class": "lecture",
                "id": 20,
                "title": "HLS video",
                "asset": {
                    "id": 200,
                    "asset_type": "Video",
                    "media_license_token": None,
                    "media_sources": [
                        {
                            "type": "application/x-mpegURL",
                            "src": "https://cdn.example/video.m3u8",
                        }
                    ],
                },
            }
        ],
    )
    lecture = manifest.video_lectures[0]
    assert lecture.is_video
    assert not lecture.drm_hint
    assert not lecture.is_drm


def test_media_license_token_marks_video_as_drm():
    manifest = build_manifest(
        COURSE,
        [
            {
                "_class": "lecture",
                "id": 21,
                "title": "DRM video",
                "asset": {
                    "id": 201,
                    "asset_type": "Video",
                    "media_license_token": "token",
                },
            }
        ],
    )
    assert manifest.video_lectures[0].is_drm


def test_title_with_dots_keeps_full_name_for_output_paths(tmp_path: Path):
    manifest = build_manifest(
        COURSE,
        [
            {
                "_class": "lecture",
                "id": 30,
                "title": "0.1 - Componenti fondamentali",
                "asset": {"id": 300, "asset_type": "Video"},
            },
            {
                "_class": "lecture",
                "id": 31,
                "title": "3.3.1 - Classi e range",
                "asset": {"id": 301, "asset_type": "Article", "body": "<p>x</p>"},
            },
        ],
    )
    video, article = manifest.lectures
    assert video.video_path(tmp_path).name == "001 - 0.1 - Componenti fondamentali.mp4"
    assert article.article_path(tmp_path).name == "002 - 3.3.1 - Classi e range.html"


def test_video_key_prefers_asset_id():
    manifest = build_manifest(COURSE, ITEMS)
    assert manifest.video_lectures[0].asset.id == 100
    assert manifest.video_lectures[0].video_key == "asset:100"


def test_video_key_falls_back_to_normalized_stream_url():
    manifest = build_manifest(
        COURSE,
        [
            {
                "_class": "lecture",
                "id": 40,
                "title": "Video",
                "asset": {
                    "asset_type": "Video",
                    "stream_urls": {
                        "Video": [
                            {
                                "file": "https://CDN.example/video.mpd?token=secret",
                            }
                        ]
                    },
                },
            }
        ],
    )
    assert manifest.video_lectures[0].video_key == "url:https://cdn.example/video.mpd"


def test_lesson_before_first_chapter_gets_implicit_chapter():
    manifest = build_manifest(
        COURSE,
        [{"_class": "lecture", "id": 1, "title": "Intro", "asset": None}],
    )
    assert manifest.chapters[0].title == "Introduzione"
    assert manifest.chapters[0].lectures[0].chapter_index == 1
