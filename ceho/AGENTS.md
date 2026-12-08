# Hot path

This package is the live session runtime. The console script is `ceho-hot` (`ceho.hot.server:main`). That entrypoint calls `configure` once before other work. Other modules leave the handler alone.

Import the shared logger as `from ceho.logging import get_logger`.

## Schema

Mapped classes in `ceho/models.py` are the source of truth for the `ceho_core` schema. Tenant id 1 is the generic tenant, and that data is global to all tenants.

Migrations for this schema live in the repo-root `alembic/` tree and record versions in `public.alembic_version`. Apply them with `alembic upgrade head` from the repo root. This history migrates only `ceho_core`.

A model change ships with an Alembic revision in the same change, and with a metadata test for the composite foreign keys, check and unique constraints, and indexes that revision must carry.

## Design record

Implementation detail goes in `docs/technical/architecture/low-level-design.md`. A one-line pointer to Delibero is enough. Do not add Delibero tables, processes, or package layout to that file.

## Tests

Mirror this package under `tests/hot/`. `ceho/hot/pipeline.py` is tested in `tests/hot/test_pipeline.py`.
