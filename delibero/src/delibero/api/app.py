"""FastAPI routes for the browser-facing Delibero Topics service."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime

from fastapi import FastAPI, Header, HTTPException, Path
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict
from sqlalchemy import Engine, text

from delibero.access import (
    AccessDenied,
    AuthorizedCaller,
    PresentedPrincipal,
    ResourceNotFound,
    require_project_access,
)
from delibero.api.availability import mark_audio_availability
from delibero.api.citations import (
    CitationStoreError,
    media_for_turn,
    resolve_memories,
    transcript_turns,
)
from delibero.api.types import IdentityPort, TurnCitation
from delibero.api.upstream import UpstreamUnavailable
from delibero.logging import get_logger
from delibero.topic.report.document import assert_chain, document_from_json
from delibero.topic.run.opening import open_report
from delibero.topic.store.queries import project_ids_for_tenant
from delibero.utils.qdrant.store import QdrantTransport

logger = get_logger(__name__)


class LoginBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str
    password: str


def create_app(
    *,
    engine: Engine,
    identity: IdentityPort,
    qdrant: QdrantTransport,
) -> FastAPI:
    """Build the API with database and upstream clients supplied by the edge."""
    app = FastAPI(title="Delibero Topics API", docs_url=None, redoc_url=None)

    @app.middleware("http")
    async def private_responses(request, call_next):
        response = await call_next(request)
        response.headers["Cache-Control"] = "private, no-store"
        response.headers["Vary"] = "Authorization"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.exception_handler(HTTPException)
    async def http_error(request, exc: HTTPException):
        _ = request
        detail = exc.detail if isinstance(exc.detail, str) else "not found"
        return JSONResponse({"detail": detail}, status_code=exc.status_code, headers=exc.headers)

    @app.post("/api/delibero/login")
    def login(body: LoginBody) -> Mapping[str, object]:
        try:
            result = identity.login(body.email, body.password)
        except UpstreamUnavailable:
            logger.exception("login upstream failed")
            raise HTTPException(status_code=503, detail="login is unavailable") from None
        if result is None:
            raise HTTPException(status_code=401, detail="login rejected")
        if not _valid_login(result):
            logger.error("login response invalid")
            raise HTTPException(status_code=503, detail="login is unavailable")
        logger.info("login succeeded", user_id=result["user_id"], tenant_id=result["tenant_id"])
        return result

    @app.get("/api/delibero/projects")
    def projects(authorization: str | None = Header(default=None)) -> dict[str, object]:
        _token, principal = _principal(identity, authorization)
        if principal.removed:
            raise HTTPException(status_code=404, detail="not found")
        try:
            named = identity.projects(_token, principal)
        except UpstreamUnavailable:
            logger.exception("project listing failed")
            raise HTTPException(status_code=503, detail="project listing unavailable") from None
        with engine.connect() as connection:
            known = set(project_ids_for_tenant(connection, principal.tenant_id))
        rows = [
            {"project_id": row.project_id, "name": row.name}
            for row in named
            if row.project_id in known and principal.project_memberships.get(row.project_id) is True
        ]
        logger.debug("projects listed", user_id=principal.hot_user_id, project_count=len(rows))
        return {"projects": rows}

    @app.get("/api/delibero/projects/{project_id}/topics")
    def topics(
        project_id: str = Path(min_length=1),
        authorization: str | None = Header(default=None),
    ) -> dict[str, object]:
        _token, principal = _principal(identity, authorization)
        caller = _authorize(principal, project_id, engine)
        with engine.connect() as connection:
            rows = connection.execute(
                text(
                    "SELECT id, subject, updated_at FROM delibero_topic.topic "
                    "WHERE project_id = :project_id ORDER BY updated_at DESC, id"
                ),
                {"project_id": caller.project_id},
            ).all()
        topics_body = [
            {
                "topic_id": str(row.id),
                "subject": str(row.subject),
                "updated_at": _stamp(row.updated_at),
            }
            for row in rows
        ]
        logger.debug("topics listed", project_id=caller.project_id, topic_count=len(topics_body))
        return {"topics": topics_body}

    @app.get("/api/delibero/projects/{project_id}/topics/{topic_id}")
    def report(
        project_id: str = Path(min_length=1),
        topic_id: str = Path(min_length=1),
        authorization: str | None = Header(default=None),
    ) -> dict[str, object]:
        _token, principal = _principal(identity, authorization)
        caller = _authorize(principal, project_id, engine)
        try:
            with engine.connect() as connection:
                opened = open_report(connection, caller, topic_id)
            names = identity.speaker_names(_token, principal, caller.project_id)
        except ResourceNotFound:
            raise HTTPException(status_code=404, detail="not found") from None
        except UpstreamUnavailable:
            logger.exception("speaker lookup failed", project_id=caller.project_id)
            raise HTTPException(status_code=503, detail="speaker lookup unavailable") from None
        return {**opened, "speaker_names": dict(names)}

    @app.get(
        "/api/delibero/projects/{project_id}/topics/{topic_id}/sentences/{sentence_id}/citations"
    )
    def citations(
        project_id: str = Path(min_length=1),
        topic_id: str = Path(min_length=1),
        sentence_id: str = Path(min_length=1),
        authorization: str | None = Header(default=None),
    ) -> dict[str, object]:
        token, principal = _principal(identity, authorization)
        caller = _authorize(principal, project_id, engine)
        memory_ids = _sentence_memory_ids(
            engine, caller.tenant_id, caller.project_id, topic_id, sentence_id
        )
        try:
            resolved = resolve_memories(
                qdrant, memory_ids, tenant_id=caller.tenant_id, project_id=caller.project_id
            )
            mark_audio_availability(
                resolved,
                qdrant,
                identity,
                token=token,
                tenant_id=caller.tenant_id,
                project_id=caller.project_id,
            )
        except CitationStoreError:
            logger.exception(
                "citation lookup failed", project_id=caller.project_id, topic_id=topic_id
            )
            raise HTTPException(status_code=503, detail="citation lookup unavailable") from None
        logger.debug(
            "citations resolved",
            project_id=caller.project_id,
            topic_id=topic_id,
            citation_count=len(resolved),
        )
        return {"citations": resolved}

    @app.get(
        "/api/delibero/projects/{project_id}/topics/{topic_id}/sentences/{sentence_id}"
        "/sessions/{session_id}/turns/{turn_id}/audio"
    )
    def play_audio(
        project_id: str = Path(min_length=1),
        topic_id: str = Path(min_length=1),
        sentence_id: str = Path(min_length=1),
        session_id: str = Path(min_length=1),
        turn_id: str = Path(min_length=1),
        authorization: str | None = Header(default=None),
    ) -> Response:
        token, principal = _principal(identity, authorization)
        caller = _authorize(principal, project_id, engine)
        memory_ids = _sentence_memory_ids(
            engine, caller.tenant_id, caller.project_id, topic_id, sentence_id
        )
        try:
            citations_body = resolve_memories(
                qdrant, memory_ids, tenant_id=caller.tenant_id, project_id=caller.project_id
            )
            support = transcript_turns(
                qdrant,
                tenant_id=caller.tenant_id,
                project_id=caller.project_id,
                session_id=session_id,
                turn_id=turn_id,
            )
        except CitationStoreError:
            logger.exception("audio support lookup failed", project_id=caller.project_id)
            raise HTTPException(status_code=503, detail="audio unavailable") from None
        return _audio_response(
            identity,
            token=token,
            tenant_id=caller.tenant_id,
            project_id=caller.project_id,
            citations_body=citations_body,
            support=support,
            session_id=session_id,
            turn_id=turn_id,
        )

    return app


def _principal(identity: IdentityPort, authorization: str | None) -> tuple[str, PresentedPrincipal]:
    scheme, _, token = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise HTTPException(status_code=401, detail="control credential is missing")
    try:
        principal = identity.authenticate(token.strip())
    except UpstreamUnavailable:
        logger.exception("identity lookup failed")
        raise HTTPException(status_code=503, detail="identity service unavailable") from None
    if principal is None:
        raise HTTPException(status_code=401, detail="control credential is invalid")
    return token.strip(), principal


def _authorize(principal: PresentedPrincipal, project_id: str, engine: Engine) -> AuthorizedCaller:
    with engine.connect() as connection:
        project = connection.execute(
            text("SELECT tenant_id FROM delibero.project WHERE project_id = :project_id"),
            {"project_id": project_id},
        ).one_or_none()
    if project is None:
        logger.warning("access denied", project_id=project_id, hot_user_id=principal.hot_user_id)
        raise HTTPException(status_code=404, detail="not found")
    try:
        return require_project_access(
            principal, tenant_id=str(project.tenant_id), project_id=project_id
        )
    except AccessDenied:
        raise HTTPException(status_code=404, detail="not found") from None


def _sentence_memory_ids(
    engine: Engine, tenant_id: str, project_id: str, topic_id: str, sentence_id: str
) -> list[str]:
    caller = AuthorizedCaller(tenant_id=tenant_id, project_id=project_id, hot_user_id="")
    try:
        with engine.connect() as connection:
            opened = open_report(connection, caller, topic_id)
    except ResourceNotFound:
        raise HTTPException(status_code=404, detail="not found") from None
    document = document_from_json(opened["document"])
    try:
        assert_chain(document)
    except Exception:
        logger.error("report document invalid", project_id=project_id, topic_id=topic_id)
        raise HTTPException(status_code=503, detail="report unavailable") from None
    sentence = document["sentences"].get(sentence_id)
    if sentence is None:
        raise HTTPException(status_code=404, detail="not found")
    return [item["id"] for item in sentence["citations"] if item.get("kind") == "session_memory"]


def _audio_response(
    identity: IdentityPort,
    *,
    token: str,
    tenant_id: str,
    project_id: str,
    citations_body: list[dict[str, object]],
    support: list[TurnCitation],
    session_id: str,
    turn_id: str,
) -> Response:
    if not _turn_is_cited(citations_body, session_id, turn_id):
        raise HTTPException(status_code=404, detail="not found")
    media = media_for_turn(citations_body, support, session_id=session_id, turn_id=turn_id)
    if media is None:
        raise HTTPException(status_code=404, detail="not found")
    media_id, start_ms, end_ms = media
    try:
        clip = identity.read_audio(token, tenant_id, session_id, media_id, start_ms, end_ms)
    except UpstreamUnavailable:
        logger.exception("audio upstream failed", session_id=session_id, turn_id=turn_id)
        raise HTTPException(status_code=503, detail="audio unavailable") from None
    if clip is None:
        raise HTTPException(status_code=404, detail="not found")
    body, content_type = clip
    if not body or not content_type.startswith("audio/"):
        logger.warning("audio response invalid", session_id=session_id, turn_id=turn_id)
        raise HTTPException(status_code=404, detail="not found")
    logger.info(
        "audio served",
        project_id=project_id,
        session_id=session_id,
        turn_id=turn_id,
        byte_count=len(body),
    )
    return Response(body, media_type=content_type)


def _turn_is_cited(citations: list[dict[str, object]], session_id: str, turn_id: str) -> bool:
    for citation in citations:
        turns = citation.get("turns")
        if not isinstance(turns, list):
            continue
        for turn in turns:
            if (
                isinstance(turn, Mapping)
                and turn.get("session_id") == session_id
                and turn.get("turn_id") == turn_id
            ):
                return True
    return False


def _valid_login(value: Mapping[str, object]) -> bool:
    return (
        isinstance(value.get("credential"), str)
        and bool(value["credential"])
        and isinstance(value.get("expires_at"), str)
        and isinstance(value.get("user_id"), int)
        and isinstance(value.get("tenant_id"), int)
    )


def _stamp(value: object) -> str:
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)
