import hashlib
import secrets
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone

from argon2 import PasswordHasher
from argon2.exceptions import Argon2Error, InvalidHashError
from fastapi import HTTPException, Request, Response

from .config import settings
from .models import LoginSession, Session, User

COOKIE = "session"
hasher = PasswordHasher()
_DUMMY_HASH = hasher.hash("no such user")
_failures: dict[str, deque] = defaultdict(deque)


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def check_password(user: User | None, password: str) -> bool:
    # Always hash, so response time doesn't reveal which emails have accounts.
    try:
        hasher.verify(user.password_hash if user else _DUMMY_HASH, password)
        return user is not None
    except (Argon2Error, InvalidHashError):
        return False


def throttle(key: str, limit: int = 8, window: int = 900) -> None:
    """Refuse after `limit` recorded failures. In memory, so per server process."""
    recent = _failures[key]
    while recent and recent[0] < time.monotonic() - window:
        recent.popleft()
    if len(recent) >= limit:
        raise HTTPException(429, "Too many attempts. Try again in 15 minutes.")
    if not recent:
        _failures.pop(key, None)


def record_failure(key: str) -> None:
    _failures[key].append(time.monotonic())


def start_session(db, user: User, response: Response) -> None:
    token = secrets.token_urlsafe(32)
    age = timedelta(days=settings.session_days)
    db.add(LoginSession(token_hash=_digest(token), user_id=user.id,
                        expires_at=datetime.now(timezone.utc) + age))
    response.set_cookie(COOKIE, token, max_age=int(age.total_seconds()), httponly=True,
                        samesite="lax", secure=settings.cookie_secure)


def end_session(db, request: Request, response: Response) -> None:
    row = db.get(LoginSession, _digest(request.cookies.get(COOKIE, "")))
    if row:
        db.delete(row)
    response.delete_cookie(COOKIE)


def current_user(request: Request) -> User:
    token = request.cookies.get(COOKIE)
    if token:
        with Session() as db:
            row = db.get(LoginSession, _digest(token))
            if row and row.expires_at > datetime.now(timezone.utc):
                return db.get(User, row.user_id)
    raise HTTPException(401, "Sign in to continue.")
