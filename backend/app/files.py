"""Build downloadable files from the text the agent writes."""

import csv
import io
import re
import unicodedata
from pathlib import Path

from docx import Document as Docx
from markdown_it import MarkdownIt
from openpyxl import Workbook
from openpyxl.styles import Font

TEXT_TYPES = {".md", ".txt", ".csv", ".json", ".html", ".css", ".js", ".ts", ".tsx", ".jsx", ".py",
              ".sql", ".yaml", ".yml", ".xml", ".sh", ".java", ".go", ".php", ".rb", ".c", ".cpp", ".cs"}
ALLOWED = TEXT_TYPES | {".docx", ".xlsx"}
NUMBER = re.compile(r"-?(0|[1-9]\d{0,14})(\.\d+)?")
# Only plain arithmetic formulas: nothing that can fetch a URL or run a command.
# (?>...) never backtracks, so a long formula that doesn't match can't hang the server.
FORMULA = re.compile(r"=(?>(?:SUM|AVERAGE|MIN|MAX|COUNT|COUNTA|ROUND|ABS|IF)\(|\$?[A-Z]{1,3}\$?\d{1,7}|[\d\s().,:+\-*/<>=%])+")


def safe_name(name: str) -> str:
    name = name.replace("\\", "/").split("/")[-1]
    # Category M is vowel signs and tone marks, which Thai, Hindi and others need.
    name = "".join(c for c in name if c.isalnum() or c in "_ .()-" or unicodedata.category(c)[0] == "M").strip(" .")
    path = Path(name)
    return path.stem[:100] + path.suffix.lower()


def build(name: str, content: str) -> bytes:
    ext = Path(name).suffix.lower()
    if ext == ".docx":
        return _docx(content)
    if ext == ".xlsx":
        return _xlsx(content)
    return content.encode("utf-8-sig" if ext == ".csv" else "utf-8")  # BOM so Excel reads it as UTF-8


def _xlsx(content: str) -> bytes:
    book = Workbook()
    sheet = book.active
    for r, row in enumerate(csv.reader(io.StringIO(content.strip()), skipinitialspace=True), 1):
        for c, value in enumerate(row, 1):
            cell = sheet.cell(r, c)
            if NUMBER.fullmatch(value):
                cell.value = float(value) if "." in value else int(value)
            else:
                cell.value = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", value)
                if value.startswith("=") and not FORMULA.fullmatch(value):
                    cell.data_type = "s"
            if r == 1:
                cell.font = Font(bold=True)
    for column in sheet.columns:
        width = max(len(str(c.value or "")) for c in column)
        sheet.column_dimensions[column[0].column_letter].width = min(max(width + 2, 10), 60)
    sheet.freeze_panes = "A2"
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def _inline(paragraph, token):
    bold = italic = 0
    href, start = "", 0
    for t in token.children or []:
        if t.type == "strong_open": bold += 1
        elif t.type == "strong_close": bold -= 1
        elif t.type == "em_open": italic += 1
        elif t.type == "em_close": italic -= 1
        elif t.type == "link_open":
            href, start = str(t.attrs.get("href", "")), len(paragraph.text)
        elif t.type == "link_close":
            if href and href != paragraph.text[start:]:
                paragraph.add_run(f" ({href})")
        elif t.type in ("softbreak", "hardbreak"):
            paragraph.add_run(" ") if t.type == "softbreak" else paragraph.add_run().add_break()
        elif t.content:
            run = paragraph.add_run(t.content)
            run.bold, run.italic = bool(bold) or None, bool(italic) or None
            if t.type == "code_inline":
                run.font.name = "Consolas"


def _docx(content: str) -> bytes:
    doc = Docx()
    content = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", content)
    lists, heading, table, row = [], None, None, None
    for t in MarkdownIt("commonmark").enable("table").parse(content):
        if t.type == "heading_open":
            heading = int(t.tag[1])
        elif t.type == "heading_close":
            heading = None
        elif t.type in ("bullet_list_open", "ordered_list_open"):
            lists.append("List Bullet" if t.type.startswith("bullet") else "List Number")
        elif t.type in ("bullet_list_close", "ordered_list_close"):
            lists.pop()
        elif t.type == "table_open":
            table = []
        elif t.type == "tr_open":
            row = []
        elif t.type == "tr_close":
            table.append(row)
        elif t.type == "table_close":
            grid = doc.add_table(len(table), max(map(len, table)), style="Table Grid")
            for r, cells in enumerate(table):
                for c, inline in enumerate(cells):
                    paragraph = grid.cell(r, c).paragraphs[0]
                    _inline(paragraph, inline)
                    if r == 0:
                        for run in paragraph.runs:
                            run.bold = True
            doc.add_paragraph()
            table = None
        elif t.type in ("fence", "code_block"):
            doc.add_paragraph().add_run(t.content.rstrip()).font.name = "Consolas"
        elif t.type == "html_block":
            doc.add_paragraph(t.content.strip())
        elif t.type == "inline":
            if table is not None:
                row.append(t)
            elif heading:
                _inline(doc.add_heading(level=min(heading, 4)), t)
            else:
                style = None
                if lists:
                    level = min(len(lists), 3)
                    style = lists[-1] + (f" {level}" if level > 1 else "")
                _inline(doc.add_paragraph(style=style), t)
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()
