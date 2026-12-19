"""Mapped tables for topic reports. They live in ``delibero_topic``.

A topic does not store a bus id. The fingerprint lives on ``topic_run``.
"""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    Text,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from delibero.pipeline.models import Base

TOPIC_SCHEMA = "delibero_topic"
_EMPTY_DOCUMENT = """'{"head": null, "blocks": {}, "sentences": {}}'::jsonb"""


class ProjectMode(Base):
    """One mode row per project. A missing row is read as ``strict``."""

    __tablename__ = "project_mode"
    __table_args__ = (
        CheckConstraint(
            "mode IN ('strict', 'loose', 'agent')",
            name="project_mode_mode_check",
        ),
        CheckConstraint("btrim(project_id) <> ''", name="project_mode_project_id_check"),
        {"schema": TOPIC_SCHEMA},
    )

    project_id: Mapped[str] = mapped_column(
        Text,
        ForeignKey("delibero.project.project_id", name="project_mode_project_id_fkey"),
        primary_key=True,
    )
    mode: Mapped[str] = mapped_column(Text, nullable=False)


class TopicRun(Base):
    """One poller pass. ``fingerprint`` stays null until the pass finishes."""

    __tablename__ = "topic_run"
    __table_args__ = (
        CheckConstraint(
            "status IN ('running', 'done', 'failed')",
            name="topic_run_status_check",
        ),
        CheckConstraint(
            "status <> 'done' OR fingerprint IS NOT NULL",
            name="topic_run_fingerprint_check",
        ),
        CheckConstraint(
            "status <> 'running' OR (fingerprint IS NULL AND finished_at IS NULL)",
            name="topic_run_running_check",
        ),
        {"schema": TOPIC_SCHEMA},
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    project_id: Mapped[str] = mapped_column(
        Text,
        ForeignKey("delibero.project.project_id", name="topic_run_project_id_fkey"),
        nullable=False,
    )
    fingerprint: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    routing: Mapped[list[object]] = mapped_column(
        JSONB,
        nullable=False,
        server_default=text("'[]'::jsonb"),
    )
    status: Mapped[str] = mapped_column(Text, nullable=False)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Topic(Base):
    """The subject and the current document. There is no fingerprint column."""

    __tablename__ = "topic"
    __table_args__ = (
        CheckConstraint("origin IN ('user', 'agent')", name="topic_origin_check"),
        CheckConstraint("btrim(subject) <> ''", name="topic_subject_check"),
        CheckConstraint("btrim(tenant_id) <> ''", name="topic_tenant_id_check"),
        CheckConstraint("btrim(project_id) <> ''", name="topic_project_id_check"),
        CheckConstraint("block_high >= 0", name="topic_block_high_check"),
        CheckConstraint("sentence_high >= 0", name="topic_sentence_high_check"),
        {"schema": TOPIC_SCHEMA},
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    project_id: Mapped[str] = mapped_column(
        Text,
        ForeignKey("delibero.project.project_id", name="topic_project_id_fkey"),
        nullable=False,
    )
    tenant_id: Mapped[str] = mapped_column(Text, nullable=False)
    subject: Mapped[str] = mapped_column(Text, nullable=False)
    origin: Mapped[str] = mapped_column(Text, nullable=False)
    document: Mapped[dict[str, object]] = mapped_column(
        JSONB,
        nullable=False,
        server_default=text(_EMPTY_DOCUMENT),
    )
    block_high: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default=text("0"),
    )
    sentence_high: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        server_default=text("0"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )


class Report(Base):
    """One committed edit. Rows are inserted, never updated."""

    __tablename__ = "report"
    __table_args__ = {"schema": TOPIC_SCHEMA}

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    topic_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("delibero_topic.topic.id", name="report_topic_id_fkey"),
        nullable=False,
    )
    operations: Mapped[list[object]] = mapped_column(JSONB, nullable=False)
    snapshot: Mapped[dict[str, object] | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )
