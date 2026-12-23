import logging
import mimetypes
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.exc import IntegrityError

from .agent import Run, stream_run
from .config import settings
from .extract import SUPPORTED
from .models import (Ask, Base, Chunk, Conversation, CreatedFile, Document, LoginSession, Session, Turn, User, engine)
from .search import index_document, visible
from .security import check_password, current_user, end_session, hasher, record_failure, start_session, throttle
from .tools import as_blocks

logging.basicConfig(level=logging.INFO)


@asynccontextmanager
async def lifespan(app):
    Base.metadata.create_all(engine)
    with Session() as db:
        # Finish what a restart interrupted.
        db.execute(update(Turn).where(Turn.status == "running").values(
            status="failed", error="The server restarted before this answer was finished."))
        db.execute(delete(LoginSession).where(LoginSession.expires_at < func.now()))
        pending = db.scalars(select(Document.id).where(Document.status == "processing")).all()
        db.commit()
    for document_id in pending:
        try:
            index_document(document_id)
        except Exception:
            logging.exception("Could not index document %s", document_id)
    yield


app = FastAPI(title="Document agent", lifespan=lifespan, docs_url="/api/docs", openapi_url="/api/openapi.json")


@app.middleware("http")
async def headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "same-origin"
    if not request.url.path.startswith("/api/docs"):
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self' data:; "
            "frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
    return response


def owned(db, model, item_id: int, user: User):
    item = db.get(model, item_id)
    if not item or getattr(item, "owner_id", None) != user.id and getattr(item, "user_id", None) != user.id:
        raise HTTPException(404, "Not found.")
    return item


def download(name: str, data: bytes) -> Response:
    return Response(data, media_type="application/octet-stream",
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}"})


@app.get("/api/health")
def health():
    with Session() as db:
        db.execute(text("select 1"))
    return {"ok": True}


# ---- Accounts ----

class Credentials(BaseModel):
    email: str = Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$", max_length=200)
    password: str = Field(min_length=8, max_length=200)


class SignUp(Credentials):
    code: str = ""


@app.get("/api/auth/options")
def auth_options():
    with Session() as db:
        first = not db.scalar(select(func.count(User.id)))
    return {"first_account": first, "signup_open": first or settings.open_signup or bool(settings.signup_code),
            "needs_code": not first and bool(settings.signup_code)}


@app.post("/api/auth/signup")
def signup(body: SignUp, request: Request, response: Response):
    key = f"signup:{request.client.host}"
    throttle(key)
    with Session() as db:
        db.execute(text("select pg_advisory_xact_lock(4711)"))  # only one "first account"
        if db.scalar(select(func.count(User.id))):
            if not settings.signup_code and not settings.open_signup:
                raise HTTPException(403, "Sign-up is closed.")
            if settings.signup_code and body.code != settings.signup_code:
                record_failure(key)
                raise HTTPException(403, "That sign-up code is not right.")
        user = User(email=body.email.lower(), password_hash=hasher.hash(body.password))
        db.add(user)
        try:
            db.flush()
        except IntegrityError:
            raise HTTPException(409, "There is already an account with this email. Sign in instead.")
        start_session(db, user, response)
        db.commit()
        return {"email": user.email}


@app.post("/api/auth/login")
def login(body: Credentials, response: Response):
    email = body.email.lower()
    throttle(f"login:{email}")
    with Session() as db:
        user = db.scalar(select(User).where(User.email == email))
        if not check_password(user, body.password):
            record_failure(f"login:{email}")
            raise HTTPException(401, "The email or password is not right.")
        start_session(db, user, response)
        db.commit()
        return {"email": user.email}


@app.post("/api/auth/logout")
def logout(request: Request, response: Response):
    with Session() as db:
        end_session(db, request, response)
        db.commit()
    return {"ok": True}


@app.get("/api/me")
def me(user: User = Depends(current_user)):
    return {"email": user.email}


# ---- Documents ----

def document_json(d: Document, user: User) -> dict:
    return dict(id=d.id, name=d.name, size=d.size, shared=d.shared, mine=d.owner_id == user.id,
                status=d.status, error=d.error, created_at=d.created_at)


@app.get("/api/documents")
def documents(user: User = Depends(current_user)):
    with Session() as db:
        return [document_json(d, user) for d in
                db.scalars(select(Document).where(visible(user.id)).order_by(Document.id.desc()))]


@app.post("/api/documents")
def upload(file: UploadFile, tasks: BackgroundTasks, user: User = Depends(current_user)):
    name = Path((file.filename or "").replace("\\", "/")).name.replace("\x00", "")[:200]
    if Path(name).suffix.lower() not in SUPPORTED:
        raise HTTPException(415, "This file type is not supported. Use " + ", ".join(sorted(SUPPORTED)) + ".")
    limit = settings.max_upload_mb * 1024 * 1024
    data = file.file.read(limit + 1)
    if len(data) > limit:
        raise HTTPException(413, f"This file is larger than {settings.max_upload_mb} MB.")
    if not data:
        raise HTTPException(422, "This file is empty.")
    with Session() as db:
        doc = Document(owner_id=user.id, name=name, size=len(data), data=data)
        db.add(doc)
        db.commit()
        tasks.add_task(index_document, doc.id)
        return document_json(doc, user)


class DocumentChange(BaseModel):
    shared: bool


@app.patch("/api/documents/{item_id}")
def change_document(item_id: int, body: DocumentChange, user: User = Depends(current_user)):
    with Session() as db:
        doc = owned(db, Document, item_id, user)
        doc.shared = body.shared
        db.commit()
        return document_json(doc, user)


@app.delete("/api/documents/{item_id}")
def delete_document(item_id: int, user: User = Depends(current_user)):
    with Session() as db:
        owned(db, Document, item_id, user)
        db.execute(delete(Document).where(Document.id == item_id))
        db.commit()
    return {"ok": True}


@app.get("/api/documents/{item_id}/download")
def download_document(item_id: int, user: User = Depends(current_user)):
    with Session() as db:
        doc = db.scalar(select(Document).where(Document.id == item_id, visible(user.id)))
        if not doc:
            raise HTTPException(404, "Not found.")
        return download(doc.name, doc.data)


@app.get("/api/parts/{part_id}")
def part(part_id: int, user: User = Depends(current_user)):
    with Session() as db:
        row = db.execute(select(Chunk, Document).join(Document, Document.id == Chunk.document_id)
                         .where(Chunk.id == part_id, visible(user.id))).first()
        if not row:
            raise HTTPException(404, "This document was deleted or is no longer shared with you.")
        chunk, doc = row
        return dict(document_id=doc.id, document=doc.name, location=chunk.location, blocks=as_blocks(chunk.text))


# ---- Files the agent created ----

@app.get("/api/files")
def files(user: User = Depends(current_user)):
    with Session() as db:
        return [dict(id=f.id, name=f.name, size=f.size, created_at=f.created_at) for f in db.scalars(
            select(CreatedFile).where(CreatedFile.user_id == user.id).order_by(CreatedFile.id.desc()))]


@app.get("/api/files/{item_id}/download")
def download_file(item_id: int, user: User = Depends(current_user)):
    with Session() as db:
        file = owned(db, CreatedFile, item_id, user)
        return download(file.name, file.data)


@app.delete("/api/files/{item_id}")
def delete_file(item_id: int, user: User = Depends(current_user)):
    with Session() as db:
        db.delete(owned(db, CreatedFile, item_id, user))
        db.commit()
    return {"ok": True}


# ---- Conversations ----

@app.get("/api/conversations")
def conversations(user: User = Depends(current_user)):
    with Session() as db:
        return [dict(id=c.id, title=c.title) for c in db.scalars(
            select(Conversation).where(Conversation.user_id == user.id)
            .order_by(Conversation.updated_at.desc()).limit(200))]


@app.get("/api/conversations/{item_id}")
def conversation(item_id: int, user: User = Depends(current_user)):
    with Session() as db:
        c = owned(db, Conversation, item_id, user)
        turns = db.scalars(select(Turn).where(Turn.conversation_id == c.id).order_by(Turn.id))
        return dict(id=c.id, title=c.title, turns=[
            dict(id=t.id, question=t.question, answer=t.answer, status=t.status, error=t.error,
                 steps=t.steps, sources=t.sources) for t in turns])


@app.delete("/api/conversations/{item_id}")
def delete_conversation(item_id: int, user: User = Depends(current_user)):
    with Session() as db:
        owned(db, Conversation, item_id, user)
        db.execute(delete(Conversation).where(Conversation.id == item_id))
        db.commit()
    return {"ok": True}


class Question(BaseModel):
    text: str = Field(min_length=1, max_length=20000)
    conversation_id: int | None = None


@app.post("/api/ask")
def ask(body: Question, user: User = Depends(current_user)):
    question = body.text.replace("\x00", "").strip()
    if not question:
        raise HTTPException(422, "Write a question first.")
    with Session() as db:
        db.execute(select(User.id).where(User.id == user.id).with_for_update())  # one at a time per person
        now = datetime.now(timezone.utc)
        asked = select(func.count(Ask.id)).where(Ask.user_id == user.id, Ask.created_at > now - timedelta(days=1))
        if db.scalar(asked) >= settings.daily_message_limit:
            raise HTTPException(429, f"You have reached the limit of {settings.daily_message_limit} questions a day.")
        if body.conversation_id:
            c = owned(db, Conversation, body.conversation_id, user)
            if db.scalar(select(func.count(Turn.id)).where(
                    Turn.conversation_id == c.id, Turn.status == "running",
                    Turn.created_at > now - timedelta(minutes=15))):
                raise HTTPException(409, "The last question in this chat is still being answered.")
        else:
            title = " ".join(question.split())
            c = Conversation(user_id=user.id, title=title if len(title) <= 60 else title[:59] + "…")
            db.add(c)
            db.flush()
        turn = Turn(conversation_id=c.id, question=question)
        db.add_all([turn, Ask(user_id=user.id)])
        db.commit()
        run = Run(turn.id, c.id, user.id, question)
    run.emit("start", conversation_id=c.id, title=c.title, turn_id=turn.id)
    return StreamingResponse(stream_run(run), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# ---- The web app ----

static = Path(settings.static_dir).resolve()
# Some Windows computers list these as plain text, and browsers then refuse to run the page.
mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("text/css", ".css")
mimetypes.add_type("image/svg+xml", ".svg")


@app.get("/{path:path}", include_in_schema=False)
def web(path: str):
    if path.startswith("api/"):
        raise HTTPException(404, "Not found.")
    file = (static / path).resolve()
    if file.is_file() and file.is_relative_to(static):
        return FileResponse(file)
    if not (static / "index.html").is_file():
        raise HTTPException(404, "The web app is not built. Run: npm run build")
    return FileResponse(static / "index.html", headers={"Cache-Control": "no-cache"})
