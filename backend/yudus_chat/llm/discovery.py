"""Model detection: `GET {base}/models`, then server-specific extras.

`/models` gives the ids (every target server has it). What it doesn't say is filled in from
the server's own API, found once per endpoint (`kind: auto` tries them in order):

- llama.cpp: `GET {root}/props`: context size per slot, modalities, chat template caps.
- LM Studio: `GET {root}/api/v0/models`: type (llm / vlm / embeddings), context, load state.
- Ollama: `POST {root}/api/show` per model: context length and capabilities.
- vLLM: `/v1/models` already has `max_model_len`.
- TabbyAPI: known by its `owned_by`; has llama.cpp's `/props`.
"""

from __future__ import annotations

import asyncio
import re
import time
from dataclasses import asdict, dataclass, field
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx

from ..endpoint_store import Endpoint

# Model ids that are not chat models. Hidden unless the server says otherwise.
_NON_CHAT = re.compile(r"embed|rerank|bge-|e5-|minilm|whisper|tts", re.IGNORECASE)
_NON_CHAT_TYPES = {"embedding", "embeddings", "rerank", "reranker"}

# owned_by values that identify the server software.
_OWNED_BY = {
    "llamacpp": "llamacpp",
    "vllm": "vllm",
    "organization_owner": "lmstudio",
    "tabbyAPI": "tabbyapi",
}
SERVER_NAMES = {
    "llamacpp": "llama.cpp",
    "lmstudio": "LM Studio",
    "ollama": "Ollama",
    "vllm": "vLLM",
    "tabbyapi": "TabbyAPI",
}

MODELS_TIMEOUT = httpx.Timeout(8.0, connect=3.0)
# Probes for server-specific APIs: short, a missing route answers fast anyway.
PROBE_TIMEOUT = httpx.Timeout(4.0, connect=2.0)
# Models listed by an Ollama server are looked up with /api/show at most this many at once.
OLLAMA_SHOW_CONCURRENCY = 4


def api_base(base_url: str) -> str:
    """The URL that `/models` and `/chat/completions` hang off.

    A bare host (`http://localhost:8080`) gets `/v1`, which every target server serves.
    Anything with a path is used as written, so `/v1`, `/openai/v1` or `/api/v1` all work.
    """
    url = base_url.strip().rstrip("/")
    if not urlsplit(url).path:
        url += "/v1"
    return url


def server_root(base_url: str) -> str:
    """The server's own root, where `/props`, `/api/v0` and `/api/show` live."""
    parts = urlsplit(api_base(base_url))
    path = re.sub(r"/v1$", "", parts.path)
    return urlunsplit((parts.scheme, parts.netloc, path, "", "")).rstrip("/")


def auth_headers(ep: Endpoint) -> dict[str, str]:
    return {"Authorization": f"Bearer {ep.api_key}"} if ep.api_key else {}


@dataclass(slots=True)
class ModelInfo:
    id: str
    context_len: int | None = None
    vision: bool | None = None
    tools: bool | None = None
    reasoning: bool | None = None
    hidden: bool = False
    # LM Studio, TabbyAPI: "loaded" / "not-loaded". None when the server doesn't say.
    state: str | None = None


@dataclass(slots=True)
class Discovery:
    ok: bool
    latency_ms: int | None = None
    server: str | None = None
    # The server software, as detected: llamacpp | lmstudio | ollama | vllm | tabbyapi | None.
    kind: str | None = None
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


def _kind_from_owner(entries: list[dict[str, Any]]) -> str | None:
    for e in entries:
        kind = _OWNED_BY.get(str(e.get("owned_by", "")))
        if kind:
            return kind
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


# --- server-specific probes ------------------------------------------------------------
# Each returns True if the server answered as that kind (and fills in `models`), else False.
# None of them raise: a probe that fails just leaves the /models data as it was.


async def _get_json(
    client: httpx.AsyncClient, ep: Endpoint, url: str, **kw: Any
) -> dict[str, Any] | None:
    try:
        r = await client.request(
            kw.pop("method", "GET"), url, headers=auth_headers(ep), timeout=PROBE_TIMEOUT, **kw
        )
        if r.status_code != 200:
            return None
        body = r.json()
    except (httpx.HTTPError, httpx.InvalidURL, ValueError):
        return None
    return body if isinstance(body, dict) else None


def apply_llamacpp_props(models: list[ModelInfo], props: dict[str, Any]) -> None:
    settings = props.get("default_generation_settings") or {}
    # Per-slot context: what one conversation can use (n_ctx is split across parallel slots).
    n_ctx = _int(settings.get("n_ctx")) if isinstance(settings, dict) else None
    modalities = props.get("modalities") if isinstance(props.get("modalities"), dict) else {}
    caps = (
        props.get("chat_template_caps") if isinstance(props.get("chat_template_caps"), dict) else {}
    )
    template = props.get("chat_template") if isinstance(props.get("chat_template"), str) else ""
    tools = caps.get("supports_tools") if isinstance(caps.get("supports_tools"), bool) else None
    if tools is None and template:
        tools = "tools" in template
    reasoning: bool | None = None
    if template:
        reasoning = (
            "enable_thinking" in template or "<think>" in template or "reasoning" in template
        )
    if caps.get("supports_reasoning_effort") is True:
        reasoning = True
    for m in models:
        if n_ctx:
            m.context_len = n_ctx
        if "vision" in modalities:
            m.vision = bool(modalities["vision"])
        if tools is not None:
            m.tools = tools
        if reasoning is not None:
            m.reasoning = reasoning


async def probe_llamacpp(client: httpx.AsyncClient, ep: Endpoint, models: list[ModelInfo]) -> bool:
    root = server_root(ep.base_url)
    # One model: its props. Router mode (several models): `/props?model=…` for each one.
    if len(models) <= 1:
        props = await _get_json(client, ep, f"{root}/props")
        if props is None or "default_generation_settings" not in props:
            return False
        apply_llamacpp_props(models, props)
        return True

    async def one(m: ModelInfo) -> bool:
        props = await _get_json(client, ep, f"{root}/props", params={"model": m.id})
        if props is None or "default_generation_settings" not in props:
            return False
        apply_llamacpp_props([m], props)
        return True

    results = await asyncio.gather(*(one(m) for m in models))
    return any(results)


async def probe_lmstudio(client: httpx.AsyncClient, ep: Endpoint, models: list[ModelInfo]) -> bool:
    body = await _get_json(client, ep, f"{server_root(ep.base_url)}/api/v0/models")
    entries = body.get("data") if body else None
    if not isinstance(entries, list):
        return False
    by_id = {str(e.get("id")): e for e in entries if isinstance(e, dict)}
    for m in models:
        e = by_id.get(m.id)
        if not e:
            continue
        kind = str(e.get("type", "")).lower()
        if kind in _NON_CHAT_TYPES:
            m.hidden = True
        if kind == "vlm":
            m.vision = True
        elif kind == "llm" and m.vision is None:
            m.vision = False
        ctx = _int(e.get("loaded_context_length")) or _int(e.get("max_context_length"))
        if ctx:
            m.context_len = ctx
        caps = e.get("capabilities")
        if isinstance(caps, list):
            m.tools = "tool_use" in caps
        if isinstance(e.get("state"), str):
            m.state = e["state"]
    return True


def apply_ollama_show(m: ModelInfo, show: dict[str, Any]) -> None:
    caps = show.get("capabilities")
    if isinstance(caps, list):
        m.tools = "tools" in caps
        m.vision = "vision" in caps
        m.reasoning = "thinking" in caps
        if "embedding" in caps and "completion" not in caps:
            m.hidden = True
    info = show.get("model_info")
    if isinstance(info, dict):
        for k, v in info.items():
            if k.endswith(".context_length") and _int(v):
                m.context_len = _int(v)
                break
    # A context set in the Modelfile (`PARAMETER num_ctx`) is what the server actually uses.
    params = show.get("parameters")
    if isinstance(params, str):
        found = re.search(r"^num_ctx\s+(\d+)", params, re.MULTILINE)
        if found:
            m.context_len = int(found.group(1))


async def probe_ollama(client: httpx.AsyncClient, ep: Endpoint, models: list[ModelInfo]) -> bool:
    root = server_root(ep.base_url)
    version = await _get_json(client, ep, f"{root}/api/version")
    if version is None or "version" not in version:
        return False
    sem = asyncio.Semaphore(OLLAMA_SHOW_CONCURRENCY)

    async def one(m: ModelInfo) -> None:
        async with sem:
            show = await _get_json(
                client, ep, f"{root}/api/show", method="POST", json={"model": m.id}
            )
        if show:
            apply_ollama_show(m, show)

    await asyncio.gather(*(one(m) for m in models))
    return True


def apply_tabbyapi_state(entries: list[dict[str, Any]], models: list[ModelInfo]) -> None:
    """/models lists every model on disk: `meta.n_ctx` is null for those not loaded."""
    for e, m in zip(entries, models, strict=True):
        meta = e.get("meta")
        if isinstance(meta, dict) and "n_ctx" in meta:
            m.state = "loaded" if _int(meta["n_ctx"]) else "not-loaded"


async def probe_vllm(client: httpx.AsyncClient, ep: Endpoint, models: list[ModelInfo]) -> bool:
    return False  # /v1/models already has everything vLLM reports


PROBES = {
    "llamacpp": probe_llamacpp,
    "lmstudio": probe_lmstudio,
    "ollama": probe_ollama,
    "vllm": probe_vllm,
    "tabbyapi": probe_llamacpp,  # same /props; a model that isn't loaded gets an error
}
# `auto` tries these when /models gives no hint.
AUTO_ORDER = ("llamacpp", "lmstudio", "ollama")


async def detect(
    client: httpx.AsyncClient,
    ep: Endpoint,
    entries: list[dict[str, Any]],
    models: list[ModelInfo],
    remembered: str | None = None,
) -> str | None:
    """Fill `models` in from the server's own API. Returns the kind that answered."""
    if ep.kind == "generic":
        return None
    owner = _kind_from_owner(entries)
    if "tabbyapi" in (ep.kind, owner):
        apply_tabbyapi_state(entries, models)
    if ep.kind in PROBES:
        await PROBES[ep.kind](client, ep, models)
        return ep.kind
    if owner in ("vllm", "tabbyapi"):
        # Sure enough to not try the others: TabbyAPI would pass for llama.cpp.
        await PROBES[owner](client, ep, models)
        return owner
    hint = owner or remembered
    order = ([hint] if hint in PROBES else []) + [k for k in AUTO_ORDER if k != hint]
    for kind in order:
        if await PROBES[kind](client, ep, models):
            return kind
    return hint


async def discover(
    client: httpx.AsyncClient, ep: Endpoint, remembered: str | None = None
) -> Discovery:
    """List the endpoint's models. `remembered` is the kind found last time, tried first."""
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
    models = [parse_model(e) for e in entries]
    kind = await detect(client, ep, entries, models, remembered)
    return Discovery(
        ok=True,
        latency_ms=latency,
        server=SERVER_NAMES.get(kind or ""),
        kind=kind,
        models=models,
    )


# --- localhost scan --------------------------------------------------------------------

# Default ports of the servers this app targets, plus a few common alternatives.
SCAN_PORTS: list[tuple[int, str]] = [
    (8080, "llama.cpp"),
    (1234, "LM Studio"),
    (11434, "Ollama"),
    (8000, "vLLM"),
    (5000, "TabbyAPI"),
    (5001, "KoboldCpp"),
    (8001, "llama.cpp"),
    (8081, "llama.cpp"),
]
SCAN_TIMEOUT = httpx.Timeout(2.5, connect=0.8)


async def scan_localhost(
    client: httpx.AsyncClient, ports: list[tuple[int, str]] | None = None
) -> list[dict[str, Any]]:
    """OpenAI-compatible servers answering on localhost's usual ports."""

    async def one(port: int, guess: str) -> dict[str, Any] | None:
        base = f"http://127.0.0.1:{port}/v1"
        try:
            r = await client.get(f"{base}/models", timeout=SCAN_TIMEOUT)
            if r.status_code in (401, 403):
                return {
                    "base_url": base,
                    "port": port,
                    "server": guess,
                    "models": [],
                    "needs_key": True,
                }
            if r.status_code != 200:
                return None
            body = r.json()
        except (httpx.HTTPError, ValueError):
            return None
        entries = body.get("data") if isinstance(body, dict) else None
        if not isinstance(entries, list):
            return None
        ids = [str(e["id"]) for e in entries if isinstance(e, dict) and e.get("id")]
        kind = _kind_from_owner([e for e in entries if isinstance(e, dict)])
        return {
            "base_url": base,
            "port": port,
            "server": SERVER_NAMES.get(kind or "", guess),
            "models": ids,
            "needs_key": False,
        }

    found = await asyncio.gather(*(one(p, g) for p, g in (ports or SCAN_PORTS)))
    return [f for f in found if f]
