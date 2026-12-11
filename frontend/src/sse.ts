/**
 * Yields each event's `data:` payload from a server-sent event body and returns at `[DONE]`.
 * Comments and other fields are skipped; a body that ends before `[DONE]` throws.
 */
export async function* sseData(body: ReadableStream<Uint8Array>): AsyncGenerator<string> {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let data: string[] = [];
  try {
    for (;;) {
      const { done, value } = await reader.read();
      // stream: true holds back a multibyte character split across reads
      buffer += decoder.decode(value, { stream: !done });
      const lines = buffer.split("\n");
      buffer = lines.pop() ?? "";
      for (const raw of lines) {
        const line = raw.endsWith("\r") ? raw.slice(0, -1) : raw;
        if (line === "") {
          const payload = data.join("\n");
          data = [];
          if (payload === "[DONE]") {
            return;
          }
          if (payload !== "") {
            yield payload;
          }
        } else if (line.startsWith("data:")) {
          data.push(line.slice(line.startsWith("data: ") ? 6 : 5));
        }
      }
      if (done) {
        throw new Error("The stream ended before [DONE].");
      }
    }
  } finally {
    // closes the connection when the consumer stops early; a no-op on a finished body
    reader.cancel().catch(() => undefined);
  }
}
