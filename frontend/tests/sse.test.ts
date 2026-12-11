import { describe, expect, it } from "vitest";
import { sseData } from "../src/sse";

/** A body that delivers exactly these byte pieces, one per read. */
function body(...pieces: (string | Uint8Array)[]): ReadableStream<Uint8Array> {
  const encoder = new TextEncoder();
  return new ReadableStream({
    start(controller) {
      for (const piece of pieces) {
        controller.enqueue(typeof piece === "string" ? encoder.encode(piece) : piece);
      }
      controller.close();
    },
  });
}

async function collect(stream: ReadableStream<Uint8Array>): Promise<string[]> {
  const payloads: string[] = [];
  for await (const payload of sseData(stream)) {
    payloads.push(payload);
  }
  return payloads;
}

describe("sseData", () => {
  it("joins a frame split across reads", async () => {
    expect(await collect(body('data: {"a"', ":1}\n", "\ndata: [DONE]\n\n"))).toEqual(['{"a":1}']);
  });

  it("yields several frames from one read", async () => {
    expect(await collect(body("data: 1\n\ndata: 2\r\n\r\ndata:3\n\ndata: [DONE]\n\n"))).toEqual([
      "1",
      "2",
      "3",
    ]);
  });

  it("keeps a multibyte character split across reads", async () => {
    const bytes = new TextEncoder().encode("data: héllo\n\ndata: [DONE]\n\n");
    const cut = bytes.indexOf(0xc3) + 1; // between the two bytes of "é"
    expect(await collect(body(bytes.slice(0, cut), bytes.slice(cut)))).toEqual(["héllo"]);
  });

  it("skips keepalive comments, other fields and empty events", async () => {
    const text = ": ping\n\nevent: message\nid: 7\ndata: x\n\n\n\ndata: [DONE]\n\n";
    expect(await collect(body(text))).toEqual(["x"]);
  });

  it("stops at [DONE] and ignores anything after it", async () => {
    expect(await collect(body("data: a\n\ndata: [DONE]\n\ndata: late\n\n"))).toEqual(["a"]);
  });

  it("throws when the body ends before [DONE]", async () => {
    await expect(collect(body("data: a\n\n"))).rejects.toThrow("before [DONE]");
  });
});
