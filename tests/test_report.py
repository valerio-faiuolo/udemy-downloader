from __future__ import annotations

import json

from udl.assets import ResourceResult
from udl.manifest import build_manifest
from udl.report import CourseReport
from udl.video import VideoResult

COURSE = {"id": 1, "title": "Course", "url": "https://www.udemy.com/course/test/"}
ITEMS = [
    {"_class": "chapter", "id": 1, "title": "Section"},
    {"_class": "lecture", "id": 10, "title": "Video", "asset": {"asset_type": "Video"}},
    {"_class": "lecture", "id": 11, "title": "Article", "asset": {"asset_type": "Article"}},
]


def test_report_tracks_videos_resources_and_links(tmp_path):
    lectures = build_manifest(COURSE, ITEMS).lectures
    report = CourseReport(course_id=1, course_title="Course", course_url=COURSE["url"])

    report.add_video(lectures[0], VideoResult("drm", message="DRM"))
    report.add_video(
        lectures[0],
        VideoResult(
            "duplicate",
            message="stesso video di a.mp4",
            path=tmp_path / "b.mp4",
            canonical=tmp_path / "a.mp4",
            reason="sha256",
        ),
    )
    report.add_duplicate_group(tmp_path / "c.mp4", [tmp_path / "d.mp4"], linked=False)
    report.add_resource(lectures[1], ResourceResult("article", "downloaded"))
    report.add_resource(lectures[1], ResourceResult("attachment", "failed", message="boom"))
    report.add_links(lectures[1], [("Docs", "https://example.com")])
    report.finish()
    report.save(tmp_path / "_report.json")
    report.save_links_markdown(tmp_path / "links.md")

    payload = json.loads((tmp_path / "_report.json").read_text())
    assert payload["videos"]["drm"] == 1
    assert payload["videos"]["duplicate"] == 1
    assert payload["duplicates"][0]["canonical"] == str(tmp_path / "a.mp4")
    assert payload["duplicates"][1]["linked"] is False
    assert payload["resources"]["article"]["downloaded"] == 1
    assert payload["resources"]["attachment"]["failed"] == 1
    assert payload["drm_lectures"][0]["lecture_id"] == 10
    assert payload["failed"][0]["type"] == "attachment"
    assert "https://example.com" in (tmp_path / "links.md").read_text()
