"""Turn uploaded files into (location, text) sections, then into chunks."""

import csv
import io
import zipfile
from pathlib import Path

from charset_normalizer import from_bytes
from docx import Document as Docx
from docx.table import Table
from openpyxl import load_workbook
from pypdf import PdfReader

SUPPORTED = {".pdf", ".docx", ".xlsx", ".csv", ".txt", ".md"}
CHUNK_CHARS = 1200
MAX_TEXT_CHARS = 5_000_000
MAX_UNZIPPED = 300 * 1024 * 1024


class ExtractError(Exception):
    """The message is shown to the user."""


def extract(name: str, data: bytes) -> list[tuple[str, str]]:
    ext = Path(name).suffix.lower()
    try:
        if ext in (".docx", ".xlsx"):
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                if sum(i.file_size for i in z.infolist()) > MAX_UNZIPPED:
                    raise ExtractError("This file is too large once unpacked.")
        sections = {".pdf": _pdf, ".docx": _docx, ".xlsx": _xlsx, ".csv": _csv}.get(ext, _plain)(data)
    except ExtractError:
        raise
    except Exception as e:
        raise ExtractError("This file could not be read. It may be damaged or password protected.") from e
    sections = [(loc, text.replace("\x00", "").strip()) for loc, text in sections]
    sections = [s for s in sections if s[1]]
    if not sections:
        hint = " It looks like a scan: run text recognition (OCR) on it first." if ext == ".pdf" else ""
        raise ExtractError("No text was found in this file." + hint)
    if sum(len(t) for _, t in sections) > MAX_TEXT_CHARS:
        raise ExtractError("This file has too much text. Split it into smaller files.")
    return sections


def _pdf(data):
    return [(f"Page {n}", page.extract_text() or "")
            for n, page in enumerate(PdfReader(io.BytesIO(data)).pages, 1)]


def _docx(data):
    sections, heading, lines = [], "Start", []
    for item in Docx(io.BytesIO(data)).iter_inner_content():
        if isinstance(item, Table):
            for row in item.rows:
                lines.append(" | ".join(c.text.strip().replace("\n", " ") for c in row.cells))
        elif (item.style.name or "").startswith(("Heading", "Title")) and item.text.strip():
            sections.append((heading, "\n".join(lines)))
            heading, lines = item.text.strip()[:80], [item.text.strip()]
        else:
            lines.append(item.text)
    sections.append((heading, "\n".join(lines)))
    return sections


def _rows(rows, label):
    """Group rows into sections, repeating the header so every part makes sense alone."""
    rows = [(n, " | ".join("" if v is None else str(v).replace("\n", " ") for v in r))
            for n, r in enumerate(rows, 1) if any(v not in (None, "") for v in r)]
    if not rows:
        return []
    header, body = rows[0][1], rows[1:]
    if not body:
        return [(label, header)]
    out, group, size = [], [], 0
    for n, text in body:
        if group and size + len(text) > CHUNK_CHARS - len(header[:400]):
            out.append(group)
            group, size = [], 0
        group.append((n, text))
        size += len(text) + 1
    out.append(group)
    return [(f"{label}, rows {g[0][0]}-{g[-1][0]}", "\n".join([header] + [t for _, t in g])) for g in out]


def _xlsx(data):
    book = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    out = []
    for sheet in book.worksheets:
        out += _rows(sheet.iter_rows(values_only=True), f"Sheet {sheet.title}")
    return out


def _decode(data):
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        best = from_bytes(data).best()
        if best is None:
            raise ExtractError("The text encoding was not recognized. Save the file as UTF-8.")
        return str(best)


def _csv(data):
    text = _decode(data)
    try:
        dialect = csv.Sniffer().sniff(text[:4000], ",;\t|")
    except csv.Error:
        dialect = csv.excel
    return _rows(csv.reader(io.StringIO(text), dialect), "Table")


def _plain(data):
    return [("Text", _decode(data))]


def chunk(sections):
    """Split sections on line breaks into parts of about CHUNK_CHARS characters."""
    out = []
    for location, text in sections:
        lines = []
        for line in (l.strip() for l in text.splitlines()):
            while len(line) > CHUNK_CHARS:
                cut = line.rfind(" ", CHUNK_CHARS // 2, CHUNK_CHARS)
                cut = cut if cut > 0 else CHUNK_CHARS
                lines.append(line[:cut].strip())
                line = line[cut:].strip()
            if line:
                lines.append(line)
        current, size = [], 0
        for line in lines:
            # Rows were already grouped to fit; only prose needs splitting here.
            if current and size + len(line) > CHUNK_CHARS and ", rows " not in location:
                out.append((location, "\n".join(current)))
                current, size = [], 0
            current.append(line)
            size += len(line) + 1
        if current:
            out.append((location, "\n".join(current)))
    return out
