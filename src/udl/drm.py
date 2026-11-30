"""Widevine (L3) decryption of DRM-protected Udemy lectures.

Pipeline: DASH manifest -> PSSH/KID -> encrypted tracks via yt-dlp -> license
request with pywidevine -> mp4decrypt -> ffmpeg mux. The CDM is a software
device (`.wvd`) supplied by the user or by `udl drm-setup`.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import subprocess
import sys
import tempfile
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
from xml.etree import ElementTree

import requests

from .api import UdemyAPI
from .auth import AuthOptions, UdemySession
from .errors import ApiError, AuthError, DrmError
from .manifest import Asset, Lecture
from .paths import default_wvd, mp4decrypt_path
from .utils import find_existing_video, iter_urls

WIDEVINE_SYSTEM_ID = uuid.UUID("edef8ba9-79d6-4ace-a3c8-27dcd51d21ed")
LICENSE_PATH = "/api-2.0/media-license-server/validate-auth-token"
LICENSE_TIMEOUT = 120

# Bento4 binaries, pinned per platform.
BENTO4_VERSION = "1.6.0-641"
BENTO4_BASE = (
    f"https://www.bok.net/Bento4/binaries/Bento4-SDK-{BENTO4_VERSION.replace('.', '-')}."
)
BENTO4_ARCHIVES = {
    ("linux", "x86_64"): "x86_64-unknown-linux.zip",
    ("darwin", "x86_64"): "universal-apple-macosx.zip",
    ("darwin", "arm64"): "universal-apple-macosx.zip",
    ("windows", "amd64"): "x86_64-microsoft-win32.zip",
}
PUBLIC_WVD_URL = "https://raw.githubusercontent.com/vinefeeder/HellYes/main/device.wvd"

_NS = "{urn:mpeg:dash:schema:mpd:2011}"
_CENC = "{urn:mpeg:cenc:2013}"
_CONTENT_KEY = "CONTENT"
_WIDEVINE_RE = re.compile(r"widevine|edef8ba9", re.IGNORECASE)
_KID_KEYS = ("default_KID", "defaultKID")


@dataclass
class MpdTrack:
    """One DASH representation carrying encrypted media."""

    representation_id: str
    bandwidth: int
    height: int | None
    codecs: str
    mime_type: str
    init_url: str | None = None
    segment_urls: list[str] = field(default_factory=list)
    base_url: str | None = None
    pssh: list[str] = field(default_factory=list)
    kids: list[str] = field(default_factory=list)

    def kwargs(self) -> dict[str, Any]:
        return {"init": self.init_url, "segments": self.segment_urls}


@dataclass
class MpdInfo:
    video: list[MpdTrack] = field(default_factory=list)
    audio: list[MpdTrack] = field(default_factory=list)
    pssh: list[str] = field(default_factory=list)
    kids: list[str] = field(default_factory=list)


@dataclass
class DrmOptions:
    auth: AuthOptions
    quality: str = "1080"
    wvd: Path | None = None
    keep_temp: bool = False
    overwrite: bool = False
    fragments: int = 8
    retries: int = 5
    impersonate: str | None = "chrome"
    referer: str = "https://www.udemy.com/"


@dataclass
class DrmResult:
    status: str  # decrypted | skipped | failed
    message: str = ""
    path: Path | None = None


# ------------------------------------------------------------------ helpers


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _children(element: ElementTree.Element, name: str) -> list[ElementTree.Element]:
    return [child for child in element if _local(child.tag) == name]


def _first(element: ElementTree.Element, name: str) -> ElementTree.Element | None:
    for child in element:
        if _local(child.tag) == name:
            return child
    return None


def _text(element: ElementTree.Element | None, name: str) -> str | None:
    if element is None:
        return None
    found = _first(element, name)
    if found is not None and found.text:
        return found.text.strip()
    return None


def _int(value: str | None, default: int = 0) -> int:
    try:
        return int(value or default)
    except ValueError:
        return default


def normalize_kid(value: str) -> str:
    """Accept `uuid`, `urn:uuid:uuid` or 32 hex chars; return lowercase UUID."""
    raw = value.strip()
    if raw.lower().startswith("urn:uuid:"):
        raw = raw[9:]
    hexed = re.sub(r"[^0-9a-fA-F]", "", raw)
    if len(hexed) != 32:
        raise ValueError(f"KID non valido: {value}")
    return str(uuid.UUID(hex=hexed))


def _protection_info(protections: list[ElementTree.Element], track: MpdTrack) -> None:
    """Collect PSSH boxes and default KIDs from ContentProtection nodes."""
    for protection in protections:
        scheme = (protection.get("schemeIdUri") or "").lower()
        system = (protection.get("systemId") or "").lower()
        is_widevine = _WIDEVINE_RE.search(scheme) is not None or _WIDEVINE_RE.search(system) is not None
        if not is_widevine and "mp4protection" not in scheme:
            continue
        node = _first(protection, "pssh")
        value = (node.text or "").strip() if node is not None else ""
        if is_widevine and value and value not in track.pssh:
            track.pssh.append(value)
        for key in _KID_KEYS:
            for name in (key, f"{_CENC}{key}"):
                raw = protection.get(name)
                if not raw:
                    continue
                try:
                    normalized = normalize_kid(raw)
                except ValueError:
                    continue
                if normalized not in track.kids:
                    track.kids.append(normalized)


def _protections(element: ElementTree.Element, inherited: list[ElementTree.Element] = ()) -> list[ElementTree.Element]:
    """ContentProtection attribute maps declared on an element, over inherited ones."""
    found = list(_children(element, "ContentProtection"))
    found.extend(inherited)
    return found


def _segment_template(element: ElementTree.Element) -> ElementTree.Element | None:
    return _first(element, "SegmentTemplate")


def _segment_urls(
    element: ElementTree.Element,
    inherited: str | None,
    *,
    merge_from: ElementTree.Element | None = None,
) -> list[str]:
    """Segment URLs for a Representation, re-expanding inherited templates."""
    segments: list[str] = []
    exclusions = {child.get("id") or "" for child in _children(element, "Representation")}
    layer = _first(element, "SegmentList")
    if layer is not None:
        for segment in _children(layer, "SegmentURL"):
            url = segment.get("media")
            if url:
                segments.append(url)
    template = _first(element, "SegmentTemplate")
    owns_template = template is not None
    if template is None and merge_from is not None:
        template = _segment_template(merge_from)
    if template is not None and template.get("media"):
        representation_id = element.get("id") if _local(element.tag) == "Representation" else None
        expanded = _expand_template(template, template.get("media"), representation_id, exclusions)
        segments.extend(expanded)
    if inherited:
        segments = [_join_url(inherited, url) for url in segments]
    if not segments and merge_from is not None and not owns_template:
        segments = _segment_urls(merge_from, inherited)
    return segments


def _join_url(base: str | None, url: str) -> str:
    if url.startswith(("http://", "https://")):
        return url
    if not base:
        return url
    if not base.endswith("/"):
        base += "/"
    return base + url


def _expand_template(
    template_node: ElementTree.Element,
    template: str,
    representation_id: str | None = None,
    exclusions: set[str] | None = None,
) -> list[str]:
    """Expand a `$Number$`/`$Time$`/`$RepresentationID$` media template."""

    def render(number: int | None, time: str | None) -> str:
        url = template
        if representation_id is not None:
            url = url.replace("$RepresentationID$", representation_id)
        if number is not None:
            url = url.replace("$Number$", str(number))
        if time is not None:
            url = url.replace("$Time$", time)
        if exclusions:
            for value in exclusions:
                if value:
                    url = url.replace(f"${value}$", "")
        return url

    urls: list[str] = []
    number = _int(template_node.get("startNumber"), 1)
    timeline = _first(template_node, "SegmentTimeline")
    if timeline is None:
        return [render(number, None)]
    for entry in _children(timeline, "S"):
        repeat = _int(entry.get("r"), 0)
        count = 1 if repeat < 0 else repeat + 1
        time = entry.get("t") or "0"
        for _ in range(count):
            urls.append(render(number, time))
            number += 1
    return urls


def parse_mpd(text: str) -> MpdInfo:
    """Parse an MPD into encrypted video/audio representations."""
    try:
        root = ElementTree.fromstring(text)
    except ElementTree.ParseError as exc:
        raise DrmError(f"MPD illeggibile: {exc}") from exc

    info = MpdInfo()
    for period in (element for element in root.iter() if _local(element.tag) == "Period"):
        base_node = _first(period, "BaseURL")
        period_base = base_node.text.strip() if base_node is not None and base_node.text else None
        for adaptation in _children(period, "AdaptationSet"):
            mime = adaptation.get("mimeType") or ""
            protections = _protections(adaptation)
            adaptation_base_node = _first(adaptation, "BaseURL")
            adaptation_base = adaptation_base_node.text.strip() if adaptation_base_node is not None and adaptation_base_node.text else None
            for representation in _children(adaptation, "Representation"):
                track = MpdTrack(
                    representation_id=representation.get("id") or "",
                    bandwidth=_int(representation.get("bandwidth")),
                    height=_int(representation.get("height")) or _int(adaptation.get("height")) or None,
                    codecs=representation.get("codecs") or adaptation.get("codecs") or "",
                    mime_type=mime,
                )
                representation_base_node = _first(representation, "BaseURL")
                base_url = (
                    representation_base_node.text.strip()
                    if representation_base_node is not None and representation_base_node.text
                    else adaptation_base or period_base
                )
                track.base_url = base_url
                representation_template = _first(representation, "SegmentTemplate")
                segment_template = (
                    representation_template
                    if representation_template is not None
                    else _first(adaptation, "SegmentTemplate")
                )
                if segment_template is not None:
                    init = segment_template.get("initialization")
                    if init:
                        init = init.replace("$RepresentationID$", track.representation_id)
                        track.init_url = _join_url(base_url, init)
                if representation_template is not None:
                    track.segment_urls = _segment_urls(representation, base_url)
                else:
                    track.segment_urls = _segment_urls(
                        representation, base_url, merge_from=adaptation
                    )
                _protection_info(_protections(representation, protections), track)
                if not track.pssh and not track.kids:
                    continue
                if "audio" in mime:
                    info.audio.append(track)
                else:
                    info.video.append(track)
                for value in track.pssh:
                    if value not in info.pssh:
                        info.pssh.append(value)
                for kid in track.kids:
                    if kid not in info.kids:
                        info.kids.append(kid)
    if not info.video:
        raise DrmError("MPD senza tracce video cifrate")
    return info


def choose_video(tracks: list[MpdTrack], quality: str | None) -> MpdTrack:
    """Best video at or below `quality` (ignored for `best`)."""
    usable = [track for track in tracks if track.height]
    if not usable:
        return max(tracks, key=lambda track: track.bandwidth)
    value = (quality or "best").lower()
    limit = int(value) if value.isdigit() and int(value) > 0 else None
    fitting = [track for track in usable if limit is None or (track.height or 0) <= limit]
    candidates = fitting or usable
    return max(candidates, key=lambda track: ((track.height or 0), track.bandwidth))


def choose_audio(tracks: list[MpdTrack]) -> MpdTrack | None:
    return max(tracks, key=lambda track: track.bandwidth) if tracks else None


def license_url(token: str, base_url: str = "https://www.udemy.com") -> str:
    from urllib.parse import quote

    return (
        f"{base_url.rstrip('/')}{LICENSE_PATH}"
        f"?drm_type=widevine&auth_token={quote(token, safe='')}"
    )


def media_license_token(asset: Asset) -> str | None:
    if asset.media_license_token:
        return asset.media_license_token
    if not asset.id:
        return None
    try:
        with tempfile.TemporaryDirectory() as tmp:
            cmd = [
                sys.executable,
                "-m",
                "yt_dlp",
                "--no-color",
                "--skip-download",
                "--dump-single-json",
                f"https://www.udemy.com/assets/{asset.id}/",
            ]
            completed = subprocess.run(cmd, capture_output=True, text=True, check=False, cwd=tmp)
    except OSError:
        return None
    try:
        payload = json.loads(completed.stdout)
    except ValueError:
        return None
    if isinstance(payload, dict):
        token = payload.get("__udl_token") or payload.get("media_license_token")
        if isinstance(token, str) and token:
            return token
    return None


# ------------------------------------------------------------------- CDM


@dataclass
class _DecryptedKeys:
    keys: list[tuple[str, str]]

    def kwargs(self) -> dict[str, list[tuple[str, str]]]:
        return {"keys": list(self.keys)}


def _load_device(wvd: Path):
    try:
        from pywidevine.device import Device
    except ImportError as exc:  # pragma: no cover - dependency problem
        raise DrmError("pywidevine non installato: esegui `uv sync`") from exc
    if not wvd.exists():
        raise DrmError(
            f"Device Widevine non trovato: {wvd}\n"
            "Crea un CDM L3 con `udl drm-setup` oppure passa --wvd."
        )
    try:
        return Device.load(wvd)
    except Exception as exc:
        raise DrmError(f"Device Widevine non valido ({wvd}): {exc}") from exc


def build_pssh(pssh_values: list[str], kids: list[str]):
    from pywidevine.pssh import PSSH

    for value in pssh_values:
        try:
            return PSSH(value)
        except Exception:
            continue
    if kids:
        return PSSH.new(system_id=WIDEVINE_SYSTEM_ID, key_ids=kids)
    raise DrmError("nessun PSSH né KID nel manifest")


def content_keys(raw_keys: Any) -> list[tuple[str, str]]:
    """Keep CONTENT keys only, normalised for mp4decrypt."""
    pairs: list[tuple[str, str]] = []
    for key in raw_keys:
        kind = getattr(key, "type", None)
        # pywidevine stores the type as a string today, but keep this robust
        # if it becomes an enum in a future release.
        kind_name = str(getattr(kind, "name", kind)).upper()
        if kind_name != _CONTENT_KEY:
            continue
        kid = normalize_kid(str(key.kid))
        raw_key = key.key
        if isinstance(raw_key, (bytes, bytearray)):
            value = raw_key.hex()
        else:
            value = str(raw_key).lower()
        if not re.fullmatch(r"[0-9a-f]{32}", value):
            continue
        if all(existing != kid for existing, _ in pairs):
            pairs.append((kid, value))
    if not pairs:
        raise DrmError("il license server non ha restituito chiavi CONTENT")
    return pairs


def request_keys(
    session: UdemySession,
    token: str,
    pssh: list[str],
    kids: list[str],
    wvd: Path,
    *,
    base_url: str = "https://www.udemy.com",
) -> list[tuple[str, str]]:
    from pywidevine.cdm import Cdm

    device = _load_device(wvd)
    cdm = Cdm.from_device(device)
    session_id = cdm.open()
    try:
        challenge = cdm.get_license_challenge(
            session_id, build_pssh(pssh, kids), license_type="STREAMING", privacy_mode=True
        )
        try:
            response = session.post(
                license_url(token, base_url),
                data=challenge,
                headers={"Content-Type": "application/octet-stream"},
                timeout=LICENSE_TIMEOUT,
            )
        except (AuthError, ApiError) as exc:
            # UdemySession raises before we can inspect the HTTP status.
            raise DrmError(f"licenza rifiutata: {exc}") from exc
        if response.status_code >= 400:
            status = response.status_code
            hint = (
                "token licenza scaduto o non valido"
                if status in (400, 401, 403)
                else "license server non disponibile"
            )
            raise DrmError(f"licenza rifiutata (HTTP {status}): {hint}")
        try:
            cdm.parse_license(session_id, response.content)
        except Exception as exc:
            raise DrmError(f"licenza illeggibile (WVD revocato?): {exc}") from exc
        return content_keys(cdm.get_keys(session_id))
    finally:
        with contextlib.suppress(Exception):
            cdm.close(session_id)


# ------------------------------------------------------------- utilities


def mp4decrypt_binary() -> str:
    local = mp4decrypt_path()
    if local.is_file() and os.access(local, os.X_OK):
        return str(local)
    from shutil import which

    found = which("mp4decrypt")
    if found:
        return found
    raise DrmError(
        "mp4decrypt non trovato: esegui `udl drm-setup` o installa Bento4 nel PATH"
    )


def _ffmpeg() -> str:
    from shutil import which

    found = which("ffmpeg")
    if not found:
        raise DrmError("ffmpeg non trovato nel PATH")
    return found


def ytdlp_format(track: MpdTrack) -> str:
    """yt-dlp sanitises DASH ids (`video/avc1/1` -> `video_avc1_1`)."""
    if not track.representation_id:
        return "best"
    identifier = re.sub(r"[^0-9A-Za-z._-]+", "_", track.representation_id).strip("_")
    return identifier or "best"


def build_dash_command(
    mpd_url: str,
    track: MpdTrack,
    dest: Path,
    options: DrmOptions,
    *,
    local_mpd: Path | None = None,
) -> list[str]:
    from .video import cookie_args

    cmd = [
        sys.executable,
        "-m",
        "yt_dlp",
        "--no-color",
        "--newline",
        "--no-warnings",
        "--allow-unplayable-formats",
        "--fixup",
        "never",
        "--no-part",
        "--no-playlist",
        "--no-overwrites" if not options.overwrite else "--force-overwrites",
        "--retries",
        str(options.retries),
        "--socket-timeout",
        "30",
        "--concurrent-fragments",
        str(max(1, options.fragments)),
        "--add-header",
        "Origin: https://www.udemy.com",
        "--referer",
        options.referer,
        "-f",
        ytdlp_format(track),
        "-o",
        str(dest).replace("%", "%%"),
        *cookie_args(options.auth),
    ]
    if options.impersonate and options.impersonate.lower() not in {"none", "no", "off"}:
        cmd.extend(["--impersonate", options.impersonate])
    if local_mpd is not None:
        cmd.append("--enable-file-urls")
        cmd.append(local_mpd.resolve().as_uri())
    else:
        cmd.append(mpd_url)
    return cmd


def build_decrypt_command(
    binary: str, keys: list[tuple[str, str]], source: Path, dest: Path
) -> list[str]:
    """`mp4decrypt --key KID:KEY ...` with every key the license returned."""
    cmd = [binary]
    for kid, key in keys:
        # mp4decrypt wants 32 hex chars, not the canonical UUID form.
        cmd.extend(["--key", f"{kid.replace('-', '').lower()}:{key.lower()}"])
    cmd.extend([str(source), str(dest)])
    return cmd


def build_mux_command(ffmpeg: str, video: Path, audio: Path | None, dest: Path) -> list[str]:
    cmd = [ffmpeg, "-y", "-loglevel", "error", "-i", str(video)]
    if audio is not None:
        cmd.extend(["-i", str(audio)])
    cmd.extend(["-c", "copy", "-map", "0:v:0"])
    if audio is not None:
        cmd.extend(["-map", "1:a:0"])
    cmd.extend(["-movflags", "+faststart", str(dest)])
    return cmd


def _run(cmd: list[str], label: str, *, timeout: int = 600) -> subprocess.CompletedProcess:
    try:
        completed = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise DrmError(f"{label}: timeout") from exc
    except OSError as exc:
        raise DrmError(f"{label}: {exc}") from exc
    if completed.returncode != 0:
        tail = (completed.stderr or completed.stdout or "").strip().splitlines()[-1:] or ["errore"]
        raise DrmError(f"{label} fallito: {tail[0]}")
    return completed


# ------------------------------------------------------------------ main


def load_mpd(session: UdemySession, url: str) -> str:
    response = session.get(url, headers={"Accept": "*/*"}, timeout=LICENSE_TIMEOUT)
    text = response.text
    if "<MPD" not in text[:2000]:
        raise DrmError(f"risposta non MPD per {url}")
    return text


def _absolutize(mpd: str, base_url: str) -> str:
    """Rewrite relative BaseURLs to absolute URLs so a local manifest still works."""
    from urllib.parse import urljoin

    def replace(match: re.Match[str]) -> str:
        return f"{match.group(1)}{urljoin(base_url, match.group(2).strip())}{match.group(3)}"

    mpd = re.sub(r"(<BaseURL[^>]*>)([^<]*)(</BaseURL>)", replace, mpd)

    # Absolutize every relative segment template (BaseURLs may not exist).
    for attribute in ("initialization", "media"):
        mpd = re.sub(
            rf'({attribute}=")(?!https?://|\$BaseURL\$)([^"]+)(")',
            lambda match: f"{match.group(1)}{urljoin(base_url, match.group(2))}{match.group(3)}",
            mpd,
        )
    return mpd


def fetch_license_token(api: UdemyAPI, asset: Asset) -> str:
    """Always refresh from the asset detail: tokens expire (~1 day)."""
    if asset.id:
        try:
            payload = api.asset(asset.id)
        except Exception:
            payload = {}
        token = payload.get("media_license_token")
        if isinstance(token, str) and token:
            return token
    if asset.media_license_token:
        return asset.media_license_token
    raise DrmError("nessun media_license_token disponibile per l'asset")


def decrypt_lecture(
    lecture: Lecture,
    course_dir: Path,
    api: UdemyAPI,
    session: UdemySession,
    options: DrmOptions,
    *,
    on_progress: Callable[[float], None] | None = None,
) -> DrmResult:
    asset = lecture.asset
    if asset is None:
        return DrmResult("failed", "asset video mancante")
    final = lecture.video_path(course_dir)
    existing = find_existing_video(final)
    if existing and not options.overwrite:
        return DrmResult("skipped", "già presente", existing)

    wvd = Path(options.wvd).expanduser() if options.wvd else default_wvd()
    mpd_url = asset.dash_url()
    if not mpd_url:
        return DrmResult("failed", "asset DRM senza manifest DASH")

    mp4decrypt = mp4decrypt_binary()
    ffmpeg = _ffmpeg()

    final.parent.mkdir(parents=True, exist_ok=True)
    temp_root = final.parent if options.keep_temp else Path(
        tempfile.mkdtemp(prefix="udl-drm-", dir=final.parent)
    )
    part = final.with_name(final.name + ".part")
    try:
        mpd_text = load_mpd(session, mpd_url)
        with tempfile.TemporaryDirectory(prefix="udl-cdm-", dir=final.parent) as cdm_dir:
            info = parse_mpd(mpd_text)
            video = choose_video(info.video, options.quality)
            audio_track = choose_audio(info.audio)
            kids = info.kids + [kid for track in info.video + info.audio for kid in track.kids]
            token = fetch_license_token(api, asset)
            if on_progress:
                on_progress(5.0)

            # yt-dlp resolves relative BaseURLs against the manifest location.
            local_mpd = Path(cdm_dir) / f"manifest{Path(urlparse(mpd_url).path).suffix or '.mpd'}"
            local_mpd.write_text(_absolutize(mpd_text, mpd_url), encoding="utf-8")

            enc_video = temp_root / "enc-video.mp4"
            enc_audio = temp_root / "enc-audio.m4a"
            _run(
                build_dash_command(mpd_url, video, enc_video, options, local_mpd=local_mpd),
                "download video cifrato",
                timeout=3600,
            )
            if on_progress:
                on_progress(40.0)
            has_audio = False
            if audio_track is not None:
                try:
                    _run(
                        build_dash_command(mpd_url, audio_track, enc_audio, options, local_mpd=local_mpd),
                        "download audio cifrato",
                        timeout=3600,
                    )
                    has_audio = True
                except DrmError:
                    enc_audio.unlink(missing_ok=True)

            keys = request_keys(session, token, info.pssh, kids, wvd, base_url=session.base_url)
            if on_progress:
                on_progress(60.0)

            dec_video = temp_root / "dec-video.mp4"
            dec_audio = temp_root / "dec-audio.m4a"
            _run(build_decrypt_command(mp4decrypt, keys, enc_video, dec_video), "decifratura video")
            if has_audio and audio_track is not None:
                _run(build_decrypt_command(mp4decrypt, keys, enc_audio, dec_audio), "decifratura audio")
            if on_progress:
                on_progress(80.0)

        mux_part = part.with_suffix(".part.mp4")
        _run(build_mux_command(ffmpeg, dec_video, dec_audio if has_audio else None, mux_part), "mux")
        if not mux_part.exists() or mux_part.stat().st_size == 0:
            raise DrmError("mux senza output")
        mux_part.replace(final)
        if on_progress:
            on_progress(100.0)
        return DrmResult("decrypted", "video decifrato", final)
    except (DrmError, AuthError, ApiError, requests.RequestException, OSError, ValueError) as exc:
        return DrmResult("failed", str(exc))
    finally:
        for leftover in final.parent.glob(final.name + ".part*"):
            leftover.unlink(missing_ok=True)
        if not options.keep_temp:
            import shutil

            shutil.rmtree(temp_root, ignore_errors=True)


def available_wvd() -> Path | None:
    path = default_wvd()
    return path if path.exists() else None


def url_of(urls: Any) -> list[str]:
    return iter_urls(urls)
