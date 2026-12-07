# Delibero

Workspace member for the cold product. Dependencies only this package uses live in `delibero/pyproject.toml`. It depends on the root package for `ceho.logging`.

Do not import `ceho.hot` or `ceho.models`. Do not query `ceho_core`. Mapped classes have no foreign key to a producer table.

The console script is `delibero` (`delibero.main:main`). That entrypoint calls `configure` once before other work. Import the logger as `from ceho.logging import get_logger`.

## Schema

Mapped classes in `src/delibero/pipeline/models.py` are the source of truth. Control-plane tables live in the `delibero` schema. Feature schemas are `delibero_topic`, `delibero_ask`, and `delibero_vote`.

This package has its own Alembic history at `delibero/alembic`. Versions are recorded in `delibero.alembic_version`. Apply with:

```bash
uv run alembic -c delibero/alembic.ini upgrade head
```

Do not revise the hot history in the repo-root `alembic/` tree from this package. Do not change the database with `metadata.create_all()`, hand-written DDL, or an edit to a live database. Review autogenerate output, and write composite foreign keys, `ON DELETE SET NULL (user_id)`, check constraints, and the `updated_at` trigger by hand when autogenerate drops them.

`DELIBERO_DATABASE_URL` is the only database setting for this process. There is no fallback to `DATABASE_URL`.

## Design record

Implementation detail goes in `docs/delibero/low-level-design.md`. Do not add it to the hot-server LLD.

## Tests

Mirror this package under `tests/delibero/`. A model change gets a metadata test for what the revision must carry. Each required setting gets a test for its default and its clear failure message.
