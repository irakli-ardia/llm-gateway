import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "../src/api";
import { sendChat } from "../src/playground/chat";

const fetchMock = vi.fn<typeof fetch>();
const HEADERS = { "X-Request-ID": "req-1", "Content-Type": "text/event-stream" };

afterEach(() => {
  fetchMock.mockReset();
  vi.unstubAllGlobals();
});

function frame(body: unknown): string {
  return `data: ${JSON.stringify(body)}\n\n`;
}

function chunk(delta: Record<string, unknown>): string {
  return frame({ object: "chat.completion.chunk", choices: [{ index: 0, delta }] });
}

function streamed(...frames: string[]): Response {
  return new Response(frames.join(""), { headers: HEADERS });
}

function call(response: Response | Promise<Response>, signal = new AbortController().signal) {
  fetchMock.mockReturnValueOnce(Promise.resolve(response));
  vi.stubGlobal("fetch", fetchMock);
  const deltas: string[] = [];
  const result = sendChat({
    key: "gw_k",
    alias: "smart-chat",
    system: "",
    user: "Hi",
    stream: true,
    maxTokens: null,
    signal,
    onDelta: (d) => deltas.push(d),
  });
  return { result, deltas };
}

describe("sendChat", () => {
  it("skips role-only, empty-choice and usage-only chunks", async () => {
    const usage = { prompt_tokens: 3, completion_tokens: 2, total_tokens: 5 };
    const { result, deltas } = call(
      streamed(
        chunk({ role: "assistant" }),
        chunk({ content: "Hel" }),
        frame({ choices: [] }),
        chunk({ content: "lo" }),
        frame({ choices: [], usage }),
        "data: [DONE]\n\n",
      ),
    );

    expect(await result).toEqual({ requestId: "req-1", text: "Hello", stopped: false });
    expect(deltas).toEqual(["Hel", "lo"]);
    const body = fetchMock.mock.calls[0]?.[1]?.body;
    expect(JSON.parse(String(body))).toEqual({
      model: "smart-chat",
      messages: [{ role: "user", content: "Hi" }],
      stream: true,
    });
  });

  it("throws the mid-stream error frame after delivering the partial text", async () => {
    const error = { message: "Upstream failed.", type: "upstream_error", code: "upstream_error" };
    const { result, deltas } = call(streamed(chunk({ content: "Part" }), frame({ error })));

    await expect(result).rejects.toEqual(
      new ApiError(200, "upstream_error", "Upstream failed.", "req-1"),
    );
    expect(deltas).toEqual(["Part"]);
  });

  it("throws ApiError for an HTTP error", async () => {
    const envelope = { error: { message: "Bad key.", code: "invalid_api_key" } };
    const { result } = call(Response.json(envelope, { status: 401, headers: HEADERS }));

    await expect(result).rejects.toMatchObject({ status: 401, code: "invalid_api_key" });
  });

  it("returns the text so far when stopped mid-stream", async () => {
    const controller = new AbortController();
    const encoder = new TextEncoder();
    const body = new ReadableStream<Uint8Array>({
      start(stream) {
        stream.enqueue(encoder.encode(chunk({ content: "Hel" })));
        controller.signal.addEventListener("abort", () => stream.error(controller.signal.reason));
      },
    });
    fetchMock.mockReturnValueOnce(Promise.resolve(new Response(body, { headers: HEADERS })));
    vi.stubGlobal("fetch", fetchMock);

    const result = await sendChat({
      key: "gw_k",
      alias: "smart-chat",
      system: "Be brief.",
      user: "Hi",
      stream: true,
      maxTokens: null,
      signal: controller.signal,
      onDelta: () => controller.abort(),
    });

    expect(result).toEqual({ requestId: "req-1", text: "Hel", stopped: true });
  });

  it("has no request ID when stopped before the gateway responded", async () => {
    const controller = new AbortController();
    controller.abort();
    const { result } = call(Promise.reject(controller.signal.reason), controller.signal);

    expect(await result).toEqual({ requestId: null, text: "", stopped: true });
  });

  it("delivers a non-streamed answer whole", async () => {
    fetchMock.mockResolvedValueOnce(
      Response.json(
        { choices: [{ message: { role: "assistant", content: "Hello" } }] },
        { headers: { "X-Request-ID": "req-2" } },
      ),
    );
    vi.stubGlobal("fetch", fetchMock);
    const deltas: string[] = [];

    const result = await sendChat({
      key: "gw_k",
      alias: "smart-chat",
      system: "",
      user: "Hi",
      stream: false,
      maxTokens: null,
      signal: new AbortController().signal,
      onDelta: (d) => deltas.push(d),
    });

    expect(result).toEqual({ requestId: "req-2", text: "Hello", stopped: false });
    expect(deltas).toEqual(["Hello"]);
  });
});
