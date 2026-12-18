"""Router and editor model calls. The router has no tools. The editor has the nine tools."""

from __future__ import annotations

import json
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field
from pydantic_ai import Agent, RunContext
from pydantic_ai.models import Model
from pydantic_ai_harness import StepPersistence
from pydantic_ai_litellm import LiteLLMModel

from delibero.topic.report.draft import EditorSession
from delibero.topic.run.persistence import step_persistence
from delibero.topic.types import TopicError

_ROUTER_PROMPT = (
    "Route session memories to topics. A memory may stay unassigned. "
    "Return one entry per topic_id or new subject with all its memory_ids in a single list. "
    "Never repeat a destination in the routing list. "
    "route_to_existing names a catalog topic_id. "
    "route_to_new names a new subject and is allowed only when mode is loose or agent. "
    "In strict mode, use only route_to_existing. "
    "When the catalog is empty in strict mode, return an empty routing list. "
    "When the catalog is empty in loose or agent mode, open a subject with route_to_new. "
    "Do not edit a report."
)
_EDITOR_PROMPT = (
    "Edit one topic document with the tools. "
    "Cite only memories in this packet. Put each memory_id only in memory_ids. "
    "add_block appends one sentence per new block in call order. "
    "It does not take a block id, sentence id or after. Pass only markdown and memory_ids. "
    "Both add_block and add_sentence save all supplied memory_ids as citations immediately. "
    "Do not call add_citations for those memories again. "
    "add_block returns id (block) and sentence_id. add_sentence returns the new sentence id. "
    "Use only ids from the report or earlier tool results. Wait for results before "
    "referencing new ids. Use move_block to reposition a block. "
    "Keep speaker tokens as {@speaker:<id>}. "
    "Review the draft with read_report. Its citations list shows the support already saved "
    "for each sentence (s0001, etc.). Only add missing support. "
    "If a tool fails, check the draft and correct only what is missing. "
    "Once the draft is complete, finish with accept=true in a separate step. "
    "Return accept=false if the draft is unsatisfactory."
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


def _capabilities(database_url: str | None, agent_name: str) -> list[StepPersistence] | None:
    if database_url is None:
        return None
    return [step_persistence(database_url, agent_name)]


def router_system_prompt() -> str:
    """The router instructions. Unassigned memories are allowed, and strict has no new subjects."""
    return _ROUTER_PROMPT


def editor_system_prompt() -> str:
    """The editor instructions. The model cites a memory id, not a kind."""
    return _EDITOR_PROMPT


class PydanticRouter:
    """One structured router call. It has no tools."""

    def __init__(
        self,
        model_id: str,
        *,
        model: Model | None = None,
        database_url: str | None = None,
    ) -> None:
        selected: Model = model if model is not None else LiteLLMModel(model_id)
        self._agent: Agent[None, RouterOutput] = Agent(
            selected,
            output_type=RouterOutput,
            system_prompt=_ROUTER_PROMPT,
            capabilities=_capabilities(database_url, "topic_router"),
        )

    def route(self, prompt: str) -> dict[str, object]:
        """Return the routing object. A model failure is raised to the poller."""
        result = self._agent.run_sync(prompt)
        return result.output.model_dump(mode="json")


class PydanticEditor:
    """One editor call. Tools append to the draft the poller passes in."""

    def __init__(
        self,
        model_id: str,
        *,
        model: Model | None = None,
        database_url: str | None = None,
    ) -> None:
        selected: Model = model if model is not None else LiteLLMModel(model_id)
        self._agent: Agent[EditorSession, EditorOutput] = Agent(
            selected,
            deps_type=EditorSession,
            output_type=EditorOutput,
            system_prompt=_EDITOR_PROMPT,
            capabilities=_capabilities(database_url, "topic_editor"),
        )
        _register_tools(self._agent)

    def edit(self, packet: object, session: object) -> bool:
        """Return the model's accept flag. The session holds the draft."""
        if not isinstance(session, EditorSession):
            raise TopicError("editor session is invalid")
        # Each tool must see the draft left by the preceding call in the same response.
        with self._agent.parallel_tool_call_execution_mode("sequential"):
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
        markdown: str,
        memory_ids: list[str],
    ) -> dict[str, object]:
        """Append a block with one sentence. Returns id (block) and sentence_id."""
        return ctx.deps.add_block(
            markdown=markdown,
            citations=session_citations(memory_ids),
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
        markdown: str,
        memory_ids: list[str],
    ) -> dict[str, object]:
        """Insert after a sentence in this block, or first if null. Returns the new id."""
        return ctx.deps.add_sentence(
            block_id=block_id,
            after=after,
            markdown=markdown,
            citations=session_citations(memory_ids),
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
        sentence_id: str,
        memory_ids: list[str],
    ) -> dict[str, object]:
        """Add new support to a sentence (s0001). Inserts already saved their citations."""
        result = ctx.deps.add_citations(id=sentence_id, citations=session_citations(memory_ids))
        if result.get("error") == "duplicate citation":
            return {
                **result,
                "hint": "Read the sentence's citations. Skip already cited or repeated memory ids.",
            }
        return result

    @agent.tool
    def update_citations(
        ctx: RunContext[EditorSession],
        sentence_id: str,
        memory_ids: list[str],
    ) -> dict[str, object]:
        """Replace support for a sentence (s0001). An empty list clears it."""
        return ctx.deps.update_citations(id=sentence_id, citations=session_citations(memory_ids))


def session_citations(memory_ids: list[str]) -> list[dict[str, str]]:
    """Record every cited id as a session memory. The model does not send the kind."""
    return [{"kind": "session_memory", "id": memory_id} for memory_id in memory_ids]
