"""`udl drm-setup`: fetch a Widevine L3 device and mp4decrypt."""

from __future__ import annotations

import platform
import stat
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path

import requests

from .drm import BENTO4_ARCHIVES, BENTO4_BASE, BENTO4_VERSION, PUBLIC_WVD_URL
from .errors import DrmError
from .paths import bin_dir, config_dir, default_wvd, ensure_private, mp4decrypt_path

TIMEOUT = 120


@dataclass
class SetupResult:
    kind: str
    status: str
    path: Path | None = None
    message: str = ""


def _download(url: str) -> bytes:
    try:
        response = requests.get(url, timeout=TIMEOUT)
    except requests.RequestException as exc:
        raise DrmError(f"download fallito da {url}: {exc}") from exc
    if response.status_code >= 400:
        raise DrmError(f"download fallito da {url}: HTTP {response.status_code}")
    return response.content


def validate_wvd(path: Path) -> None:
    try:
        from pywidevine.device import Device
    except ImportError as exc:
        raise DrmError("pywidevine non installato: esegui `uv sync`") from exc

    try:
        device = Device.load(path)
    except Exception as exc:
        raise DrmError(f"WVD non valido: {exc}") from exc
    security = str(getattr(device, "security_level", "?"))
    if security and security not in {"L3", "3", "LEVEL_3"}:
        raise DrmError(f"WVD con security level {security}: serve un device L3")


def install_wvd(url: str | None = None, *, force: bool = False) -> SetupResult:
    dest = default_wvd()
    if dest.exists() and not force:
        validate_wvd(dest)
        return SetupResult("wvd", "skipped", dest, "già presente")
    payload = _download(url or PUBLIC_WVD_URL)
    if len(payload) < 500:
        raise DrmError("file WVD troppo piccolo, probabile errore remoto")
    dest.parent.mkdir(parents=True, exist_ok=True)
    temp = dest.with_name(dest.name + ".part")
    temp.write_bytes(payload)
    try:
        validate_wvd(temp)
    except DrmError:
        temp.unlink(missing_ok=True)
        raise
    temp.replace(dest)
    ensure_private(dest)
    return SetupResult("wvd", "ok", dest, "device L3 installato")


def _archive_name() -> str:
    key = (platform.system().lower(), platform.machine().lower())
    archive = BENTO4_ARCHIVES.get(key)
    if not archive:
        raise DrmError(
            f"Bento4 non distribuito per {key[0]}/{key[1]}: metti mp4decrypt nel PATH"
        )
    return archive


def install_mp4decrypt(*, force: bool = False) -> SetupResult:
    from shutil import which

    dest = mp4decrypt_path()
    if dest.exists() and not force and dest.stat().st_size:
        return SetupResult("mp4decrypt", "skipped", dest, "già presente")
    found = which("mp4decrypt")
    if found and not force and not dest.exists():
        return SetupResult("mp4decrypt", "skipped", Path(found), "trovato nel PATH")

    url = BENTO4_BASE + _archive_name()
    payload = _download(url)
    with tempfile.TemporaryDirectory() as tmp:
        archive = Path(tmp) / "bento4.zip"
        archive.write_bytes(payload)
        try:
            with zipfile.ZipFile(archive) as bundle:
                member = next(
                    (
                        name
                        for name in bundle.namelist()
                        if name.replace("\\", "/").endswith("/bin/mp4decrypt")
                        or name.replace("\\", "/").endswith("/bin/mp4decrypt.exe")
                    ),
                    None,
                )
                if member is None:
                    raise DrmError("mp4decrypt assente nell'archivio Bento4")
                data = bundle.read(member)
        except zipfile.BadZipFile as exc:
            raise DrmError(f"archivio Bento4 corrotto: {exc}") from exc

    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)
    dest.chmod(dest.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return SetupResult("mp4decrypt", "ok", dest, f"Bento4 {BENTO4_VERSION}")


def setup(url: str | None = None, *, force: bool = False) -> list[SetupResult]:
    results: list[SetupResult] = []
    for step in (lambda: install_wvd(url, force=force), lambda: install_mp4decrypt(force=force)):
        try:
            results.append(step())
        except DrmError as exc:
            results.append(SetupResult("?", "failed", None, str(exc)))
    return results


def paths() -> tuple[Path, Path]:
    return config_dir(), bin_dir()
