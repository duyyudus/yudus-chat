"""Model detection: `GET {base}/models`, plus what each server already puts in that response."""

from __future__ import annotations

import re
import time
from dataclasses import asdict, dataclass, field
from typing import Any
from urllib.parse import urlsplit

import httpx

from ..endpoint_store import Endpoint

# Model ids that are not chat models. Hidden unless the server says otherwise.
_NON_CHAT = re.compile(r"embed|rerank|bge-|e5-|minilm|whisper|tts", re.IGNORECASE)
_NON_CHAT_TYPES = {"embedding", "embeddings", "rerank", "reranker"}

# owned_by values that identify the server software.
_SERVERS = {"llamacpp": "llama.cpp", "vllm": "vLLM", "organization_owner": "LM Studio"}

MODELS_TIMEOUT = httpx.Timeout(8.0, connect=3.0)


def api_base(base_url: str) -> str:
    """The URL that `/models` and `/chat/completions` hang off.

    A bare host (`http://localhost:8080`) gets `/v1`, which every target server serves.
    Anything with a path is used as written, so `/v1`, `/openai/v1` or `/api/v1` all work.
    """
    url = base_url.strip().rstrip("/")
    if not urlsplit(url).path:
        url += "/v1"
    return url


def auth_headers(ep: Endpoint) -> dict[str, str]:
    return {"Authorization": f"Bearer {ep.api_key}"} if ep.api_key else {}


@dataclass(slots=True)
class ModelInfo:
    id: str
    context_len: int | None = None
    vision: bool | None = None
    hidden: bool = False


@dataclass(slots=True)
class Discovery:
    ok: bool
    latency_ms: int | None = None
    server: str | None = None
    error: str | None = None
    models: list[ModelInfo] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        return asdict(self)


def _int(v: object) -> int | None:
    return v if isinstance(v, int) and not isinstance(v, bool) and v > 0 else None


def parse_model(entry: dict[str, Any]) -> ModelInfo:
    model_id = str(entry.get("id", ""))
    meta = entry.get("meta") if isinstance(entry.get("meta"), dict) else {}
    context_len = (
        _int(entry.get("max_model_len"))  # vLLM
        or _int(meta.get("n_ctx"))  # llama.cpp
        or _int(entry.get("context_length"))  # OpenRouter-style, some proxies
        or _int(entry.get("max_context_length"))  # LM Studio /api/v0
    )
    vision = None
    arch = entry.get("architecture")
    if isinstance(arch, dict) and isinstance(arch.get("input_modalities"), list):
        vision = "image" in arch["input_modalities"]
    elif entry.get("type") == "vlm":
        vision = True
    kind = str(entry.get("type", "")).lower()
    hidden = kind in _NON_CHAT_TYPES or bool(_NON_CHAT.search(model_id))
    return ModelInfo(id=model_id, context_len=context_len, vision=vision, hidden=hidden)


def _server(entries: list[dict[str, Any]]) -> str | None:
    for e in entries:
        name = _SERVERS.get(str(e.get("owned_by", "")))
        if name:
            return name
    return None


def describe_error(exc: Exception) -> str:
    if isinstance(exc, httpx.ConnectError):
        return "Connection refused: is the server running?"
    if isinstance(exc, httpx.TimeoutException):
        return "Timed out"
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        if code in (401, 403):
            return f"HTTP {code}: check the API key"
        return f"HTTP {code}"
    if isinstance(exc, httpx.InvalidURL | httpx.UnsupportedProtocol):
        return "Invalid base URL"
    return str(exc) or type(exc).__name__


async def discover(client: httpx.AsyncClient, ep: Endpoint) -> Discovery:
    started = time.perf_counter()
    try:
        r = await client.get(
            f"{api_base(ep.base_url)}/models", headers=auth_headers(ep), timeout=MODELS_TIMEOUT
        )
        r.raise_for_status()
        body = r.json()
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        return Discovery(ok=False, error=describe_error(exc))
    except ValueError:
        return Discovery(ok=False, error="Not an OpenAI-compatible /models response")
    latency = round((time.perf_counter() - started) * 1000)

    entries = body.get("data") if isinstance(body, dict) else None
    if not isinstance(entries, list):
        return Discovery(ok=False, latency_ms=latency, error="No model list in /models response")
    entries = [e for e in entries if isinstance(e, dict) and e.get("id")]
    return Discovery(
        ok=True,
        latency_ms=latency,
        server=_server(entries),
        models=[parse_model(e) for e in entries],
    )
