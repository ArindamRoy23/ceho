"""Router and editor model calls. The router has no tools. The editor has the nine tools."""

from __future__ import annotations

import json
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field
from pydantic_ai import Agent, RunContext
from pydantic_ai.models import Model
from pydantic_ai_litellm import LiteLLMModel

from delibero.topic.report.draft import EditorSession
from delibero.topic.types import TopicError

_ROUTER_PROMPT = (
    "Route session memories to topics. A memory may stay unassigned. "
    "route_to_existing names a catalog topic_id. "
    "route_to_new names a new subject and is allowed only when mode is loose or agent. "
    "In strict mode, use only route_to_existing. "
    "When the catalog is empty in strict mode, return an empty routing list. "
    "When the catalog is empty in loose or agent mode, open a subject with route_to_new. "
    "Do not edit a report."
)
_EDITOR_PROMPT = (
    "Edit one topic document with the tools. Cite only the memories in this "
    "call. Keep speaker tokens as {@speaker:<id>}. End by accepting or rejecting "
    "the draft."
)


class RouteToExisting(BaseModel):
    """An assignment to a topic the catalog already contains."""

    model_config = ConfigDict(extra="forbid")

    route: Literal["route_to_existing"]
    topic_id: str
    memory_ids: list[str]


class RouteToNew(BaseModel):
    """An assignment that asks the server to open a subject."""

    model_config = ConfigDict(extra="forbid")

    route: Literal["route_to_new"]
    subject: str
    memory_ids: list[str]


class RouterOutput(BaseModel):
    """The router's only output."""

    model_config = ConfigDict(extra="forbid")

    routing: list[Annotated[RouteToExisting | RouteToNew, Field(discriminator="route")]]


class EditorOutput(BaseModel):
    """The editor accepts or discards the draft. The tools already recorded the operations."""

    model_config = ConfigDict(extra="forbid")

    accept: bool


class CitationArg(BaseModel):
    """One citation argument. The server checks that the memory was in the call."""

    model_config = ConfigDict(extra="forbid")

    kind: str
    id: str


def router_system_prompt() -> str:
    """The router instructions. Unassigned memories are allowed, and strict has no new subjects."""
    return _ROUTER_PROMPT


class PydanticRouter:
    """One structured router call. It has no tools."""

    def __init__(self, model_id: str, *, model: Model | None = None) -> None:
        selected: Model = model if model is not None else LiteLLMModel(model_id)
        self._agent: Agent[None, RouterOutput] = Agent(
            selected,
            output_type=RouterOutput,
            system_prompt=_ROUTER_PROMPT,
        )

    def route(self, prompt: str) -> dict[str, object]:
        """Return the routing object. A model failure is raised to the poller."""
        result = self._agent.run_sync(prompt)
        return result.output.model_dump(mode="json")


class PydanticEditor:
    """One editor call. Tools append to the draft the poller passes in."""

    def __init__(self, model_id: str, *, model: Model | None = None) -> None:
        selected: Model = model if model is not None else LiteLLMModel(model_id)
        self._agent: Agent[EditorSession, EditorOutput] = Agent(
            selected,
            deps_type=EditorSession,
            output_type=EditorOutput,
            system_prompt=_EDITOR_PROMPT,
        )
        _register_tools(self._agent)

    def edit(self, packet: object, session: object) -> bool:
        """Return the model's accept flag. The session holds the draft."""
        if not isinstance(session, EditorSession):
            raise TopicError("editor session is invalid")
        result = self._agent.run_sync(json.dumps(packet, sort_keys=True), deps=session)
        return result.output.accept


def _register_tools(agent: Agent[EditorSession, EditorOutput]) -> None:
    @agent.tool
    def read_report(
        ctx: RunContext[EditorSession], block_id: str | None = None
    ) -> dict[str, object]:
        """Read the draft, or one block when block_id is set."""
        return ctx.deps.read_report(block_id)

    @agent.tool
    def add_block(
        ctx: RunContext[EditorSession],
        after: str | None,
        id: str,
        sentence_id: str,
        markdown: str,
        citations: list[CitationArg],
    ) -> dict[str, object]:
        """Add a block born with one sentence. after null inserts at the head."""
        return ctx.deps.add_block(
            after=after,
            id=id,
            sentence_id=sentence_id,
            markdown=markdown,
            citations=[item.model_dump() for item in citations],
        )

    @agent.tool
    def remove_block(ctx: RunContext[EditorSession], id: str) -> dict[str, object]:
        """Drop a block and its sentences."""
        return ctx.deps.remove_block(id=id)

    @agent.tool
    def move_block(
        ctx: RunContext[EditorSession],
        id: str,
        after: str | None,
    ) -> dict[str, object]:
        """Move a block. after null places it at the head."""
        return ctx.deps.move_block(id=id, after=after)

    @agent.tool
    def add_sentence(
        ctx: RunContext[EditorSession],
        block_id: str,
        after: str | None,
        id: str,
        markdown: str,
        citations: list[CitationArg],
    ) -> dict[str, object]:
        """Add a sentence to a block."""
        return ctx.deps.add_sentence(
            block_id=block_id,
            after=after,
            id=id,
            markdown=markdown,
            citations=[item.model_dump() for item in citations],
        )

    @agent.tool
    def remove_sentence(ctx: RunContext[EditorSession], id: str) -> dict[str, object]:
        """Remove a sentence. The only sentence in a block is rejected."""
        return ctx.deps.remove_sentence(id=id)

    @agent.tool
    def update_sentence(
        ctx: RunContext[EditorSession],
        id: str,
        markdown: str,
    ) -> dict[str, object]:
        """Change markdown and leave citations."""
        return ctx.deps.update_sentence(id=id, markdown=markdown)

    @agent.tool
    def add_citations(
        ctx: RunContext[EditorSession],
        id: str,
        citations: list[CitationArg],
    ) -> dict[str, object]:
        """Append citations."""
        return ctx.deps.add_citations(id=id, citations=[item.model_dump() for item in citations])

    @agent.tool
    def update_citations(
        ctx: RunContext[EditorSession],
        id: str,
        citations: list[CitationArg],
    ) -> dict[str, object]:
        """Replace citations. An empty list clears them."""
        return ctx.deps.update_citations(
            id=id,
            citations=[item.model_dump() for item in citations],
        )
