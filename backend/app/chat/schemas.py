"""The public chat request contract and the upstream completion we accept."""

from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Message(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    role: Literal["system", "user", "assistant"]
    content: str = Field(max_length=200_000)


class StreamOptions(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    include_usage: bool = False


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    model: str = Field(min_length=1)
    messages: list[Message] = Field(min_length=1, max_length=256)
    temperature: float | None = Field(default=None, ge=0, le=2)
    max_tokens: int | None = Field(default=None, ge=1)
    stream: bool = False
    stream_options: StreamOptions | None = None

    @model_validator(mode="after")
    def _stream_options_need_stream(self) -> Self:
        if self.stream_options is not None and not self.stream:
            raise ValueError("stream_options requires stream: true")
        return self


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


class Delta(BaseModel):
    model_config = ConfigDict(strict=True)

    role: Literal["assistant"] | None = None
    content: str | None = None


class ChunkChoice(BaseModel):
    model_config = ConfigDict(strict=True)

    index: int
    delta: Delta
    finish_reason: str | None = None


class Chunk(BaseModel):
    model_config = ConfigDict(strict=True)

    id: str
    object: Literal["chat.completion.chunk"]
    created: int
    choices: list[ChunkChoice]  # empty in the usage-only chunk
    usage: Usage | None = None
