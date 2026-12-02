# Delibero low-level design

## Status and scope

**Status:** Process, control-plane store, the ingest run, the vectorize step, and the memory step. Finalize, Ask, topic reports, and the experimental vote are not built yet. Their behavior stays in the [high-level design](high-level-design.md). This document is where the implementation of that design is recorded, one slice at a time.

Delibero is the cold product. It reads what hot publishes and keeps reports, answers, and votes. Hot keeps accounts, membership, sessions, and media bytes.

## Why a separate process

A person asks, votes, or opens a report after the live session. That work has to start on a machine where the live session runtime is not installed. The only process that existed before this package was hot. Putting Delibero's rows in `ceho_core`, or importing `ceho.hot`, would make the cold product require the producer.

The package is the workspace member `delibero`. Its entrypoint is `delibero`. It depends on the root package for the shared logger and does not import `ceho.hot` or `ceho.models`. Importing the logger does not import the live session.

A third package that held only the logger was rejected for this slice. The logger already lives in `ceho.logging`. Moving it would touch every hot call site and would not change the runtime boundary this slice needs. The import test is the boundary: after `import delibero.main`, `ceho.hot` and `ceho.models` are absent.

`uv sync` installs the member through the root dev group so the test suite can import it. `uv sync --no-dev` does not install it. The member declares a dependency on the root package, so the root is built as a wheel whose only package is `ceho`. That keeps `alembic`, `frontend`, and the Delibero tree out of the hot wheel. Installing the member still installs the root's libraries, because that is where the logger lives. Those libraries are present on disk. They are not imported.

## Why its own database

`DELIBERO_DATABASE_URL` is the only database setting. There is no fallback to `DATABASE_URL`. A missing, empty, or whitespace value fails startup with `DELIBERO_DATABASE_URL must be configured`. A value that is not an absolute `postgresql` or `postgres` URI fails with `DELIBERO_DATABASE_URL must be an absolute postgresql URI`.

`DELIBERO_EMBEDDING_MODEL_ID`, `DELIBERO_LLM_MODEL`, `OPENROUTER_API_KEY`, and `DELIBERO_PROMPT_VERSION` are required too. Each missing or blank value fails startup with `<NAME> must be configured`. `LLM_MODEL` is accepted only when `DELIBERO_LLM_MODEL` is unset. The two model ids are LiteLLM model names, including the `openrouter/` prefix. They are copied onto the points they produce. The key is not copied.

Text embeddings call `litellm.embedding`. Agent calls are Pydantic AI agents whose model is `LiteLLMModel` from `pydantic-ai-litellm`, so the chat completion goes through the same LiteLLM SDK. Pydantic AI's `LiteLLMProvider` is not used: that client talks to a proxy and does not embed. Audio embedding stays on the audio port. LiteLLM's embedding API is text. Sparse `bm25` on a memory point is a local term-frequency vector, not a model call, so there is still no sparse-encoder setting. Qdrant scores chunk quotes from a full-text index on the payload `quote`. There is no object-storage setting on this process. The text path never receives one.

The Alembic environment reads that same variable and ignores `DATABASE_URL`. Hot's history stays in `public.alembic_version` and migrates only `ceho_core`. Delibero's history is `delibero.alembic_version`. The two histories can sit on one Postgres instance during development and cannot revise each other. The operator command is:

```bash
DELIBERO_DATABASE_URL=postgresql://ceho:ceho@postgres:5432/delibero \
  uv run alembic -c delibero/alembic.ini upgrade head
```

The version table lives in the `delibero` schema so `public` gains no Delibero table. `env.py` creates that schema before Alembic creates the version table. A downgrade drops `project` and the feature schemas and leaves `delibero`, because dropping it would drop the version table while Alembic is still using it.

Startup does not call `metadata.create_all()` and does not run Alembic. The revision is the only creator of the tables. Startup opens an engine, runs `SELECT 1`, and logs `process ready`. It does not bind a socket. Later issues add the bus loop to this process.

A driver error is logged as `database check failed` with the exception class name and no traceback. The psycopg message repeats the URL, password included. The entrypoint then logs `process exiting` with `error=database unreachable` and returns exit code 1. The connection attempt gives up after five seconds.

## Logging

The entrypoint calls `configure` once, after `LOG_LEVEL` is accepted and before settings or the engine. `LOG_LEVEL` is Delibero's name. The shared logger still reads `CEHO_LOG_LEVEL`, so the entrypoint passes the accepted level in that mapping. Unset means `INFO`. `debug`, `TRACE`, and an empty value exit with `LOG_LEVEL must be DEBUG, INFO, WARNING, ERROR, or CRITICAL` and do not configure logging, open the database, or bind a socket.

`configure` attaches the `delibero` logger to the same stderr JSON handler as `ceho`. A child logger such as `delibero.main` propagates to that logger. This process has no degraded path yet, so it has no WARNING. An unreachable database is ERROR in the checker, because that function returns the failure to its caller, and CRITICAL in the entrypoint, because the process exits.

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

`accept_message` in `delibero.ingest` is the only writer of a new run. The process does not poll the bus yet. The caller hands over one mapping and the configured tenant. The mapping carries `bus_msg_id`, `event_id`, `event_type`, `tenant_id`, `project_id`, an optional `session_id`, and a `payload` object. The listener reads that mapping. It does not import `ceho.hot` or `ceho.models`, and it does not open a connection of its own, so it cannot reach the producer's database.

`bus_msg_id` has to be an `int`. A bool, a float, or a string is not a run. `event_id`, `event_type`, `project_id`, and `tenant_id` are stored as stripped text. A missing tenant, a blank id, or any tenant other than the configured one writes no project and no run. A project row that already belongs to the other tenant is left as it was.

One transaction inserts the project if it is new, then the run, then every step. The project insert is `ON CONFLICT DO NOTHING` on `project_id`, so a later event does not change `tenant_id` or `latest_bus_msg_id`. `bus_msg_id` is the primary key and `event_id` is unique across projects. Either conflict rolls the transaction back, including a project insert that happened in that same transaction. That rollback is the success path for a redelivery: no second run, and `on_accepted` is not called. The bus keeps the message and clears it on its own retention. A failed insert that is not a duplicate leaves the transaction rolled back so the message can be read again.

`new` is inserted `done` when the event is valid and `failed`, with `last_error`, when it is not. Later steps are inserted `pending` only for an accepted run. A failed run has no later step, so nothing on it can be claimed, and `finished_at` stays null. `attempt_count` starts at 0. Step `metadata` stays `{}`. There is no quote column, no vector column, and no payload column. `last_error` is a fixed phrase. It does not repeat the quote.

The step list is chosen from the event type:

| Event | Steps |
| --- | --- |
| `transcript.created` | `new`, `vectorize`, `memory`, `finalize` |
| `turn.revised` whose quote changed, or whose chunk is missing | `new`, `vectorize`, `memory`, `finalize` |
| `turn.revised` whose stored quote is unchanged | `new`, `finalize` |
| `turn.retracted`, `session.removed` | `new`, `delete`, `finalize` |
| `principal.removed`, `membership.changed`, `session.opened`, `session.closed` | `new`, `finalize` |

An unknown type is a failed run with only `new`. It is not the short list. `principal.removed` stores a null `session_id` and still inserts the project when the event has one. A turn's `session_id` is taken from the message, then from the payload. `turn_id`, `speaker`, `text`, `start`, and `end` are required for `transcript.created` and `turn.revised`. `start` equal to `end` is valid. `end` before `start` is not. A media pointer is optional. When `media_object_id` is set, both offsets are required, neither may be negative, and the end offset may not precede the start. Offsets without a media id are rejected. The text path does not read object storage.

Quote changes go through `ChunkPoints.quote_for_turn`. The listener compares that string to the payload `text`. No point means the quote changed. The real point store is the vectorizer. This slice tests the port with a fake.

`claim_next` claims one `pending` step of an `accepted` run whose earlier steps are all `done`, and only when `attempt_count` is 0. The update adds one to `attempt_count` and leaves the status `pending`, because the check constraint has no claimed value. A second update matches zero rows. The statement locks the candidate with `FOR UPDATE SKIP LOCKED`, so one of two workers wins. Earlier and later are the ranks `new`, then `vectorize` or `delete`, then `memory`, then `finalize`. A step behind a `pending` or `failed` predecessor is not claimable. A `done` step is not claimed again. A failed run is not claimed.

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

`vectorize` in `delibero.vectorize` claims each supplied message's `vectorize` step and reads the quote from that message. The quote is not in PostgreSQL. The handler does not import `ceho.hot` or `ceho.models`, and it does not open object storage for a turn with no media pointer.

One batch call embeds every claimed quote, including quotes from different sessions. Each point is then upserted on its own and the write waits for acknowledgement. A failed item is removed from the batch and retried once, as its own call. The other items are still stored. A second failure marks that step `failed`, sets `last_error` to `embedding failed` or `point was not acknowledged`, and does not mark the point `ready`. `latest_bus_msg_id` is not updated.

The point id is `uuid5` of the event id under the namespace `uuid5(NAMESPACE_URL, "delibero/chunks")`. A later vectorize of the same event id overwrites that point. A different event id is a different point, even when `session_id` and `turn_id` match. The named dense vector is `text`. Optional `audio` is the same kind of named vector. They are not concatenated. Lexical match is Qdrant's BM25 full-text index on the payload field `quote`. The vectorize step does not build or store a sparse vector. The payload is `tenant_id`, `project_id`, `session_id`, `speaker_id`, `turns` (one `session_id` and `turn_id` pair), `quote`, `start_at`, `end_at`, `event_id`, `bus_msg_id`, `ready=false`, and the same `model_id`, `prompt_version`, and `validation_passed` stored on the step. A media pointer adds `media_object_id`, `media_start_offset_ms`, and `media_end_offset_ms` as they arrived. The handler does not invent a bucket path.

The step is marked `done` after the text point is acknowledged. Memory can be claimed then. `ready` stays false until finalize.

Audio runs only after that, and only when the payload has a media pointer. The reader is called with the hot `media_object_id` and the two offsets. The embedding of those bytes is applied with `update_vector` of the named vector `audio`. That call does not upsert the point. A full upsert whose body contained only `audio` is refused before it is sent. A read error, a timeout, empty bytes, or an audio-write that is not acknowledged records `audio_error` on the step metadata, writes no `audio` vector, and leaves the step `done`.

A payload whose tenant or project differs from the run row writes no point. An empty quote, a missing speaker, a missing turn pair, or an end before the start fails the step with `validation_passed` false. PostgreSQL gains no quote column and no vector column.

The Qdrant request shape lives in `delibero.qdrant`. The collection is `chunks`. Its named vectors are dense `text` and dense `audio`. Upsert is `PUT /collections/chunks/points?wait=true` and carries `text` only. The BM25 index is `PUT /collections/chunks/index?wait=true` on the payload field `quote`, with text scoring type `bm25`. The audio update is `PUT /collections/chunks/points/vectors?wait=true` and its body is only the `audio` vector. A response that is not acknowledged raises, and a failed text upsert leaves the step unfinished.

Logs on this path carry `event_id`, `bus_msg_id`, `session_id`, `turn_id`, and `byte_count`. They do not carry the quote or a storage credential. `vectorize started`, `point stored`, and `step done` are INFO. `item retried` and `audio failed` are WARNING. `vectorize failed` is ERROR. This module does not exit the process.

## Memory

`remember` in `delibero.memory` claims a `memory` step only when the chunk point exists and every smaller `turn_index` of that session, starting at 0, already has a ready session memory. A later turn is left `pending` with `attempt_count` still 0. Another session in the same call is not held. `turn_index` comes from the event payload. The first turn is index 0 and runs with no previous memory.

The previous session memory is the ready `kind=session` point for that tenant, project, and session with the greatest `bus_msg_id`. Points that are not ready, or that belong to another session, are not that input. The agent also receives ready points of this tenant and project. A point from another tenant or project is not included. The agent is a Pydantic AI agent. Tests pass a double that returns the draft. The live agent is `pydantic_memory_model`, and its completion goes through LiteLLM.

The draft is the object in the high-level design. Unknown fields are rejected. Validation compares the draft to the chunk before any memory write: the session, the turn, and the span match; the session memory cites only this turn; there is at most one user memory and its speaker is the turn's speaker; a `hot_user_id` is stored only when the event already linked that speaker, and a different value from the model fails the call. Omission is filled from the link. The server sets `kind`. A failure writes nothing and retries the call once. The second failure marks the step `failed` with `memory call failed`, `memory validation failed`, `embedding failed`, or `point was not acknowledged`.

A passing call embeds the memory text through the text embedder, one call per chunk, not as part of the quote batch. It upserts the session point, then the optional user point, and waits for acknowledgement. The point id is a UUIDv5 of the event id, the kind, and the speaker id under `uuid5(NAMESPACE_URL, "delibero/memories")`. Named vectors are dense `text` and sparse `bm25`. The payload is `kind`, `text`, `tenant_id`, `project_id`, `session_id`, `chunk_id`, `speaker_id`, `hot_user_id` when the user point has a link, `event_id`, `bus_msg_id`, `ready=false`, and `model_id`, `prompt_version`, `validation_passed`. The step stores the same three metadata fields. `model_id` is the chat model. The chunk point is not changed. `latest_bus_msg_id` is not moved. A rejected user-point write leaves the step not `done`.

Logs on this path carry `event_id`, `bus_msg_id`, `session_id`, `turn_id`, and `speaker_id`. They do not carry the memory text or the key. `memory started`, `point stored`, `step done`, and `memory call completed` are INFO. `item retried` is WARNING. `memory failed` and `embedding failed` are ERROR. This module does not exit the process.

## What this slice does not decide

Memory points are written with `ready=false`. Finishing a run, advancing `latest_bus_msg_id`, setting `ready=true`, removal filters, access checks, topic documents, Ask, the vote, and citation hover are specified in the high-level design and are not implemented here. Replacing a point when a revision uses a new event id belongs to the removal issue. This document grows when those issues land. It does not copy their acceptance criteria.
