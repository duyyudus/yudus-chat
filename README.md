# Yudus Chat

A minimal, chat-only web UI for local LLMs served over OpenAI-compatible APIs (llama.cpp, LM Studio, Ollama, vLLM, TabbyAPI…). See [docs/IMPLEMENTATION_PLAN.md](docs/IMPLEMENTATION_PLAN.md).

## Requirements

- Python 3.12+ and [uv](https://docs.astral.sh/uv/)
- Node.js 22+ (build time only)

## Run

```sh
cd frontend && npm ci && npm run build && cd ..
uv run yudus-chat            # http://127.0.0.1:8765
```

`npm run build` writes the SPA into `backend/yudus_chat/static/`, which the backend serves.

## Develop

Two terminals:

```sh
uv run yudus-chat            # backend on :8765
cd frontend && npm run dev   # Vite on :5173, proxies /api to :8765
```

## Checks

```sh
uv run ruff check . && uv run ruff format --check . && uv run pytest
cd frontend && npm run lint && npm run format:check && npm run typecheck && npm test
```
