from __future__ import annotations

import pytest

from udl.errors import UdlError
from udl.urls import build_lecture_url, parse_course_url


def test_parse_standard_course_url():
    ref = parse_course_url("https://www.udemy.com/course/python-bootcamp/")
    assert ref.host == "www.udemy.com"
    assert ref.slug == "python-bootcamp"
    assert ref.url == "https://www.udemy.com/course/python-bootcamp/"
    assert ref.lecture_url(123) == "https://www.udemy.com/python-bootcamp/learn/v4/t/lecture/123"


def test_lecture_url_matches_single_lecture_extractor():
    from yt_dlp.extractor.udemy import UdemyCourseIE, UdemyIE

    url = build_lecture_url("https://www.udemy.com/course/python-bootcamp/", 123)
    assert url == "https://www.udemy.com/python-bootcamp/learn/v4/t/lecture/123"
    assert UdemyIE.suitable(url)
    assert not UdemyCourseIE.suitable(url)


def test_parse_url_without_scheme_and_extra_path():
    ref = parse_course_url("www.udemy.com/course/python-bootcamp/learn/lecture/123?x=1")
    assert ref.slug == "python-bootcamp"
    assert ref.url == "https://www.udemy.com/course/python-bootcamp/"


def test_parse_udemy_business_host():
    ref = parse_course_url("https://company.udemy.com/course/internal-course/")
    assert ref.host == "company.udemy.com"
    assert ref.base_url == "https://company.udemy.com"


@pytest.mark.parametrize(
    "value",
    [
        "",
        "https://example.com/course/foo/",
        "https://www.udemy.com/",
        "https://www.udemy.com/course/",
    ],
)
def test_reject_invalid_urls(value):
    with pytest.raises(UdlError):
        parse_course_url(value)
