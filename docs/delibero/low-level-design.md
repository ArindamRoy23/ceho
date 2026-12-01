# Delibero low-level design

## Status and scope

**Status:** Process and control-plane store. The pipeline, Qdrant, Ask, topic reports, and the experimental vote are not built yet. Their behavior stays in the [high-level design](high-level-design.md). This document is where the implementation of that design is recorded, one slice at a time.

Delibero is the cold product. It reads what hot publishes and keeps reports, answers, and votes. Hot keeps accounts, membership, sessions, and media bytes.

## Why a separate process

A person asks, votes, or opens a report after the live session. That work has to start on a machine where the live session runtime is not installed. The only process that existed before this package was hot. Putting Delibero's rows in `ceho_core`, or importing `ceho.hot`, would make the cold product require the producer.

The package is the workspace member `delibero`. Its entrypoint is `delibero`. It depends on the root package for the shared logger and does not import `ceho.hot` or `ceho.models`. Importing the logger does not import the live session.

A third package that held only the logger was rejected for this slice. The logger already lives in `ceho.logging`. Moving it would touch every hot call site and would not change the runtime boundary this slice needs. The import test is the boundary: after `import delibero.main`, `ceho.hot` and `ceho.models` are absent.

`uv sync` installs the member through the root dev group so the test suite can import it. `uv sync --no-dev` does not install it. The member declares a dependency on the root package, so the root is built as a wheel whose only package is `ceho`. That keeps `alembic`, `frontend`, and the Delibero tree out of the hot wheel. Installing the member still installs the root's libraries, because that is where the logger lives. Those libraries are present on disk. They are not imported.

## Why its own database

`DELIBERO_DATABASE_URL` is the only database setting. There is no fallback to `DATABASE_URL`. A missing, empty, or whitespace value fails startup with `DELIBERO_DATABASE_URL must be configured`. A value that is not an absolute `postgresql` or `postgres` URI fails with `DELIBERO_DATABASE_URL must be an absolute postgresql URI`.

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

Four schemas, and one table.

| Schema | What it holds now |
| --- | --- |
| `delibero` | `project` |
| `delibero_topic` | nothing |
| `delibero_ask` | nothing |
| `delibero_vote` | nothing |

The empty schemas are created in this revision on purpose. A feature issue adds tables in its own schema. It does not add a table to `delibero`, and the pipeline does not add a table to a feature schema. Creating the schemas now makes that mistake a review failure instead of a later migration that has to move rows.

`delibero.project` is one row per hot project. The first event for a project will insert it. That insert is a later issue. The table is here so the insert has a target that does not copy hot's project.

| Column | Type | Why |
| --- | --- | --- |
| `project_id` | text, primary key | The hot project id, copied as text. It is not a foreign key. Delibero must not require hot's tables to be present, and a hot id is not a bigint in this design. |
| `tenant_id` | text, not null | The tenant on the event. Same reason. |
| `latest_bus_msg_id` | bigint, null | Null until a run finishes. Nothing in this slice writes it. A later finalize advances it only when the new id is greater. |
| `updated_at` | timestamptz, not null, default `now()` | Maintained by `delibero.set_updated_at` on update. Autogenerate drops triggers, so the revision creates the function and `project_set_updated_at` by hand. |

`btrim(project_id) <> ''` and `btrim(tenant_id) <> ''` reject empty and whitespace-only ids. A null `project_id` fails the primary key. A null `tenant_id` fails the not-null constraint. Ids that are not UUIDs are stored as given. Delibero does not look them up in hot.

There is no quote column, no vector column, and no user column. The quote will live on a Qdrant payload. There is no user table. The hot user id, when a later feature stores one, is text on that feature's row.

The runtime role on `DELIBERO_DATABASE_URL` is expected to hold rights on these four schemas and no rights on producer schemas. The application does not issue a query against `ceho_core`. Privilege is what makes a shared Postgres instance safe. A role that can also read `ceho_core` is the wrong role for this URL.

## What this slice does not decide

Ingest, the step machine, chunk vectors, memory, finalize, removal, access checks, topic documents, Ask, the vote, and citation hover are specified in the high-level design and are not implemented here. This document grows when those issues land. It does not copy their acceptance criteria.
