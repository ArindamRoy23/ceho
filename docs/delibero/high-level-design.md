# Delibero high-level design

## Index

- [1. Document status](#1-document-status)
- [2. Shape](#2-shape)
- [3. The commit](#3-the-commit)
- [4. Processor pipeline](#4-processor-pipeline)
  - [Latest bus id](#latest-bus-id)
- [5. Chunks and the vectorizer](#5-chunks-and-the-vectorizer)
  - [Text and audio vectors](#text-and-audio-vectors)
- [6. Stores](#6-stores)
- [7. Memory](#7-memory)
- [8. Topics](#8-topics)
  - [Modes](#modes)
  - [The poller and the fingerprint](#the-poller-and-the-fingerprint)
  - [Router and editor](#router-and-editor)
  - [The document](#the-document)
  - [Citations](#citations)
- [9. Ask](#9-ask)
- [10. Removal](#10-removal)
- [11. Vote](#11-vote)

## 1. Document status

- **Status:** Design for the processor pipeline, topic reports, Ask, and an experimental vote
- **Product:** Delibero
- **Date:** 2026-12-01
- **Product definition:** [Delibero product requirements](PRD.md)
- **Implementation:** [Delibero low-level design](low-level-design.md)
- **Hot path:** The live session runtime publishes commits. This document does not extend that design.

This document records the shape agreed for the first build. The experimental vote below is not the PRD's choice list and several judges. Worker code and model choice stay out. The ingest tables are in section 6. Feature tables land in their own schemas when those features are built.

## 2. Shape

Delibero is its own process and its own store. It starts without the live session runtime installed. It does not import the producer's session or account code, it does not read the producer's tables, and it does not write the project.

Three couplings are allowed:

- The bus. Delibero consumes published events and dedupes on the event id.
- The login hot presents, when a person later asks, votes, or opens a report.
- Object storage, and only for the audio embedding. The text path never reads it.

Hot remains the owner of accounts, membership, sessions, and media bytes.

## 3. The commit

The ingest unit is one published turn. Hot emits it as `transcript.created`. The event id is the bus id. Delibero dedupes on it. The durable turn identity is the pair the event already carries: `session_id` and `turn_index`.

The payload carries `turn_index`, `session_speaker_id`, `text`, `start_at`, `end_at`, and an optional media pointer (`media_object_id` and the start and end offsets). The chunk records `turn_index` as `turn_id`. The audio bytes stay in hot's object storage. A commit with no media pointer is still a valid text commit.

A repeated delivery of the same event id changes nothing. Once the run is stored, that bus message is marked so a later poll skips it. The bus keeps the message until its own retention clears it. Citations do not point at that message. The bus assigns an increasing message id for the whole queue. That id is not a hot turn id.

## 4. Processor pipeline

Delibero has two parts. The processor pipeline accepts events and finishes the records features are allowed to read. The features are Ask, topic reports, and an experimental vote. A feature does not read a turn the pipeline has not finished.

One process polls the bus and reads the oldest visible message that is not yet marked. It branches on the event type. The first transaction inserts the run and its `new` step. `bus_msg_id` is the primary key. `event_id` is unique, because hot can send the same event again under a new message id. A redelivery does not enter the pipeline again. This transaction does not move the project's latest bus id.

A published turn then runs `vectorize`, then `memory`, then `finalize`. The audio vector is not a gate. A memory failure leaves the latest bus id where it was, and the memory step retries. A session removal or a retraction runs `delete`, then `finalize`. A revision whose quote changed runs `vectorize`, then `memory`, then `finalize`, and keeps the same `session_id` and `turn_id`. Principal and membership events make the affected records unreachable for that person. Delibero does not keep its own membership list.

Ask and the topic agent are not stages of this pipeline. They wake on their own and read finished records.

### Latest bus id

`delibero.project.latest_bus_msg_id` is the greatest bus message id whose run for that project has reached `done`. Finalize advances it when this run's id is greater. A message still in `new`, `vectorize`, or `memory` does not move it.

An answer or a vote stores the bus id it consumed. That record is behind when the project's latest id is greater, and it stays as written. A topic report does not store a bus id. The last completed topic run stores the id it judged, and opening any report compares that id with the project's latest id. A feature reads only points with `ready = true`.

## 5. Chunks and the vectorizer

The vectorizer decides what a chunk is. The first rule is one chunk per turn. A later rule may span several turns. The text span and the audio span stay the same span, and the chunk keeps the `session_id` and `turn_id` pairs it consumed.

A chunk is the embedding and memory unit. It is not a citation target. A citation names a hot turn, or a session memory that itself names hot turns.

Embedding calls are batched across whatever turns are ready, including turns from different sessions. The batch is the model call. Each chunk is stored under its own id, tenant, and session. One failed item is retried alone.

The quote, the speaker, the time span, and the media pointer live on the chunk point. A transcript citation resolves by that payload. The hover reads it from Qdrant. It does not read the bus, and it does not look the turn up in hot. PostgreSQL does not keep a copy of the quote or the vectors.

### Text and audio vectors

A chunk is one Qdrant point. Its id is a UUIDv5 of the event id, so a retry overwrites the same point. Named dense vectors are `text` and, when the media pointer is present, `audio`. The dense vectors are never concatenated. Lexical match is a BM25 full-text index on the payload `quote`. Qdrant keeps that index. The vectorizer does not store a sparse vector. The payload carries the tenant, the project, the session, the speaker, the turns, the quote, the time span, the media pointer, the event id, the bus message id, and `ready`.

The vectorize step upserts the point with `ready = false` and may omit `audio`. The audio vector is an update of that named vector on the same point. A full upsert that sent only `audio` would clear `text`, so the audio stage does not do that. A turn with no media pointer stays text-only. `ready` becomes true only in finalize.

Resolving `media_object_id` to an object and reading the bytes is the storage coupling in section 2. The pointer on the event is a hot row id. The text path does not take that dependency.

## 6. Stores

PostgreSQL holds the control plane and the feature records Delibero creates. Qdrant holds chunks and memories. There is no cache, no outbox, and no copy of the bus payload or of hot's turn rows. Topic documents stay in PostgreSQL. They are not objects in the media store.

Schemas separate the parent from the features. A feature does not create tables in `delibero`, and the pipeline does not create tables in a feature schema.

| Schema | Owns |
| --- | --- |
| `delibero` | `project`, `ingest_run`, `ingest_step` |
| `delibero_topic` | Topics and reports |
| `delibero_ask` | Answers |
| `delibero_vote` | Vote results |

### `delibero.project`

One row per hot project. The first event for that project inserts it. It stores the hot project id, not a copy of hot's project.

| Field | |
| --- | --- |
| `project_id` | text, primary key |
| `tenant_id` | text |
| `latest_bus_msg_id` | bigint, null until a run finishes |
| `updated_at` | timestamptz |

### `delibero.ingest_run`

One row per bus message. `bus_msg_id` catches a redelivery of the same message. `event_id` catches hot sending the same event again under a new message id.

| Field | |
| --- | --- |
| `bus_msg_id` | bigint, primary key |
| `event_id` | text, unique |
| `event_type` | text |
| `project_id` | text, references `delibero.project` |
| `session_id` | text, null |
| `status` | `accepted`, `done`, or `failed` |
| `created_at`, `finished_at` | timestamptz |

### `delibero.ingest_step`

One row per step of a run. The listener inserts `new` in the same transaction as the run. A worker claims a run whose `new` step is done and whose next step is not.

| Field | |
| --- | --- |
| `run_id` | bigint, references `ingest_run` |
| `step` | `new`, `vectorize`, `memory`, `delete`, or `finalize` |
| `status` | `pending`, `done`, or `failed` |
| `attempt_count` | int |
| `metadata` | jsonb. Vectorize and memory record `model_id`, `prompt_version`, and `validation_passed` here. The same object is copied onto the Qdrant payload |
| `last_error` | text, null |
| | primary key (`run_id`, `step`) |

A published turn, and a revision whose quote changed, runs `new`, then `vectorize`, then `memory`, then `finalize`. A retraction or a session removal runs `new`, then `delete`, then `finalize`.

### Qdrant

Two collections. Search reads points with `ready = true`.

`chunks`. The point id is a UUIDv5 of the event id. Named vectors are dense `text` and optional dense `audio`. BM25 is a full-text index on the payload `quote`. The payload is `tenant_id`, `project_id`, `session_id`, `speaker_id`, `turns`, `quote`, `start_at`, `end_at`, the media pointer, `event_id`, `bus_msg_id`, and `ready`.

`memories`. The point id is a UUIDv5 of the event id, the kind, and the speaker id. Named vector is dense `text`. BM25 is a full-text index on the payload `text`. Qdrant keeps that index; the memory step does not build or store a sparse vector. The payload is `kind` (`session` or `user`), `text`, `tenant_id`, `project_id`, `session_id`, `chunk_id`, `speaker_id`, `hot_user_id`, the step metadata, `event_id`, `bus_msg_id`, and `ready`.

PostgreSQL and Qdrant do not share a transaction. Qdrant is written first, with ids that a retry overwrites. Every Qdrant call waits for acknowledgement.

1. Vectorize upserts the chunk point with `ready = false`.
2. Memory upserts the memory points with `ready = false`.
3. Finalize sets `ready = true` on every point with this `event_id`.
4. One PostgreSQL transaction marks the run `done` and advances `latest_bus_msg_id`.

A crash before that transaction leaves the run unfinished. The retry overwrites the same points and finishes. A run marked `failed` deletes its points by `event_id`. A delete filters Qdrant first, and the PostgreSQL transaction commits after that filter has succeeded. Repeating a delete changes nothing. Rebuilding Qdrant means embedding again from the bus, while the bus still retains the message, or calling the memory model again. Qdrant snapshots are the recovery for memories.

## 7. Memory

Memory is one agent call per chunk, after the text vector is ready. The call returns the session memory text and, optionally, one user memory text. The worker links both to the chunk it claimed. That link is the hot turn. The model does not receive or return the session, the turn, the speaker, or the times.

The previous session memory for that session is an input. It is the latest `ready` memory point for that session, ordered by `bus_msg_id`. Tools may browse the quote of a chunk and the text of a memory. They do not read hot's tables and they do not show turn ids.

```json
{ "session_memory": "…", "user_memory": "…" }
```

The session-memory text may mention another person. That mention does not create a user memory. A user memory, when the model returns one, is stored for the speaker of this chunk. A hot user id is stored only when that speaker is already linked. The agent does not invent a person from a name in the text.

Validation runs before any memory point is written. A failure writes nothing for that call and leaves the chunk point in place. The call retries.

A passing call upserts one session-memory point and at most one user-memory point per valid speaker. Finalize then marks them `ready` and advances `latest_bus_msg_id`. A second delivery of the same event id overwrites those point ids. User memories are projections for later readers. They are not a citation target. A separate page of memories about one person remains out of scope, as the PRD says.

Memory for one session runs in producer sequence, so the previous turn's memory is visible. Across sessions it runs in parallel. It is not part of the embedding batch.

## 8. Topics

A topic belongs to a project and covers every session in it. A person reads one current document. Each edit inserts a new report row. Earlier rows stay. The person does not edit the prose and does not refresh the report.

The poller writes the editions. Two agents split that work. The router assigns new session memories to topics. The editor of one topic turns that assignment into operations. The server applies the operations to the document. The tables, the document JSON, and the tool calls are in the [low-level design](low-level-design.md).

### Modes

The project has one mode. The mode chooses the catalog the router sees and whether it may open a subject.

| Mode | Catalog | What the router may return |
| --- | --- | --- |
| `strict` | Subjects a person named | Those topic ids |
| `loose` | Subjects a person named, and subjects the router has already opened | Those topic ids, and a new subject |
| `agent` | Subjects the router has already opened | Those topic ids, and a new subject |

A person naming a subject inserts an empty topic and does not call the model. A mode change leaves existing rows in place. In `strict`, a subject the router opened earlier stays stored and leaves the catalog.

### The poller and the fingerprint

The poller is the only writer. It wakes after a quiet period once the project's latest finished bus id is greater than the fingerprint of the last completed topic run.

That fingerprint is one bus id on the run, not a field on the topic. Opening a report compares the two ids in that request. A greater project id means every topic in the project is behind. No completed run means the same. A run that has not finished does not count. The fingerprint is written after the router and every editor in that run have finished. A crash leaves the previous fingerprint, and the next poll retries the same delta.

A topic the router does not name is current once the run completes. A topic created after the run stays empty until a later run, and that run only sees memories newer than the fingerprint.

The run reads ready session memories for this project whose bus id is greater than the last fingerprint. It skips other projects. It does not move the fingerprint past a message for this project whose pipeline has not finished.

### Router and editor

The router does not see a report. It sees the mode, the catalog as topic id and subject, and the new session memories. It returns assignments only. An entry is `route_to_existing` for a catalog topic id, or `route_to_new` for a new subject, and the memory ids that belong with it. It does not say how the document should change. A topic left out of the list gets no editor. The same memory id may be assigned to more than one topic. In `strict`, `route_to_new` is rejected. The server inserts an empty topic for a new subject before the editor runs.

Editors for different topics run in parallel after the routing list is stored. One editor sees one topic. Its input is that document, the memories named for it, and the session ids those memories belong to. It does not see the rest of the project's sessions or the router's prompt. It returns operations. The server writes the links.

One editor runs at a time on a topic. A second writer waits.

### The document

The document is a doubly linked list of blocks. Each block is a doubly linked list of sentences. The first and last node of each list have a null link on the outer side.

A block has a stable id. It can be added, removed, or moved. A sentence has a stable id. Its text and its citations can be updated, and the id stays. The editor never writes `prev` or `next`. The server does, and it stamps each change.

The client walks the blocks and, inside each block, the sentences. It renders that walk as markdown and strips the ids.

A person is written as `{@speaker:<session_speaker_id>}`. The editor uses that token for a speaker on a memory it was given. It does not write a display name. The stored markdown keeps the token. When hot has linked that speaker to a person, the client fills the name in at render time. Until then, the client shows the speaker as unnamed. Delibero does not read hot's account tables to make the substitution.

### Citations

A topic sentence cites a session memory. The citation is the memory id. That point carries the hot turns, so the citation ends at those turns. A user memory is not a citation target. A transcript citation, a chunk id, and a bus event id are not topic citations.

The memory id has to be in the editor's input. A memory that exists in the store and was not shown is rejected with the rest of the operations. The keys live inside the sentence node. They are not a child table, and they are not foreign keys into hot.

## 9. Ask

Ask answers one question across a project. It reads only what the pipeline has finished: turns whose text vector is stored and whose memory has been written, and the deletions the pipeline has applied.

Retrieval is one hybrid query on the `chunks` collection, filtered to `ready` points in the project. One leg is a BM25 text query on the payload `quote`. The other is the dense `text` vector. The lists are merged, and the model answers from those hits. A turn whose run is not `done` is not a candidate. A later leg may search the `audio` vector on the same point. That leg is not part of this retrieval.

The answer cites a transcript turn or a session memory. A topic sentence cites a session memory. A later finished run advances `latest_bus_msg_id` and leaves the answer as written. The answer is latest while the project's latest id is not greater. A person gets a new answer by asking again.

Ask's conversation tables are not designed here. They come from the agent package. ADK is the example: its session and event tables are brought in as that package defines them, configured into `delibero_ask`, and not placed in `delibero`. An ADK session is the Ask thread. It is not a CEHO media session. Delibero's own row in that schema only links the thread to a hot user id, `delibero.project`, an optional hot session id for a question asked during a live session, and the `latest_bus_msg_id` the answer consumed. The user is that id and nothing else. There is no user table in Delibero. Retrieval stays the whole project.

## 10. Removal

`session.removed` runs `new`, then `delete`, then `finalize`. Delete removes the chunk and memory points for that session by filter. Finalize then marks the run `done` and advances `latest_bus_msg_id`. It does not run vectorize or memory. A citation whose point is gone no longer presents that turn. The report, the answer, and the vote scores are left as written. The lookup comes back empty. The removal is a newer finished bus message for the project, so the last topic run is behind the project and the poller writes the next edition. The ingest pipeline does not write that edition.

A revision keeps the same `session_id` and `turn_id`. When the quote changed, vectorize overwrites the chunk point, memory overwrites the memory points, and finalize advances the latest bus id. A retraction uses the delete path for that one turn. The pipeline does not write a new report, a new answer, or a new vote.

## 11. Vote

Vote is an experiment. A person submits a question and no choices. Delibero does not invent choices. Every speaker is scored on one fixed scale, so the numbers compare. The scale is disagree, mixed, and agree.

The run is one call per speaker per session. The text of that call is that speaker's pipeline-finished turns in that session, in time order, and nothing said by anyone else. A member who never spoke is an empty row. A speaker whose turns the pipeline has not finished is not scored. A session longer than the model's validated context is truncated, and the score records that truncation.

The result is stored in `delibero_vote`: the question, one row per speaker and session, the score, the model's own confidence, the model id, and the bus id it consumed. That confidence is one model's number. It is not the agreement of several judges. A later finished run advances `latest_bus_msg_id` and leaves the scores as written. The result is latest while the project's latest id is not greater. Submitting the question again stores a new result.

The score does not carry citations. A later search embeds the question and queries the `text` vector filtered to that speaker and session. The hits are the nearest turns. The client shows them as retrieved, not as evidence the model cited.
