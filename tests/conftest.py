import json
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx2
import pytest
from anthropic import Anthropic, DefaultHttpxClient
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.config import Settings
from app.db.session import ensure_database, read_only_engine
from app.main import create_app


def make_settings(database: Path, **overrides: Any) -> Settings:
    """Settings isolated from the developer's own .env file and environment."""
    values = {"agent_mode": "demo", "anthropic_api_key": None, "database_path": database}
    return Settings(_env_file=None, **(values | overrides))


@pytest.fixture(scope="session")
def database(tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = tmp_path_factory.mktemp("db") / "test.db"
    ensure_database(path)
    return path


@pytest.fixture
def session(database: Path) -> Iterator[Session]:
    engine = read_only_engine(database)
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
