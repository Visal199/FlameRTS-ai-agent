"""What the agent can do. To add an ability, write a function and list it in TOOLS.

A tool function receives (user_id, **input) and returns either a string or a
list of search_result blocks. Raise ToolError to tell the model what went wrong.
"""

import ast
import json
import math
import operator
from pathlib import Path

from sqlalchemy import select

from .files import ALLOWED, build, safe_name
from .models import Chunk, CreatedFile, Document, Session
from .search import search, visible


class ToolError(Exception):
    pass


def as_blocks(text: str) -> list[str]:
    """The pieces of a chunk that can be cited one by one."""
    return [line for line in text.split("\n") if line.strip()]


def _result(chunk: Chunk, doc: Document) -> dict:
    return {
        "type": "search_result",
        "source": f"part:{chunk.id}",
        "title": f"{doc.name} ({chunk.location}) [document_id {doc.id}, part {chunk.position} of {doc.parts}]",
        "content": [{"type": "text", "text": b} for b in as_blocks(chunk.text)],
        "citations": {"enabled": True},
    }


def list_documents(user_id: int) -> str:
    with Session() as db:
        docs = db.scalars(select(Document).where(visible(user_id)).order_by(Document.id.desc()).limit(300)).all()
        if not docs:
            return "There are no documents yet. The user can upload some on the Documents page."
        return json.dumps([dict(document_id=d.id, name=d.name, status=d.status, parts=d.parts,
                                uploaded=d.created_at.date().isoformat()) for d in docs], ensure_ascii=False)


def search_documents(user_id: int, query: str, document_ids: list[int] | None = None):
    with Session() as db:
        found = search(db, user_id, query, document_ids)
        return [_result(c, d) for c, d in found] or "Nothing matched. Try other words or a synonym."


def read_document(user_id: int, document_id: int, start_part: int = 1):
    with Session() as db:
        doc = db.scalar(select(Document).where(Document.id == document_id, visible(user_id)))
        if not doc:
            raise ToolError("No document has that id. Use list_documents to see the ids.")
        chunks = db.scalars(select(Chunk).where(Chunk.document_id == doc.id, Chunk.position >= start_part)
                            .order_by(Chunk.position).limit(15)).all()
        return [_result(c, doc) for c in chunks] or f"There is nothing to read from there: it has {doc.parts} parts."


def create_file(user_id: int, filename: str, content: str) -> str:
    name = safe_name(filename)
    if Path(name).suffix not in ALLOWED or not Path(name).stem:
        raise ToolError("Use a filename with one of these endings: " + " ".join(sorted(ALLOWED)))
    data = build(name, content)
    with Session() as db:
        file = CreatedFile(user_id=user_id, name=name, size=len(data), data=data)
        db.add(file)
        db.commit()
        return json.dumps(dict(file_id=file.id, name=name, size=len(data)), ensure_ascii=False)


_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
        ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod, ast.USub: operator.neg, ast.UAdd: operator.pos}
_FUNCS = {"sum": lambda *a: math.fsum(a), "min": min, "max": max, "abs": abs, "round": round,
          "avg": lambda *a: math.fsum(a) / len(a), "sqrt": math.sqrt}


def calculate(user_id: int, expression: str) -> str:
    def run(node):
        if isinstance(node, ast.Expression):
            return run(node.body)
        if isinstance(node, ast.Constant) and type(node.value) in (int, float):
            return node.value
        if isinstance(node, ast.UnaryOp) and type(node.op) in _OPS:
            return _OPS[type(node.op)](run(node.operand))
        if isinstance(node, ast.BinOp):
            left, right = run(node.left), run(node.right)
            if isinstance(node.op, ast.Pow):
                return math.pow(left, right)  # floats, so huge powers can't hang the server
            if type(node.op) in _OPS:
                return _OPS[type(node.op)](left, right)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id.lower() in _FUNCS and not node.keywords:
            return _FUNCS[node.func.id.lower()](*map(run, node.args))
        raise ToolError("Only numbers, + - * / // % ** and sum, avg, min, max, abs, round, sqrt are allowed.")

    try:
        return f"{run(ast.parse(expression[:5000], mode='eval')):.15g}"
    except (SyntaxError, ArithmeticError, TypeError, ValueError, RecursionError) as e:
        raise ToolError(f"Could not calculate that: {e}")


def _schema(required: list[str], **properties) -> dict:
    return {"type": "object", "properties": properties, "required": required, "additionalProperties": False}


# name: (function, label shown while it runs, API description, input schema)
TOOLS = {
    "list_documents": (
        list_documents, "Looking through the library",
        "List every document the user can see, with ids and number of parts.", _schema([])),
    "search_documents": (
        search_documents, "Searching documents",
        "Keyword search over the text of the user's documents. Returns the best matching parts. It matches words, "
        "not meaning, so use words likely to be in the document, in the document's own language, and search again "
        "with synonyms when results are weak.",
        _schema(["query"], query={"type": "string"},
                document_ids={"type": "array", "items": {"type": "integer"}, "description": "Only search these documents"})),
    "read_document": (
        read_document, "Reading a document",
        "Read a document in order, 15 parts at a time. Use it for summaries, comparisons, totals over a whole table, "
        "or to see what surrounds a search result.",
        _schema(["document_id"], document_id={"type": "integer"}, start_part={"type": "integer", "minimum": 1})),
    "calculate": (
        calculate, "Calculating",
        "Work out arithmetic exactly, for example: sum(120.5, 99, 340) * 1.07. Use it for every total or percentage.",
        _schema(["expression"], expression={"type": "string"})),
    "create_file": (
        create_file, "Writing a file",
        "Create a file the user can download. For .docx write the content as Markdown; it becomes a formatted Word "
        "document. For .xlsx write the content as CSV with a header row; formulas such as =SUM(B2:B9) work. Other "
        "types (.md .csv .html .json .py and similar) are saved exactly as written. Always write the complete content.",
        _schema(["filename", "content"], filename={"type": "string"}, content={"type": "string"})),
}

API_TOOLS = [dict(name=n, description=d, input_schema=s) for n, (_, _, d, s) in TOOLS.items()]


def run_tool(user_id: int, name: str, args: dict):
    """Returns (content for the model, is_error)."""
    if name not in TOOLS:
        return f"There is no tool called {name}.", True
    unknown = set(args) - set(TOOLS[name][3]["properties"])
    missing = set(TOOLS[name][3]["required"]) - set(args)
    if unknown or missing:
        return f"Wrong input. Missing: {sorted(missing)}. Unknown: {sorted(unknown)}.", True
    try:
        return TOOLS[name][0](user_id, **args), False
    except ToolError as e:
        return str(e), True
