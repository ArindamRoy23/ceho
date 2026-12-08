# CEHO

Persistent, speaker-aware conversational runtime. The hot path lives in `ceho/`. Delibero, the cold product, is the `delibero` workspace member. The frontend is a separate tree with its own package manager.

## Git

Never commit to `main` directly. Always create a new branch and open a pull request. Follow trunk-based development. Small features, small pull requests.

## GitHub

Use the `gh` CLI through the shell for every GitHub task: issues, pull requests, reviews, checks, releases, and repository metadata. If given a GitHub URL, use `gh` to read it.

Do not call the GitHub MCP (`project-0-ceho-github` or any other GitHub MCP namespace), including discovery of those tools.

```bash
# ❌ BAD — GitHub MCP
# CallDynamicTool namespace=project-0-ceho-github toolName=create_pull_request

# ✅ GOOD — GitHub CLI
gh pr create --title "the pr title" --body "$(cat <<'EOF'
## Summary
...

EOF
)"
```

## Development lifecycle

Everything is driven by GitHub issues and pull requests.

Before writing any code, come up with a clear design on what has to happen in the issue body. Consider this as documentation of the pull request. Once the feature is ready to be implemented, create a new branch and open a pull request.

In each pull request, ensure the documentation in `docs/` has been updated to reflect the changes. The issue body is the pull request description. Keep all implementation detail in the LLD; see Documentation below.

## Documentation

`docs/contributions.md` is the product-manual policy. This section covers where implementation detail goes while the hot-server design is concentrated.

### Single technical design home

- Put all implementation detail in `docs/technical/architecture/low-level-design.md` (the LLD).
- Do not add new architecture pages for slices of that design (schema notes, process foundation, outbox shape, and similar). Update the LLD instead.
- Split a topic out of the LLD only when the team explicitly asks for a later split.
- Delibero implementation detail goes in `docs/delibero/low-level-design.md`. Do not add Delibero tables, processes, or package layout to the hot-server LLD. A one-line pointer from the hot LLD is enough.

### What other docs may hold

- `docs/technical/architecture/local-development.md` is a running memory and scratch pad. It is never committed. Make all implementation updates in the LLD.
- `docs/technical/architecture/high-level-design.md` holds product-level shape, not table-level or process-level or implementation detail.
- `docs/functional/` holds observable product behavior only, once it exists.
- Issues hold acceptance criteria. Do not copy those into the manual.

## Packages

Python code lives in one uv workspace with one `uv.lock` at the repo root. A subdirectory package is a member of that workspace. Members do not contain their own workspace.

The root package holds dependencies used across the repo. A member holds the dependencies only it uses, and it depends on the root package when it uses the shared ones. uv installs the dependency list of the package you sync. `uv sync --package <name>` installs that member, the root package, and the dependencies each declares.

Add a member when that code needs its own dependencies, entrypoint, or deployable. Until then, leave it as a module of an existing package.

- The frontend lives in this repo with its own package manager and is not a workspace member.
- Development tools stay in the root `dev` group.
- A marketplace adapter ships in its own environment and its own lockfile.

## Maintainability

Applies to hand-written logic, including tests. Not to generated code, migrations, lockfiles, or data-only modules.

### Size

- Modules: reconsider the design past 400 lines; never exceed 1000.
- Functions: reconsider past 50 lines; never exceed 100.
- Split by concern. Do not compress formatting, shorten names, or merge concerns to fit.

### Structure

- One module, one concern, even if mixed concerns would fit the limit.
- Entry functions read as a sequence of named steps.
- Prefer named intermediate values and early returns over nesting and clever one-liners.
- If a flag makes a function do two different jobs, write two functions.

### Dependencies

- Pass I/O, storage, and external clients in from the edge.
- Add an interface or extension point only when there is a real second implementation or a test needs it.
- Subtypes and implementations honor the caller's contract.

### Existing code

- Don't make an oversized module or function substantially bigger. Put new logic in a focused unit.
- Small fixes may be made in place.
- Propose larger refactors separately instead of mixing them into the change.

## Logging

Application code logs through one shared logger. The five standard levels are written on the path that needs them and stay in the source. A log-level setting chooses which of those calls are emitted. A later debug session raises the level; it does not add the calls.

The formatter builds the line only after the level check. Pass values as fields so a silenced DEBUG call stays a level check.

### Import

```python
from <package>.logging import get_logger

logger = get_logger(__name__)
```

That import is the only logger used in application code and in tests. Bind it once at module scope. Pass `__name__` so the `logger` field is the module path. Hot imports `ceho.logging`. Delibero imports `delibero.logging`. A process does not import the other process's logger.

`configure` is the only place that sets the level, the handler, and the format. Each process entrypoint calls it once before other work. Other modules leave the handler alone.

`configure` attaches third-party loggers (the server, the database, libraries) to that same handler and the same line, so the process has one format.

### Five levels

Use only `DEBUG`, `INFO`, `WARNING`, `ERROR`, and `CRITICAL`. Write the call on the path itself, with no `if` on the level or on a debug flag around it.

A module that starts, stops, branches, or talks to another system ships all five in the same change:

| Level | Call it when |
| --- | --- |
| DEBUG | The branch, size, timing, id, or per-item fact that explains a later failure |
| INFO | A lifecycle step succeeded: process up or down, job start or finish, a unit of work completed |
| WARNING | Work continued degraded: retry, dropped item, upstream error still inside the failure budget |
| ERROR | This operation failed and the caller sees the failure. Inside `except`, call `logger.exception` |
| CRITICAL | The process cannot keep serving and is exiting: startup configuration rejected, listen socket failed |

Per-item facts go to DEBUG. They are in the source for a later session and stay quiet at the default INFO level.

When a module cannot itself exit the process, its failure is ERROR, and the CRITICAL call lives in the entrypoint that exits. A pure function with no state transition and no failure mode does not log. A placeholder line that exists only to fill a level is not a log.

### Call shape

The message is a static phrase: lowercase, no trailing period, no interpolated values. Keyword arguments become JSON fields.

```python
logger.debug("item accepted", item_id=item_id, byte_count=len(payload))
logger.info("job started", job_id=job_id)
logger.warning("upstream error", job_id=job_id, error=message, fatal=fatal)
logger.exception("job failed", job_id=job_id)
logger.critical("process exiting", error=str(error))
```

Log the id that points at the record. Add `error` for a short failure string. `logger.exception` and `exc_info=True` add `exc`.

Leave out credentials, bearer tokens, signing secrets, API keys, password hashes, and raw payloads that are not needed to diagnose the event.

### Line format

`configure` writes one UTF-8 JSON object per line to stderr. `ts`, `level`, `logger`, and `msg` are always present, in that order. Call fields follow, sorted by name. `exc` is last when the call carried an exception.

```json
{"ts":"2026-10-31T09:12:03.018Z","level":"INFO","logger":"app.jobs","msg":"job started","job_id":42}
```

- `ts` is UTC, ISO-8601, millisecond precision, `Z` suffix.
- `level` is `DEBUG`, `INFO`, `WARNING`, `ERROR`, or `CRITICAL`.
- `logger` is the `__name__` passed to `get_logger`.
- `msg` is the static phrase. Identical events share it, so a query can group them.
- `exc` is `{"type","msg","trace"}`.

The default level is `INFO`. `LOG_LEVEL` overrides it. An unknown value fails startup with `LOG_LEVEL must be DEBUG, INFO, WARNING, ERROR, or CRITICAL`.

### Tests

Assert a log when the log is the contract. Use pytest `caplog` on the application logger name. Leave `configure` uncalled except in a test that asserts the JSON line.

## Database

Use SQLAlchemy for models and queries. Use Alembic for every schema change.

- Mapped classes are the schema source of truth. Put them in the `ceho_core` schema for the hot path.
- A model change ships with an Alembic revision in the same change. Apply it with `alembic upgrade head`.
- Do not change the database with `metadata.create_all()`, hand-written DDL, or an edit to a live database.
- Review autogenerate output before applying it. Write these by hand when autogenerate drops them: composite foreign keys, `ON DELETE SET NULL (user_id)`, check constraints, and the `updated_at` trigger.
- Each environment runs `alembic upgrade head` once, from the release step, before the new app serves traffic.

1 is the generic tenant id, and this data is global to all tenants.

The hot path and Delibero keep separate Alembic histories. See `ceho/AGENTS.md`, `alembic/AGENTS.md`, and `delibero/AGENTS.md`.

## Testing

### Workflow (fail first)

- Write tests before the code. List every failure case you can think of first, then see each one fail (red) before making it pass (green).
- Failure cases to cover: invalid or empty input, boundaries, missing or bad config, upstream errors and timeouts, partial failures, and state-transition violations.
- A bug fix starts with a test that fails without the fix.

### When to write tests

- Every behavior change ships with tests in the same PR.
- Test the contract a caller depends on: inputs, outputs, errors, emitted frames or events, state transitions. Do not test private helpers or pin implementation details.
- A model change gets a metadata test for what the Alembic revision must carry: composite foreign keys, check and unique constraints, indexes.
- Each required setting gets a test for its default and its clear failure message.
- Pure refactors, dependency bumps, and docs-only changes need no new tests; existing tests must pass unchanged.

### Structure

- Use `pytest`. Plain functions and `assert`; no `unittest.TestCase`.
- Mirror the package layout: `ceho/hot/pipeline.py` is tested in `tests/hot/test_pipeline.py`.
- Name tests after the behavior: `test_missing_required_setting_fails_clearly`. One behavior per test, arranged as arrange, act, assert.
- Use `@pytest.mark.parametrize` for input variations and `pytest.raises(..., match=...)` for errors.
- Annotate tests (`-> None`); ruff and mypy check them like other code.
- Manual harnesses that hit real services (e.g. `tests/hot/transcribe.py`) must not use the `test_` prefix.

### Fixtures

- Shared fixtures and fakes live in `conftest.py`, at the lowest directory that needs them. Keep a one-off helper in its test module until a second module needs it.
- Root `tests/conftest.py` has autouse fixtures that clear env vars and block network access, so a test cannot read `.env` or call out by accident.
- Prefer built-ins: `tmp_path`, `monkeypatch`, `caplog`, `capsys`. Builders are factory fixtures (`make_settings(**overrides)`).
- Keep fixtures function-scoped unless setup is expensive and the object is immutable. Avoid hidden magic: a test should be readable from its signature.

### Isolation

- Unit tests run offline: no Deepgram, S3, Postgres, or network. Pass explicit settings or use `monkeypatch.setenv`.
- Fake at the boundary (transport, STT, storage, DB session). Do not mock the code under test.
- Generate audio and other data in the test; no fixture files over a few KB.
- Async tests use `pytest-asyncio`. No real sleeps or wall-clock timing.

### Running

```bash
uv run pytest
```

Run the full suite before finishing and before opening a PR, plus the checks in Type and lint.

## Type and lint

Before finishing any change, and again before opening a pull request, check only the Python files changed on the current branch. Do not run ruff or mypy on the whole tree.

Changed files are the committed diff against `main`, plus staged, unstaged, and untracked `*.py` files. From the repo root:

```bash
base=$(git merge-base HEAD main 2>/dev/null || git merge-base HEAD origin/main)
mapfile -t files < <(
  {
    git diff --name-only --diff-filter=ACMR "$base"...HEAD
    git diff --name-only --diff-filter=ACMR HEAD
    git ls-files --others --exclude-standard
  } | grep -E '\.py$' | sort -u
)
```

If `files` is empty, skip the checks and say so. Otherwise:

```bash
uv run ruff check "${files[@]}"
uv run ruff format --check "${files[@]}"
uv run mypy --follow-imports=silent "${files[@]}"
```

Fix every failure in those files before treating the work as done or opening the pull request. Format only those files with `uv run ruff format "${files[@]}"`, then re-run the format check.

Frontend changes use the checks in `frontend/AGENTS.md`.
