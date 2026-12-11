# ruff: noqa: F401, F811  (api, chat_app and upstream are fixtures imported from test_chat)
import json
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from test_chat import BODY, COMPLETION, PATH, Upstream, api, chat_app, upstream

from app.chat.catalog import Deployment
from app.chat.schemas import MAX_ID, MAX_SCHEMA, MAX_TEXT
from app.chat.schemas import ChatRequest as ChatBody
from app.keys.manage import reservations

TOOL = {
    "type": "function",
    "function": {
        "name": "get_weather",
        "description": "Weather for a city",
        "parameters": {"type": "object", "properties": {"city": {"type": "string"}}},
    },
}
CALL: dict[str, Any] = {
    "id": "call_1",
    "type": "function",
    "function": {"name": "get_weather", "arguments": "{}"},
}
WITH_TOOLS = BODY | {"tools": [TOOL], "tool_choice": "auto"}


def _reply(message: dict[str, object], finish: str) -> dict[str, object]:
    choice = {"index": 0, "message": message, "finish_reason": finish}
    return COMPLETION | {"choices": [choice]}


def test_tools_and_tool_choice_reach_the_provider(api: TestClient, upstream: Upstream) -> None:
    named = {"type": "function", "function": {"name": "get_weather"}}
    assert api.post(PATH, json=WITH_TOOLS | {"tool_choice": named}).status_code == 200

    sent = json.loads(upstream.requests[0].content)
    assert sent["tools"] == [TOOL]
    assert sent["tool_choice"] == named


def test_a_tool_call_round_trip(api: TestClient, upstream: Upstream) -> None:
    upstream.reply = lambda _: httpx.Response(
        200, json=_reply({"role": "assistant", "content": None, "tool_calls": [CALL]}, "tool_calls")
    )
    first = api.post(PATH, json=WITH_TOOLS).json()["choices"][0]
    assert first["finish_reason"] == "tool_calls"
    assert first["message"] == {"role": "assistant", "content": None, "tool_calls": [CALL]}

    upstream.reply = lambda _: httpx.Response(200, json=COMPLETION)
    messages = [
        *BODY["messages"],
        {"role": "assistant", "content": None, "tool_calls": [CALL]},
        {"role": "tool", "tool_call_id": "call_1", "content": "sunny"},
    ]
    assert api.post(PATH, json=WITH_TOOLS | {"messages": messages}).status_code == 200
    sent = json.loads(upstream.requests[-1].content)["messages"]
    assert sent[1]["tool_calls"] == [CALL]
    assert sent[2] == {"role": "tool", "tool_call_id": "call_1", "content": "sunny"}


def test_unknown_keys_on_an_upstream_tool_call_are_dropped(
    api: TestClient, upstream: Upstream
) -> None:
    noisy = {**CALL, "index": 0, "function": {**CALL["function"], "extra": 1}}
    message: dict[str, object] = {"role": "assistant", "content": None, "tool_calls": [noisy]}
    upstream.reply = lambda _: httpx.Response(200, json=_reply(message, "tool_calls"))
    response = api.post(PATH, json=WITH_TOOLS)

    assert response.status_code == 200
    assert response.json()["choices"][0]["message"]["tool_calls"] == [CALL]


def test_streamed_tool_call_deltas_pass_through(api: TestClient, upstream: Upstream) -> None:
    def chunk(delta: dict[str, object], finish: str | None = None) -> str:
        choice = {"index": 0, "delta": delta, "finish_reason": finish}
        body = {"id": "c1", "object": "chat.completion.chunk", "created": 1, "choices": [choice]}
        return f"data: {json.dumps(body)}\n\n"

    def fragment(**function: str) -> dict[str, object]:
        return {"tool_calls": [{"index": 0, "function": function}]}

    start = {"index": 0, "id": "call_1", "type": "function", "function": {"name": "get_weather"}}
    sse = (
        chunk({"role": "assistant", "tool_calls": [start]})
        + chunk(fragment(arguments='{"city"'))
        + chunk(fragment(arguments=':"Rome"}'), "tool_calls")
        + "data: [DONE]\n\n"
    )
    upstream.reply = lambda _: httpx.Response(
        200, text=sse, headers={"Content-Type": "text/event-stream"}
    )
    response = api.post(PATH, json=WITH_TOOLS | {"stream": True})

    frames = [json.loads(f[6:]) for f in response.text.split("\n\n") if f.startswith("data: {")]
    deltas = [f["choices"][0]["delta"] for f in frames]
    assert deltas[0]["tool_calls"] == [start]
    assert deltas[1]["tool_calls"] == [{"index": 0, "function": {"arguments": '{"city"'}}]
    assert "".join(d["tool_calls"][0]["function"].get("arguments", "") for d in deltas) == (
        '{"city":"Rome"}'
    )
    assert frames[-1]["choices"][0]["finish_reason"] == "tool_calls"


@pytest.mark.parametrize(
    "extra",
    [
        {"tools": [{"type": "function", "function": {}}]},
        {"tools": [{"type": "retrieval"}]},
        {"tools": [{"type": "function", "function": {"name": "f", "parameters": "x"}}]},
        {"tools": []},
        {"tool_choice": "auto"},
        {"tools": [TOOL], "tool_choice": "sometimes"},
        {"tools": [TOOL], "tool_choice": {"type": "function", "function": {}}},
        {"messages": [{"role": "tool", "content": "x"}]},
        {"messages": [{"role": "user", "content": "x", "tool_call_id": "c"}]},
        {"messages": [{"role": "user", "content": "x", "tool_calls": [CALL]}]},
        {"messages": [{"role": "user", "content": None}]},
        {"messages": [{"role": "user"}]},
        {"messages": [{"role": "system", "content": None}]},
        {"messages": [{"role": "tool", "tool_call_id": "c", "content": None}]},
        {"messages": [{"role": "assistant", "content": None}]},
        {"messages": [{"role": "assistant", "content": None, "tool_calls": []}]},
        {"tools": [TOOL], "tool_choice": {"type": "function", "function": {"name": "other"}}},
    ],
)
def test_bad_tool_input_is_a_400_with_no_upstream_call(
    api: TestClient, upstream: Upstream, extra: dict[str, object]
) -> None:
    response = api.post(PATH, json=BODY | extra)

    assert response.status_code == 400
    assert response.json()["error"]["type"] == "invalid_request_error"
    assert upstream.requests == []


def test_openai_sdk_tool_call_round_trip(api: TestClient, upstream: Upstream) -> None:
    from openai import OpenAI  # the SDK rides on the TestClient, so no socket is opened

    key = api.headers["Authorization"].removeprefix("Bearer ")
    client = OpenAI(base_url="http://testserver/v1", api_key=key, http_client=api)
    upstream.reply = lambda _: httpx.Response(
        200, json=_reply({"role": "assistant", "content": None, "tool_calls": [CALL]}, "tool_calls")
    )
    first = client.chat.completions.create(
        model="smart-chat",
        messages=[{"role": "user", "content": "Weather in Rome?"}],
        tools=[TOOL],  # type: ignore[list-item]  # plain dict mirrors the wire format
    )
    (call,) = first.choices[0].message.tool_calls or []
    assert call.id == "call_1" and call.function.name == "get_weather"  # type: ignore[union-attr]

    upstream.reply = lambda _: httpx.Response(200, json=COMPLETION)
    second = client.chat.completions.create(
        model="smart-chat",
        messages=[
            {"role": "user", "content": "Weather in Rome?"},
            {"role": "assistant", "content": None, "tool_calls": [CALL]},  # type: ignore[list-item]
            {"role": "tool", "tool_call_id": call.id, "content": "sunny"},
        ],
        tools=[TOOL],  # type: ignore[list-item]
    )
    assert second.choices[0].message.content == "Hi!"


def _padded(size: int) -> dict[str, str]:
    """A dict whose JSON serialization is exactly `size` characters."""
    return {"d": "x" * (size - len('{"d": ""}'))}


def _tool_with(parameters: dict[str, str]) -> dict[str, object]:
    return {"type": "function", "function": {"name": "f", "parameters": parameters}}


def _call_with(arguments: str) -> dict[str, object]:
    return CALL | {"function": {"name": "get_weather", "arguments": arguments}}


def _assistant(arguments: str) -> dict[str, object]:
    return {"role": "assistant", "content": None, "tool_calls": [_call_with(arguments)]}


def test_tool_size_limits_have_exact_boundaries(api: TestClient, upstream: Upstream) -> None:
    at_limit = BODY | {"tools": [_tool_with(_padded(MAX_SCHEMA))]}
    assert api.post(PATH, json=at_limit).status_code == 200

    over = BODY | {"tools": [_tool_with(_padded(MAX_SCHEMA + 1))]}
    assert api.post(PATH, json=over).status_code == 400

    messages = [*BODY["messages"], _assistant("x" * MAX_TEXT)]
    assert api.post(PATH, json=BODY | {"messages": messages}).status_code == 200
    assert len(upstream.requests) == 2

    messages = [*BODY["messages"], _assistant("x" * (MAX_TEXT + 1))]
    assert api.post(PATH, json=BODY | {"messages": messages}).status_code == 400
    assert len(upstream.requests) == 2  # neither oversized request reached the provider


def test_the_budget_reservation_counts_tool_definitions_and_calls() -> None:
    deployment = Deployment.model_validate(
        {
            "id": "d",
            "provider": "kodikrouter",
            "upstream_model": "m",
            "input_price_per_1m": "1000000",  # one currency unit per token
            "output_price_per_1m": "0",
        }
    )

    def reserved(extra: dict[str, object]) -> int:
        body = ChatBody.model_validate(BODY | extra)
        return int(reservations(body, 1, [deployment])["d"])

    plain = reserved({})
    with_tool = reserved({"tools": [TOOL]})
    assert with_tool - plain >= len(json.dumps(TOOL, separators=(",", ":")))

    call_turn = [*BODY["messages"], _assistant("x" * 1000)]
    assert reserved({"messages": call_turn}) - plain >= 1000


def test_tool_call_ids_and_names_have_exact_boundaries(api: TestClient, upstream: Upstream) -> None:
    def post(call_id: str, name: str, tool_call_id: str) -> int:
        call = {"id": call_id, "type": "function", "function": {"name": name, "arguments": "{}"}}
        messages = [
            *BODY["messages"],
            {"role": "assistant", "content": None, "tool_calls": [call]},
            {"role": "tool", "tool_call_id": tool_call_id, "content": "ok"},
        ]
        return api.post(PATH, json=BODY | {"messages": messages}).status_code

    full = "x" * MAX_ID
    assert post(full, full, full) == 200
    assert post(full + "x", "n", "t") == 400
    assert post("c", full + "x", "t") == 400
    assert post("c", "n", full + "x") == 400
    assert len(upstream.requests) == 1


def test_tool_count_name_and_description_limits(api: TestClient, upstream: Upstream) -> None:
    def tool(name: str = "f", description: str = "") -> dict[str, object]:
        return {"type": "function", "function": {"name": name, "description": description}}

    def post(tools: list[dict[str, object]]) -> int:
        return api.post(PATH, json=BODY | {"tools": tools}).status_code

    assert post([tool()] * 128) == 200
    assert post([tool()] * 129) == 400
    assert post([tool("n" * 64)]) == 200
    assert post([tool("n" * 65)]) == 400
    assert post([tool(description="d" * MAX_TEXT)]) == 200
    assert post([tool(description="d" * (MAX_TEXT + 1))]) == 400
    assert len(upstream.requests) == 3


def test_tool_calls_per_message_limit_and_absent_content(
    api: TestClient, upstream: Upstream
) -> None:
    def post(count: int) -> int:
        turn = {"role": "assistant", "tool_calls": [CALL] * count}  # no content key at all
        return api.post(PATH, json=BODY | {"messages": [*BODY["messages"], turn]}).status_code

    assert post(128) == 200
    assert post(129) == 400
    assert len(upstream.requests) == 1


def test_a_large_upstream_tool_call_is_accepted(api: TestClient, upstream: Upstream) -> None:
    big = {
        "id": "i" * (MAX_ID + 1),
        "type": "function",
        "function": {"name": "n" * 100, "arguments": "x" * (MAX_TEXT + 1)},
    }
    message: dict[str, object] = {"role": "assistant", "content": None, "tool_calls": [big]}
    upstream.reply = lambda _: httpx.Response(200, json=_reply(message, "tool_calls"))
    response = api.post(PATH, json=WITH_TOOLS)

    assert response.status_code == 200  # the request limits do not apply to replies
    assert response.json()["choices"][0]["message"]["tool_calls"] == [big]
