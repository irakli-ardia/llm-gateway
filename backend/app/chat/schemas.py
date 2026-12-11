"""The public chat request contract and the upstream completion we accept."""

import json
from typing import Any, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    model_serializer,
    model_validator,
)

MAX_TEXT = 200_000  # characters: message content and tool-call arguments
MAX_ID = 256  # characters: a tool-call id, or the name of a called function
MAX_SCHEMA = 50_000  # characters of one tool's serialized JSON Schema


# Shared by requests and upstream replies, so unknown keys are ignored, not rejected.
class FunctionCall(BaseModel):
    model_config = ConfigDict(strict=True)

    name: str = Field(min_length=1)
    arguments: str  # a JSON string, passed through unparsed


class ToolCall(BaseModel):
    model_config = ConfigDict(strict=True)

    id: str = Field(min_length=1)
    type: Literal["function"]
    function: FunctionCall


class Message(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    role: Literal["system", "user", "assistant", "tool"]
    content: str = Field(max_length=MAX_TEXT)
    tool_calls: list[ToolCall] | None = Field(default=None, max_length=128)
    tool_call_id: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _only_a_tool_call_turn_may_omit_content(cls, data: Any) -> Any:
        """`content` may be null or absent only on an assistant message that has tool_calls."""
        if isinstance(data, dict) and data.get("content") is None:
            if data.get("role") != "assistant" or not data.get("tool_calls"):
                raise ValueError("content is required unless an assistant message has tool_calls")
            return data | {"content": ""}  # keeps `content` a str for the budget estimate
        return data

    @model_validator(mode="after")
    def _tool_fields_match_role(self) -> Self:
        if self.tool_calls is not None and self.role != "assistant":
            raise ValueError("tool_calls is only valid on assistant messages")
        if (self.role == "tool") != (self.tool_call_id is not None):
            raise ValueError("tool_call_id is required on, and only on, tool messages")
        # bounded here, not on ToolCall, which also parses upstream replies
        calls = self.tool_calls or []
        if any(len(c.function.arguments) > MAX_TEXT for c in calls):
            raise ValueError(f"tool call arguments exceed {MAX_TEXT} characters")
        ids = [self.tool_call_id or "", *(c.id for c in calls), *(c.function.name for c in calls)]
        if any(len(i) > MAX_ID for i in ids):
            raise ValueError(f"tool call ids and names are limited to {MAX_ID} characters")
        return self


class ToolFunction(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    name: str = Field(min_length=1, max_length=64)
    description: str | None = Field(default=None, max_length=MAX_TEXT)
    parameters: dict[str, Any] | None = None
    strict: bool | None = None

    @model_validator(mode="after")
    def _schema_is_bounded(self) -> Self:
        if len(json.dumps(self.parameters)) > MAX_SCHEMA:
            raise ValueError(f"tool parameters exceed {MAX_SCHEMA} characters")
        return self


class Tool(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    type: Literal["function"]
    function: ToolFunction


class ToolName(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    name: str = Field(min_length=1)


class NamedToolChoice(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    type: Literal["function"]
    function: ToolName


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
    tools: list[Tool] | None = Field(default=None, min_length=1, max_length=128)
    tool_choice: Literal["none", "auto", "required"] | NamedToolChoice | None = None

    @model_validator(mode="after")
    def _tool_choice_needs_tools(self) -> Self:
        if self.tool_choice is not None and not self.tools:
            raise ValueError("tool_choice requires tools")
        if isinstance(self.tool_choice, NamedToolChoice):
            names = {t.function.name for t in self.tools or []}
            if self.tool_choice.function.name not in names:
                raise ValueError("tool_choice names a function that is not in tools")
        return self

    @model_validator(mode="after")
    def _stream_options_need_stream(self) -> Self:
        if self.stream_options is not None and not self.stream:
            raise ValueError("stream_options requires stream: true")
        return self


def _without_null_tool_calls(dumped: dict[str, Any]) -> dict[str, Any]:
    """Plain replies keep their old shape: `tool_calls` appears only when there are some."""
    if dumped.get("tool_calls") is None:
        dumped.pop("tool_calls", None)
    return dumped


# Upstream schemas ignore unknown fields: the response is rebuilt from these models only.
class CompletionMessage(BaseModel):
    model_config = ConfigDict(strict=True)

    role: Literal["assistant"]
    content: str | None
    tool_calls: list[ToolCall] | None = None

    @model_serializer(mode="wrap")
    def _omit_absent_tool_calls(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        return _without_null_tool_calls(handler(self))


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


class DeltaFunction(BaseModel):
    model_config = ConfigDict(strict=True)

    name: str | None = None
    arguments: str | None = None

    @model_serializer(mode="wrap")
    def _omit_nulls(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        return {k: v for k, v in handler(self).items() if v is not None}


class DeltaToolCall(BaseModel):
    """A streamed tool-call fragment: only `index` is always present."""

    model_config = ConfigDict(strict=True)

    index: int
    id: str | None = None
    type: Literal["function"] | None = None
    function: DeltaFunction | None = None

    @model_serializer(mode="wrap")
    def _omit_nulls(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        return {k: v for k, v in handler(self).items() if v is not None}


class Delta(BaseModel):
    model_config = ConfigDict(strict=True)

    role: Literal["assistant"] | None = None
    content: str | None = None
    tool_calls: list[DeltaToolCall] | None = None

    @model_serializer(mode="wrap")
    def _omit_absent_tool_calls(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        return _without_null_tool_calls(handler(self))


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
