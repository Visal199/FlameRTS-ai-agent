"""Talks to a free model running on this computer through Ollama. No account and no API key.

The rest of the app keeps conversations in Claude's message format, so this file translates both ways.
Local models can't cite sources by themselves. Every document line is therefore sent with a tag such as
[p12.3] (part 12, line 3), the model repeats the tag after a claim, and TagReader takes it out of the answer again.
"""

import json
import re
import uuid
from types import SimpleNamespace

import httpx
from anthropic.types import TextBlock, ThinkingBlock, ToolUseBlock

from .config import settings
from .tools import API_TOOLS, TOOLS

CITING = """

Sources
- Each line of a document starts with a tag such as [p12.3]. After every sentence or list item that uses a line, repeat \
the tag of that line, for example: Breakfast is included [p12.3]. The app turns tags into numbered links.
- Only repeat tags you were given, exactly as written. Never put tags in a file you create, and never explain them.

Numbers
- Never do arithmetic in your head; you get it wrong. Every total, difference and percentage you state must come from its \
own calculate call, for example calculate("(20 + 30) / 80 * 100"). Give calculate plain numbers, not tags or cell names."""

TAG = re.compile(r"\[p\d+(?:\.\d+)?(?:[\s,;–-]+p\d+(?:\.\d+)?)*\]")
UNFINISHED = re.compile(r"\[(?:p[\d.,;\sp–-]*)?$")
TOOL_SPECS = [{"type": "function", "function": {
    "name": t["name"], "description": t["description"], "parameters": t["input_schema"]}} for t in API_TOOLS]
GONE = "(Removed to save space. Call the tool again if you still need this.)"


class OllamaError(Exception):
    """The message is written for the person using the app."""


class TagReader:
    """Splits streamed text into plain text and source tags, even when a tag arrives in pieces."""

    def __init__(self):
        self.rest = ""

    def feed(self, text: str, final: bool = False):
        text = self.rest + text
        self.rest = ""
        if not final and (m := UNFINISHED.search(text)):
            text, self.rest = text[:m.start()], text[m.start():]
        at = 0
        for m in TAG.finditer(text):
            yield text[at:m.start()], [(int(p), int(line) if line else None)
                                       for p, line in re.findall(r"p(\d+)(?:\.(\d+))?", m.group())]
            at = m.end()
        yield text[at:], []


def result_text(content) -> str:
    if isinstance(content, str):
        return content
    parts, part = [], ""
    for r in content:
        part = r["source"].partition(":")[2]
        lines = [f"[p{part}.{n}] {b['text']}" for n, b in enumerate(r["content"], 1)]
        # Square brackets are only for tags, or the model copies the title as if it were one.
        title = re.sub(r" \[(document_id \d+, part \d+ of \d+)\]$", r" (\1)", r["title"])
        parts.append("\n".join([f"## {title}", *lines]))
    return "\n\n".join(parts) + f"\n\n(In your answer, repeat the tag after each fact, like this: [p{part}.1])"


def translate(messages: list[dict]) -> list[dict]:
    out, names = [], {}
    for m in messages:
        if isinstance(m["content"], str):
            out.append({"role": m["role"], "content": m["content"]})
        elif m["role"] == "user":
            out += [{"role": "tool", "tool_name": names.get(b["tool_use_id"], ""), "content":
                     ("Error: " if b.get("is_error") else "") + result_text(b["content"])} for b in m["content"]]
        else:
            message = {"role": "assistant", "content": "".join(b["text"] for b in m["content"] if b["type"] == "text")}
            if thinking := "".join(b["thinking"] for b in m["content"] if b["type"] == "thinking"):
                message["thinking"] = thinking
            calls = [b for b in m["content"] if b["type"] == "tool_use"]
            if calls:
                names.update({b["id"]: b["name"] for b in calls})
                message["tool_calls"] = [{"function": {"name": b["name"], "arguments": b["input"]}} for b in calls]
            out.append(message)
    return out


def tokens(value) -> int:
    """A rough count, on the high side."""
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    plain = sum(c < "\u0250" for c in text)
    return plain // 3 + (len(text) - plain) + 8


def fit(messages: list[dict], room: int) -> list[dict]:
    """Make the conversation fit in the model's memory. Ollama would otherwise cut it without telling anyone."""
    messages = [dict(m) for m in messages]
    sizes = [tokens(m) for m in messages]
    questions = [i for i, m in enumerate(messages) if m["role"] == "user"]
    start = next((i for i in questions if sum(sizes[i:]) <= room), questions[-1])  # drop whole old questions first
    messages, sizes = messages[start:], sizes[start:]
    results = [i for i, m in enumerate(messages) if m["role"] == "tool"]
    for i in results[:-1]:  # then the oldest tool results
        if sum(sizes) <= room:
            break
        messages[i]["content"] = GONE
        sizes[i] = tokens(messages[i])
    if results and (extra := sum(sizes) - room) > 0:
        text = messages[results[-1]]["content"]
        keep = max(0, int(len(text) * (1 - extra / sizes[results[-1]])) - 200)
        messages[results[-1]]["content"] = text[:keep] + "\n(The rest did not fit. Ask for a smaller part.)"
    return messages


def clean_input(name: str, args) -> dict:
    """Repair small slips local models make: numbers sent as text, empty options, tags inside files."""
    if not isinstance(args, dict):
        return {}
    schema = TOOLS[name][3] if name in TOOLS else {"properties": {}, "required": []}
    out = {}
    for key, value in args.items():
        kind = schema["properties"].get(key, {}).get("type")
        if value in (None, "", []) and key not in schema["required"]:
            continue
        if kind in ("integer", "array") and isinstance(value, str):
            try:
                value = json.loads(value)
            except ValueError:
                pass
        if kind == "array" and isinstance(value, int):
            value = [value]
        if name == "create_file" and key == "content" and isinstance(value, str):
            value = re.sub(r" ?" + TAG.pattern, "", value)
        out[key] = value
    return out


async def chat(system: str, messages: list[dict], use_tools: bool, on_text, on_tool):
    """One model call. Returns the same kind of message object as the Claude client."""
    reply_room = min(settings.max_output_tokens, settings.ollama_context // 3)
    specs = TOOL_SPECS if use_tools else []
    system += CITING
    if not use_tools:
        system += "\n\nYou can't use any more tools for this question. Answer now with what you have."
    room = settings.ollama_context - reply_room - tokens(system) - tokens(specs)
    body = {
        "model": settings.ollama_model, "stream": True, "think": settings.ollama_think, "keep_alive": "30m",
        "messages": [{"role": "system", "content": system}, *fit(translate(messages), room)], "tools": specs,
        "options": {"num_ctx": settings.ollama_context, "num_predict": reply_room,
                    "temperature": settings.ollama_temperature},
    }
    text, thinking, calls, end = "", "", [], {}
    try:
        # Loading the model and reading long documents can take minutes on a slow computer.
        async with httpx.AsyncClient(timeout=httpx.Timeout(600, connect=5), trust_env=False) as client:
            async with client.stream("POST", settings.ollama_url.rstrip("/") + "/api/chat", json=body) as response:
                if response.status_code != 200:
                    await response.aread()
                    if response.status_code == 404:
                        raise OllamaError(f"The model {settings.ollama_model} is not downloaded yet. "
                                          f"Run: ollama pull {settings.ollama_model}")
                    raise OllamaError(f"Ollama returned an error: {response.text[:300]}")
                async for line in response.aiter_lines():
                    if not line.strip():
                        continue
                    data = json.loads(line)
                    if data.get("error"):
                        raise OllamaError(f"Ollama returned an error: {str(data['error'])[:300]}")
                    message = data.get("message") or {}
                    thinking += message.get("thinking") or ""
                    if piece := message.get("content"):
                        text += piece
                        await on_text(piece)
                    for call in message.get("tool_calls") or []:
                        name = call["function"]["name"]
                        block = ToolUseBlock(type="tool_use", id=f"toolu_{uuid.uuid4().hex}", name=name,
                                             input=clean_input(name, call["function"].get("arguments")))
                        calls.append(block)
                        on_tool(block)
                    if data.get("done"):
                        end = data
    except (httpx.ConnectError, httpx.ConnectTimeout):
        raise OllamaError("Ollama is not running on this computer. Start the Ollama app and try again.") from None
    except httpx.HTTPError as e:
        raise OllamaError("The connection to Ollama broke before the answer was finished. Try again.") from e
    if not end:
        raise OllamaError("Ollama stopped before the answer was finished. Try again.")
    content = [ThinkingBlock(type="thinking", thinking=thinking, signature="")] if thinking else []
    if text:
        content.append(TextBlock(type="text", text=text))
    return SimpleNamespace(
        content=content + calls,
        stop_reason="max_tokens" if end.get("done_reason") == "length" else "tool_use" if calls else "end_turn",
        input_tokens=end.get("prompt_eval_count") or 0, output_tokens=end.get("eval_count") or 0)
