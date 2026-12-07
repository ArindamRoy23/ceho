"""Outbox envelope, publisher, and at-least-once delivery."""

from __future__ import annotations

from collections.abc import Collection
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, select, text

from ceho.hot.config import ConfigurationError
from ceho.hot.outbox import (
    SCHEMA_VERSION,
    DatabaseOutboxStore,
    EventEnvelope,
    EventQueueError,
    OutboxPublishError,
    PgmqPublisher,
    insert_outbox_event,
    publish_pending,
    publisher_from_url,
    transcript_created_payload,
)
from ceho.hot.session import FinalizeTranscript, finalize_transcript
from ceho.models import OutboxEvent
from tests.conftest import ActiveSession, as_table

OCCURRED_AT = datetime(2026, 10, 31, 9, 0, tzinfo=timezone.utc)


def _envelope(
    *,
    event_id: int,
    session_id: int,
    sequence: int,
    tenant_id: int = 1,
    event_type: str = "transcript.created",
    project_id: str = "1",
) -> EventEnvelope:
    return EventEnvelope(
        event_id=event_id,
        schema_version=SCHEMA_VERSION,
        event_type=event_type,
        tenant_id=tenant_id,
        session_id=session_id,
        project_id=project_id,
        sequence=sequence,
        occurred_at=OCCURRED_AT,
        payload={"turn_index": sequence, "text": "hello"},
    )


class _Row:
    def __init__(self, envelope: EventEnvelope) -> None:
        self.envelope = envelope
        self.status = "pending"
        self.attempt_count = 0


class RecordingOutbox:
    """In-memory outbox with the same claim rule as the database store."""

    def __init__(self, rows: list[_Row]) -> None:
        self.rows = rows
        self.claims = 0

    def claim_next(self, blocked_sessions: Collection[tuple[int, int]]) -> EventEnvelope | None:
        self.claims += 1
        if self.claims > 10:
            raise AssertionError("publish loop did not stop retrying a pending event")
        blocked = set(blocked_sessions)
        eligible: list[_Row] = []
        for row in self.rows:
            envelope = row.envelope
            if row.status != "pending":
                continue
            if (envelope.tenant_id, envelope.session_id) in blocked:
                continue
            earlier_unpublished = any(
                other.envelope.tenant_id == envelope.tenant_id
                and other.envelope.session_id == envelope.session_id
                and other.envelope.sequence < envelope.sequence
                and other.status == "pending"
                for other in self.rows
            )
            if not earlier_unpublished:
                eligible.append(row)
        if not eligible:
            return None
        chosen = min(
            eligible,
            key=lambda row: (
                row.envelope.tenant_id,
                row.envelope.session_id,
                row.envelope.sequence,
            ),
        )
        chosen.attempt_count += 1
        return chosen.envelope

    def mark_published(self, event_id: int) -> None:
        for row in self.rows:
            if row.envelope.event_id == event_id and row.status == "pending":
                row.status = "published"
                return
        raise AssertionError(f"event {event_id} was not pending")


class _Publisher:
    def __init__(self, fail_sessions: set[int] | None = None) -> None:
        self.fail_sessions = fail_sessions or set()
        self.sent: list[tuple[int, int, int]] = []

    @property
    def preserves_session_order(self) -> bool:
        return True

    def publish(self, envelope: EventEnvelope) -> None:
        self.sent.append((envelope.session_id, envelope.sequence, envelope.event_id))
        if envelope.session_id in self.fail_sessions:
            raise RuntimeError("bus down")


def test_transcript_created_payload_is_version_1() -> None:
    start_at = OCCURRED_AT
    end_at = OCCURRED_AT + timedelta(milliseconds=400)
    payload = transcript_created_payload(
        turn_index=3,
        session_speaker_id=8,
        text="hello",
        start_at=start_at,
        end_at=end_at,
        media_object_id=None,
        media_start_offset_ms=None,
        media_end_offset_ms=None,
    )

    assert SCHEMA_VERSION == 1
    assert payload == {
        "turn_index": 3,
        "session_speaker_id": 8,
        "text": "hello",
        "start_at": start_at.isoformat(),
        "end_at": end_at.isoformat(),
        "media_object_id": None,
        "media_start_offset_ms": None,
        "media_end_offset_ms": None,
    }


def test_pgmq_url_selects_the_postgres_queue(active_session: ActiveSession) -> None:
    publisher = publisher_from_url("pgmq://probe", active_session.engine)

    assert isinstance(publisher, PgmqPublisher)
    assert publisher.queue_name == "probe"
    assert publisher.preserves_session_order is True


def test_unknown_publisher_scheme_fails_clearly() -> None:
    engine = create_engine("postgresql+psycopg://ceho:ceho@localhost/ceho")

    with pytest.raises(ConfigurationError, match="pgmq://"):
        publisher_from_url("kafka://broker:9092", engine)


def test_pgmq_url_must_name_a_queue() -> None:
    engine = create_engine("postgresql+psycopg://ceho:ceho@localhost/ceho")

    with pytest.raises(ConfigurationError, match="pgmq://"):
        publisher_from_url("pgmq://", engine)


def test_pgmq_keeps_envelopes_in_send_order(active_session: ActiveSession) -> None:
    queue = PgmqPublisher(active_session.engine, f"order-{uuid4()}")
    first = _envelope(event_id=1, session_id=4, sequence=0)
    second = _envelope(event_id=2, session_id=4, sequence=1)

    queue.publish(first)
    queue.publish(second)
    messages = queue.read(batch=10, visibility_seconds=30)

    assert [message.envelope for message in messages] == [first, second]
    assert queue.read(batch=10, visibility_seconds=30) == []


def test_publish_stays_on_the_named_queue(active_session: ActiveSession) -> None:
    left = PgmqPublisher(active_session.engine, f"left-{uuid4()}")
    right = PgmqPublisher(active_session.engine, f"right-{uuid4()}")
    left.publish(_envelope(event_id=1, session_id=1, sequence=0))

    assert right.read(batch=10, visibility_seconds=30) == []
    claimed = left.read(batch=10, visibility_seconds=30)
    assert [message.envelope.event_id for message in claimed] == [1]


def test_claimed_message_is_hidden_until_it_becomes_visible(
    active_session: ActiveSession,
) -> None:
    queue = PgmqPublisher(active_session.engine, f"vt-{uuid4()}")
    queue.publish(_envelope(event_id=7, session_id=1, sequence=0))

    claimed = queue.read(batch=1, visibility_seconds=60)

    assert len(claimed) == 1
    assert claimed[0].read_count == 1
    assert queue.read(batch=1, visibility_seconds=60) == []
    with active_session.engine.begin() as connection:
        connection.execute(
            text(
                "SELECT pgmq.set_vt(CAST(:queue_name AS text), CAST(:msg_id AS bigint), "
                "CAST(:vt AS integer))"
            ),
            {"queue_name": queue.queue_name, "msg_id": claimed[0].message_id, "vt": 0},
        )
    again = queue.read(batch=1, visibility_seconds=60)
    assert [message.envelope.event_id for message in again] == [7]
    assert again[0].read_count == 2


def test_archived_message_is_not_read_again(active_session: ActiveSession) -> None:
    queue = PgmqPublisher(active_session.engine, f"ack-{uuid4()}")
    queue.publish(_envelope(event_id=8, session_id=1, sequence=0))
    claimed = queue.read(batch=1, visibility_seconds=60)
    queue.archive(claimed[0].message_id)

    assert queue.read(batch=1, visibility_seconds=0) == []


def test_archive_of_an_unknown_message_fails(active_session: ActiveSession) -> None:
    queue = PgmqPublisher(active_session.engine, f"missing-{uuid4()}")

    with pytest.raises(EventQueueError, match="message"):
        queue.archive(9_999_999_999)


def test_publish_failure_blocks_later_sequences_and_continues_other_sessions() -> None:
    rows = [
        _Row(_envelope(event_id=10, session_id=1, sequence=0)),
        _Row(_envelope(event_id=11, session_id=1, sequence=1)),
        _Row(_envelope(event_id=20, session_id=2, sequence=0)),
    ]
    publisher = _Publisher(fail_sessions={1})

    published = publish_pending(RecordingOutbox(rows), publisher)

    assert published == 1
    assert (1, 1, 11) not in publisher.sent
    assert (2, 0, 20) in publisher.sent
    assert rows[0].status == "pending"
    assert rows[1].status == "pending"
    assert rows[2].status == "published"


def test_crash_before_send_retries_the_pending_event() -> None:
    row = _Row(_envelope(event_id=10, session_id=1, sequence=0))
    store = RecordingOutbox([row])
    failing = _Publisher(fail_sessions={1})

    assert publish_pending(store, failing) == 0
    assert row.status == "pending"
    assert row.attempt_count == 1

    delivered = _Publisher()
    assert publish_pending(store, delivered) == 1
    assert delivered.sent == [(1, 0, 10)]
    assert row.status == "published"


def test_crash_after_send_redelivers_the_same_event_id() -> None:
    row = _Row(_envelope(event_id=10, session_id=1, sequence=0))
    store = RecordingOutbox([row])

    class CrashAfterSend:
        def __init__(self) -> None:
            self.event_ids: list[int] = []
            self.crash = True

        @property
        def preserves_session_order(self) -> bool:
            return True

        def publish(self, envelope: EventEnvelope) -> None:
            self.event_ids.append(envelope.event_id)
            if self.crash:
                self.crash = False
                raise RuntimeError("crash after send")

    publisher = CrashAfterSend()
    assert publish_pending(store, publisher) == 0
    assert row.status == "pending"

    assert publish_pending(store, publisher) == 1
    assert publisher.event_ids == [10, 10]
    assert row.status == "published"


def test_events_publish_in_session_sequence_order() -> None:
    rows = [
        _Row(_envelope(event_id=2, session_id=1, sequence=1)),
        _Row(_envelope(event_id=1, session_id=1, sequence=0)),
    ]
    publisher = _Publisher()

    assert publish_pending(RecordingOutbox(rows), publisher) == 2
    assert [event_id for _, _, event_id in publisher.sent] == [1, 2]


def _command(rows: ActiveSession) -> FinalizeTranscript:
    return FinalizeTranscript(
        tenant_id=rows.tenant_id,
        session_id=rows.session_id,
        text="hello",
        start_ms=500,
        end_ms=900,
    )


def test_committed_transcript_is_visible_before_the_bus_accepts_it(
    active_session: ActiveSession,
) -> None:
    class SeeCommit:
        def __init__(self) -> None:
            self.saw_transcript = False

        @property
        def preserves_session_order(self) -> bool:
            return True

        def publish(self, envelope: EventEnvelope) -> None:
            with active_session.engine.connect() as connection:
                transcript = connection.execute(
                    select(OutboxEvent.__table__.c.publication_status).where(
                        OutboxEvent.__table__.c.event_id == envelope.event_id
                    )
                ).scalar_one()
            self.saw_transcript = transcript == "pending"
            raise RuntimeError("bus down")

    publisher = SeeCommit()
    with active_session.connect() as connection:
        finalized = finalize_transcript(connection, _command(active_session), publisher)

    assert publisher.saw_transcript is True
    with active_session.connect() as connection:
        status = connection.execute(
            select(OutboxEvent.__table__.c.publication_status).where(
                OutboxEvent.__table__.c.event_id == finalized.event_id
            )
        ).scalar_one()
    assert status == "pending"


def test_database_redelivers_the_same_event_id_after_a_crash(
    active_session: ActiveSession,
) -> None:
    with active_session.connect() as connection:
        finalized = finalize_transcript(connection, _command(active_session))

    class CrashAfterSend:
        def __init__(self) -> None:
            self.event_ids: list[int] = []
            self.crash = True

        @property
        def preserves_session_order(self) -> bool:
            return True

        def publish(self, envelope: EventEnvelope) -> None:
            self.event_ids.append(envelope.event_id)
            if self.crash:
                self.crash = False
                raise RuntimeError("crash after send")

    publisher = CrashAfterSend()
    with active_session.connect() as connection:
        assert (
            publish_pending(
                DatabaseOutboxStore(
                    connection,
                    tenant_id=active_session.tenant_id,
                    session_id=active_session.session_id,
                ),
                publisher,
            )
            == 0
        )
    with active_session.connect() as connection:
        status = connection.execute(
            select(OutboxEvent.__table__.c.publication_status).where(
                OutboxEvent.__table__.c.event_id == finalized.event_id
            )
        ).scalar_one()
    assert status == "pending"

    with active_session.connect() as connection:
        assert (
            publish_pending(
                DatabaseOutboxStore(
                    connection,
                    tenant_id=active_session.tenant_id,
                    session_id=active_session.session_id,
                ),
                publisher,
            )
            == 1
        )
    assert publisher.event_ids == [finalized.event_id, finalized.event_id]


def test_database_publishes_an_earlier_session_event_before_the_transcript(
    active_session: ActiveSession,
) -> None:
    with active_session.connect() as connection:
        with connection.begin():
            insert_outbox_event(
                connection,
                tenant_id=active_session.tenant_id,
                session_id=active_session.session_id,
                event_type="session.created",
                sequence=0,
                payload={"hello": "session"},
            )
        finalized = finalize_transcript(connection, _command(active_session))
    assert finalized.turn_index == 0
    assert finalized.sequence == 1

    publisher = PgmqPublisher(active_session.engine, f"session-{active_session.session_id}")
    with active_session.connect() as connection:
        assert (
            publish_pending(
                DatabaseOutboxStore(
                    connection,
                    tenant_id=active_session.tenant_id,
                    session_id=active_session.session_id,
                ),
                publisher,
            )
            == 2
        )

    messages = publisher.read(batch=10, visibility_seconds=30)
    assert [(message.envelope.event_type, message.envelope.sequence) for message in messages] == [
        ("session.created", 0),
        ("transcript.created", 1),
    ]
    assert messages[1].envelope.event_id == finalized.event_id


def test_published_events_carry_the_channel_as_project_id(
    active_session: ActiveSession,
) -> None:
    channel = str(active_session.channel_id)
    with active_session.connect() as connection:
        with connection.begin():
            insert_outbox_event(
                connection,
                tenant_id=active_session.tenant_id,
                session_id=active_session.session_id,
                event_type="session.created",
                sequence=0,
                payload={"channel_id": active_session.channel_id},
            )
        finalized = finalize_transcript(connection, _command(active_session))
        with connection.begin():
            insert_outbox_event(
                connection,
                tenant_id=active_session.tenant_id,
                session_id=active_session.session_id,
                event_type="session.ended",
                sequence=2,
                payload={"channel_id": active_session.channel_id},
            )
        outbox = OutboxEvent.__table__
        stored = connection.execute(
            select(outbox.c.event_type, outbox.c.project_id)
            .where(
                outbox.c.tenant_id == active_session.tenant_id,
                outbox.c.session_id == active_session.session_id,
            )
            .order_by(outbox.c.sequence)
        ).all()
    assert [(str(row.event_type), str(row.project_id)) for row in stored] == [
        ("session.created", channel),
        ("transcript.created", channel),
        ("session.ended", channel),
    ]

    publisher = PgmqPublisher(active_session.engine, f"project{active_session.session_id}")
    with active_session.connect() as connection:
        assert (
            publish_pending(
                DatabaseOutboxStore(
                    connection,
                    tenant_id=active_session.tenant_id,
                    session_id=active_session.session_id,
                ),
                publisher,
            )
            == 3
        )
    first = publisher.read(batch=10, visibility_seconds=60)
    assert [message.envelope.event_type for message in first] == [
        "session.created",
        "transcript.created",
        "session.ended",
    ]
    assert {message.envelope.project_id for message in first} == {channel}
    assert first[1].envelope.event_id == finalized.event_id
    bodies = _queue_messages(active_session, publisher.queue_name)
    assert [body["project_id"] for body in bodies] == [channel, channel, channel]
    assert all(
        isinstance(body["payload"], dict) and "project_id" not in body["payload"] for body in bodies
    )

    with active_session.engine.begin() as connection:
        for message in first:
            connection.execute(
                text(
                    "SELECT pgmq.set_vt(CAST(:queue_name AS text), CAST(:msg_id AS bigint), "
                    "CAST(:vt AS integer))"
                ),
                {
                    "queue_name": publisher.queue_name,
                    "msg_id": message.message_id,
                    "vt": 0,
                },
            )
    again = publisher.read(batch=10, visibility_seconds=60)
    assert [message.envelope.project_id for message in again] == [channel, channel, channel]


def _queue_messages(active_session: ActiveSession, queue_name: str) -> list[dict[str, object]]:
    with active_session.engine.connect() as connection:
        rows = connection.execute(
            text(f"SELECT message FROM pgmq.q_{queue_name} ORDER BY msg_id")
        ).scalars()
        bodies = list(rows)
    assert all(isinstance(body, dict) for body in bodies)
    return [body for body in bodies if isinstance(body, dict)]


def test_database_publishes_past_a_failed_earlier_event(
    active_session: ActiveSession,
) -> None:
    outbox = as_table(OutboxEvent)
    with active_session.connect() as connection:
        with connection.begin():
            failed_id = insert_outbox_event(
                connection,
                tenant_id=active_session.tenant_id,
                session_id=active_session.session_id,
                event_type="session.created",
                sequence=0,
                payload={"hello": "session"},
            )
            connection.execute(
                outbox.update()
                .where(outbox.c.event_id == failed_id)
                .values(publication_status="failed")
            )
            pending_id = insert_outbox_event(
                connection,
                tenant_id=active_session.tenant_id,
                session_id=active_session.session_id,
                event_type="session.ended",
                sequence=1,
                payload={"bye": "session"},
            )
    publisher = _Publisher()

    with active_session.connect() as connection:
        published = publish_pending(
            DatabaseOutboxStore(
                connection,
                tenant_id=active_session.tenant_id,
                session_id=active_session.session_id,
            ),
            publisher,
        )

    assert published == 1
    assert publisher.sent == [(active_session.session_id, 1, pending_id)]


def test_failed_event_is_not_sent_and_does_not_block_the_session() -> None:
    failed = _Row(_envelope(event_id=1, session_id=10, sequence=0))
    failed.status = "failed"
    store = RecordingOutbox([failed, _Row(_envelope(event_id=2, session_id=10, sequence=1))])
    publisher = _Publisher()

    assert publish_pending(store, publisher) == 1
    assert publisher.sent == [(10, 1, 2)]


def _fields(record: object) -> dict[str, object]:
    fields = getattr(record, "ceho_fields", None)
    assert isinstance(fields, dict)
    return fields


def test_publish_logs_the_claim_the_failure_and_the_success(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("DEBUG", logger="ceho.hot.outbox")
    rows = [
        _Row(_envelope(event_id=10, session_id=1, sequence=0)),
        _Row(_envelope(event_id=11, session_id=1, sequence=1)),
        _Row(_envelope(event_id=20, session_id=2, sequence=0)),
    ]
    publisher = _Publisher(fail_sessions={1})

    assert publish_pending(RecordingOutbox(rows), publisher) == 1

    records = [record for record in caplog.records if record.name == "ceho.hot.outbox"]
    claimed = [record for record in records if record.msg == "outbox event claimed"]
    claimed_ids: list[int] = []
    for record in claimed:
        outbox_id = _fields(record)["outbox_id"]
        assert isinstance(outbox_id, int)
        claimed_ids.append(outbox_id)
    assert claimed_ids == [10, 20]
    warnings = [record for record in records if record.msg == "outbox event not published"]
    assert len(warnings) == 1
    assert warnings[0].levelname == "WARNING"
    assert warnings[0].exc_info is not None
    assert _fields(warnings[0])["outbox_id"] == 10
    assert _fields(warnings[0])["tenant_id"] == 1
    assert _fields(warnings[0])["session_id"] == 1
    published = [record for record in records if record.msg == "outbox event published"]
    assert len(published) == 1
    assert published[0].levelname == "INFO"
    assert _fields(published[0])["outbox_id"] == 20
    assert _fields(published[0])["sequence"] == 0
    assert all("hello" not in record.msg for record in records)
    assert all("hello" not in str(getattr(record, "ceho_fields", "")) for record in records)


def test_invalid_outbox_payload_is_logged(
    active_session: ActiveSession,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("ERROR", logger="ceho.hot.outbox")
    with active_session.connect() as connection:
        with connection.begin():
            event_id = connection.execute(
                text(
                    "INSERT INTO ceho_core.outbox_events "
                    "(tenant_id, session_id, project_id, event_type, schema_version, sequence, "
                    "payload) "
                    "VALUES (:tenant_id, :session_id, :project_id, 'transcript.created', 1, 0, "
                    "'[]'::jsonb) "
                    "RETURNING event_id"
                ),
                {
                    "tenant_id": active_session.tenant_id,
                    "session_id": active_session.session_id,
                    "project_id": str(active_session.channel_id),
                },
            ).scalar_one()
        with pytest.raises(OutboxPublishError, match="not an object"):
            DatabaseOutboxStore(
                connection,
                tenant_id=active_session.tenant_id,
                session_id=active_session.session_id,
            ).claim_next(())

    records = [record for record in caplog.records if record.msg == "outbox event payload invalid"]
    assert len(records) == 1
    assert records[0].levelname == "ERROR"
    assert _fields(records[0])["outbox_id"] == event_id
    assert "hello" not in str(_fields(records[0]))


def test_mark_published_logs_when_the_row_is_not_pending(
    active_session: ActiveSession,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level("ERROR", logger="ceho.hot.outbox")
    with active_session.connect() as connection:
        with pytest.raises(OutboxPublishError, match="not pending"):
            DatabaseOutboxStore(connection).mark_published(9_999_999_999)

    records = [record for record in caplog.records if record.msg == "outbox event not pending"]
    assert len(records) == 1
    assert records[0].levelname == "ERROR"
    assert _fields(records[0])["outbox_id"] == 9_999_999_999
