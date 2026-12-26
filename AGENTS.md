# For coding agents

## Tests

- **Backend:** `uv run pytest -n 4 --dist worksteal` (about 4 minutes).
- **e2e:** build the frontend first (`npm run build` in `frontend/`), then `uv run --group e2e pytest -m e2e -n 4 --dist worksteal` (about 3 minutes).
- **Never more than 4 workers, and never both suites at once:** browser tests fail under the load. If one fails, run it again by itself before looking for a bug.
- **A single file or test:** leave out `-n` and `--dist`.
- The other checks (ruff, and the frontend's) are in [README.md](README.md#checks).
