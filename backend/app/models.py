from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, LargeBinary, Text, create_engine, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker

from .config import settings

engine = create_engine(settings.database_url, pool_pre_ping=True, pool_size=10, max_overflow=20)
Session = sessionmaker(engine, expire_on_commit=False)


class Base(DeclarativeBase):
    type_annotation_map = {str: Text, datetime: DateTime(timezone=True), dict: JSONB, list: JSONB}


def fk(target: str):
    return mapped_column(ForeignKey(target, ondelete="CASCADE"), index=True)


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(unique=True)
    password_hash: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class LoginSession(Base):
    __tablename__ = "login_sessions"
    token_hash: Mapped[str] = mapped_column(primary_key=True)
    user_id: Mapped[int] = fk("users.id")
    expires_at: Mapped[datetime]


class Document(Base):
    __tablename__ = "documents"
    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = fk("users.id")
    name: Mapped[str]
    size: Mapped[int]
    data: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)
    shared: Mapped[bool] = mapped_column(default=False)
    status: Mapped[str] = mapped_column(default="processing")  # processing | ready | failed
    error: Mapped[str | None]
    parts: Mapped[int] = mapped_column(default=0)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class Chunk(Base):
    """One searchable part of a document."""

    __tablename__ = "chunks"
    id: Mapped[int] = mapped_column(primary_key=True)
    document_id: Mapped[int] = fk("documents.id")
    position: Mapped[int]  # 1-based order inside the document
    location: Mapped[str]  # "Page 3", "Sheet Sales, rows 2-30"
    text: Mapped[str]
    length: Mapped[int]  # number of search terms


class Posting(Base):
    """Search index: how often each term appears in each chunk."""

    __tablename__ = "postings"
    term: Mapped[str] = mapped_column(primary_key=True)
    chunk_id: Mapped[int] = mapped_column(
        ForeignKey("chunks.id", ondelete="CASCADE"), primary_key=True
    )
    count: Mapped[int]
    __table_args__ = (Index("ix_postings_chunk", "chunk_id"),)


class Conversation(Base):
    __tablename__ = "conversations"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = fk("users.id")
    title: Mapped[str]
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())


class Turn(Base):
    """One question and everything the agent did to answer it."""

    __tablename__ = "turns"
    id: Mapped[int] = mapped_column(primary_key=True)
    conversation_id: Mapped[int] = fk("conversations.id")
    question: Mapped[str]
    answer: Mapped[str] = mapped_column(default="")
    status: Mapped[str] = mapped_column(default="running")  # running | done | stopped | failed
    error: Mapped[str | None]
    steps: Mapped[list] = mapped_column(default=list)
    sources: Mapped[list] = mapped_column(default=list)
    # Exact API messages, kept only for turns that ended cleanly.
    api_messages: Mapped[list] = mapped_column(default=list, deferred=True)
    usage: Mapped[dict] = mapped_column(default=dict)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class Ask(Base):
    """One row per question, for the daily limit. Outlives deleted conversations."""

    __tablename__ = "asks"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = fk("users.id")
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class CreatedFile(Base):
    """A file the agent wrote for the user."""

    __tablename__ = "created_files"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = fk("users.id")
    name: Mapped[str]
    size: Mapped[int]
    data: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
