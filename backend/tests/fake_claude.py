"""A stand-in for the Claude API, so tests need no key and cost nothing.

It speaks the real streaming protocol and checks the shape of every request.
Its "answers" are scripted: it searches with the question, then quotes the top result.
"""

import hashlib
import json
import time

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

app = FastAPI()
seen: list[dict] = []


def signature(body, before: int) -> str:
    """Like the real API, tie thinking to everything that came before it."""
    prefix = [body["system"], body["tools"], body["messages"][:before]]
    return hashlib.sha256(json.dumps(prefix, sort_keys=True).encode()).hexdigest()


def check(body):
    for i, m in enumerate(body["messages"]):
        for b in m["content"] if isinstance(m["content"], list) else []:
            if b["type"] == "thinking":
                assert b["signature"] == signature(body, i), "The block is bound to a different conversation"
    messages = body["messages"]
    assert messages[0]["role"] == "user"
    pending = set()
    for m in messages:
        blocks = m["content"] if isinstance(m["content"], list) else [{"type": "text", "text": m["content"]}]
        assert blocks, "empty content"
        if m["role"] == "user":
            results = {b["tool_use_id"] for b in blocks if b["type"] == "tool_result"}
            assert results == pending, "every tool_use needs a tool_result"
            pending = set()
            for b in blocks:
                if b["type"] == "tool_result" and isinstance(b["content"], list):
                    for r in b["content"]:
                        assert r["type"] == "search_result" and r["citations"]["enabled"] is True
                        assert r["source"] and r["title"] and all(t["text"] for t in r["content"])
        else:
            assert not pending
            for b in blocks:
                assert b["type"] != "text" or b["text"], "empty text block"
            pending = {b["id"] for b in blocks if b["type"] == "tool_use"}
    assert not pending


def reply(body):
    """Returns (blocks, stop_reason). A text block may carry citations."""
    last = body["messages"][-1]["content"]
    question = next(m["content"] for m in reversed(body["messages"]) if isinstance(m["content"], str))
    think = {"type": "thinking", "thinking": "", "signature": signature(body, len(body["messages"]))}
    step = 0 if isinstance(last, str) else sum(
        isinstance(m["content"], list) and m["role"] == "user" for m in body["messages"][
            max(i for i, m in enumerate(body["messages"]) if isinstance(m["content"], str)):])

    def tool(name, args):
        return [think, {"type": "tool_use", "id": f"toolu_{len(body['messages'])}", "name": name, "input": args}], "tool_use"

    if body["tool_choice"]["type"] == "none":
        return [think, {"type": "text", "text": "Out of steps."}], "end_turn"
    if question.startswith("LOOP"):
        return tool("list_documents", {})
    if question.startswith("REFUSE"):
        return [], "refusal"
    if question.startswith("LONG"):
        return [think, {"type": "text", "text": "cut off"}], "max_tokens"
    if question.startswith("SLOW"):
        return [think, {"type": "text", "text": "word " * 400}], "end_turn"
    if question.startswith("TOOL "):
        if step == 0:
            _, name, args = question.split(" ", 2)
            return tool(name, json.loads(args))
        return [think, {"type": "text", "text": "TOOL SAID " + json.dumps(last[0]["content"])[:3000]}], "end_turn"
    if step == 0:
        return tool("search_documents", {"query": question})
    results = next((b["content"] for b in last if isinstance(b["content"], list)), None)
    if step == 1 and "report" in question and results:
        return tool("create_file", {"filename": "Summary report.docx", "content":
                    f"# Summary\n\nFrom **{results[0]['title'].split(' [')[0]}**\n\n- {results[0]['content'][0]['text']}\n\n"
                    "| Item | Value |\n|---|---|\n| A | 1 |"})
    if step == 2:
        return [think, {"type": "text", "text": "I wrote the report as a Word document."}], "end_turn"
    if not results:
        return [think, {"type": "text", "text": "I found nothing about that in your documents."}], "end_turn"
    top = results[0]
    n = min(len(top["content"]), 2)
    return [think, {"type": "text", "text": "Here is what your documents say:\n\n- "},
            {"type": "text", "text": top["content"][n - 1]["text"] + "\n", "citations": [{
                "type": "search_result_location", "source": top["source"], "title": top["title"],
                "cited_text": top["content"][n - 1]["text"], "search_result_index": 0,
                "start_block_index": n - 1, "end_block_index": n}]},
            {"type": "text", "text": "\nAsk me to turn this into a **report** if you want to keep it."}], "end_turn"


@app.post("/v1/messages")
async def messages(request: Request):
    body = await request.json()
    try:
        check(body)
    except (AssertionError, KeyError) as e:
        return JSONResponse({"type": "error", "error": {"type": "invalid_request_error", "message": repr(e)}}, 400)
    seen.append(body)
    blocks, stop = reply(body)
    slow = "SLOW" in json.dumps(body["messages"][-1])

    def events():
        yield {"type": "message_start", "message": {
            "id": "msg_1", "type": "message", "role": "assistant", "model": body["model"], "content": [],
            "stop_reason": None, "stop_sequence": None, "usage": {"input_tokens": 10, "output_tokens": 1}}}
        for i, b in enumerate(blocks):
            start = {"text": {"type": "text", "text": ""}, "thinking": {"type": "thinking", "thinking": "", "signature": ""},
                     "tool_use": {**b, "input": {}}}[b["type"]]
            yield {"type": "content_block_start", "index": i, "content_block": start}
            deltas = []
            if b["type"] == "text":
                deltas = [{"type": "citations_delta", "citation": c} for c in b.get("citations", [])]
                deltas += [{"type": "text_delta", "text": b["text"][j:j + 12]} for j in range(0, len(b["text"]), 12)]
            elif b["type"] == "thinking":
                deltas = [{"type": "signature_delta", "signature": b["signature"]}]
            else:
                deltas = [{"type": "input_json_delta", "partial_json": json.dumps(b["input"])}]
            for d in deltas:
                if slow:
                    time.sleep(0.05)
                yield {"type": "content_block_delta", "index": i, "delta": d}
            yield {"type": "content_block_stop", "index": i}
        yield {"type": "message_delta", "delta": {"stop_reason": stop, "stop_sequence": None}, "usage": {"output_tokens": 20}}
        yield {"type": "message_stop"}

    return StreamingResponse((f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events()),
                             media_type="text/event-stream")
