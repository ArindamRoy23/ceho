# Hot-path migrations

This tree is the hot-path Alembic history. It migrates only `ceho_core` and records versions in `public.alembic_version`. Delibero's history is `delibero/alembic` (`delibero.alembic_version`) and is not revised here.

Mapped classes in `ceho/models.py` are the schema source of truth. A model change ships with a revision in this tree in the same change. Apply it with `alembic upgrade head` from the repo root.

Do not change the database with `metadata.create_all()`, hand-written DDL outside a revision, or an edit to a live database.

Review autogenerate output before applying it. Write these by hand when autogenerate drops them: composite foreign keys, `ON DELETE SET NULL (user_id)`, check constraints, and the `updated_at` trigger.

Each environment runs `alembic upgrade head` once, from the release step, before the new app serves traffic. Tenant id 1 is the generic tenant, and that data is global to all tenants.
