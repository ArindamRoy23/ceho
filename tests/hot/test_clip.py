"""Clip recorded PCM into a playable WAV span."""

from __future__ import annotations

import pytest

from ceho.hot.clip import clip_wav


def test_clip_wav_returns_the_requested_span() -> None:
    pcm = bytes(range(32))
    wav = clip_wav(pcm, sample_rate_hz=8, channel_count=1, start_ms=500, end_ms=1500)

    assert wav[:4] == b"RIFF"
    assert wav[8:12] == b"WAVE"
    assert wav[44:] == pcm[8:24]


def test_clip_outside_the_recording_is_rejected() -> None:
    with pytest.raises(ValueError, match="outside"):
        clip_wav(b"\x00\x00" * 8, sample_rate_hz=8, channel_count=1, start_ms=0, end_ms=5000)
