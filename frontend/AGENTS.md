# Frontend

This tree is not a uv workspace member. npm is its package manager (`package-lock.json`). Dependencies stay in `frontend/package.json`. Do not add them to the root `pyproject.toml` or `uv.lock`.

Python ruff and mypy do not apply here. Before finishing a change in this tree, and again before opening a pull request, run from `frontend/`:

```bash
npm run typecheck
npm run lint
npm test
```

Hand-written logic in this tree still follows the size and structure limits in the root `AGENTS.md`.
