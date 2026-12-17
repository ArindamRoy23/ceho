"""Prompts. The router never sees a report. The editor sees one topic."""

from __future__ import annotations

import json
from collections.abc import Sequence

from delibero.topic.catalog.budget import memory_payload
from delibero.topic.report.document import (
    Document,
    citation_sidecar,
    heading_sentences,
    highest_issued,
    render_markdown,
)
from delibero.topic.types import SessionMemory, TopicRef

PREVIEW_BLOCKS = 32
PREVIEW_SENTENCES = 64


def router_prompt(
    *,
    mode: str,
    target_fingerprint: int,
    catalog: Sequence[TopicRef],
    memories: Sequence[SessionMemory],
) -> str:
    """The only text the router sees: mode, catalog subjects, and one memory slice."""
    body = {
        "mode": mode,
        "target_fingerprint": target_fingerprint,
        "topics": [
            {"topic_id": topic.topic_id, "subject": topic.subject, "origin": topic.origin}
            for topic in catalog
        ],
        "memories": [memory_payload(memory) for memory in memories],
    }
    return json.dumps(body, sort_keys=True)


def editor_packet(
    *,
    topic_id: str,
    subject: str,
    origin: str,
    document: Document,
    memories: Sequence[SessionMemory],
    next_block_ids: Sequence[str],
    next_sentence_ids: Sequence[str],
    budget: int,
) -> dict[str, object]:
    """One topic, the memories named for it, and the ids this call may introduce."""
    markdown, citations = _report_fields(document, budget)
    return {
        "topic_id": topic_id,
        "subject": subject,
        "origin": origin,
        "session_ids": _session_ids(memories),
        "next_block_ids": list(next_block_ids),
        "next_sentence_ids": list(next_sentence_ids),
        "report_markdown": markdown,
        "citations": citations,
        "memories": [memory_payload(memory) for memory in memories],
    }


def preview_ids(
    document: Document,
    *,
    prefix: str,
    count: int,
    floor: int = 0,
) -> list[str]:
    """Return the next ``count`` ids. The floor is the highest id this topic has issued."""
    nodes = document["blocks"] if prefix == "b" else document["sentences"]
    highest = max(floor, highest_issued(nodes, prefix))
    start = highest + 1
    return [f"{prefix}{number:04d}" for number in range(start, start + count)]


def catalog_for(mode: str, topics: Sequence[TopicRef]) -> list[TopicRef]:
    """The topics the router may name. A missing or unknown mode is strict."""
    if mode == "agent":
        origins = {"agent"}
    elif mode == "loose":
        origins = {"user", "agent"}
    else:
        origins = {"user"}
    return [topic for topic in topics if topic.origin in origins]


def _report_fields(document: Document, budget: int) -> tuple[str, list[dict[str, object]]]:
    markdown = render_markdown(document)
    if len(markdown) <= budget:
        return markdown, citation_sidecar(document)
    headings = heading_sentences(document)
    outline = render_markdown(document, headings_only=True)
    return outline, citation_sidecar(document, [str(item["id"]) for item in headings])


def _session_ids(memories: Sequence[SessionMemory]) -> list[str]:
    ordered = sorted(memories, key=lambda item: (item.bus_msg_id, item.memory_id))
    found: list[str] = []
    for memory in ordered:
        if memory.session_id not in found:
            found.append(memory.session_id)
    return found
