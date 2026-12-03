"""yt-dlp integration for video lectures."""

from __future__ import annotations

import contextlib
import re
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

from .api import UdemyAPI
from .auth import AuthOptions, UdemySession
from .drm import DrmOptions, decrypt_lecture
from .errors import AuthError
from .manifest import Lecture
from .paths import default_wvd
from .utils import find_existing_video, hardlink_or_copy
from .video_index import VideoIndex

_PERCENT_RE = re.compile(r"(\d{1,3}(?:\.\d+)?)%")


@dataclass
class VideoOptions:
    auth: AuthOptions
    quality: str = "1080"
    subs: str = "all"
    overwrite: bool = False
    impersonate: str | None = "chrome"
    fragments: int = 8
    retries: int = 5
    referer: str = "https://www.udemy.com/"
    drm: bool = True
    wvd: Path | None = None
    keep_temp: bool = False
    dedupe: str = "hardlink"  # hardlink | report | off


@dataclass
class VideoResult:
    status: str  # downloaded | skipped | drm | decrypted | duplicate | failed
    message: str = ""
    path: Path | None = None
    output: str = ""
    canonical: Path | None = None
    reason: str | None = None


def format_selector(quality: str | None) -> str:
    value = (quality or "best").lower()
    if value in {"best", "max", "0"}:
        return "bv*+ba/b"
    if not value.isdigit():
        return "bv*+ba/b"
    height = int(value)
    return (
        f"bv*[height<={height}]+ba/b[height<={height}]/b[height<={height}]/b"
    )


def cookie_args(auth: AuthOptions) -> list[str]:
    if auth.cookies_file:
        return ["--cookies", str(Path(auth.cookies_file).expanduser())]
    if auth.browser and auth.browser.lower() not in {"none", "no"}:
        spec = auth.browser
        if auth.profile:
            spec = f"{spec}:{auth.profile}"
        return ["--cookies-from-browser", spec]
    raise AuthError("Nessuna autenticazione disponibile per yt-dlp")


def build_command(
    lecture: Lecture,
    output_stem: Path,
    options: VideoOptions,
    *,
    impersonate: str | None = None,
) -> list[str]:
    """Build the yt-dlp command for one lecture."""
    referer = options.referer
    template = str(output_stem).replace("%", "%%") + ".%(ext)s"
    cmd = [
        sys.executable,
        "-m",
        "yt_dlp",
        "--no-color",
        "--newline",
        "--no-warnings",
        "--no-playlist",
        "--no-overwrites" if not options.overwrite else "--force-overwrites",
        "--retries",
        str(options.retries),
        "--fragment-retries",
        str(options.retries),
        "--socket-timeout",
        "30",
        "--concurrent-fragments",
        str(max(1, options.fragments)),
        "--add-header",
        "Origin: https://www.udemy.com",
        "--referer",
        referer,
        "-f",
        format_selector(options.quality),
        "--merge-output-format",
        "mp4",
        "--remux-video",
        "mp4",
        "-o",
        template,
        "--progress",
        "--progress-template",
        "download:UDL_PROGRESS %(progress._percent_str)s %(progress._speed_str)s",
        "--print",
        "after_move:UDL_FILE %(filepath)s",
    ]
    if options.subs and options.subs.lower() not in {"none", "no", "off"}:
        cmd.extend(
            [
                "--write-subs",
                "--write-auto-subs",
                "--sub-langs",
                options.subs,
                "--convert-subs",
                "srt",
            ]
        )
    cmd.extend(cookie_args(options.auth))

    target = impersonate if impersonate is not None else options.impersonate
    if target and target.lower() not in {"none", "no", "off"}:
        cmd.extend(["--impersonate", target])

    cmd.append(lecture.lecture_url(referer.rstrip("/")))
    return cmd


def run_command(
    cmd: list[str],
    *,
    on_progress: Callable[[float], None] | None = None,
) -> tuple[int, str]:
    """Run a command streaming output, returning (exit code, combined output)."""
    process = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
        errors="replace",
    )
    lines: list[str] = []
    assert process.stdout is not None
    for raw_line in process.stdout:
        line = raw_line.rstrip("\n")
        lines.append(line)
        if on_progress and "UDL_PROGRESS" in line:
            match = _PERCENT_RE.search(line)
            if match:
                with contextlib.suppress(ValueError):
                    on_progress(min(100.0, float(match.group(1))))
    return process.wait(), "\n".join(lines)


def _finalize_result(
    result: VideoResult,
    lecture: Lecture,
    options: VideoOptions,
    index: VideoIndex | None,
) -> VideoResult:
    if (
        index is None
        or options.dedupe == "off"
        or result.path is None
        or not result.path.exists()
        or result.status not in {"downloaded", "decrypted", "skipped"}
    ):
        return result

    outcome = index.record(
        result.path,
        lecture_id=lecture.id,
        video_key=lecture.video_key,
        quality=options.quality,
        link=options.dedupe == "hardlink",
    )
    if outcome.duplicate_of is not None and outcome.duplicate_of.resolve() != result.path.resolve():
        return replace(
            result,
            status="duplicate",
            canonical=outcome.duplicate_of,
            message=f"stesso video di {outcome.duplicate_of.name}",
            reason="sha256",
        )
    return result


def _unlink_hardlinked(path: Path | None) -> None:
    """Drop one hardlinked name before overwriting.

    yt-dlp may write through the existing path. If that path shares an inode
    with another lecture, rewriting it would corrupt every linked copy.
    """
    if path is None:
        return
    try:
        if path.stat().st_nlink > 1:
            path.unlink()
    except OSError:
        pass


def download_lecture(
    lecture: Lecture,
    course_dir: Path,
    options: VideoOptions,
    *,
    on_progress: Callable[[float], None] | None = None,
    api: UdemyAPI | None = None,
    session: UdemySession | None = None,
    index: VideoIndex | None = None,
) -> VideoResult:
    expected = lecture.video_path(course_dir)
    existing = find_existing_video(expected)
    if existing and options.overwrite:
        _unlink_hardlinked(existing)
    if existing and not options.overwrite:
        return _finalize_result(
            VideoResult(status="skipped", path=existing, message="già presente"),
            lecture,
            options,
            index,
        )

    if index is not None and not options.overwrite and options.dedupe != "off":
        prior = index.find_by_lecture(lecture.id)
        if (
            prior is not None
            and prior.path.resolve() != expected.resolve()
            and prior.quality in {None, options.quality}
        ):
            return VideoResult(
                status="skipped",
                path=prior.path,
                message="già presente con nome precedente",
            )
        if options.dedupe == "hardlink" and lecture.video_key:
            prior = index.find_by_key(lecture.video_key, options.quality)
            if prior is not None and prior.path.resolve() != expected.resolve():
                if hardlink_or_copy(prior.path, expected):
                    index.record(
                        expected,
                        lecture_id=lecture.id,
                        video_key=lecture.video_key,
                        quality=options.quality,
                        link=False,
                    )
                    path = expected
                else:
                    path = prior.path
                return VideoResult(
                    status="duplicate",
                    message=f"stesso video di {prior.path.name}",
                    path=path,
                    canonical=prior.path,
                    reason="video_key",
                )

    if lecture.is_drm:
        if not options.drm:
            return VideoResult(
                status="drm",
                message="video protetto da DRM (saltato: --no-drm)",
            )
        wvd = Path(options.wvd).expanduser() if options.wvd else default_wvd()
        if not wvd.exists():
            return VideoResult(
                status="drm",
                message=f"video DRM saltato: CDM Widevine assente ({wvd}); esegui `udl drm-setup`",
            )
        if session is not None:
            drm_api = api or UdemyAPI(session)
            drm_result = decrypt_lecture(
                lecture,
                course_dir,
                drm_api,
                session,
                DrmOptions(
                    auth=options.auth,
                    quality=options.quality,
                    wvd=wvd,
                    keep_temp=options.keep_temp,
                    overwrite=options.overwrite,
                    fragments=options.fragments,
                    retries=options.retries,
                    impersonate=options.impersonate,
                    referer=options.referer,
                ),
                on_progress=on_progress,
            )
            return _finalize_result(
                VideoResult(
                    status=drm_result.status,
                    message=drm_result.message,
                    path=drm_result.path,
                ),
                lecture,
                options,
                index,
            )
        if options.drm:
            return VideoResult(status="failed", message="sessione API mancante per il DRM")

    cmd = build_command(lecture, expected.with_suffix(""), options)
    returncode, output = run_command(cmd, on_progress=on_progress)

    lowered = output.lower()
    if returncode != 0 and options.impersonate and any(
        marker in lowered
        for marker in ("impersonate", "curl_cffi", "curl-cffi", "impersonation")
    ):
        # Old yt-dlp / missing curl_cffi: retry without impersonation.
        retry_cmd = build_command(
            lecture, expected.with_suffix(""), replace(options, impersonate=None), impersonate="none"
        )
        returncode, output = run_command(retry_cmd, on_progress=on_progress)
        lowered = output.lower()

    if returncode == 0:
        found = find_existing_video(expected)
        if found is None:
            for line in output.splitlines():
                if line.startswith("UDL_FILE "):
                    candidate = Path(line.removeprefix("UDL_FILE ").strip())
                    if candidate.exists():
                        found = candidate
                        break
        if found is None:
            return VideoResult(
                status="failed",
                message="yt-dlp è terminato senza produrre un file video",
                output=output,
            )
        return _finalize_result(
            VideoResult(status="downloaded", path=found, output=output),
            lecture,
            options,
            index,
        )

    if "drm protected" in lowered or "drm-protected" in lowered:
        return VideoResult(
            status="drm",
            message="video protetto da DRM (saltato)",
            output=output,
        )

    error_lines = [line for line in output.splitlines() if line.startswith("ERROR:")]
    message = error_lines[-1] if error_lines else f"yt-dlp exit code {returncode}"
    if "403" in message:
        message += " — cookie scaduti o Cloudflare; riprova dal browser"
    return VideoResult(status="failed", message=message, output=output)


def ytdlp_version() -> str | None:
    try:
        result = subprocess.run(
            [sys.executable, "-m", "yt_dlp", "--version"],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        return result.stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def impersonate_targets() -> list[str]:
    try:
        result = subprocess.run(
            [sys.executable, "-m", "yt_dlp", "--list-impersonate-targets"],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    targets: list[str] = []
    for line in result.stdout.splitlines():
        cols = line.split()
        if (
            len(cols) >= 3
            and cols[2].lower() in {"curl_cffi", "curl-cffi"}
            and "(unavailable)" not in line
        ):
            targets.append(cols[0])
    return targets
