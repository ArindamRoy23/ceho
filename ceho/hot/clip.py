"""Clip recorded PCM into a WAV span the browser can play."""

from __future__ import annotations

import struct

_SAMPLE_WIDTH = 2


def clip_wav(
    pcm: bytes,
    *,
    sample_rate_hz: int,
    channel_count: int,
    start_ms: int,
    end_ms: int,
) -> bytes:
    """Return a WAV file for ``[start_ms, end_ms)`` of little-endian PCM."""
    if sample_rate_hz < 1 or channel_count < 1:
        raise ValueError("audio format is invalid")
    if start_ms < 0 or end_ms < start_ms:
        raise ValueError("media interval is outside the recording")
    frame_bytes = channel_count * _SAMPLE_WIDTH
    start_byte = (start_ms * sample_rate_hz // 1000) * frame_bytes
    end_byte = (end_ms * sample_rate_hz // 1000) * frame_bytes
    if end_byte > len(pcm) or start_byte > len(pcm):
        raise ValueError("media interval is outside the recording")
    clip = pcm[start_byte:end_byte]
    return _wav_header(len(clip), sample_rate_hz, channel_count) + clip


def _wav_header(data_bytes: int, sample_rate_hz: int, channel_count: int) -> bytes:
    byte_rate = sample_rate_hz * channel_count * _SAMPLE_WIDTH
    block_align = channel_count * _SAMPLE_WIDTH
    return b"".join(
        [
            b"RIFF",
            struct.pack("<I", 36 + data_bytes),
            b"WAVE",
            b"fmt ",
            struct.pack(
                "<IHHIIHH",
                16,
                1,
                channel_count,
                sample_rate_hz,
                byte_rate,
                block_align,
                16,
            ),
            b"data",
            struct.pack("<I", data_bytes),
        ]
    )
