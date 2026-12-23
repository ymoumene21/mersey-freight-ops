import json
import os
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx2
import pytest
from anthropic import Anthropic, DefaultHttpxClient
from fastapi.testclient import TestClient
from sqlalchemy import make_url
from sqlalchemy.orm import Session

from app.config import Settings
from app.db.session import ensure_database, open_database
from app.main import create_app

# Set this to run the whole suite on Postgres instead of SQLite. The login must be able to create
# roles and databases, so point it at a throwaway server.
POSTGRES_OWNER_URL = os.environ.get("TEST_POSTGRES_OWNER_URL")


def app_url(owner_url: str) -> str:
    """The read-only login for the same database."""
    url = make_url(owner_url).set(username="mersey_test_app", password="it's-only-a-test")
    return url.render_as_string(hide_password=False)


def make_settings(database: Path, **overrides: Any) -> Settings:
    """Settings isolated from the developer's own .env file and environment."""
    values = {"agent_mode": "demo", "anthropic_api_key": None, "database_path": database}
    if POSTGRES_OWNER_URL:
        values["database_url"] = app_url(POSTGRES_OWNER_URL)
    return Settings(_env_file=None, **(values | overrides))


@pytest.fixture(scope="session")
def database(tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = tmp_path_factory.mktemp("db") / "test.db"
    ensure_database(path)
    if POSTGRES_OWNER_URL:
        from app.db.postgres import set_up

        set_up(POSTGRES_OWNER_URL, app_url(POSTGRES_OWNER_URL))
    return path


@pytest.fixture
def session(database: Path) -> Iterator[Session]:
    engine = open_database(make_settings(database))
    with Session(engine) as session:
        yield session
    engine.dispose()


@pytest.fixture
def client(database: Path) -> Iterator[TestClient]:
    with TestClient(create_app(make_settings(database))) as client:
        yield client


def api_message(stop_reason: str, *blocks: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": "msg_test",
        "type": "message",
        "role": "assistant",
        "model": "claude-opus-5-6",
        "content": list(blocks),
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "usage": {"input_tokens": 10, "output_tokens": 5},
    }


def text(value: str) -> dict[str, Any]:
    return {"type": "text", "text": value}


def tool_use(name: str, arguments: dict[str, Any], call_id: str = "toolu_1") -> dict[str, Any]:
    return {"type": "tool_use", "id": call_id, "name": name, "input": arguments}


class FakeClaude:
    """The real SDK over a scripted HTTP transport. No request leaves the process."""

    def __init__(self, reply: Callable[[int], httpx2.Response | dict[str, Any]]) -> None:
        self.requests: list[dict[str, Any]] = []

        def handle(request: httpx2.Request) -> httpx2.Response:
            self.requests.append(json.loads(request.content))
            outcome = reply(len(self.requests) - 1)
            if isinstance(outcome, httpx2.Response):
                return outcome
            return httpx2.Response(200, json=outcome)

        self.client = Anthropic(
            api_key="test-key",
            max_retries=0,
            http_client=DefaultHttpxClient(transport=httpx2.MockTransport(handle)),
        )

    @classmethod
    def script(cls, *replies: httpx2.Response | dict[str, Any]) -> "FakeClaude":
        return cls(lambda index: replies[index])
