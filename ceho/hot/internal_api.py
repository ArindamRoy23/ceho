"""Internal routes for identity, project names, speaker names, and clips.

These routes verify the same control credential as the rest of the hot
server. They do not accept a tenant, user, or membership from the caller.
"""

from __future__ import annotations

from typing import Annotated, Protocol

from fastapi import FastAPI, HTTPException, Path, Query, Request
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.engine import Engine

from ceho.hot.auth import AuthenticationError, ControlPrincipal, read_control_credential
from ceho.hot.clip import clip_wav
from ceho.hot.media import s3_object_storage
from ceho.logging import get_logger
from ceho.models import (
    GENERIC_TENANT_ID,
    Channel,
    MediaObject,
    Session,
    SessionSpeaker,
    Speaker,
    User,
)

logger = get_logger(__name__)

_NOT_FOUND = "not found"


class ObjectReader(Protocol):
    """Read one stored media object by its server-owned URI."""

    def read_object(self, storage_uri: str) -> bytes:
        """Return the object bytes."""


def register_internal_routes(app: FastAPI) -> None:
    """Attach the presentation, catalog, speaker, and clip routes."""

    @app.get("/internal/presentation")
    def presentation(request: Request) -> dict[str, object]:
        principal = _principal(request)
        memberships = {
            project_id: True for project_id, _name in _projects(request, principal.tenant_id)
        }
        logger.debug(
            "presentation issued",
            user_id=principal.user_id,
            tenant_id=principal.tenant_id,
            project_count=len(memberships),
        )
        return {
            "user_id": principal.user_id,
            "tenant_id": principal.tenant_id,
            "removed": False,
            "project_memberships": memberships,
        }

    @app.get("/internal/projects")
    def projects(request: Request) -> dict[str, object]:
        principal = _principal(request)
        rows = [
            {"project_id": project_id, "name": name}
            for project_id, name in _projects(request, principal.tenant_id)
        ]
        logger.debug("projects listed", tenant_id=principal.tenant_id, project_count=len(rows))
        return {"projects": rows}

    @app.get("/internal/projects/{project_id}/speakers")
    def speakers(
        request: Request,
        project_id: Annotated[str, Path(min_length=1)],
    ) -> dict[str, object]:
        principal = _principal(request)
        allowed = {item[0] for item in _projects(request, principal.tenant_id)}
        if project_id not in allowed:
            raise HTTPException(status_code=404, detail=_NOT_FOUND)
        names = _speaker_names(request, principal.tenant_id, project_id)
        logger.debug(
            "speaker names listed",
            tenant_id=principal.tenant_id,
            project_id=project_id,
            speaker_count=len(names),
        )
        return {"speaker_names": names}

    @app.get("/internal/sessions/{session_id}/media/{media_object_id}")
    def media_clip(
        request: Request,
        session_id: Annotated[int, Path(gt=0)],
        media_object_id: Annotated[int, Path(gt=0)],
        start_ms: Annotated[int, Query(ge=0)],
        end_ms: Annotated[int, Query(ge=0)],
    ) -> Response:
        principal = _principal(request)
        clip = _clip(request, principal.tenant_id, session_id, media_object_id, start_ms, end_ms)
        logger.info(
            "audio clip served",
            tenant_id=principal.tenant_id,
            session_id=session_id,
            media_object_id=media_object_id,
            byte_count=len(clip),
        )
        return Response(clip, media_type="audio/wav")


def _principal(request: Request) -> ControlPrincipal:
    header = request.headers.get("Authorization", "")
    scheme, _, token = header.partition(" ")
    if scheme != "Bearer" or not token.strip():
        raise HTTPException(status_code=401, detail="control credential is missing")
    try:
        principal = read_control_credential(
            token.strip(),
            request.app.state.settings.control_secret,
            now=request.app.state.now(),
        )
    except AuthenticationError as error:
        raise HTTPException(status_code=401, detail=str(error)) from None
    users = User.__table__
    with _engine(request).connect() as connection:
        account = connection.execute(
            select(users.c.user_id).where(
                users.c.tenant_id == principal.tenant_id,
                users.c.user_id == principal.user_id,
            )
        ).scalar_one_or_none()
    if account is None:
        raise HTTPException(status_code=401, detail="control credential is invalid")
    return principal


def _engine(request: Request) -> Engine:
    engine = request.app.state.engine
    if engine is None:
        raise HTTPException(status_code=503, detail="identity service unavailable")
    return engine


def _projects(request: Request, tenant_id: int) -> list[tuple[str, str]]:
    channels = Channel.__table__
    with _engine(request).connect() as connection:
        rows = connection.execute(
            select(channels.c.channel_id, channels.c.channel_name)
            .where(
                (channels.c.tenant_id == tenant_id) | (channels.c.tenant_id == GENERIC_TENANT_ID)
            )
            .order_by(channels.c.channel_id)
        ).all()
    return [(str(row.channel_id), str(row.channel_name)) for row in rows]


def _speaker_names(request: Request, tenant_id: int, project_id: str) -> dict[str, str]:
    try:
        channel_id = int(project_id)
    except ValueError:
        return {}
    sessions = Session.__table__
    session_speakers = SessionSpeaker.__table__
    speakers = Speaker.__table__
    users = User.__table__
    statement = (
        select(session_speakers.c.session_speaker_id, users.c.display_name)
        .select_from(
            session_speakers.join(
                sessions,
                (sessions.c.tenant_id == session_speakers.c.tenant_id)
                & (sessions.c.session_id == session_speakers.c.session_id),
            )
            .join(
                speakers,
                (speakers.c.tenant_id == session_speakers.c.tenant_id)
                & (speakers.c.speaker_id == session_speakers.c.speaker_id),
            )
            .join(
                users,
                (users.c.tenant_id == speakers.c.tenant_id)
                & (users.c.user_id == speakers.c.user_id),
            )
        )
        .where(
            sessions.c.tenant_id == tenant_id,
            sessions.c.channel_id == channel_id,
            users.c.display_name.is_not(None),
        )
    )
    with _engine(request).connect() as connection:
        rows = connection.execute(statement).all()
    names: dict[str, str] = {}
    for row in rows:
        name = row.display_name
        if isinstance(name, str) and name.strip():
            names[str(row.session_speaker_id)] = name
    return names


def _clip(
    request: Request,
    tenant_id: int,
    session_id: int,
    media_object_id: int,
    start_ms: int,
    end_ms: int,
) -> bytes:
    media = MediaObject.__table__
    sessions = Session.__table__
    with _engine(request).connect() as connection:
        session = connection.execute(
            select(sessions.c.session_id).where(
                sessions.c.tenant_id == tenant_id,
                sessions.c.session_id == session_id,
            )
        ).one_or_none()
        row = connection.execute(
            select(
                media.c.storage_uri,
                media.c.sample_rate_hz,
                media.c.channel_count,
                media.c.write_status,
                media.c.retention_status,
            ).where(
                media.c.tenant_id == tenant_id,
                media.c.session_id == session_id,
                media.c.media_object_id == media_object_id,
            )
        ).one_or_none()
    if session is None or row is None:
        raise HTTPException(status_code=404, detail=_NOT_FOUND)
    if row.write_status != "complete" or row.retention_status != "active":
        raise HTTPException(status_code=404, detail=_NOT_FOUND)
    if row.sample_rate_hz is None or row.channel_count is None:
        raise HTTPException(status_code=404, detail=_NOT_FOUND)
    try:
        pcm = _reader(request).read_object(str(row.storage_uri))
        return clip_wav(
            pcm,
            sample_rate_hz=int(row.sample_rate_hz),
            channel_count=int(row.channel_count),
            start_ms=start_ms,
            end_ms=end_ms,
        )
    except HTTPException:
        raise
    except Exception:
        logger.exception(
            "audio clip failed",
            tenant_id=tenant_id,
            session_id=session_id,
            media_object_id=media_object_id,
        )
        raise HTTPException(status_code=404, detail=_NOT_FOUND) from None


def _reader(request: Request) -> ObjectReader:
    storage = request.app.state.object_storage
    if storage is None:
        storage = s3_object_storage(request.app.state.settings)
        request.app.state.object_storage = storage
    reader = storage
    if not hasattr(reader, "read_object"):
        raise HTTPException(status_code=503, detail="audio unavailable")
    return reader
