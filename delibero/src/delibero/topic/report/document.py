"""The topic document: a doubly linked list of blocks, each a list of sentences."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from copy import deepcopy
from typing import TypedDict, cast

from delibero.topic.types import ChainError


class Citation(TypedDict):
    """A session-memory citation stored on a sentence."""

    kind: str
    id: str


class SentenceNode(TypedDict):
    """One sentence. The server owns ``prev``, ``next``, and the timestamps."""

    block_id: str
    markdown: str
    prev: str | None
    next: str | None
    citations: list[Citation]
    created_at: str
    updated_at: str


class BlockNode(TypedDict):
    """One block. ``sentence_head`` is the first sentence in that block."""

    prev: str | None
    next: str | None
    sentence_head: str
    created_at: str
    updated_at: str


class Document(TypedDict):
    """The current document stored on the topic row."""

    head: str | None
    blocks: dict[str, BlockNode]
    sentences: dict[str, SentenceNode]


def highest_issued(node_ids: Iterable[str], prefix: str) -> int:
    """Largest numeric id with this prefix. A missing id does not lower the result."""
    highest = 0
    for node_id in node_ids:
        if node_id.startswith(prefix) and node_id[len(prefix) :].isdigit():
            highest = max(highest, int(node_id[len(prefix) :]))
    return highest


def empty_document() -> Document:
    """Return a document with no blocks."""
    return {"head": None, "blocks": {}, "sentences": {}}


def clone_document(document: Document) -> Document:
    """Return a deep copy so a discarded draft cannot change the stored document."""
    return deepcopy(document)


def document_from_json(value: object) -> Document:
    """Read a document out of JSONB. A non-object fails closed."""
    if not isinstance(value, dict):
        raise ChainError("document is invalid")
    head = value.get("head")
    blocks = value.get("blocks")
    sentences = value.get("sentences")
    if (head is not None and not isinstance(head, str)) or not isinstance(blocks, dict):
        raise ChainError("document is invalid")
    if not isinstance(sentences, dict):
        raise ChainError("document is invalid")
    return cast(Document, {"head": head, "blocks": blocks, "sentences": sentences})


def assert_chain(document: Document) -> None:
    """Walk both lists. A cycle, a skip, a missing id, or an empty block fails."""
    if document["head"] is None:
        if document["blocks"] or document["sentences"]:
            raise ChainError("block chain is broken")
        return
    block_ids = walk_blocks(document)
    seen: set[str] = set()
    for block_id in block_ids:
        sentence_ids = walk_sentences(document, block_id)
        if not sentence_ids:
            raise ChainError("block has no sentence")
        seen.update(sentence_ids)
    if seen != set(document["sentences"]):
        raise ChainError("sentence chain is broken")


def walk_blocks(document: Document) -> list[str]:
    """Return every block id once, from ``head`` back to null."""
    return _walk(document["blocks"], document["head"], label="block")


def walk_sentences(document: Document, block_id: str) -> list[str]:
    """Return every sentence of ``block_id`` once. A mismatched ``block_id`` fails."""
    block = document["blocks"].get(block_id)
    if block is None:
        raise ChainError("block chain is broken")
    expected = {
        sentence_id
        for sentence_id, sentence in document["sentences"].items()
        if sentence["block_id"] == block_id
    }
    seen = _walk(document["sentences"], block["sentence_head"], label="sentence")
    for sentence_id in seen:
        if document["sentences"][sentence_id]["block_id"] != block_id:
            raise ChainError("sentence chain is broken")
    if set(seen) != expected:
        raise ChainError("sentence chain is broken")
    return seen


def render_markdown(document: Document, *, headings_only: bool = False) -> str:
    """Render the walk. Ids are prefixes. Links and citations stay out of the prose."""
    parts: list[str] = []
    for block_id in _walk_or_empty(document):
        parts.append(f"{{#{block_id}}}")
        for sentence_id in walk_sentences(document, block_id):
            markdown = document["sentences"][sentence_id]["markdown"]
            if headings_only and not markdown.startswith("#"):
                continue
            parts.append(f"{{#{sentence_id}}} {markdown}")
    if not parts:
        return ""
    return "\n\n".join(parts) + "\n"


def citation_sidecar(
    document: Document,
    sentence_ids: Sequence[str] | None = None,
) -> list[dict[str, object]]:
    """Return citations in walk order, or for the ids given."""
    ids = list(sentence_ids) if sentence_ids is not None else _all_sentence_ids(document)
    return [
        {"id": sentence_id, "citations": list(document["sentences"][sentence_id]["citations"])}
        for sentence_id in ids
    ]


def heading_sentences(document: Document) -> list[dict[str, object]]:
    """Return sentences whose markdown starts with ``#``, in walk order."""
    found: list[dict[str, object]] = []
    for block_id in _walk_or_empty(document):
        for sentence_id in walk_sentences(document, block_id):
            sentence = document["sentences"][sentence_id]
            if sentence["markdown"].startswith("#"):
                found.append(
                    {
                        "id": sentence_id,
                        "block_id": block_id,
                        "markdown": sentence["markdown"],
                        "citations": list(sentence["citations"]),
                    }
                )
    return found


def copy_citations(citations: Sequence[Citation]) -> list[Citation]:
    """Copy citation objects so a later edit cannot alias the stored list."""
    return [{"kind": item["kind"], "id": item["id"]} for item in citations]


def _all_sentence_ids(document: Document) -> list[str]:
    ids: list[str] = []
    for block_id in _walk_or_empty(document):
        ids.extend(walk_sentences(document, block_id))
    return ids


def _walk_or_empty(document: Document) -> list[str]:
    if document["head"] is None and not document["blocks"]:
        return []
    return walk_blocks(document)


def _walk(
    nodes: Mapping[str, Mapping[str, object]],
    head: str | None,
    *,
    label: str,
) -> list[str]:
    seen: list[str] = []
    visited: set[str] = set()
    current = head
    while current is not None:
        if current in visited or current not in nodes:
            raise ChainError(f"{label} chain is broken")
        visited.add(current)
        seen.append(current)
        nxt = nodes[current].get("next")
        if nxt is not None and not isinstance(nxt, str):
            raise ChainError(f"{label} chain is broken")
        current = nxt
    if label == "block" and len(seen) != len(nodes):
        raise ChainError("block chain is broken")
    return seen
