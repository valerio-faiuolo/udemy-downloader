"""Downloads for non-video course assets: articles, files, links, captions."""

from __future__ import annotations

import html
import json
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urljoin, urlparse

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from .api import UdemyAPI
from .auth import DEFAULT_USER_AGENT
from .manifest import Asset, Lecture, Supplementary
from .utils import iter_urls, safe_suffix, sanitize_filename

_IMG_RE = re.compile(
    r"(?P<prefix><img\b[^>]*?\bsrc=[\"'])(?P<url>[^\"']+)(?P<suffix>[\"'])",
    re.IGNORECASE,
)
_M3U8_SUFFIXES = {".m3u8", ".mpd"}


@dataclass
class ResourceOptions:
    overwrite: bool = False
    resources: bool = True
    referer: str = "https://www.udemy.com/"


@dataclass
class ResourceResult:
    kind: str
    status: str  # downloaded | skipped | failed | link
    path: Path | None = None
    message: str = ""
    link: tuple[str, str] | None = None


@dataclass
class _DirectResult:
    status: str
    path: Path | None = None
    message: str = ""


def _plain_session() -> requests.Session:
    session = requests.Session()
    session.headers.update(
        {
            "User-Agent": DEFAULT_USER_AGENT,
            "Accept": "*/*",
        }
    )
    retry = Retry(
        total=3,
        connect=3,
        read=3,
        status=3,
        backoff_factor=1.0,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=frozenset({"GET"}),
        respect_retry_after_header=True,
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session


_HTTP = _plain_session()


# ------------------------------------------------------------------ helpers


def iter_download_urls(download_urls: Any) -> list[str]:
    """Flatten the several shapes used by Udemy for download_urls."""
    return iter_urls(download_urls)


def _best_download_url(download_urls: Any) -> str | None:
    if isinstance(download_urls, dict):
        for entries in download_urls.values():
            if isinstance(entries, list):
                for entry in entries:
                    if isinstance(entry, dict) and entry.get("label") == "download":
                        url = entry.get("file") or entry.get("url")
                        if isinstance(url, str):
                            return url
    urls = iter_download_urls(download_urls)
    return urls[0] if urls else None


def filename_from_url(url: str) -> str:
    path = urlparse(url).path
    name = unquote(Path(path).name)
    return sanitize_filename(name, fallback="resource")


def _headers_for(referer: str | None) -> dict[str, str]:
    headers: dict[str, str] = {}
    if referer:
        headers["Referer"] = referer
        parsed = urlparse(referer)
        if parsed.scheme and parsed.netloc:
            headers["Origin"] = f"{parsed.scheme}://{parsed.netloc}"
    return headers


def download_file(
    url: str,
    dest: Path,
    *,
    overwrite: bool = False,
    referer: str | None = None,
) -> _DirectResult:
    if dest.exists() and dest.stat().st_size > 0 and not overwrite:
        return _DirectResult(status="skipped", path=dest, message="già presente")

    dest.parent.mkdir(parents=True, exist_ok=True)
    temp = dest.with_name(dest.name + ".part")
    try:
        with _HTTP.get(
            url,
            stream=True,
            timeout=(30, 180),
            headers=_headers_for(referer),
            allow_redirects=True,
        ) as response:
            if response.status_code >= 400:
                return _DirectResult(
                    status="failed", message=f"HTTP {response.status_code} per {url}"
                )
            content_type = response.headers.get("content-type", "").lower()
            if "text/html" in content_type and dest.suffix.lower() not in {".html", ".htm"}:
                return _DirectResult(
                    status="failed",
                    message=f"risposta HTML invece del file (possibile 403/Cloudflare): {url}",
                )
            total = 0
            with temp.open("wb") as handle:
                for chunk in response.iter_content(chunk_size=256 * 1024):
                    if chunk:
                        handle.write(chunk)
                        total += len(chunk)
            expected = response.headers.get("content-length")
            if expected and expected.isdigit() and total < int(expected):
                temp.unlink(missing_ok=True)
                return _DirectResult(
                    status="failed",
                    message=f"download incompleto ({total}/{expected} byte)",
                )
        temp.replace(dest)
        return _DirectResult(status="downloaded", path=dest)
    except requests.RequestException as exc:
        temp.unlink(missing_ok=True)
        return _DirectResult(status="failed", message=f"errore rete: {exc}")
    except OSError as exc:
        temp.unlink(missing_ok=True)
        return _DirectResult(status="failed", message=f"errore disco: {exc}")


def _write_text(path: Path, text: str, *, overwrite: bool = False) -> _DirectResult:
    if path.exists() and not overwrite:
        return _DirectResult(status="skipped", path=path, message="già presente")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return _DirectResult(status="downloaded", path=path)


# ----------------------------------------------------------------- captions


@dataclass
class CaptionTrack:
    url: str
    lang: str
    auto: bool = False


_LOCALE_RE = re.compile(r"^[a-z]{2,3}(?:[_-][A-Za-z]{2,4})?$")


def _locale_from_url(url: str) -> str | None:
    parts = [unquote(part) for part in urlparse(url).path.split("/") if part]
    for part in parts:
        if _LOCALE_RE.match(part):
            return part
    return None


def caption_tracks(captions: Any) -> list[CaptionTrack]:
    tracks: list[CaptionTrack] = []
    seen: set[str] = set()
    if not isinstance(captions, list):
        return tracks
    for entry in captions:
        if not isinstance(entry, dict):
            continue
        url = entry.get("url") or entry.get("src")
        if not isinstance(url, str) or not url.startswith(("http://", "https://")):
            continue
        if url in seen:
            continue
        seen.add(url)
        locale = entry.get("locale") if isinstance(entry.get("locale"), dict) else {}
        lang = (
            locale.get("locale")
            or entry.get("language")
            or entry.get("srclang")
            or entry.get("label")
            or _locale_from_url(url)
            or "und"
        )
        auto = bool(
            entry.get("autogenerated")
            or entry.get("auto")
            or entry.get("source") == "auto"
            or "auto" in str(entry.get("source", "")).lower()
        )
        tracks.append(CaptionTrack(url=url, lang=sanitize_filename(str(lang), max_length=20), auto=auto))
    return tracks


def download_captions(
    asset: Asset,
    stem: Path,
    *,
    referer: str,
    overwrite: bool = False,
) -> list[ResourceResult]:
    results: list[ResourceResult] = []
    for track in caption_tracks(asset.captions):
        suffix = ".auto" if track.auto else ""
        vtt_path = stem.with_name(f"{stem.name}.{track.lang}{suffix}.vtt")
        srt_path = vtt_path.with_suffix(".srt")
        if (srt_path.exists() or vtt_path.exists()) and not overwrite:
            results.append(ResourceResult("caption", "skipped", path=srt_path if srt_path.exists() else vtt_path))
            continue

        try:
            response = _HTTP.get(
                track.url,
                timeout=(30, 120),
                headers=_headers_for(referer),
            )
        except requests.RequestException as exc:
            results.append(ResourceResult("caption", "failed", message=f"rete: {exc}"))
            continue
        if response.status_code >= 400:
            results.append(
                ResourceResult("caption", "failed", message=f"HTTP {response.status_code} ({track.lang})")
            )
            continue
        text = response.text
        if "<html" in text[:200].lower():
            results.append(
                ResourceResult("caption", "failed", message=f"risposta HTML per sottotitoli {track.lang}")
            )
            continue
        vtt_path.parent.mkdir(parents=True, exist_ok=True)
        vtt_path.write_text(text, encoding="utf-8")

        if shutil.which("ffmpeg"):
            completed = subprocess.run(
                ["ffmpeg", "-y", "-loglevel", "error", "-i", str(vtt_path), str(srt_path)],
                capture_output=True,
                text=True,
                check=False,
            )
            if completed.returncode == 0 and srt_path.exists():
                vtt_path.unlink(missing_ok=True)
                results.append(ResourceResult("caption", "downloaded", path=srt_path))
                continue
        results.append(ResourceResult("caption", "downloaded", path=vtt_path))
    return results


# ------------------------------------------------------------------ article


def _article_body(api: UdemyAPI, asset: Asset) -> str | None:
    if asset.body:
        return asset.body
    if asset.id:
        payload = api.asset(asset.id)
        return payload.get("body")
    return None


def _rewrite_article_images(
    body: str,
    *,
    base_url: str,
    images_dir: Path,
    relative_prefix: str,
    overwrite: bool,
) -> tuple[str, int, int]:
    downloaded = 0
    failed = 0
    used_names: set[str] = set()

    def replace(match: re.Match[str]) -> str:
        nonlocal downloaded, failed
        raw_url = match.group("url").strip()
        if not raw_url or raw_url.startswith(("data:", "blob:", "mailto:")):
            return match.group(0)
        absolute = urljoin(base_url, raw_url)
        if not absolute.startswith(("http://", "https://")):
            return match.group(0)
        name = filename_from_url(absolute)
        if name in used_names:
            stem = Path(name).stem
            name = f"{stem}-{downloaded}{Path(name).suffix}"
        used_names.add(name)
        result = download_file(
            absolute,
            images_dir / name,
            overwrite=overwrite,
            referer=base_url,
        )
        if result.status == "failed" or not result.path:
            failed += 1
            return match.group(0)
        downloaded += 1
        rel = f"{relative_prefix}/{name}".replace("\\", "/")
        return f"{match.group('prefix')}{html.escape(rel, quote=True)}{match.group('suffix')}"

    return _IMG_RE.sub(replace, body), downloaded, failed


def _wrap_article(title: str, body: str, subtitle: str) -> str:
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title)}</title>
<style>
  body {{ font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif;
         line-height: 1.6; max-width: 900px; margin: 2rem auto; padding: 0 1rem; color: #1c1d1f; }}
  img, video {{ max-width: 100%; height: auto; }}
  pre, code {{ background: #f7f9fa; padding: .1rem .3rem; border-radius: 4px; }}
  pre {{ overflow-x: auto; padding: 1rem; }}
  blockquote {{ border-left: 4px solid #d1d7dc; margin-left: 0; padding-left: 1rem; color: #555; }}
  .udl-meta {{ color: #6a6f73; font-size: .9rem; margin-bottom: 2rem; }}
</style>
</head>
<body>
<article>
<div class="udl-meta">{html.escape(subtitle)}</div>
{body}
</article>
</body>
</html>
"""


def save_article(
    lecture: Lecture,
    course_dir: Path,
    api: UdemyAPI,
    *,
    options: ResourceOptions,
) -> list[ResourceResult]:
    asset = lecture.asset
    if asset is None:
        return [ResourceResult("article", "failed", message="asset mancante")]
    try:
        body = _article_body(api, asset)
    except Exception as exc:
        return [
            ResourceResult(
                "article",
                "failed",
                message=f"corpo articolo non recuperabile: {exc}",
            )
        ]
    if not body:
        return [ResourceResult("article", "failed", message="corpo articolo non disponibile")]

    dest = lecture.article_path(course_dir)
    if dest.exists() and not options.overwrite:
        return [ResourceResult("article", "skipped", path=dest, message="già presente")]

    rel_prefix = f"{lecture.attachments_dir(course_dir).name}/images"
    images_dir = lecture.attachments_dir(course_dir) / "images"
    body, downloaded, failed = _rewrite_article_images(
        body,
        base_url=options.referer,
        images_dir=images_dir,
        relative_prefix=rel_prefix,
        overwrite=options.overwrite,
    )
    subtitle = f"{lecture.chapter_title} / {lecture.title}"
    content = _wrap_article(lecture.title, body, subtitle)
    result = _write_text(dest, content, overwrite=options.overwrite)
    message = f"immagini: {downloaded} scaricate"
    if failed:
        message += f", {failed} fallite"
    return [ResourceResult("article", result.status, path=result.path, message=message)]


# -------------------------------------------------------------------- links


def save_links(
    lecture: Lecture,
    course_dir: Path,
    *,
    overwrite: bool,
) -> tuple[list[ResourceResult], list[tuple[str, str]]]:
    links: list[tuple[str, str]] = []
    asset = lecture.asset
    if asset and asset.external_url:
        links.append((lecture.title, asset.external_url))
    for supp in lecture.supplementary:
        if supp.external_url:
            links.append((supp.title or supp.filename or lecture.title, supp.external_url))
        elif supp.asset_type == "externallink" and supp.raw.get("external_url"):
            links.append((supp.title or lecture.title, supp.raw["external_url"]))

    results: list[ResourceResult] = []
    if not links:
        return results, []

    path = lecture.links_path(course_dir)
    if path.exists() and not overwrite:
        results.append(ResourceResult("link", "skipped", path=path, message="già presente"))
        return results, links

    lines = [f"# {lecture.title}", ""]
    for title, url in links:
        lines.append(f"- [{title}]({url})")
    result = _write_text(path, "\n".join(lines) + "\n", overwrite=overwrite)
    results.append(ResourceResult("link", result.status, path=result.path))
    return results, links


# ------------------------------------------------------------- supplementary


def _supplementary_meta(
    api: UdemyAPI,
    course_id: int,
    lecture: Lecture,
    supp: Supplementary,
) -> Supplementary:
    if supp.download_urls or supp.external_url or not supp.id:
        return supp
    try:
        payload = api.supplementary_asset(course_id, lecture.id, supp.id)
    except Exception:
        return supp
    if not payload:
        return supp
    return Supplementary(
        id=supp.id,
        asset_type=str(payload.get("asset_type") or supp.asset_type).lower(),
        title=payload.get("title") or supp.title,
        filename=payload.get("filename") or supp.filename,
        download_urls=payload.get("download_urls") or supp.download_urls,
        external_url=payload.get("external_url") or supp.external_url,
        raw={**supp.raw, **payload},
    )


def download_supplementary(
    lecture: Lecture,
    course_dir: Path,
    api: UdemyAPI,
    course_id: int,
    *,
    options: ResourceOptions,
) -> list[ResourceResult]:
    results: list[ResourceResult] = []
    if not lecture.supplementary:
        return results
    dest_dir = lecture.attachments_dir(course_dir)
    used: set[str] = set()

    for supp in lecture.supplementary:
        supp = _supplementary_meta(api, course_id, lecture, supp)
        if supp.external_url or supp.asset_type == "externallink":
            continue  # handled by save_links()

        url = _best_download_url(supp.download_urls)
        if not url:
            results.append(
                ResourceResult(
                    "attachment",
                    "failed",
                    message=f"URL mancante per {supp.filename or supp.title or supp.id}",
                )
            )
            continue

        filename = supp.filename or supp.title or f"asset-{supp.id or 'x'}"
        if not Path(filename).suffix:
            filename += safe_suffix(filename_from_url(url), default=".bin")
        name = sanitize_filename(filename, fallback=f"asset-{supp.id or 'x'}")
        if name in used:
            name = f"{Path(name).stem}-{supp.id or len(used)}{Path(name).suffix}"
        used.add(name)

        result = download_file(
            url,
            dest_dir / name,
            overwrite=options.overwrite,
            referer=options.referer,
        )
        results.append(
            ResourceResult(
                "attachment",
                result.status,
                path=result.path,
                message=result.message,
            )
        )
    return results


# ---------------------------------------------------------------- other assets


def _stream_urls(stream_urls: Any) -> list[str]:
    return iter_download_urls(stream_urls)


def _download_stream(
    url: str,
    stem: Path,
    *,
    referer: str,
    overwrite: bool,
) -> _DirectResult:
    parsed = urlparse(url)
    if Path(parsed.path).suffix.lower() in _M3U8_SUFFIXES:
        template = str(stem).replace("%", "%%") + ".%(ext)s"
        cmd = [
            sys.executable,
            "-m",
            "yt_dlp",
            "--no-color",
            "--newline",
            "--no-warnings",
            "--no-playlist",
            "--no-overwrites" if not overwrite else "--force-overwrites",
            "--add-header",
            "Origin: https://www.udemy.com",
            "--referer",
            referer,
            "-o",
            template,
            url,
        ]
        completed = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if completed.returncode == 0:
            for candidate in sorted(stem.parent.glob(f"{stem.name}.*")):
                if candidate.is_file() and candidate.suffix not in {".part", ".ytdl"}:
                    return _DirectResult(status="downloaded", path=candidate)
        output = (completed.stderr or completed.stdout or "").strip()
        message = output.splitlines()[-1] if output else "yt-dlp stream fallito"
        return _DirectResult(status="failed", message=message)
    filename = stem.name + safe_suffix(parsed.path, ".mp4")
    return download_file(url, stem.with_name(filename), overwrite=overwrite, referer=referer)


def download_other_asset(
    lecture: Lecture,
    course_dir: Path,
    *,
    options: ResourceOptions,
) -> list[ResourceResult]:
    asset = lecture.asset
    if asset is None:
        return []
    results: list[ResourceResult] = []

    dest_dir = lecture.attachments_dir(course_dir)
    url = _best_download_url(asset.download_urls)
    if url:
        filename = asset.filename or asset.title or f"asset-{asset.id or 'x'}"
        filename = sanitize_filename(filename, fallback=f"asset-{asset.id or 'x'}")
        if not Path(filename).suffix:
            filename += safe_suffix(filename_from_url(url), default=".bin")
        result = download_file(
            url,
            dest_dir / filename,
            overwrite=options.overwrite,
            referer=options.referer,
        )
        results.append(ResourceResult(asset.asset_type, result.status, path=result.path, message=result.message))

    streams = _stream_urls(asset.stream_urls)
    for index, stream_url in enumerate(streams):
        stem = lecture.lecture_path(course_dir)
        if index:
            stem = stem.with_name(f"{stem.name} - {index + 1}")
        result = _download_stream(
            stream_url,
            stem,
            referer=options.referer,
            overwrite=options.overwrite,
        )
        results.append(ResourceResult(asset.asset_type, result.status, path=result.path, message=result.message))

    if not results:
        # Unknown/interactive asset: preserve the metadata so nothing is silently lost.
        dest = dest_dir / f"{lecture.stem()} - asset.json"
        payload = {
            "lecture_id": lecture.id,
            "chapter": lecture.chapter_title,
            "lecture": lecture.title,
            "asset_type": asset.asset_type,
            "asset": asset.raw,
        }
        result = _write_text(
            dest,
            json.dumps(payload, ensure_ascii=False, indent=2),
            overwrite=options.overwrite,
        )
        results.append(
            ResourceResult(
                asset.asset_type,
                result.status,
                path=result.path,
                message=(
                    "tipo non scaricabile: metadati salvati"
                    if result.status == "downloaded"
                    else result.message
                ),
            )
        )
    return results


# ------------------------------------------------------------------ quizzes


def save_quiz(lecture: Lecture, course_dir: Path, *, overwrite: bool) -> list[ResourceResult]:
    dest = lecture.quiz_path(course_dir)
    payload = {
        "chapter": lecture.chapter_title,
        "lecture": lecture.title,
        "kind": lecture.kind,
        "raw": lecture.raw,
    }
    result = _write_text(
        dest,
        json.dumps(payload, ensure_ascii=False, indent=2),
        overwrite=overwrite,
    )
    return [ResourceResult("quiz", result.status, path=result.path, message="metadati quiz")]


# -------------------------------------------------------------- orchestration


def download_lecture_resources(
    lecture: Lecture,
    course_dir: Path,
    api: UdemyAPI,
    course_id: int,
    *,
    options: ResourceOptions,
) -> tuple[list[ResourceResult], list[tuple[str, str]]]:
    results: list[ResourceResult] = []
    links: list[tuple[str, str]] = []
    if not options.resources:
        return results, links

    asset = lecture.asset

    if lecture.is_quiz:
        results.extend(save_quiz(lecture, course_dir, overwrite=options.overwrite))
    elif lecture.is_article:
        results.extend(save_article(lecture, course_dir, api, options=options))
    elif asset is not None and not asset.is_video:
        results.extend(download_other_asset(lecture, course_dir, options=options))

    link_results, lecture_links = save_links(lecture, course_dir, overwrite=options.overwrite)
    results.extend(link_results)
    links.extend(lecture_links)

    if asset is not None and asset.captions:
        results.extend(
            download_captions(
                asset,
                lecture.lecture_path(course_dir),
                referer=options.referer,
                overwrite=options.overwrite,
            )
        )

    results.extend(
        download_supplementary(
            lecture,
            course_dir,
            api,
            course_id,
            options=options,
        )
    )
    return results, links
