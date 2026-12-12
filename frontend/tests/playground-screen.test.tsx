// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { PlaygroundScreen } from "../src/playground/playground-screen";
import { RequestDetail } from "../src/playground/request-detail";

const fetchMock = vi.fn<typeof fetch>();
const encoder = new TextEncoder();
const STREAM_HEADERS = { "X-Request-ID": "req-1", "Content-Type": "text/event-stream" };

const ATTEMPT = {
  attempt_no: 1,
  provider: "kodikrouter",
  deployment_id: "smart-chat-primary",
  upstream_model: "m",
  upstream_status: 200,
  outcome: "success",
  error_code: null,
  injected: false,
  latency_ms: 40,
  input_tokens: 12,
  output_tokens: 15,
  cost: "0.0000108",
  currency: "USD",
};
const DETAIL = {
  id: "req-1",
  alias: "smart-chat",
  stream: true,
  key_id: 1,
  started_at: "2026-12-11T09:30:00Z",
  finished_at: "2026-12-11T09:30:01Z",
  latency_ms: 50,
  outcome: "success",
  http_status: 200,
  error_code: null,
  deployment_id: "smart-chat-primary",
  provider: "kodikrouter",
  usage_complete: true,
  input_tokens: 12,
  output_tokens: 15,
  cost: "0.0000108",
  currency: "USD",
  usage_estimated: false,
  estimated_input_tokens: null,
  estimated_output_tokens: null,
  estimated_cost: null,
  attempts: [ATTEMPT],
};

afterEach(() => {
  cleanup();
  fetchMock.mockReset();
  vi.unstubAllGlobals();
});

const frame = (content: string) =>
  encoder.encode(`data: ${JSON.stringify({ choices: [{ index: 0, delta: { content } }] })}\n\n`);

/** Serves /v1/models and the admin detail; the chat body is a stream the test pushes into. */
function start(detail: unknown = DETAIL) {
  let push: ReadableStreamDefaultController<Uint8Array> | undefined;
  const body = new ReadableStream<Uint8Array>({
    start(controller) {
      push = controller;
    },
  });
  fetchMock.mockImplementation(async (input, init) => {
    const url = String(input);
    if (url === "/v1/models") {
      return Response.json({ object: "list", data: [{ id: "smart-chat" }] });
    }
    if (url.startsWith("/admin/requests/")) {
      return Response.json(detail);
    }
    init?.signal?.addEventListener("abort", () => push?.error(init.signal?.reason));
    return new Response(body, { headers: STREAM_HEADERS });
  });
  vi.stubGlobal("fetch", fetchMock);
  render(<PlaygroundScreen token="adm" onUnauthorized={vi.fn()} />);
  return (bytes: string | Uint8Array) =>
    push?.enqueue(typeof bytes === "string" ? encoder.encode(bytes) : bytes);
}

async function sendPrompt(text: string) {
  fireEvent.change(screen.getByLabelText("Gateway key"), { target: { value: "gw_k" } });
  fireEvent.click(screen.getByRole("button", { name: "Load models" }));
  expect(await screen.findByRole("option", { name: "smart-chat" })).toBeTruthy();
  fireEvent.change(screen.getByLabelText("Message"), { target: { value: text } });
  fireEvent.click(screen.getByRole("button", { name: "Send" }));
}

describe("playground screen", () => {
  it("shows deltas as they arrive, then the recorded detail", async () => {
    const push = start();
    await sendPrompt("Hi");

    push(frame("Hel"));
    expect(await screen.findByText("Hel")).toBeTruthy();
    expect(fetchMock).not.toHaveBeenCalledWith("/admin/requests/req-1", expect.anything());

    push(frame("lo"));
    push("data: [DONE]\n\n");
    expect(await screen.findByText("Hello")).toBeTruthy();
    expect(await screen.findAllByText("0.0000108 USD")).toHaveLength(1);
    expect(screen.getByText("complete")).toBeTruthy();
    const chat = fetchMock.mock.calls.find(([url]) => url === "/v1/chat/completions");
    expect(chat?.[1]?.headers).toEqual({
      Authorization: "Bearer gw_k",
      "Content-Type": "application/json",
    });
  });

  it("keeps the prompt and partial text and shows the error", async () => {
    const push = start({ ...DETAIL, outcome: "error", usage_complete: false });
    await sendPrompt("Tell me");

    push(frame("Part"));
    const error = { message: "Upstream failed.", code: "upstream_error" };
    push(`data: ${JSON.stringify({ error })}\n\n`);

    expect(
      await screen.findByText("The call failed: Upstream failed. (HTTP 200, upstream_error)"),
    ).toBeTruthy();
    expect(screen.getByText("Part")).toBeTruthy();
    expect(screen.getByLabelText("Message")).toHaveProperty("value", "Tell me");
  });

  it("stops the stream and keeps the text", async () => {
    const push = start({ ...DETAIL, outcome: null, finished_at: null, usage_complete: null });
    await sendPrompt("Hi");

    push(frame("Hel"));
    expect(await screen.findByText("Hel")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Stop" }));

    expect(await screen.findByText(/Stopped\. The text above/)).toBeTruthy();
    expect(screen.getByText("Hel")).toBeTruthy();
    expect(await screen.findByText(/has not finished recording/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Stop" })).toHaveProperty("disabled", true);
  });
});

describe("request detail panel", () => {
  function showDetail(detail: unknown) {
    fetchMock.mockResolvedValueOnce(Response.json(detail));
    vi.stubGlobal("fetch", fetchMock);
    render(<RequestDetail token="adm" requestId="req-1" onUnauthorized={vi.fn()} />);
  }

  it("labels partial usage", async () => {
    const failed = { ...ATTEMPT, attempt_no: 2, input_tokens: null, output_tokens: null };
    showDetail({
      ...DETAIL,
      usage_complete: false,
      attempts: [ATTEMPT, { ...failed, cost: null }],
    });

    expect(await screen.findByText("partial usage")).toBeTruthy();
    expect(screen.getAllByRole("row")).toHaveLength(3);
  });

  it("labels usage not reported", async () => {
    const none = { input_tokens: null, output_tokens: null, cost: null };
    showDetail({
      ...DETAIL,
      ...none,
      usage_complete: false,
      attempts: [{ ...ATTEMPT, ...none }],
    });

    expect(await screen.findByText("usage not reported")).toBeTruthy();
    expect(screen.getByText("unknown", { selector: "dd" })).toBeTruthy();
  });

  it("shows an estimate as text apart from the reported values", async () => {
    const none = { input_tokens: null, output_tokens: null, cost: null };
    showDetail({
      ...DETAIL,
      ...none,
      outcome: "cancelled",
      usage_complete: false,
      usage_estimated: true,
      estimated_input_tokens: 7,
      estimated_output_tokens: 3,
      estimated_cost: "0.0001",
      attempts: [{ ...ATTEMPT, ...none }],
    });

    expect(await screen.findByText("estimated, not provider-reported")).toBeTruthy();
    expect(screen.getByText("7 / 3 tokens, 0.0001 USD")).toBeTruthy();
    expect(screen.getByText("unknown", { selector: "dd" })).toBeTruthy();
  });

  it("rejects a malformed estimate field", async () => {
    showDetail({ ...DETAIL, estimated_cost: 5 });

    expect(await screen.findByRole("alert")).toBeTruthy();
  });
});
