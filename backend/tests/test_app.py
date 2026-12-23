import io
import json
import time
from concurrent.futures import ThreadPoolExecutor

import docx
import httpx
import openpyxl
import pytest

from app import agent, extract, files, main, models, tools
from app.config import settings
from app.search import terms
from tests import fake_claude
from tests.conftest import BASE

POLICY = "Travel policy\nHotels are reimbursed up to 120 USD per night.\nMeals are capped at 40 USD per day.\n"


def upload(c, name="policy.txt", data=POLICY.encode()):
    r = c.post("/api/documents", files={"file": (name, data)})
    assert r.status_code == 200, r.text
    for _ in range(100):
        doc = next(d for d in c.get("/api/documents").json() if d["id"] == r.json()["id"])
        if doc["status"] != "processing":
            return doc
        time.sleep(0.05)
    raise AssertionError("still processing")


def ask(c, text, conversation_id=None):
    events = []
    with c.stream("POST", "/api/ask", json=dict(text=text, conversation_id=conversation_id)) as r:
        assert r.status_code == 200, r.read()
        for line in r.iter_lines():
            if line.startswith("data: "):
                events.append(json.loads(line[6:]))
    turn = c.get(f"/api/conversations/{events[0]['conversation_id']}").json()["turns"][-1]
    assert "".join(e["text"] for e in events if e["type"] == "text") == turn["answer"]
    return turn, events


# ---- Accounts ----

def test_signup_rules(join):
    join(code="")  # the first account needs no code
    anon = httpx.Client(base_url=BASE)
    body = dict(email="b@example.com", password="long-enough")
    assert anon.post("/api/auth/signup", json=body).status_code == 403
    assert anon.post("/api/auth/signup", json={**body, "code": "team"}).status_code == 200
    assert anon.post("/api/auth/signup", json={**body, "code": "team"}).status_code == 409


def test_signup_without_a_code(join, monkeypatch):
    join()
    anon = httpx.Client(base_url=BASE)
    body = dict(email="b@example.com", password="long-enough")
    monkeypatch.setattr(main.settings, "signup_code", "")
    assert anon.get("/api/auth/options").json() == {"first_account": False, "signup_open": False, "needs_code": False}
    assert anon.post("/api/auth/signup", json=body).status_code == 403
    monkeypatch.setattr(main.settings, "open_signup", True)
    assert anon.get("/api/auth/options").json() == {"first_account": False, "signup_open": True, "needs_code": False}
    assert anon.post("/api/auth/signup", json=body).status_code == 200
    monkeypatch.setattr(main.settings, "signup_code", "team")  # a code still wins
    assert anon.post("/api/auth/signup", json={**body, "email": "c@example.com"}).status_code == 403


def test_login_logout_and_lockout(join):
    c = join()
    c.post("/api/auth/logout")
    assert c.get("/api/me").status_code == 401
    good = dict(email="A@example.com", password="long-enough")
    assert c.post("/api/auth/login", json=good).status_code == 200
    for _ in range(8):
        assert c.post("/api/auth/login", json={**good, "password": "wrong-one"}).status_code == 401
    assert c.post("/api/auth/login", json=good).status_code == 429


def test_everything_needs_sign_in():
    anon = httpx.Client(base_url=BASE)
    for path in ("me", "documents", "files", "conversations", "parts/1", "files/1/download", "documents/1/download"):
        assert anon.get(f"/api/{path}").status_code == 401
    assert anon.post("/api/ask", json={"text": "hi"}).status_code == 401


def test_browser_gets_the_right_file_types(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "static", tmp_path)
    for name, kind in (("a.js", "text/javascript"), ("a.css", "text/css"), ("a.svg", "image/svg+xml")):
        (tmp_path / name).write_text("x")
        assert httpx.get(f"{BASE}/{name}").headers["content-type"].startswith(kind)


# ---- Documents ----

def make_docx():
    d = docx.Document()
    d.add_heading("Refunds", 1)
    d.add_paragraph("Customers can return items within 30 days.")
    t = d.add_table(1, 2)
    t.cell(0, 0).text, t.cell(0, 1).text = "Late fee", "5 percent"
    out = io.BytesIO()
    d.save(out)
    return out.getvalue()


def make_xlsx():
    b = openpyxl.Workbook()
    b.active.title = "Sales"
    b.active.append(["Region", "Total"])
    for i in range(200):
        b.active.append([f"Region {i}", i * 10])
    out = io.BytesIO()
    b.save(out)
    return out.getvalue()


def test_extract_office_files():
    parts = extract.chunk(extract.extract("a.docx", make_docx()))
    assert parts[0][0] == "Refunds" and "Late fee | 5 percent" in parts[0][1]
    parts = extract.chunk(extract.extract("a.xlsx", make_xlsx()))
    assert len(parts) > 1 and all(t.startswith("Region | Total") for _, t in parts)
    assert parts[-1][0].endswith("-201")
    assert sum(t.count("\n") for _, t in parts) == 200  # no row lost or repeated


def test_long_prose_keeps_all_text():
    words = [f"w{i}" for i in range(5000)]
    parts = extract.chunk([("Text", " ".join(words))])
    assert " ".join(t for _, t in parts).split() == words
    assert max(len(t) for _, t in parts) <= extract.CHUNK_CHARS


def test_bad_uploads(join):
    c = join()
    assert c.post("/api/documents", files={"file": ("a.exe", b"x")}).status_code == 415
    assert c.post("/api/documents", files={"file": ("a.txt", b"")}).status_code == 422
    assert upload(c, "a.pdf", b"not a pdf")["status"] == "failed"
    assert upload(c, "a.docx", b"not a zip")["status"] == "failed"


def test_thai_search(join):
    c = join()
    upload(c, "ระเบียบ.txt", "พนักงานลาพักร้อนได้ 10 วันต่อปี\n".encode())
    upload(c, "other.txt", "ค่าโรงแรมเบิกได้ไม่เกินคืนละ 2000 บาท".encode())
    turn, _ = ask(c, "ลาพักร้อนได้กี่วัน")
    assert "10 วัน" in turn["answer"] and turn["sources"][0]["document"] == "ระเบียบ.txt"
    assert terms("Invoices") == terms("invoice")


# ---- Privacy between people ----

def test_people_see_only_their_own_and_shared(join):
    a, b = join("a@example.com"), join("b@example.com")
    doc = upload(a)
    turn, _ = ask(a, "hotels per night")
    part = turn["sources"][0]["part_id"]
    chat = a.get("/api/conversations").json()[0]["id"]

    assert b.get("/api/documents").json() == []
    assert b.get(f"/api/parts/{part}").status_code == 404
    assert b.get(f"/api/documents/{doc['id']}/download").status_code == 404
    assert b.get(f"/api/conversations/{chat}").status_code == 404
    assert b.post("/api/ask", json=dict(text="x", conversation_id=chat)).status_code == 404
    assert ask(b, "hotels per night")[0]["sources"] == []
    assert "No document" in ask(b, f'TOOL read_document {{"document_id": {doc["id"]}}}')[0]["answer"]

    assert a.patch(f"/api/documents/{doc['id']}", json={"shared": True}).status_code == 200
    assert ask(b, "hotels per night")[0]["sources"]
    assert b.get(f"/api/parts/{part}").status_code == 200
    assert b.patch(f"/api/documents/{doc['id']}", json={"shared": False}).status_code == 404
    assert b.delete(f"/api/documents/{doc['id']}").status_code == 404


# ---- The agent ----

def test_answer_with_citation_and_follow_up(join):
    c = join()
    upload(c)
    turn, events = ask(c, "How much are hotels per night?")
    assert turn["status"] == "done" and "120 USD per night.⟦1⟧" in turn["answer"]
    source = turn["sources"][0]
    blocks = c.get(f"/api/parts/{source['part_id']}").json()["blocks"]
    assert "120 USD" in blocks[source["start"]]
    assert [s["state"] for s in turn["steps"]] == ["done"]

    # The follow-up sends the exact earlier messages back, and the fake API validates them.
    turn, _ = ask(c, "And meals?", events[0]["conversation_id"])
    assert turn["status"] == "done"
    sent = fake_claude.seen[-2]["messages"]
    assert sent[0]["content"] == "How much are hotels per night?" and sent[1]["content"][0]["type"] == "tool_use"


def test_long_chat_after_history_is_trimmed(join, monkeypatch):
    c = join()
    upload(c)
    monkeypatch.setattr(settings, "history_turns", 2)
    _, events = ask(c, "hotels")
    for _ in range(4):
        turn, _ = ask(c, "meals", events[0]["conversation_id"])
        assert turn["status"] == "done"
    assert len(fake_claude.seen[-1]["messages"]) == 2 * 4 + 3


def test_creates_word_report(join):
    c = join()
    upload(c)
    turn, _ = ask(c, "Write a report about hotels")
    file = turn["steps"][-1]["file"]
    data = c.get(f"/api/files/{file['file_id']}/download").content
    d = docx.Document(io.BytesIO(data))
    assert d.paragraphs[0].style.name == "Heading 1" and d.tables[0].cell(1, 1).text == "1"
    assert join("b@example.com").get(f"/api/files/{file['file_id']}/download").status_code == 404


def test_bad_tool_input_is_reported_to_the_model(join):
    c = join()
    for call in ('read_document {"document_id": 999}', 'search_documents {"nope": 1}', 'create_file {"filename": "x.exe", "content": "x"}',
                 'read_document {"document_id": "abc"}'):
        turn, _ = ask(c, "TOOL " + call)
        assert turn["status"] == "done" and turn["steps"][0]["state"] == "failed"


def test_step_limit_refusal_and_cut_off(join):
    c = join()
    turn, _ = ask(c, "LOOP")
    assert turn["answer"] == "Out of steps." and len(turn["steps"]) == settings.max_agent_steps - 1
    assert "declined" in ask(c, "REFUSE")[0]["error"]
    turn, events = ask(c, "LONG")
    assert turn["status"] == "failed" and turn["answer"] == "cut off"
    assert ask(c, "hello again", events[0]["conversation_id"])[0]["status"] == "done"


def test_closing_the_connection_stops_the_agent(join):
    c = join()
    with c.stream("POST", "/api/ask", json=dict(text="SLOW")) as r:
        for n, line in enumerate(r.iter_lines()):
            if n > 6:
                break
    chat = c.get("/api/conversations").json()[0]["id"]
    for _ in range(40):
        turn = c.get(f"/api/conversations/{chat}").json()["turns"][0]
        if turn["status"] != "running":
            break
        time.sleep(0.05)
    assert turn["status"] == "stopped" and 0 < len(turn["answer"]) < 1000
    assert ask(c, "continue", chat)[0]["status"] == "done"


def test_daily_limit_survives_deleting_chats(join, monkeypatch):
    c = join()
    monkeypatch.setattr(settings, "daily_message_limit", 1)
    _, events = ask(c, "hi")
    c.delete(f"/api/conversations/{events[0]['conversation_id']}")
    assert c.post("/api/ask", json={"text": "hi"}).status_code == 429


def test_nul_in_tool_input_does_not_hang_the_answer(join):
    turn, events = ask(join(), 'TOOL search_documents {"query": "a\\u0000b"}')
    assert turn["status"] == "done" and events[-1]["type"] == "end"


def test_history_skips_messages_left_empty(join):
    c = join()
    _, events = ask(c, "hi")
    chat = events[0]["conversation_id"]
    with models.Session() as db:
        turn = db.get(models.Turn, events[0]["turn_id"])
        turn.api_messages = [{"role": "user", "content": "hi"}, {"role": "assistant", "content": [
            {"type": "thinking", "thinking": "", "signature": "x"}, {"type": "text", "text": "\n\n"}]}]
        db.commit()
    assert agent.load_history(chat, 10**9) == [{"role": "user", "content": "hi"}]
    assert ask(c, "again", chat)[0]["status"] == "done"


def test_step_names_a_document_with_brackets(join):
    c = join()
    d = docx.Document()
    d.add_heading("Fees (2024)", 1)
    d.add_paragraph("The late fee is 5 percent.")
    out = io.BytesIO()
    d.save(out)
    upload(c, "rules (new).docx", out.getvalue())
    turn, _ = ask(c, "late fee")
    assert turn["steps"][0]["detail"] == "late fee: rules (new).docx"


# ---- Tools ----

def test_calculator():
    assert tools.calculate(0, "sum(120.5, 99, 340) * 1.07") == "598.665"
    assert tools.calculate(0, "SUM(1, 2)") == "3"
    for bad in ("__import__('os')", "9**9**9", "1/0", "(1).real", "'a'*9", "("):
        with pytest.raises(tools.ToolError):
            tools.calculate(0, bad)


def test_spreadsheet_formulas():
    data = files.build("a.xlsx", 'Item,Cost,Code\nA,10.5,007\nB,20,=HYPERLINK("http://x")\nTotal,=SUM(B2:B3),1\n')
    s = openpyxl.load_workbook(io.BytesIO(data)).active
    assert s["B2"].value == 10.5 and s["C2"].value == "007"
    assert s["B4"].data_type == "f" and s["C3"].data_type == "s"


def test_file_names():
    assert files.safe_name("../../etc/รายงาน 1.DOCX") == "รายงาน 1.docx"
    assert files.safe_name("สรุปค่าใช้จ่ายที่พัก.xlsx") == "สรุปค่าใช้จ่ายที่พัก.xlsx"
    assert files.safe_name("a<b>:c?.txt") == "abc.txt"


def test_long_formula_is_checked_quickly():
    refs = "+".join(f"B{i}" for i in range(10, 200))
    start = time.monotonic()
    assert files.FORMULA.fullmatch("=" + refs) and not files.FORMULA.fullmatch(f'={refs}&"x"')
    assert time.monotonic() - start < 1


def test_word_file_keeps_links_and_html():
    data = files.build("a.docx", "See [policy](https://x.test/p) and <https://y.test>.\n\n<div>kept</div>\n")
    text = [p.text for p in docx.Document(io.BytesIO(data)).paragraphs]
    assert text == ["See policy (https://x.test/p) and https://y.test.", "<div>kept</div>"]


def test_stemming_from_many_threads():
    words = ["running", "invoices", "organizations", "reimbursed", "policies"] * 4000
    expected = [terms(w) for w in words[:5]] * 4000
    with ThreadPoolExecutor(8) as pool:
        assert all(r == expected for r in pool.map(lambda _: [terms(w) for w in words], range(8)))
