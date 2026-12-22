"""Types shared by the live agent and the demonstration path."""

from typing import Literal

from pydantic import BaseModel, Field

from app.agent.tools import ToolCall


class Turn(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=8000)


class AgentReply(BaseModel):
    mode: Literal["live", "demo"]
    model: str | None
    answer: str
    tool_calls: list[ToolCall]
    # Amounts or record IDs in the answer that appear in none of its tool results.
    unverified: list[str] = []
    input_tokens: int = 0
    output_tokens: int = 0


class AgentError(Exception):
    """A live-agent failure with a message that is safe to show."""

    def __init__(self, code: str, message: str, status: int = 502) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
