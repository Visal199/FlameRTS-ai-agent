"""The free local model, played by a small stand-in that speaks Ollama's protocol."""

import json
import re

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy import select

from app import models, ollama
from app.agent import Run
from app.config import settings
from tests.conftest import serve
from tests.test_app import ask, upload

fake = FastAPI()
seen: list[dict] = []


@fake.post("/api/chat")
async def chat(request: Request):
    body = await request.json()
    seen.append(body)
    if body["model"] == "missing":
        return JSONResponse({"error": "model not found"}, 404)
    last = body["messages"][-1]
    call = lambda name, args: {"tool_calls": [{"function": {"name": name, "arguments": args}}]}  # noqa: E731
    reason = "stop"
    if last["role"] == "tool":
        tag = re.search(r"\[p\d+\.\d+\](?= Hotels)", last["content"])
        answer = f"Up to 120 USD {tag.group()}, not more [p999999.1]. See [note]." if tag else "Done: " + last["content"]
        out = [{"content": answer[i:i + 3]} for i in range(0, len(answer), 3)]
    elif not body["tools"]:
        out = [{"content": "Out of steps."}]
    elif last["content"] == "file":
        out = [call("create_file", {"filename": "a.txt", "content": "Hotels 120 USD [p1.2]."})]
    elif last["content"] == "long":
        out, reason = [{"content": "cut"}], "length"
    else:
        out = [{"thinking": "Let me look."}, call("search_documents", {"query": "hotels", "document_ids": "[]"})]
    lines = [{"message": {"role": "assistant", "content": "", **m}, "done": False} for m in out]
    lines.append({"message": {"role": "assistant", "content": ""}, "done": True, "done_reason": reason,
                  "prompt_eval_count": 7, "eval_count": 3})
    return StreamingResponse((json.dumps(x) + "\n" for x in lines), media_type="application/x-ndjson")


@pytest.fixture(scope="module")
def url():
    return serve(fake)


@pytest.fixture(autouse=True)
def local(monkeypatch, url):
    seen.clear()
    monkeypatch.setattr(settings, "ai_provider", "ollama")
    monkeypatch.setattr(settings, "anthropic_api_key", "")
    monkeypatch.setattr(settings, "ollama_url", url)


def test_answers_with_sources_and_no_key(join):
    c = join()
    upload(c)
    turn, events = ask(c, "How much are hotels?")
    assert turn["status"] == "done", turn["error"]
    assert turn["answer"] == "Up to 120 USD⟦1⟧, not more. See [note]."
    source, = turn["sources"]
    blocks = c.get(f"/api/parts/{source['part_id']}").json()["blocks"]
    assert "120 USD" in blocks[source["start"]] and source["document"] == "policy.txt"
    assert [m["role"] for m in seen[1]["messages"]] == ["system", "user", "assistant", "tool"]
    assert seen[1]["messages"][2]["thinking"] == "Let me look." and seen[1]["messages"][3]["tool_name"] == "search_documents"
    assert ask(c, "And again?", events[0]["conversation_id"])[0]["status"] == "done"


def test_sources_never_come_from_other_people(join):
    a, b = join("a@example.com"), join("b@example.com")
    upload(a)
    part = ask(a, "hotels")[0]["sources"][0]["part_id"]
    assert b.get("/api/me").status_code == 200
    with models.Session() as db:
        ids = {u.email: u.id for u in db.scalars(select(models.User))}
    for email, expected in (("a@example.com", 1), ("b@example.com", 0)):
        run = Run(0, 0, ids[email], "x")
        run.cite_tags([(part, 1)])
        assert len(run.sources) == expected


def test_tags_stay_out_of_files(join):
    c = join()
    file = ask(c, "file")[0]["steps"][0]["file"]
    assert c.get(f"/api/files/{file['file_id']}/download").text == "Hotels 120 USD."


def test_problems_are_explained(join, monkeypatch):
    c = join()
    assert "too long" in ask(c, "long")[0]["error"]
    monkeypatch.setattr(settings, "ollama_model", "missing")
    assert "ollama pull missing" in ask(c, "hi")[0]["error"]
    monkeypatch.setattr(settings, "ollama_url", "http://127.0.0.1:9")
    assert "not running" in ask(c, "hi")[0]["error"]


def test_tags_split_over_pieces_and_ranges():
    reader = ollama.TagReader()
    out = [x for piece in ("a [p4", ".2-p", "4.6] b [x", "] [") for x in reader.feed(piece)] + list(reader.feed("", True))
    assert "".join(t for t, _ in out) == "a  b [x] [" and [t for _, t in out if t] == [[(4, 2), (4, 6)]]


def test_long_conversations_are_shortened():
    old = [{"role": "user", "content": "old"}, {"role": "assistant", "content": "x" * 30000}]
    now = [{"role": "user", "content": "new"}, {"role": "tool", "content": "a" * 9000}, {"role": "tool", "content": "b" * 9000}]
    out = ollama.fit(old + now, 2000)
    assert out[0]["content"] == "new" and out[1]["content"] == ollama.GONE and out[2]["content"].startswith("bbb")
    assert sum(map(ollama.tokens, out)) <= 2000
    assert ollama.fit(old + now, 50000) == old + now
