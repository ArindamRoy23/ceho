"""Shared values for the topic poller, the router, and the editor."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol


class TopicError(Exception):
    """A topic operation was rejected."""


class RouteError(TopicError):
    """The routing list is invalid. The fingerprint stays where it was."""


class CheckError(TopicError):
    """An operation set or a document chain was rejected. Nothing is committed."""


class DraftError(CheckError):
    """One tool call was rejected. The draft is left unchanged."""


class ChainError(CheckError):
    """The block list or a sentence list does not walk cleanly."""


@dataclass(frozen=True)
class SessionMemory:
    """One session memory the poller may hand to the router.

    User memories and memories that are not ready stay out of the delta.
    ``memory_id`` is the memory point id.
    """

    memory_id: str
    session_id: str
    speaker_id: str
    bus_msg_id: int
    text: str
    tenant_id: str
    project_id: str
    kind: str = "session"
    ready: bool = True


@dataclass(frozen=True)
class TopicRef:
    """A stored topic as the router catalog and the subject binding see it."""

    topic_id: str
    subject: str
    origin: str


@dataclass(frozen=True)
class IngestMark:
    """One ingest run, reduced to the fields the poller uses to choose a target."""

    bus_msg_id: int
    status: str
    finished_at: datetime | None


class MemorySource(Protocol):
    """Ready memories for one project. The point store sits behind this."""

    def memories_for(
        self,
        *,
        tenant_id: str,
        project_id: str,
        after_bus_msg_id: int | None,
        through_bus_msg_id: int,
    ) -> Sequence[SessionMemory]:
        """Return ready session memories above ``after_bus_msg_id`` and through the target."""


class RouterCaller(Protocol):
    """One structured router call. It has no tools."""

    def route(self, prompt: str) -> object:
        """Return the routing object for one memory slice."""


class EditorCaller(Protocol):
    """One editor call. Tools are on the session it is given."""

    def edit(self, packet: object, session: object) -> bool:
        """Return True when the model accepts the draft."""
