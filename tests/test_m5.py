"""M5: server-specific detection, model overrides, think control, context tokens, attachments,
localhost scan, export / import."""

import base64
import json
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

import test_chats
from test_chats import LLM, FakeLLM, delta, send, sql
from test_tools import make_pdf
from yudus_chat import db as dbmod
from yudus_chat.chat_store import Attachment, Chat, now
from yudus_chat.endpoint_store import Endpoint
from yudus_chat.endpoint_store import list_all as list_endpoints
from yudus_chat.generation import build_body, user_content
from yudus_chat.llm.discovery import discover, scan_localhost, server_root
from yudus_chat.llm.thinking import least_thinking, think_fields
from yudus_chat.main import create_app
from yudus_chat.routes import chats

# Shared fixtures.
client, ep, llm, new_chat = test_chats.client, test_chats.ep, test_chats.llm, test_chats.new_chat

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8DwHwAFBQIAX8jx0gAAAABJRU5ErkJggg=="
)


def endpoint(kind: str = "auto", base: str = LLM) -> Endpoint:
    return Endpoint("e1", "Local", base, None, True, kind, 0, now())


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


# --- detection -------------------------------------------------------------------------


def test_server_root_strips_v1() -> None:
    assert server_root("http://h:8080") == "http://h:8080"
    assert server_root("http://h:8080/v1/") == "http://h:8080"
    assert server_root("http://h/openai/v1") == "http://h/openai"


@respx.mock
async def test_llamacpp_props_fill_in_the_model() -> None:
    respx.get(f"{LLM}/v1/models").respond(
        json={"data": [{"id": "qwen", "owned_by": "llamacpp", "meta": {"n_ctx": 65536}}]}
    )
    props = respx.get(f"{LLM}/props").respond(
        json={
            "default_generation_settings": {"n_ctx": 32768},
            "modalities": {"vision": True},
            "chat_template_caps": {"supports_tools": True, "supports_reasoning_effort": False},
            "chat_template": "{% if enable_thinking %}<think>{% endif %}",
        }
    )
    async with httpx.AsyncClient() as http:
        d = await discover(http, endpoint())
    assert props.called
    assert (d.kind, d.server) == ("llamacpp", "llama.cpp")
    [m] = d.models
    # Per-slot context wins over the model's training-time n_ctx.
    assert (m.context_len, m.vision, m.tools, m.reasoning) == (32768, True, True, True)


@respx.mock
async def test_tabbyapi_is_not_taken_for_llamacpp() -> None:
    respx.get(f"{LLM}/v1/models").respond(
        json={
            "data": [
                {"id": "loaded", "owned_by": "tabbyAPI", "meta": {"n_ctx": 32768}},
                {"id": "other", "owned_by": "tabbyAPI", "meta": {"n_ctx": None}},
            ]
        }
    )
    respx.get(f"{LLM}/props", params={"model": "loaded"}).respond(
        json={
            "default_generation_settings": {"n_ctx": 32768},
            "modalities": {"vision": True},
            "chat_template_caps": {"supports_tools": True, "supports_reasoning_effort": True},
        }
    )
    respx.get(f"{LLM}/props", params={"model": "other"}).respond(
        400, json={"detail": "model is not loaded"}
    )
    async with httpx.AsyncClient() as http:
        # Also when the server at this address was something else before.
        d = await discover(http, endpoint(), remembered="llamacpp")
    assert (d.kind, d.server) == ("tabbyapi", "TabbyAPI")
    loaded, other = d.models
    assert (loaded.context_len, loaded.vision, loaded.tools, loaded.reasoning) == (
        32768,
        True,
        True,
        True,
    )
    assert (other.context_len, other.vision, other.tools, other.reasoning) == (None,) * 4
    assert (loaded.state, other.state) == ("loaded", "not-loaded")
    assert respx.calls.call_count == 3  # the other servers' APIs aren't tried


@respx.mock
def test_automatic_name_follows_the_url_and_the_server(client: TestClient) -> None:
    for host in ("a.test:1", "a.test:2"):
        respx.get(f"http://{host}/v1/models").respond(
            json={"data": [{"id": "m", "owned_by": "tabbyAPI"}]}
        )
    respx.route(path="/props").respond(404)

    def shown() -> tuple[str, bool]:
        [e] = client.get("/api/models").json()
        return e["endpoint"]["name"], e["endpoint"]["auto_name"]

    ep = client.post("/api/endpoints", json={"base_url": "http://u:pw@a.test:1/v1"}).json()
    assert (ep["name"], ep["auto_name"]) == ("a.test:1", True)
    assert shown() == ("TabbyAPI · a.test:1", True)
    url = f"/api/endpoints/{ep['id']}"
    client.patch(url, json={"base_url": "http://a.test:2/v1"})
    assert shown() == ("TabbyAPI · a.test:2", True)
    client.patch(url, json={"name": " Mine "})
    assert shown() == ("Mine", False)
    client.patch(url, json={"name": ""})
    assert shown() == ("TabbyAPI · a.test:2", True)


async def test_names_the_app_made_up_become_automatic(monkeypatch: pytest.MonkeyPatch) -> None:
    url = "http://192.168.1.5:8001/v1"
    made_up = [
        ("llama.cpp :8001", "http://127.0.0.1:8001/v1"),
        ("LM Studio :1234", "http://127.0.0.1:1234/v1"),
        ("192.168.1.5:8001", url),
        ("192.168.1.5:8080", url),  # the port in the URL was changed later
        ("llm.test", "http://llm.test/v1"),
        ("llm.test", "https://llm.test"),
    ]
    typed = ["llama.cpp", "Desktop", "llama.cpp :8001 big", "qwen:8001", "1.5:8001", "Box :1"]
    current = dbmod.MIGRATIONS
    monkeypatch.setattr(dbmod, "MIGRATIONS", current[:5])
    conn = await dbmod.connect(None)
    try:
        for i, (name, base) in enumerate([*made_up, *((n, url) for n in typed)]):
            await conn.execute(
                "INSERT INTO endpoints (id, name, base_url, sort, created_at)"
                " VALUES (?, ?, ?, ?, '')",
                (str(i), name, base, i),
            )
        await conn.commit()
        monkeypatch.setattr(dbmod, "MIGRATIONS", current)
        await dbmod.migrate(conn)
        async with conn.execute("SELECT name FROM endpoints ORDER BY sort") as cur:
            names = [r[0] for r in await cur.fetchall()]
    finally:
        await conn.close()
    assert names == [""] * len(made_up) + typed


@respx.mock
async def test_lmstudio_and_ollama_probes() -> None:
    respx.get(f"{LLM}/v1/models").respond(
        json={"data": [{"id": "a", "owned_by": "organization_owner"}, {"id": "e"}]}
    )
    respx.get(f"{LLM}/api/v0/models").respond(
        json={
            "data": [
                {
                    "id": "a",
                    "type": "vlm",
                    "max_context_length": 8192,
                    "loaded_context_length": 4096,
                    "state": "loaded",
                    "capabilities": ["tool_use"],
                },
                {"id": "e", "type": "embeddings"},
            ]
        }
    )
    async with httpx.AsyncClient() as http:
        d = await discover(http, endpoint())
    a, e = d.models
    assert d.kind == "lmstudio"
    assert (a.vision, a.context_len, a.tools, a.state) == (True, 4096, True, "loaded")
    assert e.hidden is True

    with respx.mock:
        respx.get(f"{LLM}/v1/models").respond(json={"data": [{"id": "qwen3:8b"}]})
        respx.get(f"{LLM}/props").respond(404)
        respx.get(f"{LLM}/api/v0/models").respond(404)
        respx.get(f"{LLM}/api/version").respond(json={"version": "0.12.0"})
        show = respx.post(f"{LLM}/api/show").respond(
            json={
                "capabilities": ["completion", "tools", "thinking"],
                "model_info": {"qwen3.context_length": 40960},
                "parameters": "num_ctx 16384\ntemperature 0.6",
            }
        )
        async with httpx.AsyncClient() as http:
            d = await discover(http, endpoint())
        assert d.kind == "ollama"
        assert json.loads(show.calls.last.request.content) == {"model": "qwen3:8b"}
        [m] = d.models
        assert (m.tools, m.vision, m.reasoning, m.context_len) == (True, False, True, 16384)


@respx.mock
async def test_generic_kind_asks_only_for_models() -> None:
    respx.get(f"{LLM}/v1/models").respond(json={"data": [{"id": "m"}]})
    async with httpx.AsyncClient() as http:
        d = await discover(http, endpoint("generic"))
    assert d.ok and d.kind is None
    assert respx.calls.call_count == 1


@respx.mock
async def test_scan_finds_servers_on_localhost() -> None:
    respx.get("http://127.0.0.1:8080/v1/models").respond(
        json={"data": [{"id": "qwen", "owned_by": "llamacpp"}]}
    )
    respx.get("http://127.0.0.1:1234/v1/models").respond(401)
    respx.get("http://127.0.0.1:11434/v1/models").mock(side_effect=httpx.ConnectError("no"))
    async with httpx.AsyncClient() as http:
        found = await scan_localhost(
            http, [(8080, "llama.cpp"), (1234, "LM Studio"), (11434, "Ollama")]
        )
    assert [(f["port"], f["server"], f["models"], f["needs_key"]) for f in found] == [
        (8080, "llama.cpp", ["qwen"], False),
        (1234, "LM Studio", [], True),
    ]


# --- overrides -------------------------------------------------------------------------


def test_overrides_merge_into_the_model_list(client: TestClient) -> None:
    ep = client.post("/api/endpoints", json={"name": "L", "base_url": LLM}).json()
    with respx.mock:
        respx.get(f"{LLM}/v1/models").respond(
            json={"data": [{"id": "org/qwen", "owned_by": "vllm", "max_model_len": 8192}]}
        )
        r = client.put(
            f"/api/models/{ep['id']}/org/qwen",
            json={"context_len": 4096, "caps": {"vision": True}, "params": {"temperature": 0.3}},
        )
        assert r.status_code == 200, r.text
        [entry] = client.get("/api/models?refresh=1").json()
        [m] = entry["models"]
        assert m["id"] == "org/qwen"
        assert (m["context_len"], m["vision"]) == (4096, True)
        assert m["detected"]["context_len"] == 8192
        assert m["override"]["params"] == {"temperature": 0.3}

        # All fields unset: the override goes away.
        r = client.put(f"/api/models/{ep['id']}/org/qwen", json={})
        assert r.json()["override"] is None
        [entry] = client.get("/api/models").json()
        assert entry["models"][0]["context_len"] == 8192

    bad = client.put(f"/api/models/{ep['id']}/m", json={"params": {"extra_body": [1]}})
    assert bad.status_code == 422
    client.put(f"/api/models/{ep['id']}/m", json={"hidden": True})
    client.delete(f"/api/endpoints/{ep['id']}")
    assert sql(client, "SELECT COUNT(*) FROM model_overrides") == [(0,)]


# --- request body ----------------------------------------------------------------------


def test_think_fields_per_model_family() -> None:
    assert think_fields(None, "qwen", "llamacpp") == {}
    assert think_fields("auto", "qwen", "llamacpp") == {}
    assert think_fields("off", "qwen", "llamacpp") == {
        "chat_template_kwargs": {"enable_thinking": False}
    }
    assert think_fields("on", "openai/gpt-oss-20b", "vllm") == {"reasoning_effort": "high"}
    assert think_fields("off", "qwen3:8b", "ollama") == {"reasoning_effort": "none"}
    # Notes and summaries: low effort too, for templates that can't switch it off.
    assert least_thinking("qwen", "llamacpp") == {
        "chat_template_kwargs": {"enable_thinking": False, "reasoning_effort": "low"}
    }
    assert least_thinking("gpt-oss-20b", "vllm") == {"reasoning_effort": "low"}
    assert least_thinking("qwen3:8b", "ollama") == {"reasoning_effort": "none"}


def test_build_body_layers_params_and_extra_body() -> None:
    chat = Chat(
        id="c",
        title="",
        created_at=now(),
        updated_at=now(),
        params={"temperature": 0.9, "think": "off"},
    )
    settings = {"system_prompt": "", "params": {"temperature": 0.1, "top_p": 0.5, "top_k": 10}}
    info = {
        "kind": "llamacpp",
        "override": {
            "params": {
                "top_p": 0.8,
                "extra_body": {
                    "chat_template_kwargs": {"reasoning_effort": "high"},
                    "model": "nope",
                    "n_probs": 2,
                },
            }
        },
    }
    body = build_body(chat, settings, "qwen", [], model_info=info)
    assert body["model"] == "qwen"
    # App default < model override < chat.
    assert (body["temperature"], body["top_p"], body["top_k"]) == (0.9, 0.8, 10)
    assert body["n_probs"] == 2
    assert body["chat_template_kwargs"] == {"reasoning_effort": "high", "enable_thinking": False}
    assert "think" not in body


def test_model_instructions_end_the_system_prompt(client: TestClient) -> None:
    chat = Chat(id="c", title="", created_at=now(), updated_at=now())
    settings = {"system_prompt": "Be kind.", "params": {}}
    info = {"override": {"params": {"instructions": "No emojis."}}}
    body = build_body(chat, settings, "m", [], model_info=info)
    assert body["messages"][0] == {"role": "system", "content": "Be kind.\n\nNo emojis."}
    assert "instructions" not in body

    ep = client.post("/api/endpoints", json={"name": "L", "base_url": LLM}).json()
    r = client.put(f"/api/models/{ep['id']}/m", json={"params": {"instructions": "  Short.  "}})
    assert r.json()["override"]["params"] == {"instructions": "Short."}
    r = client.put(f"/api/models/{ep['id']}/m", json={"params": {"instructions": "  "}})
    assert r.json()["override"] is None
    assert (
        client.put(f"/api/models/{ep['id']}/m", json={"params": {"instructions": 3}}).status_code
        == 422
    )
    long = "x" * 20_001
    assert (
        client.put(f"/api/models/{ep['id']}/m", json={"params": {"instructions": long}}).status_code
        == 422
    )


def test_user_content_inlines_files_and_images() -> None:
    img = Attachment("i1", "c", "a.png", "image/png", len(PNG), PNG, now())
    txt = Attachment("t1", "c", "x.py", "text/plain", 5, b"x = 1", now())
    content = [
        {"type": "text", "text": "Look"},
        img.meta(),
        txt.meta(),
        {"type": "attachment", "id": "gone", "name": "old.txt"},
    ]
    files = {"i1": img, "t1": txt}
    parts = user_content(content, files, vision=True)
    assert parts[0]["image_url"]["url"].startswith("data:image/png;base64,")
    assert parts[1]["text"] == '<file name="x.py">\nx = 1\n</file>'
    assert "no longer available" in parts[2]["text"]
    assert parts[-1] == {"type": "text", "text": "Look"}

    # No vision: a note instead of the image, and plain text overall.
    flat = user_content(content, files, vision=False)
    assert isinstance(flat, str)
    assert "can't see images" in flat and flat.endswith("Look")
    assert user_content("plain", files) == "plain"


# --- through the API -------------------------------------------------------------------


def upload(client: TestClient, chat_id: str, name: str, data: bytes, mime: str = "") -> dict:
    r = client.post(
        f"/api/chats/{chat_id}/attachments", json={"name": name, "mime": mime, "data": b64(data)}
    )
    assert r.status_code == 201, r.text
    return r.json()


def test_document_text(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    r = client.post(
        "/api/document-text", json={"name": "a.pdf", "data": b64(make_pdf("Hello", "World"))}
    )
    text = "[PDF page 1 of 2]\nHello\n\n[PDF page 2 of 2]\nWorld"
    assert r.json() == {"text": text, "scan": False}
    r = client.post("/api/document-text", json={"name": "a.pdf", "data": b64(make_pdf(""))})
    assert r.json() == {"text": "", "scan": True}
    r = client.post("/api/document-text", json={"name": "a.pdf", "data": b64(b"%PDF-1.7 no")})
    assert r.status_code == 422 and "damaged" in r.json()["detail"]
    assert client.post("/api/document-text", json={"name": "a.pdf", "data": "?"}).status_code == 422
    monkeypatch.setattr(chats, "MAX_DOCUMENT_BYTES", 10)
    r = client.post("/api/document-text", json={"name": "a.pdf", "data": b64(make_pdf("Hello"))})
    assert r.status_code == 413


def test_attachments_reach_the_model(client: TestClient, llm: FakeLLM, new_chat, ep: dict) -> None:
    chat = new_chat()
    client.put(f"/api/models/{ep['id']}/m", json={"caps": {"vision": True}})
    img = upload(client, chat["id"], "dot.png", PNG, "image/png")
    txt = upload(client, chat["id"], "notes.md", b"# Notes\nhi", "text/markdown")
    assert (img["mime"], txt["mime"]) == ("image/png", "text/plain")

    events = send(client, chat["id"], "What is this?", attachments=[img["id"], txt["id"]])
    user = next(d for e, d in events if e == "user_message")
    assert [p["type"] for p in user["content"]] == ["text", "attachment", "attachment"]
    sent = llm.requests[-1]["messages"][-1]["content"]
    assert sent[0]["type"] == "image_url"
    assert "# Notes" in sent[1]["text"]
    assert sent[2] == {"type": "text", "text": "What is this?"}

    r = client.get(f"/api/chats/{chat['id']}/attachments/{img['id']}")
    assert r.content == PNG
    assert r.headers["content-type"] == "image/png"
    assert "sandbox" in r.headers["content-security-policy"]

    # Files only, no text: fine. The title falls back to the file names.
    llm.say("A dot.")
    events = send(client, chat["id"], "", attachments=[img["id"]])
    assert events[-1][0] in ("done", "title")

    # Not an image, not text.
    r = client.post(
        f"/api/chats/{chat['id']}/attachments",
        json={"name": "a.bin", "data": b64(b"\x00\x01\x02")},
    )
    assert r.status_code == 415
    r = client.post(
        f"/api/chats/{chat['id']}/attachments",
        json={"name": "a.svg", "mime": "image/svg+xml", "data": b64(b"<svg/>")},
    )
    assert r.status_code == 415
    r = client.post(f"/api/chats/{chat['id']}/messages", json={"content": "", "attachments": []})
    assert r.status_code == 422
    r = client.post(
        f"/api/chats/{chat['id']}/messages", json={"content": "x", "attachments": ["nope"]}
    )
    assert r.status_code == 422

    client.delete(f"/api/chats/{chat['id']}")
    assert sql(client, "SELECT COUNT(*) FROM attachments") == [(0,)]


def test_images_become_a_note_without_vision(client: TestClient, llm: FakeLLM, new_chat) -> None:
    chat = new_chat()
    img = upload(client, chat["id"], "dot.png", PNG, "image/png")
    send(client, chat["id"], "See?", attachments=[img["id"]])
    sent = llm.requests[-1]["messages"][-1]["content"]
    assert isinstance(sent, str) and "can't see images" in sent


def test_temporary_chat_files_stay_in_memory_until_kept(
    client: TestClient, llm: FakeLLM, new_chat
) -> None:
    chat = new_chat(temporary=True)
    img = upload(client, chat["id"], "dot.png", PNG, "image/png")
    send(client, chat["id"], "Hi", attachments=[img["id"]])
    assert sql(client, "SELECT COUNT(*) FROM attachments") == [(0,)]
    client.post(f"/api/chats/{chat['id']}/keep")
    assert sql(client, "SELECT name FROM attachments") == [("dot.png",)]


def test_think_switch_and_retry_without_it(client: TestClient, llm: FakeLLM, new_chat) -> None:
    chat = new_chat(params={"think": "off"})
    assert client.get(f"/api/chats/{chat['id']}").json()["params"] == {"think": "off"}
    send(client, chat["id"], "Hi")
    assert llm.requests[-1]["chat_template_kwargs"] == {"enable_thinking": False}

    # A server that rejects the field gets the request again without it.
    llm.replies.append(400)
    llm.say("fine")
    events = send(client, chat["id"], "Again")
    assert ("error" not in [e for e, _ in events]) and "chat_template_kwargs" not in llm.requests[
        -1
    ]

    r = client.patch(f"/api/chats/{chat['id']}", json={"params": {"think": "auto"}})
    assert r.json()["params"] == {}
    r = client.patch(f"/api/chats/{chat['id']}", json={"params": {"think": "maybe"}})
    assert r.status_code == 422


def test_model_without_tools_gets_none(
    client: TestClient, llm: FakeLLM, new_chat, ep: dict
) -> None:
    chat = new_chat(tools={"web_search": True, "fetch_page": True})
    send(client, chat["id"], "Hi")
    assert "tools" in llm.requests[-1]
    client.put(f"/api/models/{ep['id']}/m", json={"caps": {"tools": False}})
    send(client, chat["id"], "Again")
    assert "tools" not in llm.requests[-1]


def test_context_tokens_are_reported_and_saved(client: TestClient, llm: FakeLLM, new_chat) -> None:
    chat = new_chat()
    llm.reply(
        delta(content="Hi"),
        {"choices": [], "usage": {"prompt_tokens": 120, "completion_tokens": 7}},
    )
    events = send(client, chat["id"], "Hello")
    usage = next(d for e, d in events if e == "usage")
    assert usage["context_tokens"] == 127
    reply = client.get(f"/api/chats/{chat['id']}").json()["messages"][-1]
    assert reply["stats"]["context_tokens"] == 127
    assert sum(usage["context_parts"].values()) == 127
    assert reply["stats"]["context_parts"] == usage["context_parts"]


def test_context_parts_of_older_replies(client: TestClient, llm: FakeLLM, new_chat) -> None:
    chat = new_chat()
    counts = {"choices": [], "usage": {"prompt_tokens": 1_000, "completion_tokens": 100}}
    llm.reply(delta(reasoning_content="t" * 100), delta(content="a" * 300), counts)
    send(client, chat["id"], "q" * 600)

    async def forget(ratio: float | None) -> None:
        """As a reply from before the parts were saved."""
        db = client.app.state.db
        await db.execute(
            "UPDATE messages SET stats_json = json_set(json_remove(stats_json, '$.context_parts'),"
            " '$.chars_per_token', ?) WHERE role = 'assistant'",
            (ratio,),
        )
        await db.commit()

    def parts() -> dict:
        reply = client.get(f"/api/chats/{chat['id']}").json()["messages"][-1]
        return reply["stats"]["context_parts"]

    client.portal.call(forget, 2)
    assert parts() == {"messages": 300, "replies": 200, "fixed": 600}
    client.portal.call(forget, None)  # older still, so the ratio is a guess
    assert parts() == {"messages": 171, "replies": 114, "fixed": 0}
    client.portal.call(forget, 0.5)  # can't be right: more than all of it
    assert parts() == {"messages": 660, "replies": 440, "fixed": 0}


# --- export / import -------------------------------------------------------------------


@pytest.fixture
def other() -> Iterator[TestClient]:
    with TestClient(create_app(static_dir=None)) as c:
        yield c


def test_export_import_round_trip(
    client: TestClient, other: TestClient, llm: FakeLLM, new_chat, ep: dict
) -> None:
    client.patch(f"/api/endpoints/{ep['id']}", json={"api_key": "sk-secret"})
    client.put(f"/api/models/{ep['id']}/m", json={"context_len": 4096})
    client.put("/api/settings", json={"system_prompt": "Be brief."})
    client.post(
        "/api/mcp-servers",
        json={"name": "files", "transport": "stdio", "command": "x", "env": {"TOKEN": "t0p"}},
    )
    chat = new_chat()
    img = upload(client, chat["id"], "dot.png", PNG, "image/png")
    send(client, chat["id"], "Hi", attachments=[img["id"]])

    r = client.get("/api/export")
    assert "attachment;" in r.headers["content-disposition"]
    backup = r.json()
    assert "sk-secret" not in r.text and "t0p" not in r.text
    assert backup["chats"][0]["attachments"][0]["name"] == "dot.png"

    report = other.post("/api/import", json=backup).json()
    assert report["chats"] == 1 and report["endpoints"] == 1 and report["model_overrides"] == 1
    assert report["mcp_servers"] == 1 and report["settings"] and report["errors"] == []
    assert other.get("/api/settings").json()["system_prompt"] == "Be brief."
    [server] = other.get("/api/mcp-servers").json()
    assert server["enabled"] is False  # its secret wasn't in the backup
    new_ep = other.get("/api/endpoints").json()[0]
    imported = other.get(f"/api/chats/{chat['id']}").json()
    assert imported["endpoint_id"] == new_ep["id"]
    assert len(imported["messages"]) == 2
    r = other.get(f"/api/chats/{chat['id']}/attachments/{img['id']}")
    assert r.content == PNG

    # Importing again adds nothing.
    again = other.post("/api/import", json=backup).json()
    assert again["chats"] == 0 and again["chats_skipped"] == 1 and again["endpoints"] == 0

    assert other.post("/api/import", json={"chats": []}).status_code == 422


# --- an endpoint's chosen models -------------------------------------------------------


def shown(entry: dict) -> list[str]:
    return [m["id"] for m in entry["models"] if not m["hidden"]]


@respx.mock
def test_endpoint_offers_only_its_chosen_models(client: TestClient) -> None:
    listed = [{"id": "a/one"}, {"id": "b/two"}, {"id": "c/three"}, {"id": "d/embed"}]
    route = respx.get(f"{LLM}/v1/models").respond(json={"data": listed})
    body = {"base_url": LLM, "kind": "generic", "models": [" c/three ", "b/two", "b/two"]}
    ep = client.post("/api/endpoints", json=body).json()
    assert ep["models"] == ["c/three", "b/two"]
    [entry] = client.get("/api/models").json()
    assert shown(entry) == ["b/two", "c/three"] and entry["unlisted"] == []
    # The others are still there, for the list to choose from and for chats that use them.
    assert [m["id"] for m in entry["models"]] == ["a/one", "b/two", "c/three", "d/embed"]

    def choose(*models: str) -> dict:
        r = client.patch(f"/api/endpoints/{ep['id']}", json={"models": models})
        assert r.json()["models"] == list(models)
        return client.get("/api/models").json()[0]

    # Another one can be shown as well.
    client.put(f"/api/models/{ep['id']}/a/one", json={"hidden": False})
    assert shown(client.get("/api/models").json()[0]) == ["a/one", "b/two", "c/three"]

    # Choosing a model that was hidden shows it, but not others that were.
    for name in ("a/one", "b/two"):
        client.put(f"/api/models/{ep['id']}/{name}", json={"hidden": True, "context_len": 4096})
    entry = choose("b/two", "a/one")
    assert shown(entry) == ["a/one"] and entry["models"][0]["context_len"] == 4096

    # Ones the server doesn't list are offered all the same.
    entry = choose("typed", "d/embed")
    assert shown(entry) == ["d/embed", "typed"] and entry["unlisted"] == ["typed"]

    assert shown(choose()) == ["a/one", "c/three"]
    assert route.call_count == 1  # choosing doesn't ask the server again
    bad = client.patch(f"/api/endpoints/{ep['id']}", json={"models": [" "]})
    assert bad.status_code == 422


async def test_an_endpoints_single_model_becomes_a_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    current = dbmod.MIGRATIONS
    single = next(i for i, m in enumerate(current) if "ADD COLUMN model TEXT" in m)
    monkeypatch.setattr(dbmod, "MIGRATIONS", current[: single + 1])
    db = await dbmod.connect(tmp_path)
    for i, name in enumerate(("", 'a/"one"')):
        await db.execute(
            "INSERT INTO endpoints (id, name, base_url, sort, created_at, model)"
            " VALUES (?, '', ?, ?, '', ?)",
            (str(i), LLM, i, name),
        )
    await db.commit()
    await db.close()
    monkeypatch.setattr(dbmod, "MIGRATIONS", current)
    db = await dbmod.connect(tmp_path)
    assert [e.models for e in await list_endpoints(db)] == [[], ['a/"one"']]
    await db.close()


@respx.mock
def test_models_of_a_server_not_added_yet(client: TestClient) -> None:
    route = respx.get(f"{LLM}/v1/models").respond(json={"data": [{"id": "a"}, {"id": "b"}]})
    r = client.post("/api/endpoints/models", json={"base_url": LLM, "api_key": "sk-1"}).json()
    assert r["ok"] and [m["id"] for m in r["models"]] == ["a", "b"]
    assert route.calls.last.request.headers["authorization"] == "Bearer sk-1"
    assert client.get("/api/endpoints").json() == []
    route.respond(401)
    r = client.post("/api/endpoints/models", json={"base_url": LLM}).json()
    assert not r["ok"] and "API key" in r["error"]
    assert client.post("/api/endpoints/models", json={"base_url": "x"}).status_code == 422


def test_import_keeps_endpoints_that_differ_only_in_their_models(client: TestClient) -> None:
    for models in (["a"], ["a", "b"]):
        client.post("/api/endpoints", json={"base_url": LLM, "models": models})
    backup = client.get("/api/export").json()
    with TestClient(create_app(static_dir=None)) as other:
        assert other.post("/api/import", json=backup).json()["endpoints"] == 2
        assert [e["models"] for e in other.get("/api/endpoints").json()] == [["a"], ["a", "b"]]
        assert other.post("/api/import", json=backup).json()["endpoints"] == 0
    # An endpoint whose models were changed since is still the same one.
    for e in client.get("/api/endpoints").json():
        client.patch(f"/api/endpoints/{e['id']}", json={"models": ["c"]})
    assert client.post("/api/import", json=backup).json()["endpoints"] == 0
