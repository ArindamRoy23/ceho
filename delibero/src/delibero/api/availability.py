"""Verify cited recordings without hiding readable transcript support."""

from __future__ import annotations

from delibero.api.citations import media_for_turn, transcript_turns
from delibero.api.types import IdentityPort
from delibero.api.upstream import UpstreamUnavailable
from delibero.logging import get_logger
from delibero.utils.qdrant.store import QdrantTransport

logger = get_logger(__name__)


def mark_audio_availability(
    citations: list[dict[str, object]],
    qdrant: QdrantTransport,
    identity: IdentityPort,
    *,
    token: str,
    tenant_id: str,
    project_id: str,
) -> None:
    """Check each cited clip against the media authority for this request."""
    checked: dict[tuple[str, str], bool] = {}
    for citation in citations:
        turns = citation.get("turns")
        if not isinstance(turns, list):
            continue
        for turn in turns:
            if not isinstance(turn, dict) or not turn.get("audio_available"):
                continue
            session_id, turn_id = str(turn["session_id"]), str(turn["turn_id"])
            key = (session_id, turn_id)
            if key not in checked:
                support = transcript_turns(
                    qdrant,
                    tenant_id=tenant_id,
                    project_id=project_id,
                    session_id=session_id,
                    turn_id=turn_id,
                )
                media = media_for_turn(citations, support, session_id=session_id, turn_id=turn_id)
                checked[key] = _available(identity, token, tenant_id, session_id, media)
            turn["audio_available"] = checked[key]


def _available(
    identity: IdentityPort,
    token: str,
    tenant_id: str,
    session_id: str,
    media: tuple[str, int, int] | None,
) -> bool:
    if media is None:
        return False
    media_id, start_ms, end_ms = media
    try:
        clip = identity.read_audio(token, tenant_id, session_id, media_id, start_ms, end_ms)
    except UpstreamUnavailable:
        logger.warning("audio availability unavailable", session_id=session_id)
        return False
    return clip is not None and bool(clip[0]) and clip[1].startswith("audio/")
