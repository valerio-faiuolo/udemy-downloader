"""XDG paths for configuration and third-party binaries."""

from __future__ import annotations

import contextlib
import os
from pathlib import Path

WVD_FILENAME = "device.wvd"
MP4DECRYPT_NAME = "mp4decrypt"


def _xdg(env_var: str, fallback: str) -> Path:
    root = os.environ.get(env_var)
    base = Path(root) if root else Path.home() / fallback
    return base / "udl"


def config_dir() -> Path:
    return _xdg("XDG_CONFIG_HOME", ".config")


def data_dir() -> Path:
    return _xdg("XDG_DATA_HOME", ".local/share")


def default_wvd() -> Path:
    override = os.environ.get("UDL_WVD")
    if override:
        return Path(override).expanduser()
    return config_dir() / WVD_FILENAME


def bin_dir() -> Path:
    override = os.environ.get("UDL_BIN_DIR")
    if override:
        return Path(override).expanduser()
    return data_dir() / "bin"


def mp4decrypt_path() -> Path:
    """Local mp4decrypt binary, if installed by `udl drm-setup`."""
    name = f"{MP4DECRYPT_NAME}.exe" if os.name == "nt" else MP4DECRYPT_NAME
    return bin_dir() / name


def ensure_private(path: Path) -> None:
    """Best-effort chmod 600 for files holding CDM secrets."""
    with contextlib.suppress(OSError):
        path.chmod(0o600)
