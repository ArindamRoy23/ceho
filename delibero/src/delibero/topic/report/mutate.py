"""Link edits. The server writes ``prev``, ``next``, and timestamps. The agent does not."""

from __future__ import annotations

from collections.abc import Sequence

from delibero.topic.report.document import Citation, Document, copy_citations
from delibero.topic.types import DraftError


def insert_block(
    document: Document,
    *,
    block_id: str,
    after: str | None,
    sentence_id: str,
    markdown: str,
    citations: Sequence[Citation],
    now: str,
) -> None:
    """Insert a block born with one sentence. ``after`` null inserts at the head."""
    if block_id in document["blocks"] or sentence_id in document["sentences"]:
        raise DraftError("id is already used")
    _require_block_after(document, after)
    document["blocks"][block_id] = {
        "prev": None,
        "next": None,
        "sentence_head": sentence_id,
        "created_at": now,
        "updated_at": now,
    }
    document["sentences"][sentence_id] = {
        "block_id": block_id,
        "markdown": markdown,
        "prev": None,
        "next": None,
        "citations": copy_citations(citations),
        "created_at": now,
        "updated_at": now,
    }
    _link_block(document, block_id, after, now)


def remove_block(document: Document, block_id: str, now: str) -> None:
    """Drop a block and its sentences, and join the neighboring blocks."""
    if block_id not in document["blocks"]:
        raise DraftError("unknown block")
    _unlink_block(document, block_id, now)
    for sentence_id in _sentence_ids(document, block_id):
        del document["sentences"][sentence_id]
    del document["blocks"][block_id]


def move_block(document: Document, *, block_id: str, after: str | None, now: str) -> None:
    """Place a block after another block, or at the head when ``after`` is null."""
    if block_id not in document["blocks"]:
        raise DraftError("unknown block")
    if after == block_id:
        raise DraftError("block cannot move after itself")
    _require_block_after(document, after)
    _unlink_block(document, block_id, now)
    _link_block(document, block_id, after, now)
    document["blocks"][block_id]["updated_at"] = now


def insert_sentence(
    document: Document,
    *,
    block_id: str,
    after: str | None,
    sentence_id: str,
    markdown: str,
    citations: Sequence[Citation],
    now: str,
) -> None:
    """Insert a sentence in a block. ``after`` null inserts at the head of that block."""
    if block_id not in document["blocks"]:
        raise DraftError("unknown block")
    if sentence_id in document["sentences"]:
        raise DraftError("id is already used")
    _require_sentence_after(document, block_id, after)
    document["sentences"][sentence_id] = {
        "block_id": block_id,
        "markdown": markdown,
        "prev": None,
        "next": None,
        "citations": copy_citations(citations),
        "created_at": now,
        "updated_at": now,
    }
    _link_sentence(document, block_id, sentence_id, after, now)


def remove_sentence(document: Document, sentence_id: str, now: str) -> None:
    """Join the neighboring sentences. The only sentence in a block stays."""
    sentence = document["sentences"].get(sentence_id)
    if sentence is None:
        raise DraftError("unknown sentence")
    block_id = sentence["block_id"]
    if len(_sentence_ids(document, block_id)) == 1:
        raise DraftError("cannot remove the only sentence")
    _unlink_sentence(document, sentence_id, now)
    del document["sentences"][sentence_id]


def update_sentence_markdown(document: Document, sentence_id: str, markdown: str, now: str) -> None:
    """Replace markdown and leave the citations and the id in place."""
    sentence = document["sentences"].get(sentence_id)
    if sentence is None:
        raise DraftError("unknown sentence")
    sentence["markdown"] = markdown
    sentence["updated_at"] = now


def add_sentence_citations(
    document: Document,
    sentence_id: str,
    citations: Sequence[Citation],
    now: str,
) -> None:
    """Append citations. A key the sentence already has is rejected."""
    sentence = document["sentences"].get(sentence_id)
    if sentence is None:
        raise DraftError("unknown sentence")
    existing = {(item["kind"], item["id"]) for item in sentence["citations"]}
    for citation in citations:
        key = (citation["kind"], citation["id"])
        if key in existing:
            raise DraftError("duplicate citation")
        existing.add(key)
    sentence["citations"] = [*sentence["citations"], *copy_citations(citations)]
    sentence["updated_at"] = now


def replace_sentence_citations(
    document: Document,
    sentence_id: str,
    citations: Sequence[Citation],
    now: str,
) -> None:
    """Replace the citation list. An empty list means the sentence has no support."""
    sentence = document["sentences"].get(sentence_id)
    if sentence is None:
        raise DraftError("unknown sentence")
    sentence["citations"] = copy_citations(citations)
    sentence["updated_at"] = now


def _sentence_ids(document: Document, block_id: str) -> list[str]:
    return [
        sentence_id
        for sentence_id, sentence in document["sentences"].items()
        if sentence["block_id"] == block_id
    ]


def _require_block_after(document: Document, after: str | None) -> None:
    if after is not None and after not in document["blocks"]:
        raise DraftError("unknown block")


def _require_sentence_after(document: Document, block_id: str, after: str | None) -> None:
    if after is None:
        return
    sentence = document["sentences"].get(after)
    if sentence is None or sentence["block_id"] != block_id:
        raise DraftError("unknown sentence")


def _unlink_block(document: Document, block_id: str, now: str) -> None:
    block = document["blocks"][block_id]
    prev = block["prev"]
    nxt = block["next"]
    if prev is None:
        document["head"] = nxt
    else:
        document["blocks"][prev]["next"] = nxt
        document["blocks"][prev]["updated_at"] = now
    if nxt is not None:
        document["blocks"][nxt]["prev"] = prev
        document["blocks"][nxt]["updated_at"] = now
    block["prev"] = None
    block["next"] = None


def _link_block(document: Document, block_id: str, after: str | None, now: str) -> None:
    block = document["blocks"][block_id]
    if after is None:
        nxt = document["head"]
        block["prev"] = None
        block["next"] = nxt
        document["head"] = block_id
    else:
        anchor = document["blocks"][after]
        nxt = anchor["next"]
        block["prev"] = after
        block["next"] = nxt
        anchor["next"] = block_id
        anchor["updated_at"] = now
    if nxt is not None:
        document["blocks"][nxt]["prev"] = block_id
        document["blocks"][nxt]["updated_at"] = now


def _link_sentence(
    document: Document,
    block_id: str,
    sentence_id: str,
    after: str | None,
    now: str,
) -> None:
    sentence = document["sentences"][sentence_id]
    block = document["blocks"][block_id]
    nxt: str | None
    if after is None:
        nxt = block["sentence_head"]
        sentence["prev"] = None
        sentence["next"] = nxt
        block["sentence_head"] = sentence_id
        block["updated_at"] = now
    else:
        anchor = document["sentences"][after]
        nxt = anchor["next"]
        sentence["prev"] = after
        sentence["next"] = nxt
        anchor["next"] = sentence_id
        anchor["updated_at"] = now
    if nxt is not None:
        document["sentences"][nxt]["prev"] = sentence_id
        document["sentences"][nxt]["updated_at"] = now


def _unlink_sentence(document: Document, sentence_id: str, now: str) -> None:
    sentence = document["sentences"][sentence_id]
    block = document["blocks"][sentence["block_id"]]
    prev = sentence["prev"]
    nxt = sentence["next"]
    if prev is None:
        if nxt is None:
            raise DraftError("cannot remove the only sentence")
        block["sentence_head"] = nxt
        block["updated_at"] = now
    else:
        document["sentences"][prev]["next"] = nxt
        document["sentences"][prev]["updated_at"] = now
    if nxt is not None:
        document["sentences"][nxt]["prev"] = prev
        document["sentences"][nxt]["updated_at"] = now
