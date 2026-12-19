"""Ports and values used by the Delibero HTTP boundary."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol

from delibero.access import PresentedPrincipal


@dataclass(frozen=True)
class ProjectAccess:
    """One project name and membership asserted by CEHO."""

    project_id: str
    name: str


@dataclass(frozen=True)
class TurnCitation:
    """A ready supporting transcript turn read from Delibero's Qdrant."""

    session_id: str
    turn_id: str
    speaker_id: str
    quote: str
    start_at: str
    end_at: str
    media_object_id: str | None
    media_start_offset_ms: int | None
    media_end_offset_ms: int | None

    @property
    def audio_available(self) -> bool:
        return (
            self.media_object_id is not None
            and self.media_start_offset_ms is not None
            and self.media_end_offset_ms is not None
        )


class IdentityPort(Protocol):
    """Login and currently authorized identity presentation supplied by CEHO."""

    def login(self, email: str, password: str) -> Mapping[str, object] | None: ...

    def authenticate(self, token: str) -> PresentedPrincipal | None: ...

    def projects(self, token: str, principal: PresentedPrincipal) -> list[ProjectAccess]: ...

    def speaker_names(
        self, token: str, principal: PresentedPrincipal, project_id: str
    ) -> Mapping[str, str]: ...

    def read_audio(
        self,
        token: str,
        tenant_id: str,
        session_id: str,
        media_object_id: str,
        start_ms: int,
        end_ms: int,
    ) -> tuple[bytes, str] | None: ...
