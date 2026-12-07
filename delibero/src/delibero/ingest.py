"""Accept one bus message into a single ingest run, and claim its next step.

The listener is the only writer of a new run. A redelivery of the same
``bus_msg_id`` or the same ``event_id`` rolls back and leaves every row as it
was. The quote stays on the bus message. This module does not open a database
of its own and does not write Qdrant.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from sqlalchemy import insert, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import Connection
from sqlalchemy.exc import IntegrityError

from ceho.logging import get_logger
from delibero.models import IngestRun, IngestStep, Project

logger = get_logger(__name__)

_QUOTE_STEPS = ("new", "vectorize", "memory", "finalize")
_DELETE_STEPS = ("new", "delete", "finalize")
_SHORT_STEPS = ("new", "finalize")
_KNOWN_TYPES = frozenset(
    {
        "transcript.created",
        "turn.revised",
        "turn.retracted",
        "session.removed",
        "principal.removed",
        "membership.changed",
        "session.created",
        "session.ended",
    }
)
_STEP_RANK = {
    "new": 0,
    "vectorize": 1,
    "delete": 1,
    "memory": 2,
    "finalize": 3,
}
_RANK_SQL = (
    "CASE {column} "
    "WHEN 'new' THEN 0 "
    "WHEN 'vectorize' THEN 1 "
    "WHEN 'delete' THEN 1 "
    "WHEN 'memory' THEN 2 "
    "WHEN 'finalize' THEN 3 "
    "ELSE 9 END"
)
_CLAIM = f"""
WITH candidate AS (
    SELECT s.run_id, s.step
    FROM delibero.ingest_step AS s
    JOIN delibero.ingest_run AS r ON r.bus_msg_id = s.run_id
    WHERE r.status = 'accepted'
      AND s.status = 'pending'
      AND s.attempt_count = 0
      AND (CAST(:run_id AS bigint) IS NULL OR s.run_id = CAST(:run_id AS bigint))
      AND (CAST(:step AS text) IS NULL OR s.step = CAST(:step AS text))
      AND NOT EXISTS (
          SELECT 1
          FROM delibero.ingest_step AS earlier
          WHERE earlier.run_id = s.run_id
            AND earlier.status <> 'done'
            AND {_RANK_SQL.format(column="earlier.step")}
                < {_RANK_SQL.format(column="s.step")}
      )
      AND (
          CAST(:ordered AS boolean) IS NOT TRUE
          OR (
              NOT EXISTS (
                  SELECT 1
                  FROM delibero.ingest_run AS earlier_run
                  JOIN delibero.ingest_step AS earlier_step
                    ON earlier_step.run_id = earlier_run.bus_msg_id
                  WHERE earlier_run.project_id = r.project_id
                    AND earlier_run.session_id IS NOT DISTINCT FROM r.session_id
                    AND earlier_run.bus_msg_id < s.run_id
                    AND earlier_run.status = 'accepted'
                    AND earlier_step.status <> 'done'
              )
              AND (
                  s.step <> 'finalize'
                  OR NOT EXISTS (
                      SELECT 1
                      FROM delibero.ingest_run AS older_run
                      JOIN delibero.ingest_step AS older_step
                        ON older_step.run_id = older_run.bus_msg_id
                      WHERE older_run.project_id = r.project_id
                        AND older_run.bus_msg_id < s.run_id
                        AND older_run.status = 'accepted'
                        AND older_step.status <> 'done'
                  )
              )
          )
      )
    ORDER BY s.run_id, {_RANK_SQL.format(column="s.step")}
    FOR UPDATE OF s SKIP LOCKED
    LIMIT 1
)
UPDATE delibero.ingest_step AS step
SET attempt_count = step.attempt_count + 1
FROM candidate
WHERE step.run_id = candidate.run_id
  AND step.step = candidate.step
RETURNING step.run_id, step.step, step.attempt_count
"""


class ChunkPoints(Protocol):
    """Read the quote already stored for one turn.

    The vectorizer owns the real point store. No chunk means the quote changed.
    """

    def quote_for_turn(self, *, session_id: str, turn_id: str) -> str | None:
        """Return the stored quote, or None when this turn has no chunk."""


@dataclass(frozen=True)
class IngestRecord:
    """A run this call inserted. A duplicate or a skipped message is None."""

    bus_msg_id: int
    status: str


@dataclass(frozen=True)
class ClaimedStep:
    """The one pending step a worker won."""

    run_id: int
    step: str
    attempt_count: int


@dataclass(frozen=True)
class _Identity:
    bus_msg_id: int
    event_id: str
    event_type: str
    project_id: str
    tenant_id: str


@dataclass(frozen=True)
class _Decision:
    status: str
    session_id: str | None
    steps: tuple[str, ...]
    error: str | None


@dataclass(frozen=True)
class _Turn:
    session_id: str
    turn_id: str
    text: str


def accept_message(
    connection: Connection,
    message: Mapping[str, object],
    *,
    tenant_id: str,
    chunks: ChunkPoints,
    on_accepted: Callable[[], None] | None = None,
    on_recorded: Callable[[], None] | None = None,
) -> IngestRecord | None:
    """Insert one run for a new message, or leave the tables unchanged.

    ``on_accepted`` runs only after a new accepted run commits. A redelivery,
    another tenant, and a rejected payload do not call it. ``on_recorded`` runs
    after a run commits, including a rejected run, and after a duplicate
    ``bus_msg_id`` or ``event_id`` rolls back. A message that stores no run
    does not call it. The bus message is left for the bus to retain.
    """
    identity = _identity(message, tenant_id)
    if identity is None:
        return None
    payload = _payload(message)
    if payload is None:
        decision = _Decision("failed", None, ("new",), "payload is invalid")
    else:
        decision = _decide(message, payload, identity.event_type, chunks)
    scope = connection.begin_nested() if connection.in_transaction() else connection.begin()
    try:
        connection.execute(
            pg_insert(Project)
            .values(project_id=identity.project_id, tenant_id=identity.tenant_id)
            .on_conflict_do_nothing(index_elements=[Project.project_id])
        )
        connection.execute(
            insert(IngestRun).values(
                bus_msg_id=identity.bus_msg_id,
                event_id=identity.event_id,
                event_type=identity.event_type,
                project_id=identity.project_id,
                session_id=decision.session_id,
                status=decision.status,
            )
        )
        connection.execute(
            insert(IngestStep),
            [
                {
                    "run_id": identity.bus_msg_id,
                    "step": step,
                    "status": _step_status(decision, step),
                    "attempt_count": 0,
                    "last_error": decision.error if step == "new" else None,
                }
                for step in decision.steps
            ],
        )
    except IntegrityError as error:
        scope.rollback()
        if _is_unique_violation(error):
            logger.debug(
                "run already recorded",
                bus_msg_id=identity.bus_msg_id,
                event_id=identity.event_id,
                event_type=identity.event_type,
                project_id=identity.project_id,
                tenant_id=identity.tenant_id,
            )
            if on_recorded is not None:
                on_recorded()
            return None
        logger.exception(
            "run failed",
            bus_msg_id=identity.bus_msg_id,
            event_id=identity.event_id,
            event_type=identity.event_type,
            project_id=identity.project_id,
            tenant_id=identity.tenant_id,
        )
        raise
    except Exception:
        scope.rollback()
        logger.exception(
            "run failed",
            bus_msg_id=identity.bus_msg_id,
            event_id=identity.event_id,
            event_type=identity.event_type,
            project_id=identity.project_id,
            tenant_id=identity.tenant_id,
        )
        raise
    else:
        scope.commit()
    fields = {
        "bus_msg_id": identity.bus_msg_id,
        "event_id": identity.event_id,
        "event_type": identity.event_type,
        "project_id": identity.project_id,
        "tenant_id": identity.tenant_id,
    }
    if decision.status == "accepted":
        logger.info("run accepted", **fields)
        if on_accepted is not None:
            on_accepted()
    else:
        logger.warning("run rejected", error=decision.error or "", **fields)
    if on_recorded is not None:
        on_recorded()
    return IngestRecord(bus_msg_id=identity.bus_msg_id, status=decision.status)


def claim_next(connection: Connection) -> ClaimedStep | None:
    """Claim the next pending step whose predecessor is done.

    The status stays ``pending``. ``attempt_count`` moving from 0 to 1 is what
    stops a second worker. The allowed statuses have no claimed value. A later
    run of the same session waits while an earlier accepted run still has a
    step that is not ``done``. ``finalize`` also waits while any older accepted
    run in the same project has a step that is not ``done``.
    """
    return _claim(connection, run_id=None, step=None, ordered=True)


def claim_step(connection: Connection, *, run_id: int, step: str) -> ClaimedStep | None:
    """Claim one step when it is the next pending step of an accepted run."""
    if step not in _STEP_RANK:
        logger.debug("step not claimed", bus_msg_id=run_id, step=step)
        return None
    return _claim(connection, run_id=run_id, step=step, ordered=False)


def record_step_failure(
    connection: Connection,
    *,
    run_id: int,
    step: str,
    error: str,
) -> None:
    """Mark one pending step failed and leave the run accepted.

    The attempt budget that turns this into a failed run belongs to finalize.
    ``latest_bus_msg_id`` is not updated.
    """
    scope = connection.begin_nested() if connection.in_transaction() else connection.begin()
    try:
        updated = connection.execute(
            text(
                "UPDATE delibero.ingest_step "
                "SET status = 'failed', last_error = :error "
                "WHERE run_id = :run_id AND step = :step AND status = 'pending'"
            ),
            {"run_id": run_id, "step": step, "error": error},
        )
    except Exception:
        scope.rollback()
        logger.exception("step failed", bus_msg_id=run_id, step=step)
        raise
    else:
        scope.commit()
    if updated.rowcount:
        logger.error("step failed", bus_msg_id=run_id, step=step, error=error)


def _claim(
    connection: Connection,
    *,
    run_id: int | None,
    step: str | None,
    ordered: bool,
) -> ClaimedStep | None:
    scope = connection.begin_nested() if connection.in_transaction() else connection.begin()
    try:
        row = (
            connection.execute(
                text(_CLAIM),
                {"run_id": run_id, "step": step, "ordered": ordered},
            )
            .mappings()
            .one_or_none()
        )
    except Exception:
        scope.rollback()
        logger.exception("step failed", bus_msg_id=run_id, step=step or "")
        raise
    else:
        scope.commit()
    if row is None:
        logger.debug("step not claimed", bus_msg_id=run_id, step=step or "")
        return None
    claimed = ClaimedStep(
        run_id=int(row["run_id"]),
        step=str(row["step"]),
        attempt_count=int(row["attempt_count"]),
    )
    logger.info(
        "step claimed",
        bus_msg_id=claimed.run_id,
        step=claimed.step,
        attempt_count=claimed.attempt_count,
    )
    return claimed


def _identity(message: Mapping[str, object], tenant_id: str) -> _Identity | None:
    message_tenant = _identifier(message.get("tenant_id"))
    if message_tenant is None or message_tenant != tenant_id.strip():
        logger.debug(
            "message skipped",
            reason="tenant",
            bus_msg_id=_log_id(message.get("bus_msg_id")),
            event_id=_log_id(message.get("event_id")),
            event_type=_log_id(message.get("event_type")),
            project_id=_log_id(message.get("project_id")),
            tenant_id=_log_id(message.get("tenant_id")),
        )
        return None
    bus_msg_id = message.get("bus_msg_id")
    if isinstance(bus_msg_id, bool) or not isinstance(bus_msg_id, int):
        logger.debug(
            "message skipped",
            reason="bus_msg_id",
            event_id=_log_id(message.get("event_id")),
            event_type=_log_id(message.get("event_type")),
            project_id=_log_id(message.get("project_id")),
            tenant_id=message_tenant,
        )
        return None
    event_id = _identifier(message.get("event_id"))
    project_id = _identifier(message.get("project_id"))
    event_type = message.get("event_type")
    if (
        event_id is None
        or project_id is None
        or not isinstance(event_type, str)
        or not event_type.strip()
    ):
        logger.debug(
            "message skipped",
            reason="identity",
            bus_msg_id=bus_msg_id,
            event_id=_log_id(message.get("event_id")),
            event_type=_log_id(message.get("event_type")),
            project_id=_log_id(message.get("project_id")),
            tenant_id=message_tenant,
        )
        return None
    return _Identity(
        bus_msg_id=bus_msg_id,
        event_id=event_id,
        event_type=event_type.strip(),
        project_id=project_id,
        tenant_id=message_tenant,
    )


def _decide(
    message: Mapping[str, object],
    payload: Mapping[str, object],
    event_type: str,
    chunks: ChunkPoints,
) -> _Decision:
    if event_type not in _KNOWN_TYPES:
        return _Decision("failed", _session_id(message, payload), ("new",), "unknown event type")
    if event_type in {"transcript.created", "turn.revised"}:
        return _decide_turn(message, payload, event_type, chunks)
    if event_type in {"session.removed", "turn.retracted"}:
        return _decide_delete(message, payload, event_type)
    if event_type == "principal.removed":
        return _Decision("accepted", None, _SHORT_STEPS, None)
    return _Decision("accepted", _session_id(message, payload), _SHORT_STEPS, None)


def _decide_turn(
    message: Mapping[str, object],
    payload: Mapping[str, object],
    event_type: str,
    chunks: ChunkPoints,
) -> _Decision:
    turn = _turn(message, payload)
    if isinstance(turn, str):
        return _Decision("failed", _session_id(message, payload), ("new",), turn)
    steps: tuple[str, ...] = _QUOTE_STEPS
    if event_type == "turn.revised":
        stored = chunks.quote_for_turn(session_id=turn.session_id, turn_id=turn.turn_id)
        if stored is not None and stored == turn.text:
            steps = _SHORT_STEPS
    return _Decision("accepted", turn.session_id, steps, None)


def _decide_delete(
    message: Mapping[str, object],
    payload: Mapping[str, object],
    event_type: str,
) -> _Decision:
    session_id = _session_id(message, payload)
    if session_id is None:
        return _Decision("failed", None, ("new",), "session_id is required")
    if event_type == "turn.retracted" and _named_id(payload, message, "turn_index") is None:
        return _Decision("failed", session_id, ("new",), "turn_index is required")
    return _Decision("accepted", session_id, _DELETE_STEPS, None)


def _turn(message: Mapping[str, object], payload: Mapping[str, object]) -> _Turn | str:
    session_id = _session_id(message, payload)
    if session_id is None:
        return "session_id is required"
    turn_id = _named_id(payload, message, "turn_index")
    if turn_id is None:
        return "turn_index is required"
    speaker = payload.get("session_speaker_id")
    if isinstance(speaker, str):
        speaker_ok = bool(speaker.strip())
    else:
        speaker_ok = isinstance(speaker, int) and not isinstance(speaker, bool)
    if not speaker_ok:
        return "session_speaker_id is required"
    quote = payload.get("text")
    if not isinstance(quote, str):
        return "text is required"
    if not quote.strip():
        return "text is empty"
    span = _span(payload)
    if isinstance(span, str):
        return span
    media = _media(payload)
    if media is not None:
        return media
    return _Turn(session_id=session_id, turn_id=turn_id, text=quote)


def _span(payload: Mapping[str, object]) -> str | None:
    if "start_at" not in payload or payload.get("start_at") is None:
        return "start_at is required"
    if "end_at" not in payload or payload.get("end_at") is None:
        return "end_at is required"
    start = payload.get("start_at")
    end = payload.get("end_at")
    started_number = _number(start)
    ended_number = _number(end)
    if started_number is not None and ended_number is not None:
        if ended_number < started_number:
            return "end_at is before start_at"
        return None
    started = _instant(start)
    ended = _instant(end)
    if started is None:
        return "start_at is invalid"
    if ended is None:
        return "end_at is invalid"
    try:
        ended_before = ended < started
    except TypeError:
        return "start_at is invalid"
    if ended_before:
        return "end_at is before start_at"
    return None


def _number(value: object) -> int | float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value


def _media(payload: Mapping[str, object]) -> str | None:
    media_id = payload.get("media_object_id")
    has_media = _identifier(media_id) is not None
    start = payload.get("media_start_offset_ms", None)
    end = payload.get("media_end_offset_ms", None)
    offsets_set = start is not None or end is not None
    if not has_media:
        if offsets_set:
            return "media_object_id is required"
        return None
    if start is None or end is None:
        return "media offset is required"
    if isinstance(start, bool) or not isinstance(start, int):
        return "media offset is invalid"
    if isinstance(end, bool) or not isinstance(end, int):
        return "media offset is invalid"
    if start < 0 or end < 0:
        return "media offset is negative"
    if end < start:
        return "media end offset is before start"
    return None


def _payload(message: Mapping[str, object]) -> Mapping[str, object] | None:
    if "payload" not in message or message.get("payload") is None:
        return {}
    payload = message.get("payload")
    if isinstance(payload, Mapping):
        return payload
    return None


def _session_id(message: Mapping[str, object], payload: Mapping[str, object]) -> str | None:
    return _identifier(message.get("session_id")) or _identifier(payload.get("session_id"))


def _named_id(
    payload: Mapping[str, object],
    message: Mapping[str, object],
    key: str,
) -> str | None:
    if key in payload:
        return _identifier(payload.get(key))
    return _identifier(message.get(key))


def _identifier(value: object) -> str | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        stripped = value.strip()
        return stripped or None
    return None


def _instant(value: object) -> datetime | None:
    if isinstance(value, datetime):
        return value
    if isinstance(value, str) and value.strip():
        raw = value.strip()
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        try:
            return datetime.fromisoformat(raw)
        except ValueError:
            return None
    return None


def _step_status(decision: _Decision, step: str) -> str:
    if step != "new":
        return "pending"
    if decision.status == "failed":
        return "failed"
    return "done"


def _log_id(value: object) -> str | int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        return value.strip()
    return None


def _is_unique_violation(error: IntegrityError) -> bool:
    orig = error.orig
    return getattr(orig, "sqlstate", None) == "23505"
