"""The public chat request contract and the upstream completion we accept."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class Message(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    role: Literal["system", "user", "assistant"]
    content: str


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    model: str = Field(min_length=1)
    messages: list[Message] = Field(min_length=1)
    temperature: float | None = Field(default=None, ge=0, le=2)
    max_tokens: int | None = Field(default=None, ge=1)
    stream: bool = False


# Upstream schemas ignore unknown fields: the response is rebuilt from these models only.
class CompletionMessage(BaseModel):
    model_config = ConfigDict(strict=True)

    role: Literal["assistant"]
    content: str | None


class Choice(BaseModel):
    model_config = ConfigDict(strict=True)

    index: int
    message: CompletionMessage
    finish_reason: str | None


class Usage(BaseModel):
    model_config = ConfigDict(strict=True)

    prompt_tokens: int = Field(ge=0)
    completion_tokens: int = Field(ge=0)
    total_tokens: int = Field(ge=0)


class Completion(BaseModel):
    model_config = ConfigDict(strict=True)

    id: str
    object: Literal["chat.completion"]
    created: int
    choices: list[Choice] = Field(min_length=1)
    usage: Usage | None = None  # missing usage stays null, never zero
