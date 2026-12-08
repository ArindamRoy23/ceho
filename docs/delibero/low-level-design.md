# Delibero low-level design

## Status and scope

**Status:** Process, worker poll loop, control-plane store, the ingest run, the vectorize step, the memory step, the finalize step, and the access gate. Ask, topic reports, and the experimental vote are not built yet. Their behavior stays in the [high-level design](high-level-design.md). This document is where the implementation of that design is recorded, one slice at a time.

Delibero is the cold product. It reads what hot publishes and keeps reports, answers, and votes. Hot keeps accounts, membership, sessions, and media bytes.

## Why a separate process

A person asks, votes, or opens a report after the live session. That work has to start on a machine where the live session runtime is not installed. The only process that existed before this package was hot. Putting Delibero's rows in `ceho_core`, or importing `ceho.hot`, would make the cold product require the producer.

The package is the workspace member `delibero`. Its entrypoint is `delibero`. It does not depend on the root package and does not import `ceho`. The import test is the boundary: after `import delibero.main`, no `ceho` module is loaded.

`uv sync` installs the member through the root dev group so the test suite can import it. `uv sync --no-dev` does not install it. The root wheel's only package is `ceho`, which keeps `alembic`, `frontend`, and the Delibero tree out of the hot wheel. Installing this member does not install that wheel.

## Why its own database

`DELIBERO_DATABASE_URL` is the only database setting. There is no fallback to `DATABASE_URL`. A missing, empty, or whitespace value fails startup with `DELIBERO_DATABASE_URL must be configured`. A value that is not an absolute `postgresql` or `postgres` URI fails with `DELIBERO_DATABASE_URL must be an absolute postgresql URI`.

`DELIBERO_EMBEDDING_MODEL_ID`, `DELIBERO_PROMPT_VERSION`, `DELIBERO_LLM_MODEL`, `DELIBERO_TENANT_ID`, `DELIBERO_BUS_URL`, and `DELIBERO_QDRANT_URL` are required too. `DELIBERO_QDRANT_URL` is an absolute `http` or `https` URL. A missing value fails with `DELIBERO_QDRANT_URL must be configured`. Any other shape fails with `DELIBERO_QDRANT_URL must be an absolute http URL`. Each missing or blank value fails startup with `<NAME> must be configured`. `DELIBERO_POLL_INTERVAL_SECONDS` defaults to `1.0` when unset and rejects non-positive or non-numeric values with `DELIBERO_POLL_INTERVAL_SECONDS must be a positive number`. `DELIBERO_EMBEDDING_MODEL_ID` and `DELIBERO_PROMPT_VERSION` are identifiers copied onto the chunk and memory points. `DELIBERO_LLM_MODEL` is the model id passed to `pydantic_ai_litellm.LiteLLMModel` (such as an OpenRouter id `openrouter/…`). Provider API keys (such as `OPENROUTER_API_KEY`) are not stored on `Settings`; LiteLLM autodetects the configured provider's key from the environment and raises if missing, so credentials are never held by `Settings`, logged, or copied onto any point. Embedding and prompt ids do not choose a vendor. BM25 is Qdrant's full-text index on the payload (`quote` on `chunks` and `text` on `memories`). This process does not build or store a sparse vector. There is no sparse-encoder setting and no object-storage setting on this process. The text path never receives one.

The Alembic environment reads that same variable and ignores `DATABASE_URL`. Hot's history stays in `public.alembic_version` and migrates only `ceho_core`. Delibero's history is `delibero.alembic_version`. The two histories can sit on one Postgres instance during development and cannot revise each other. The operator command is:

```bash
DELIBERO_DATABASE_URL=postgresql://ceho:ceho@postgres:5432/delibero \
  uv run alembic -c delibero/alembic.ini upgrade head
```

The version table lives in the `delibero` schema so `public` gains no Delibero table. `env.py` creates that schema before Alembic creates the version table. A downgrade drops `project` and the feature schemas and leaves `delibero`, because dropping it would drop the version table while Alembic is still using it.

Startup does not call `metadata.create_all()` and does not run Alembic. The revision is the only creator of the tables. Startup opens an engine, runs `SELECT 1`, logs `process ready`, resets leftover `attempt_count` on pending steps of accepted runs back to 0, and enters the poll loop until stopped by `SIGINT` or `SIGTERM`. It does not bind a product HTTP socket.

`.env` is loaded only in `delibero.config.process_environment`. The entrypoint calls that once when it has no explicit mapping, then passes that mapping to `configure` and to `Settings.from_environment`. An explicit mapping does not load the file. Passing the mapping again does not load it again. Importing the config module does not load the file, so a caller that supplies a mapping stays off the process environment.

A driver error is logged as `database check failed` with the exception class name and no traceback. The psycopg message repeats the URL, password included. The entrypoint then logs `process exiting` with `error=database unreachable` and returns exit code 1. The connection attempt gives up after five seconds.

## Logging

The entrypoint calls `delibero.logging.configure` once with that mapping, before settings or the engine. `configure` reads `LOG_LEVEL` and sets the process-global level. It does not read `CEHO_LOG_LEVEL` and does not load `.env`. Unset means `INFO`. `debug`, `TRACE`, and an empty value are written to stderr by `configure` as `LOG_LEVEL must be DEBUG, INFO, WARNING, ERROR, or CRITICAL`. The handler is not installed, and the entrypoint returns 1 before settings or the database.

`configure` writes one stderr JSON line and attaches that handler to the `delibero` logger, SQLAlchemy, and LiteLLM. A child logger such as `delibero.main` propagates to `delibero`. Hot's `configure` does not attach `delibero`. A retried vectorize item, an audio failure, and an access denial are WARNING. An unreachable database is ERROR in the checker, because that function returns the failure to its caller, and CRITICAL in the entrypoint, because the process exits.

## The control-plane schema

Four schemas. The pipeline tables live in `delibero`. A feature issue adds tables in its own schema and does not add a table to `delibero`. The pipeline does not add a table to a feature schema.

| Schema | What it holds now |
| --- | --- |
| `delibero` | `project`, `ingest_run`, `ingest_step` |
| `delibero_topic` | nothing |
| `delibero_ask` | nothing |
| `delibero_vote` | nothing |

The empty schemas were created with `project` on purpose. Creating them there makes a feature table in `delibero` a review failure instead of a later migration that has to move rows.

`delibero.project` is one row per hot project. The listener inserts it on the first event for that project, in the same transaction as the run. The insert does not copy hot's project and does not set `latest_bus_msg_id`.

| Column | Type | Why |
| --- | --- | --- |
| `project_id` | text, primary key | The hot project id, copied as text. It is not a foreign key. Delibero must not require hot's tables to be present, and a hot id is not a bigint in this design. |
| `tenant_id` | text, not null | The tenant on the event. Same reason. |
| `latest_bus_msg_id` | bigint, null | Null until a run finishes. Accepting a run does not write it, including when the column is already set. A later finalize advances it only when the new id is greater. |
| `updated_at` | timestamptz, not null, default `now()` | Maintained by `delibero.set_updated_at` on update. Autogenerate drops triggers, so the revision creates the function and `project_set_updated_at` by hand. |

`btrim(project_id) <> ''` and `btrim(tenant_id) <> ''` reject empty and whitespace-only ids. A null `project_id` fails the primary key. A null `tenant_id` fails the not-null constraint. Ids that are not UUIDs are stored as given. Delibero does not look them up in hot.

There is no quote column, no vector column, and no user column. The quote will live on a Qdrant payload. There is no user table. The hot user id, when a later feature stores one, is text on that feature's row.

The runtime role on `DELIBERO_DATABASE_URL` is expected to hold rights on these four schemas and no rights on producer schemas. The application does not issue a query against `ceho_core`. Privilege is what makes a shared Postgres instance safe. A role that can also read `ceho_core` is the wrong role for this URL.

## Accepting a bus message

`accept_message` in `delibero.pipeline.accept` is the only writer of a new run. The process does not poll the bus yet. The caller hands over one mapping and the configured tenant. The mapping carries `bus_msg_id`, `event_id`, `event_type`, `tenant_id`, `project_id`, an optional `session_id`, and a `payload` object. Hot publishes `project_id` as the session's `channel_id` in text. Delibero copies that field and does not look it up. The listener reads that mapping. It does not import `ceho.hot` or `ceho.models`, and it does not open a connection of its own, so it cannot reach the producer's database.

`bus_msg_id` has to be an `int`. A bool, a float, or a string is not a run. `event_id`, `event_type`, `project_id`, and `tenant_id` are stored as stripped text. A missing tenant, a blank id, or any tenant other than the configured one writes no project and no run. A project row that already belongs to the other tenant is left as it was.

One transaction inserts the project if it is new, then the run, then every step. The project insert is `ON CONFLICT DO NOTHING` on `project_id`, so a later event does not change `tenant_id` or `latest_bus_msg_id`. `bus_msg_id` is the primary key and `event_id` is unique across projects. Either conflict rolls the transaction back, including a project insert that happened in that same transaction. That rollback is the success path for a redelivery: no second run, and `on_accepted` is not called. `on_recorded` runs after a run commits, including a rejected run, and after that duplicate rollback. A skipped message, such as another tenant or a blank id, does not call it. The worker then sets `delibero_accepted` to true on that queue row. The bus keeps the message and clears it on its own retention. A failed insert that is not a duplicate leaves the transaction rolled back and leaves the flag unset, so the message can be read again.

`new` is inserted `done` when the event is valid and `failed`, with `last_error`, when it is not. Later steps are inserted `pending` only for an accepted run. A failed run has no later step, so nothing on it can be claimed, and `finished_at` stays null. `attempt_count` starts at 0. Step `metadata` stays `{}`. There is no quote column, no vector column, and no payload column. `last_error` is a fixed phrase. It does not repeat the quote.

The step list is chosen from the event type:

| Event | Steps |
| --- | --- |
| `transcript.created` | `new`, `vectorize`, `memory`, `finalize` |
| `turn.revised` whose quote changed, or whose chunk is missing | `new`, `vectorize`, `memory`, `finalize` |
| `turn.revised` whose stored quote is unchanged | `new`, `finalize` |
| `turn.retracted`, `session.removed` | `new`, `delete`, `finalize` |
| `principal.removed`, `membership.changed`, `session.created`, `session.ended` | `new`, `finalize` |

An unknown type is a failed run with only `new`. It is not the short list. `session.opened` and `session.closed` are unknown. `principal.removed` stores a null `session_id` and still inserts the project when the event has one. A turn's `session_id` is taken from the message, then from the payload. `turn_index`, `session_speaker_id`, `text`, `start_at`, and `end_at` are required for `transcript.created` and `turn.revised`. The chunk records `turn_index` as `turn_id`. `start_at` equal to `end_at` is valid. `end_at` before `start_at` is not. A media pointer is optional. When `media_object_id` is set, both offsets are required, neither may be negative, and the end offset may not precede the start. Offsets without a media id are rejected. The text path does not read object storage.

Quote changes go through `ChunkPoints.quote_for_turn`. The listener compares that string to the payload `text`. No point means the quote changed. The real point store is the vectorizer. This slice tests the port with a fake.

`claim_next` claims one `pending` step of an `accepted` run whose earlier steps are all `done`, and only when `attempt_count` is 0. The update adds one to `attempt_count` and leaves the status `pending`, because the check constraint has no claimed value. A second update matches zero rows. The statement locks the candidate with `FOR UPDATE SKIP LOCKED`, so one of two workers wins. Earlier and later are the ranks `new`, then `vectorize` or `delete`, then `memory`, then `finalize`. A step behind a `pending` or `failed` predecessor is not claimable. A `done` step is not claimed again. A failed run is not claimed. A later run of the same session is not claimed while an earlier accepted run in that project and session still has a step that is not `done`. Runs with a null `session_id` share one lane per project. `finalize` is not claimed while any older accepted run in the same project has a step that is not `done`, so `latest_bus_msg_id` cannot move past an open run. `claim_step` claims one named step of one run and does not apply those two waits. Vectorize and memory use it when they already hold the message.

`record_step_failure` marks that pending step `failed`, sets `last_error`, and leaves the run `accepted`. It does not move `latest_bus_msg_id`. The attempt budget that turns a retryable failure into a failed run, and the point deletion that follows, belong to finalize. This slice does not write Qdrant and does not publish.

Logs on this path carry `bus_msg_id`, `event_id`, `event_type`, `project_id`, and `tenant_id`. They do not carry the quote. `run accepted` is INFO. `run rejected` is WARNING. A duplicate is DEBUG, `run already recorded`. A handler failure is ERROR, `step failed`.

### `delibero.ingest_run`

One row per recorded message. A duplicate key is not a second row.

| Column | Type | Why |
| --- | --- | --- |
| `bus_msg_id` | bigint, primary key | The bus message id. It is not a turn id. The same id again conflicts and returns. |
| `event_id` | text, unique, not blank | Hot can send the same event under a new message id. Uniqueness is global, not per project. |
| `event_type` | text, not blank | The type on the message, including an unknown type that was rejected. |
| `project_id` | text, references `delibero.project` | The hot project id. No `ON DELETE` action. |
| `session_id` | text, null | Set when the event has one. Null for `principal.removed`. Blank is rejected. |
| `status` | `accepted`, `done`, or `failed` | `accepted` is a run whose later steps may still be pending. `done` is unused until finalize. |
| `created_at` | timestamptz, default `now()` | Set on insert. |
| `finished_at` | timestamptz, null | Stays null in this slice. Finalize is what finishes a run. |

### `delibero.ingest_step`

One row per step. The primary key is `(run_id, step)`, so a second `vectorize` row for the same run conflicts.

| Column | Type | Why |
| --- | --- | --- |
| `run_id` | bigint, references `ingest_run.bus_msg_id` | The message this step belongs to. |
| `step` | `new`, `vectorize`, `memory`, `delete`, or `finalize` | The pipeline step. |
| `status` | `pending`, `done`, or `failed` | `new` starts `done` or `failed`. The others start `pending`. |
| `attempt_count` | int, default 0, check `>= 0` | A claim increments it from 0. That is the claim. |
| `metadata` | jsonb, default `{}` | Empty until vectorize. A finished vectorize step stores `model_id`, `prompt_version`, and `validation_passed`. An audio failure adds `audio_error` on that same object. |
| `last_error` | text, null | Set when the step is `failed`. |

The checks are written by hand in the revision. No index was added for the claim query. PostgreSQL indexes are `ingest_run_pkey`, `ingest_run_event_id_key`, and `ingest_step_pkey`. The schema test names those and no others.

## Vectorize

`vectorize` in `delibero.pipeline.vectorize.pipeline` claims each supplied message's `vectorize` step and reads the quote from that message. `delibero.pipeline.vectorize.prepare` turns the message into that item. The quote is not in PostgreSQL. The handler does not import `ceho.hot` or `ceho.models`, and it does not open object storage for a turn with no media pointer.

One batch call embeds every claimed quote, including quotes from different sessions. Each point is then upserted on its own and the write waits for acknowledgement. A failed item is removed from the batch and retried once, as its own call. The other items are still stored. A second failure marks that step `failed`, sets `last_error` to `embedding failed` or `point was not acknowledged`, and does not mark the point `ready`. `latest_bus_msg_id` is not updated.

The point id is `uuid5` of the event id under the namespace `uuid5(NAMESPACE_URL, "delibero/chunks")`. A later vectorize of the same event id overwrites that point. A different event id is a different point, even when `session_id` and `turn_id` match. The named dense vector is `text`. Optional `audio` is the same kind of named vector. They are not concatenated. Lexical match is Qdrant's BM25 full-text index on the payload field `quote`. The vectorize step does not build or store a sparse vector. The payload is `tenant_id`, `project_id`, `session_id`, `speaker_id`, `turns` (one `session_id` and `turn_id` pair), `quote`, `start_at`, `end_at`, `event_id`, `bus_msg_id`, `ready=false`, and the same `model_id`, `prompt_version`, and `validation_passed` stored on the step. A media pointer adds `media_object_id`, `media_start_offset_ms`, and `media_end_offset_ms` as they arrived. The handler does not invent a bucket path.

The step is marked `done` after the text point is acknowledged. Memory can be claimed then. `ready` stays false until finalize.

`delibero.pipeline.vectorize.audio` runs only after that, and only when the payload has a media pointer. The reader is called with the hot `media_object_id` and the two offsets. The embedding of those bytes is applied with `update_vector` of the named vector `audio`. That call does not upsert the point. A full upsert whose body contained only `audio` is refused before it is sent. A read error, a timeout, empty bytes, or an audio-write that is not acknowledged records `audio_error` on the step metadata, writes no `audio` vector, and leaves the step `done`.

A payload whose tenant or project differs from the run row writes no point. An empty quote, a missing speaker, a missing turn pair, or an end before the start fails the step with `validation_passed` false. PostgreSQL gains no quote column and no vector column.

The Qdrant request shape lives in `delibero.utils.qdrant.store`. The collection is `chunks`. Its named vectors are dense `text` and dense `audio`. Upsert is `PUT /collections/chunks/points?wait=true` and carries `text` only. The BM25 index is `PUT /collections/chunks/index?wait=true` on the payload field `quote`, with text scoring type `bm25`. The audio update is `PUT /collections/chunks/points/vectors?wait=true` and its body is only the `audio` vector. A response that is not acknowledged raises, and a failed text upsert leaves the step unfinished.

`delibero.utils.qdrant.transport` sends those requests to `DELIBERO_QDRANT_URL`. The URL is not logged. The first write creates the collection from the named vectors on that point, then creates the BM25 index. A later write of the same collection or index does not send the create again. A response that says the collection or index already exists leaves it in place. A transport failure, an empty vector, or a rejected create raises `StoreError`. Reads scroll or fetch by point id and return nothing when the collection is missing.

Logs on this path carry `event_id`, `bus_msg_id`, `session_id`, `turn_id`, and `byte_count`. They do not carry the quote or a storage credential. `vectorize started`, `point stored`, and `step done` are INFO. `item retried` and `audio failed` are WARNING. `vectorize failed` is ERROR. This module does not exit the process.

## Worker loop and orchestration

`delibero.pipeline.worker` runs the single-process ingest loop. `BusReader` in `delibero.utils.bus` reads at most one visible message per iteration. The edge implementation `PgmqBusReader` reads `pgmq.q_<queue>` on `DELIBERO_BUS_URL` and never archives or deletes messages; retention clears them. `pgmq.read` is not used. Its conditional filter keeps a message only when the JSON contains a given object, so it cannot select a missing `delibero_accepted`. The read takes the oldest row whose visibility time has passed and whose `delibero_accepted` is not true, then sets the visibility timeout and `read_ct`. A missing flag and an explicit false both stay eligible. The first read creates the partial index `q_<queue>_unaccepted` on `msg_id` for those rows, so a retained backlog is not walked to find the next message. After `on_recorded`, `mark_recorded` sets `delibero_accepted` to true on that `msg_id` and leaves the row in the queue. A mark that fails is retried on the next read of the same message. The queue name is letters, digits, and underscores, at most 47 characters. Neither `delibero.pipeline.worker`, `delibero.utils.bus`, nor `main.py` imports `ceho.hot` or `ceho.models`, and none of them queries `ceho_core`.

On startup, before the first claim, `reset_stale_claims` in `delibero.pipeline.steps` sets `attempt_count = 0` for any `pending` step belonging to an `accepted` run whose `attempt_count > 0`, recovering claims orphaned by a previous crash.

Each call to `run_iteration` reads one message from `BusReader`, hands it to `accept_message` for `DELIBERO_TENANT_ID`, and then claims a wave of at most eight session heads. One session contributes one step to a wave. A wave of one runs on the calling connection. A larger wave runs one thread per session, each with its own connection. The entrypoint builds those handlers in `delibero.pipeline.handlers`. They call `vectorize`, `write_memory`, and `finalize_run` against Qdrant at `DELIBERO_QDRANT_URL`. The worker has already set `attempt_count` to 1, and those functions claim a step only while the count is 0, so the handler releases the claim before calling them. A handler that raises `StepWaiting` puts `attempt_count` back to 0 and leaves the step `pending`. When every step in the wave waits, that iteration stops claiming, and the next poll can claim those steps. `PgmqBusReader.fetch` returns one stored message by `msg_id`, including a row already marked accepted, so a handler can read the quote the run was accepted with. The delete handler raises `delete step is not implemented` because that step is not built. When a handler returns, `mark_step_done` in `delibero.pipeline.steps` updates that pending step to `done` without touching `metadata` or `latest_bus_msg_id`, making the next step of that session claimable. When a handler raises any other error, `record_step_failure` in `delibero.pipeline.steps` marks the step `failed` and leaves the run `accepted` so later steps of that run, and later runs of that session, stay unclaimed while other sessions continue. Their `finalize` stays unclaimed until the failed step is `done`. A handler never receives a copy of the quote from PostgreSQL. Bus read errors are logged and the loop continues. Stop signals finish the claimed wave, mark those steps, and exit 0 without claiming another wave.

Logs on this path carry `bus_msg_id`, `event_id`, `event_type`, `project_id`, `tenant_id`, and `step`, and omit quotes and bus URL credentials.

## Memory

`write_memory` in `delibero.pipeline.memory` runs one Pydantic AI agent call per vectorized chunk after the `vectorize` step is `done` and the chunk point exists with `ready=false`. The audio vector is not a gate. Concerns are split into dedicated modules:

- `delibero.utils.embeddings` (`LiteLLMTextEmbedder`) wraps `litellm.embedding` using `DELIBERO_EMBEDDING_MODEL_ID` with no dependency on memory orchestration. `Embedded` and `EmbedError` are defined there.
- `delibero.pipeline.memory.types` defines domain dataclasses, errors, and protocols. `MemoryPoint`, `ChunkPoint`, and the point-id functions live in `delibero.utils.qdrant.store`.
- `delibero.pipeline.memory.browser` enforces tenant, project, and `ready=true` filtering on Qdrant reads and session turn ordering.
- `delibero.pipeline.memory.agent` (`PydanticAIMemoryCaller`) wraps `pydantic_ai_litellm.LiteLLMModel` configured with `DELIBERO_LLM_MODEL`, enforces Pydantic AI structured output (`MemoryAgentOutput`), and registers the scoped browse tools. The model returns `session_memory` text and an optional `user_memory` text. The prompt carries the quote and the previous session-memory text. It does not carry session, turn, speaker, or time fields, and the browse tools return quote or memory text only. LiteLLM autodetects provider credentials from the environment. Pydantic AI's HTTP `LiteLLMProvider` is not used.
- `delibero.pipeline.memory.validation` checks that the model returned those texts and nothing else. The worker copies session, turn, speaker, time, and `hot_user_id` from the chunk. Id, instant, and number parsing is `delibero.utils.values`.
- `delibero.pipeline.memory.points` extracts chunk context and constructs `MemoryPoint` objects.
- `delibero.pipeline.memory.repository` executes SQLAlchemy statements against the mapped models (`Project`, `IngestRun`, `IngestStep`) for run loading and step transitions.
- `delibero.pipeline.memory.pipeline` orchestrates `write_memory`.

Per-session ordering follows `turn_index` (the producer sequence, 0-based). Turn index 0 runs with no previous session memory. A later `turn_index` waits until every smaller index in the same tenant, project, and session has a `ready=true` session memory, without holding other sessions. The previous session memory passed to the agent is the `ready=true` session memory with the greatest `bus_msg_id` for that session. Tool queries (`browse_chunks` and `browse_memories`) are wrapped in `ScopedBrowser`, which filters every returned point to `ready=true` and the run's tenant and project.

`validate_memory_response` is a pure check run before any Qdrant write. `session_memory` must be non-empty text. `user_memory` is omitted, null, or non-empty text. Any other field, including `session_id`, `turn_id`, `turns`, `speaker_id`, and `hot_user_id`, is rejected. A user memory is stored for the chunk's speaker, and its `hot_user_id` is the one already on the event. The stored `turns` pair is that chunk's session and turn. Any failure writes zero points, leaves the chunk untouched, and marks the `memory` step `failed`.

On success, the handler embeds the memory texts via `litellm.embedding` and upserts one session point and at most one user point to Qdrant's `memories` collection (`PUT /collections/memories/points?wait=true`). Point ids are UUIDv5 of `event_id`, `kind`, and `speaker_id` under `uuid5(NAMESPACE_URL, "delibero/memories")`. The only named vector is dense `text` (no `audio` and no sparse vector). Lexical match is Qdrant's BM25 full-text index on the payload field `text` (`PUT /collections/memories/index?wait=true`, text scoring type `bm25`). The memory step does not build or store a sparse vector. Both points carry `ready=false`, `chunk_id`, and `model_id`, `prompt_version`, and `validation_passed` matching the step metadata. `OPENROUTER_API_KEY` is never stored on a point or logged. If a point write is not acknowledged, the step stays not-done so finalize cannot claim it. This step never sets `ready=true` and never updates `latest_bus_msg_id`.

Logs on this path carry `event_id`, `session_id`, `turn_id`, and `speaker_id`, and omit memory text, quotes, prompts, and credentials.

## Finalize and attempt budget

`finalize_run` in `delibero.pipeline.finalize` finishes an accepted run once every earlier step (`new`, `vectorize`, `memory`, `delete`) is `done`. PostgreSQL and Qdrant do not share a transaction, so Qdrant always runs first and waits for acknowledgement (`wait=true`).

`QdrantFinalizeStore` in `delibero.utils.qdrant.store` sets `ready=true` across `chunks` and `memories` with `POST /collections/{collection}/points/payload?wait=true` filtered strictly by exact `event_id` (`event_id_filter`). A point whose quote merely contains the id stays `ready=false`. Only after Qdrant acknowledges does one PostgreSQL transaction mark `finalize` `done`, set `ingest_run.status = 'done'` and `finished_at = now()`, and advance `delibero.project.latest_bus_msg_id` with `WHERE project_id = :project_id AND (latest_bus_msg_id IS NULL OR latest_bus_msg_id < :run_id)`. A smaller or equal id matches zero rows, so `latest_bus_msg_id` never moves backward and `updated_at` is not bumped unnecessarily.

If Qdrant does not acknowledge `set_ready`, the PostgreSQL transaction does not run. If the process crashes after Qdrant acknowledges and before PostgreSQL commits, retrying `finalize_run` idempotently sets `ready=true` again and commits once. Search queries use `ready_search_filter`, which always includes `ready=true` so unfinished points are invisible.

The attempt budget for a retryable step is 5 (`MAX_ATTEMPTS = 5`). `claim_retryable_step` claims a pending step whose predecessors are `done` and whose `attempt_count < 5`, incrementing `attempt_count`. `handle_step_failure` leaves the step `pending` (retryable) and the run `accepted` while `attempt_count < 5`, keeping points and `latest_bus_msg_id` unchanged. On the fifth failure (`attempt_count >= 5`), it deletes points by exact `event_id` across `chunks` and `memories` (`POST /collections/{collection}/points/delete?wait=true`), waits for acknowledgement, and only then marks the step and run `failed` with `finished_at = now()` while leaving `latest_bus_msg_id` unchanged. If deletion is not acknowledged, the run stays `accepted` so deletion retries. `delete_failed_run_points` repeats deletion idempotently.

Logs on this path carry `bus_msg_id`, `event_id`, `project_id`, and `attempt_count`, and omit point payloads.

## Access enforcement

`delibero.access` enforces project access strictly from the verified login presentation hot supplies on each request (`PresentedPrincipal`). Delibero has no user table, no membership table, and no foreign key to hot's account schema. `principal.removed` and `membership.changed` bus events run through `new` and `finalize` so `latest_bus_msg_id` can advance, without creating any access row or modifying stored feature records.

`require_project_access(principal, *, tenant_id, project_id)` verifies that the presentation is present, not marked `removed`, carries non-empty `tenant_id` and `hot_user_id`, matches the target `tenant_id`, and maps `project_id` to `True` in `project_memberships`. On success it returns an immutable `AuthorizedCaller` containing only the presented ids.

`guarded_entrypoint` wraps every topic, Ask, and vote handler so `require_project_access` runs before any store read or write, strips any spoofed `hot_user_id`, `user_id`, `tenant_id`, `project_id`, or `member` keys from the request body, and maps both `AccessDenied` and `ResourceNotFound` to the identical `DenialResponse(status_code=404, body={"detail": "not found"})` with no document, quote, score, or bus id. `assert_entrypoints_guarded` verifies that feature routes are wrapped by the gate.

Denial logs record `project_id` and `hot_user_id` at WARNING and omit document or quote content.

## What this slice does not decide

Removal filters, topic documents, Ask, the vote, and citation hover are specified in the high-level design and are not implemented here. Replacing a point when a revision uses a new event id belongs to the removal issue. This document grows when those issues land. It does not copy their acceptance criteria.
