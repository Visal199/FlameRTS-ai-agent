"""Keyword search (BM25) that also works for languages written without spaces."""

import threading
import unicodedata
from collections import Counter
from itertools import groupby

import snowballstemmer
from sqlalchemy import delete, insert, or_, select, text

from .extract import ExtractError, chunk, extract
from .models import Chunk, Document, Posting, Session

_local = threading.local()


def _stem(word: str) -> str:
    # A stemmer keeps state while it works, so each thread needs its own.
    if not hasattr(_local, "stemmer"):
        _local.stemmer = snowballstemmer.stemmer("english")
    return _local.stemmer.stemWord(word)


def _script(ch: str) -> str:
    code = ord(ch)
    if 0x0E00 <= code <= 0x0EFF or 0x1000 <= code <= 0x109F or 0x1780 <= code <= 0x17FF:
        return "sea"  # Thai, Lao, Burmese, Khmer
    if 0x3040 <= code <= 0x30FF or 0x3400 <= code <= 0x9FFF:
        return "cjk"
    return "word" if unicodedata.category(ch)[0] in "LNM" else ""


def terms(value: str) -> list[str]:
    out = []
    for script, run in groupby(unicodedata.normalize("NFKC", value).lower(), _script):
        if not script:
            continue
        word = "".join(run)
        size = {"sea": 3, "cjk": 2}.get(script)
        if size is None:
            out.append(_stem(word[:60]))
        elif len(word) <= size:
            out.append(word)
        else:
            out += [word[i:i + size] for i in range(len(word) - size + 1)]
    return out


def visible(user_id: int):
    return or_(Document.owner_id == user_id, Document.shared)


def index_document(document_id: int) -> None:
    """Read, split and index one uploaded document. Safe to run again."""
    with Session() as db:
        doc = db.get(Document, document_id)
        if not doc:
            return
        try:
            parts = chunk(extract(doc.name, doc.data))
            db.execute(delete(Chunk).where(Chunk.document_id == doc.id))
            name_terms = terms(doc.name.rsplit(".", 1)[0])
            rows, counts = [], []
            for n, (location, body) in enumerate(parts, 1):
                found = terms(body) + name_terms
                counts.append(Counter(found))
                rows.append(dict(document_id=doc.id, position=n, location=location,
                                 text=body, length=len(found)))
            ids = db.scalars(insert(Chunk).returning(Chunk.id, sort_by_parameter_order=True), rows).all()
            postings = [dict(term=t, chunk_id=i, count=c)
                        for i, counter in zip(ids, counts) for t, c in counter.items()]
            if postings:
                db.execute(insert(Posting), postings)
            doc.parts, doc.status, doc.error = len(parts), "ready", None
        except ExtractError as e:
            doc.status, doc.error = "failed", str(e)
        except Exception:
            db.rollback()
            doc = db.get(Document, document_id)
            if doc:
                doc.status, doc.error = "failed", "Something went wrong while reading this file. Upload it again."
            db.commit()
            raise
        db.commit()


_BM25 = text("""
WITH scope AS (
  SELECT c.id, c.length FROM chunks c JOIN documents d ON d.id = c.document_id
  WHERE d.status = 'ready' AND (d.owner_id = :user OR d.shared)
    AND (:all_docs OR d.id = ANY(:docs))
), stats AS (SELECT count(*)::float AS n, avg(length)::float AS avg_len FROM scope),
hits AS (
  SELECT p.chunk_id, p.count::float AS tf, s.length,
         count(*) OVER (PARTITION BY p.term)::float AS df
  FROM postings p JOIN scope s ON s.id = p.chunk_id WHERE p.term = ANY(:terms)
)
SELECT chunk_id, sum(ln(1 + (n - df + 0.5) / (df + 0.5))
       * tf * 2.2 / (tf + 1.2 * (0.25 + 0.75 * length / avg_len))) AS score
FROM hits, stats GROUP BY chunk_id ORDER BY score DESC, chunk_id LIMIT :limit
""")


def search(db, user_id: int, query: str, document_ids: list[int] | None = None, limit: int = 8):
    wanted = sorted(set(terms(query)))[:200]
    if not wanted:
        return []
    ids = [r.chunk_id for r in db.execute(_BM25, dict(
        user=user_id, all_docs=not document_ids, docs=document_ids or [0], terms=wanted, limit=limit))]
    rows = {c.id: (c, d) for c, d in db.execute(
        select(Chunk, Document).join(Document, Document.id == Chunk.document_id).where(Chunk.id.in_(ids)))}
    return [rows[i] for i in ids if i in rows]
