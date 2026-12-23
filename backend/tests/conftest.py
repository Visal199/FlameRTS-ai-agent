import os
import socket
import threading
import time

import httpx
import pytest
import uvicorn

os.environ["DATABASE_URL"] = os.environ.get("TEST_DATABASE_URL", "postgresql+psycopg://agent:agent@localhost:5432/agent_test")
assert os.environ["DATABASE_URL"].endswith("_test"), "Tests erase the database, so its name must end in _test"


def serve(app) -> str:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(0.02)
    return f"http://127.0.0.1:{port}"


from tests import fake_claude  # noqa: E402

os.environ.update(ANTHROPIC_BASE_URL=serve(fake_claude.app), ANTHROPIC_API_KEY="test", AI_PROVIDER="claude", SIGNUP_CODE="team",
                  NO_PROXY="127.0.0.1,localhost")

from app import main, models, security  # noqa: E402

models.Base.metadata.drop_all(models.engine)
BASE = serve(main.app)


@pytest.fixture(autouse=True)
def clean():
    with models.Session() as db:
        for table in reversed(models.Base.metadata.sorted_tables):
            db.execute(table.delete())
        db.commit()
    security._failures.clear()
    fake_claude.seen.clear()


@pytest.fixture
def join():
    made = []

    def make(email="a@example.com", code="team"):
        c = httpx.Client(base_url=BASE, timeout=30)
        made.append(c)
        r = c.post("/api/auth/signup", json=dict(email=email, password="long-enough", code=code))
        assert r.status_code == 200, r.text
        return c

    yield make
    for c in made:
        c.close()
