from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from udl.assets import ResourceOptions, save_article
from udl.manifest import build_manifest

COURSE = {"id": 1, "title": "Course", "url": "https://www.udemy.com/course/test/"}
ITEMS = [
    {"_class": "chapter", "id": 1, "title": "Section"},
    {
        "_class": "lecture",
        "id": 10,
        "title": "Read me",
        "asset": {
            "asset_type": "Article",
            "body": '<p>Hello</p><img src="https://cdn.test/pic.png">',
        },
    },
]


def test_save_article_writes_html_and_rewrites_images(tmp_path: Path, monkeypatch):
    lecture = build_manifest(COURSE, ITEMS).lectures[0]
    downloaded: list[Path] = []

    def fake_download(url, dest, **kwargs):
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"image")
        downloaded.append(dest)
        return SimpleNamespace(status="downloaded", path=dest)

    monkeypatch.setattr("udl.assets.download_file", fake_download)

    results = save_article(
        lecture,
        tmp_path,
        None,  # body is already part of the asset
        options=ResourceOptions(referer="https://www.udemy.com/course/test/"),
    )

    assert results[0].status == "downloaded"
    html_path = tmp_path / "01 - Section" / "001 - Read me.html"
    html = html_path.read_text()
    assert "<p>Hello</p>" in html
    assert "001 - Read me - files/images/pic.png" in html
    assert "https://cdn.test/pic.png" not in html
    assert downloaded == [tmp_path / "01 - Section" / "001 - Read me - files" / "images" / "pic.png"]
    assert downloaded[0].read_bytes() == b"image"


def test_save_article_reports_missing_body(tmp_path: Path):
    items = [
        {"_class": "chapter", "id": 1, "title": "Section"},
        {"_class": "lecture", "id": 11, "title": "Empty", "asset": {"asset_type": "Article"}},
    ]
    lecture = build_manifest(COURSE, items).lectures[0]
    results = save_article(lecture, tmp_path, None, options=ResourceOptions())
    assert results[0].status == "failed"
    assert "non disponibile" in results[0].message
