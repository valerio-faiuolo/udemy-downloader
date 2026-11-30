from __future__ import annotations

from pathlib import Path

import pytest

from udl import paths, setup_drm
from udl.drm import BENTO4_ARCHIVES
from udl.errors import DrmError


@pytest.mark.parametrize(
    ("system", "machine", "expected"),
    [
        ("Linux", "x86_64", "x86_64-unknown-linux.zip"),
        ("Darwin", "x86_64", "universal-apple-macosx.zip"),
        ("Darwin", "arm64", "universal-apple-macosx.zip"),
        ("Windows", "AMD64", "x86_64-microsoft-win32.zip"),
    ],
)
def test_archive_name_matches_bento4_releases(monkeypatch, system, machine, expected):
    monkeypatch.setattr(setup_drm.platform, "system", lambda: system)
    monkeypatch.setattr(setup_drm.platform, "machine", lambda: machine)

    assert setup_drm._archive_name() == expected
    assert expected in BENTO4_ARCHIVES.values()


def test_archive_name_rejects_unsupported_linux_arm(monkeypatch):
    monkeypatch.setattr(setup_drm.platform, "system", lambda: "Linux")
    monkeypatch.setattr(setup_drm.platform, "machine", lambda: "aarch64")

    with pytest.raises(DrmError, match="non distribuito"):
        setup_drm._archive_name()


def test_install_mp4decrypt_reports_system_binary(monkeypatch, tmp_path):
    local_dest = tmp_path / "missing" / "mp4decrypt"
    monkeypatch.setattr(setup_drm, "mp4decrypt_path", lambda: local_dest)
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/mp4decrypt")

    result = setup_drm.install_mp4decrypt()

    assert result.status == "skipped"
    assert result.path == Path("/usr/bin/mp4decrypt")
    assert "PATH" in result.message


def test_mp4decrypt_path_uses_exe_on_windows(monkeypatch, tmp_path):
    monkeypatch.setattr(paths.os, "name", "nt")
    monkeypatch.setattr(paths, "bin_dir", lambda: tmp_path)

    assert paths.mp4decrypt_path().name == "mp4decrypt.exe"
