"""`GET /api/export` and `POST /api/import`: a JSON backup of everything the app keeps.

Secrets stay out of the file: API keys of endpoints and search services, and MCP env / header
values (whose names are kept, so it's clear what to fill in again). Importing adds what isn't there
yet and never overwrites: chats and servers already present (same id / name) are skipped,
endpoints are matched by base URL (and by models, where several share one).

Chats come with their attachments and their tools' images, but not the files run_python wrote.
"""

from __future__ import annotations

import base64
import binascii
import logging
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from .. import endpoint_store, mcp_store, model_store, settings_store
from ..chat_files import load_images, map_images
from ..chat_store import Attachment, Chat, Chats, Message
from ..llm.discovery import api_base
from ..tools.registry import one_each
from . import mcp
from .settings import SettingsPatch

log = logging.getLogger(__name__)
router = APIRouter()

FORMAT = "yudus-chat-backup"
VERSION = 1


def _with_images(chats: Chats, m: Message) -> dict[str, Any]:
    """The message with its tools' images in it, not in files."""
    if chats.files:
        folder = chats.files.folder(m.chat_id)
        m = replace(m, tool_calls=map_images(m.tool_calls, lambda i: load_images(folder, i)))
    return m.to_json()


@router.get("/export")
async def export_all(request: Request) -> JSONResponse:
    db = request.app.state.db
    chats: Chats = request.app.state.chats
    out_chats = []
    for summary in await chats.saved.list():
        chat = await chats.saved.get(summary.id)
        if chat is None:
            continue
        out_chats.append(
            {
                **chat.to_json(),
                "messages": [_with_images(chats, m) for m in await chats.saved.messages(chat.id)],
                "attachments": [
                    {
                        "id": a.id,
                        "name": a.name,
                        "mime": a.mime,
                        "size": a.size,
                        "created_at": a.created_at,
                        "data": base64.b64encode(a.data).decode(),
                        **(
                            {"document": base64.b64encode(a.document).decode()}
                            if a.document is not None
                            else {}
                        ),
                    }
                    for a in await chats.saved.attachments(chat.id, documents=True)
                ],
            }
        )
    endpoints = [
        {k: v for k, v in ep.public().items() if k != "has_api_key"}
        for ep in await endpoint_store.list_all(db)
    ]
    overrides = [
        {"endpoint_id": o.endpoint_id, "model_id": o.model_id, **o.to_json()}
        for o in (await model_store.list_all(db)).values()
    ]
    servers = [
        {
            "name": s.name,
            "transport": s.transport,
            "command": s.command,
            "args": s.args,
            "env": dict.fromkeys(s.env, ""),
            "url": s.url,
            "headers": dict.fromkeys(s.headers, ""),
            "enabled": s.enabled,
            "tool_policy": s.tool_policy,
        }
        for s in await mcp_store.list_all(db)
    ]
    stamp = datetime.now(UTC)
    body = {
        "format": FORMAT,
        "version": VERSION,
        "exported_at": stamp.isoformat(),
        "settings": await settings_store.get_all(db),
        "endpoints": endpoints,
        "model_overrides": overrides,
        "mcp_servers": servers,
        "chats": out_chats,
    }
    name = f"yudus-chat-backup-{stamp.strftime('%Y-%m-%d')}.json"
    return JSONResponse(body, headers={"Content-Disposition": f'attachment; filename="{name}"'})


def _list(data: dict[str, Any], key: str) -> list[dict[str, Any]]:
    v = data.get(key)
    return [x for x in v if isinstance(x, dict)] if isinstance(v, list) else []


def _message(chat_id: str, m: dict[str, Any]) -> Message:
    if m.get("role") not in ("user", "assistant", "system", "tool") or not m.get("id"):
        raise ValueError("bad message")
    stats = m.get("stats") if isinstance(m.get("stats"), dict) else None
    if stats and stats.get("status") == "streaming":
        stats = {**stats, "status": "error", "error": "The reply was interrupted"}
    return Message(
        id=str(m["id"]),
        chat_id=chat_id,
        parent_id=str(m["parent_id"]) if m.get("parent_id") else None,
        role=m["role"],
        content=m.get("content") if isinstance(m.get("content"), str | list) else "",
        created_at=str(m.get("created_at") or datetime.now(UTC).isoformat()),
        reasoning=m.get("reasoning") if isinstance(m.get("reasoning"), str) else None,
        tool_calls=m.get("tool_calls") if isinstance(m.get("tool_calls"), list) else None,
        tool_call_id=m.get("tool_call_id"),
        tool_name=m.get("tool_name"),
        model_id=m.get("model_id"),
        stats=stats,
    )


@router.post("/import")
async def import_all(request: Request) -> dict[str, Any]:
    try:
        data = await request.json()
    except ValueError:
        raise HTTPException(422, "Not a JSON file") from None
    if not isinstance(data, dict) or data.get("format") != FORMAT:
        raise HTTPException(422, "Not a Yudus Chat backup")
    if int(data.get("version") or 0) > VERSION:
        raise HTTPException(422, "This backup is from a newer version of Yudus Chat")

    db = request.app.state.db
    chats: Chats = request.app.state.chats
    report: dict[str, Any] = {
        "chats": 0,
        "chats_skipped": 0,
        "endpoints": 0,
        "model_overrides": 0,
        "mcp_servers": 0,
        "settings": False,
        "errors": [],
    }

    # Settings: only the values this version knows, validated as a PUT /settings would.
    if isinstance(data.get("settings"), dict):
        try:
            patch = SettingsPatch.model_validate(data["settings"])
            changes = {
                k: v for k, v in patch.model_dump(exclude_unset=True).items() if v is not None
            }
            await settings_store.put(db, changes)
            report["settings"] = True
        except ValidationError:
            report["errors"].append("Settings were not valid and were skipped")

    # Endpoints, matched by base URL, and by models where several share the URL. Old id → id
    # here, for overrides and chats.
    here = await endpoint_store.list_all(db)
    by_url = {api_base(ep.base_url): ep.id for ep in here}
    existing = {(api_base(ep.base_url), tuple(ep.models)): ep.id for ep in here}
    ids: dict[str, str] = {}
    for e in _list(data, "endpoints"):
        url = str(e.get("base_url") or "").strip().rstrip("/")
        if not url.startswith(("http://", "https://")):
            continue
        listed = e.get("models")
        models = [m for m in listed if m and isinstance(m, str)] if isinstance(listed, list) else []
        key = (api_base(url), tuple(models))
        if key not in existing and key[0] in by_url:
            existing[key] = by_url[key[0]]
        if key not in existing:
            kind = e.get("kind") if e.get("kind") in endpoint_store.KINDS else "auto"
            ep = await endpoint_store.create(
                db,
                name=str(e.get("name") or "")[:100],
                base_url=url,
                enabled=bool(e.get("enabled", True)),
                kind=kind,
                models=models,
            )
            existing[key] = ep.id
            report["endpoints"] += 1
        if e.get("id"):
            ids[str(e["id"])] = existing[key]

    for o in _list(data, "model_overrides"):
        endpoint_id = ids.get(str(o.get("endpoint_id")))
        if not endpoint_id or not o.get("model_id"):
            continue
        saved = await model_store.put(
            db,
            model_store.Override(
                endpoint_id=endpoint_id,
                model_id=str(o["model_id"]),
                hidden=o.get("hidden") if isinstance(o.get("hidden"), bool) else None,
                context_len=o.get("context_len") if isinstance(o.get("context_len"), int) else None,
                caps=o.get("caps") if isinstance(o.get("caps"), dict) else {},
                params=o.get("params") if isinstance(o.get("params"), dict) else {},
            ),
        )
        report["model_overrides"] += saved is not None

    added_server = False
    for s in _list(data, "mcp_servers"):
        try:
            name = mcp_store.valid_name(str(s.get("name") or ""))
        except ValueError:
            continue
        if await mcp_store.name_taken(db, name) or s.get("transport") not in ("stdio", "http"):
            continue
        env = {str(k): "" for k in (s.get("env") or {})}
        headers = {str(k): "" for k in (s.get("headers") or {})}
        await mcp_store.create(
            db,
            name=name,
            transport=s["transport"],
            command=s.get("command"),
            args=[str(a) for a in s.get("args") or []],
            env=env,
            url=s.get("url"),
            headers=headers,
            # Secrets aren't in the backup: a server that needs them waits until they're set.
            enabled=bool(s.get("enabled", True)) and not env and not headers,
            tool_policy=s.get("tool_policy") if isinstance(s.get("tool_policy"), dict) else {},
        )
        report["mcp_servers"] += 1
        added_server = True
    if added_server:
        await mcp.sync(request)

    for c in _list(data, "chats"):
        chat_id = str(c.get("id") or "")
        if not chat_id or await chats.saved.get(chat_id) is not None:
            report["chats_skipped"] += 1
            continue
        try:
            chat = Chat(
                id=chat_id,
                title=str(c.get("title") or "")[:200],
                created_at=str(c.get("created_at") or datetime.now(UTC).isoformat()),
                updated_at=str(c.get("updated_at") or c.get("created_at") or ""),
                endpoint_id=ids.get(str(c.get("endpoint_id")), c.get("endpoint_id")),
                model_id=c.get("model_id"),
                system_prompt=c.get("system_prompt"),
                params=c.get("params") if isinstance(c.get("params"), dict) else {},
                tools=c.get("tools") if isinstance(c.get("tools"), dict) else None,
                skills=(
                    {str(k): v is True for k, v in c["skills"].items()}
                    if isinstance(c.get("skills"), dict)
                    else None
                ),
                allow_tools=one_each([str(t) for t in c.get("allow_tools") or []]),
                active_leaf_id=c.get("active_leaf_id"),
                pinned=c.get("pinned") is True,
            )
            messages = [_message(chat_id, m) for m in _list(c, "messages")]
            attachments = []
            for a in _list(c, "attachments"):
                raw = base64.b64decode(str(a.get("data") or ""), validate=True)
                document = (
                    base64.b64decode(str(a["document"]), validate=True)
                    if a.get("document")
                    else None
                )
                attachments.append(
                    Attachment(
                        id=str(a["id"]),
                        chat_id=chat_id,
                        name=str(a.get("name") or "file"),
                        mime=str(a.get("mime") or "text/plain"),
                        size=len(raw if document is None else document),
                        data=raw,
                        document=document,
                        created_at=str(a.get("created_at") or chat.created_at),
                    )
                )
            await chats.saved.import_chat(chat, messages, attachments)
            report["chats"] += 1
        except (ValueError, KeyError, TypeError, binascii.Error) as exc:
            log.info("import: chat %s skipped: %s", chat_id, exc)
            report["errors"].append(f"Chat “{c.get('title') or chat_id}” could not be read")
        except Exception as exc:  # e.g. a message id already used by another chat
            log.info("import: chat %s failed: %s", chat_id, exc)
            report["errors"].append(f"Chat “{c.get('title') or chat_id}” could not be added")
    return report
