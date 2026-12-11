import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError, apiFetch } from "../src/api";

const fetchMock = vi.fn<typeof fetch>();

afterEach(() => {
  fetchMock.mockReset();
  vi.unstubAllGlobals();
});

function stub(response: Response) {
  fetchMock.mockResolvedValueOnce(response);
  vi.stubGlobal("fetch", fetchMock);
}

describe("apiFetch", () => {
  it("sends the bearer token and a JSON body, and returns the body and request ID", async () => {
    stub(Response.json({ id: 1 }, { status: 201, headers: { "X-Request-ID": "req-1" } }));

    const result = await apiFetch("/admin/keys", { token: "t0k", method: "POST", body: { a: 1 } });

    expect(result).toEqual({ data: { id: 1 }, requestId: "req-1" });
    expect(fetchMock).toHaveBeenCalledWith("/admin/keys", {
      method: "POST",
      headers: { Authorization: "Bearer t0k", "Content-Type": "application/json" },
      body: '{"a":1}',
    });
  });

  it("turns an OpenAI error envelope into ApiError", async () => {
    const envelope = { error: { message: "Bad token.", type: "x", param: null, code: "nope" } };
    stub(Response.json(envelope, { status: 401, headers: { "X-Request-ID": "req-2" } }));

    const error = await apiFetch("/admin/keys", { token: "t" }).catch((e: unknown) => e);

    expect(error).toBeInstanceOf(ApiError);
    expect(error).toMatchObject({
      status: 401,
      code: "nope",
      message: "Bad token.",
      requestId: "req-2",
    });
  });

  it("keeps the status line when the error body is not JSON", async () => {
    stub(new Response("<html>bad gateway</html>", { status: 502, statusText: "Bad Gateway" }));

    const error = await apiFetch("/admin/keys", { token: "t" }).catch((e: unknown) => e);

    expect(error).toMatchObject({
      status: 502,
      code: null,
      message: "HTTP 502 Bad Gateway",
      requestId: null,
    });
  });
});
