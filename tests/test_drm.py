from __future__ import annotations

import uuid
from enum import Enum
from pathlib import Path
from types import SimpleNamespace

import pytest

from udl.drm import (
    build_decrypt_command,
    content_keys,
    normalize_kid,
    parse_mpd,
)
from udl.errors import DrmError

KID = uuid.UUID("e3126cb1-b5c3-4652-8e9e-21202146d4aa")
KEY = bytes.fromhex("00112233445566778899aabbccddeeff")


def test_content_keys_converts_bytes_and_uuid():
    key = SimpleNamespace(type="CONTENT", kid=KID, key=KEY)

    assert content_keys([key]) == [(str(KID), KEY.hex())]


def test_content_keys_accepts_enum_type_and_ignores_non_content():
    class KeyType(Enum):
        CONTENT = "CONTENT"

    content = SimpleNamespace(type=KeyType.CONTENT, kid=KID, key=KEY)
    signing = SimpleNamespace(type="SIGNING", kid=KID, key=KEY)

    assert content_keys([signing, content]) == [(str(KID), KEY.hex())]


def test_content_keys_requires_a_content_key():
    with pytest.raises(DrmError, match="CONTENT"):
        content_keys([SimpleNamespace(type="SIGNING", kid=KID, key=KEY)])


def test_build_decrypt_command_strips_uuid_hyphens():
    cmd = build_decrypt_command(
        "mp4decrypt",
        [(str(KID), KEY.hex().upper())],
        Path("encrypted.mp4"),
        Path("decrypted.mp4"),
    )

    key_arg = cmd[cmd.index("--key") + 1]
    assert key_arg == f"{KID.hex}:{KEY.hex()}"
    assert cmd[-2:] == ["encrypted.mp4", "decrypted.mp4"]


def test_normalize_kid_accepts_common_forms():
    assert normalize_kid(str(KID)) == str(KID)
    assert normalize_kid(f"urn:uuid:{KID}") == str(KID)
    assert normalize_kid(KID.hex.upper()) == str(KID)

    with pytest.raises(ValueError):
        normalize_kid("not-a-kid")


def test_parse_mpd_extracts_encrypted_tracks_and_pssh():
    mpd = f"""<?xml version="1.0" encoding="utf-8"?>
<MPD xmlns="urn:mpeg:dash:schema:mpd:2011"
     xmlns:cenc="urn:mpeg:cenc:2013"
     xmlns:widevine="urn:mpeg:dash:schema:mpd:2011">
  <Period>
    <AdaptationSet mimeType="video/mp4">
      <ContentProtection schemeIdUri="urn:uuid:edef8ba9-79d6-4ace-a3c8-27dcd51d21ed"
                         cenc:default_KID="{KID}">
        <widevine:pssh>AAAA</widevine:pssh>
      </ContentProtection>
      <Representation id="video-720" bandwidth="2000000" height="720" codecs="avc1.4d401f">
        <BaseURL>video/</BaseURL>
        <SegmentTemplate initialization="$RepresentationID$/init.mp4"
                          media="$RepresentationID$/segment-$Number$.m4s"/>
      </Representation>
    </AdaptationSet>
    <AdaptationSet mimeType="audio/mp4">
      <ContentProtection schemeIdUri="urn:uuid:edef8ba9-79d6-4ace-a3c8-27dcd51d21ed"
                         cenc:default_KID="{KID}">
        <widevine:pssh>BBBB</widevine:pssh>
      </ContentProtection>
      <Representation id="audio-en" bandwidth="128000" codecs="mp4a.40.2">
        <BaseURL>audio/</BaseURL>
        <SegmentTemplate initialization="$RepresentationID$/init.mp4"
                          media="$RepresentationID$/segment-$Number$.m4s"/>
      </Representation>
    </AdaptationSet>
  </Period>
</MPD>
"""

    info = parse_mpd(mpd)

    assert len(info.video) == 1
    assert len(info.audio) == 1
    assert info.video[0].height == 720
    assert info.video[0].init_url == "video/video-720/init.mp4"
    assert info.audio[0].mime_type == "audio/mp4"
    assert info.pssh == ["AAAA", "BBBB"]
    assert info.kids == [str(KID)]
