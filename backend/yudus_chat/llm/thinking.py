"""Request fields that control how much a model thinks: each kind of server has its own."""

from __future__ import annotations

from typing import Any


def think_fields(mode: str | None, model_id: str, kind: str | None) -> dict[str, Any]:
    """Request fields that switch thinking on or off. "auto" (or unset) sends nothing.

    - gpt-oss: `reasoning_effort` low / high (it can't be switched off).
    - Ollama: `reasoning_effort` none / high (its OpenAI API maps it to `think`).
    - Qwen3-style templates on llama.cpp, vLLM, LM Studio: `chat_template_kwargs.enable_thinking`.
    """
    if mode not in ("on", "off"):
        return {}
    on = mode == "on"
    if "gpt-oss" in model_id.lower():
        return {"reasoning_effort": "high" if on else "low"}
    if kind == "ollama":
        return {"reasoning_effort": "high" if on else "none"}
    return {"chat_template_kwargs": {"enable_thinking": on}}


def least_thinking(model_id: str, kind: str | None) -> dict[str, Any]:
    """As little as the model can be brought to: off, or low for templates that only know that."""
    fields = think_fields("off", model_id, kind)
    if kwargs := fields.get("chat_template_kwargs"):
        fields["chat_template_kwargs"] = {**kwargs, "reasoning_effort": "low"}
    return fields
