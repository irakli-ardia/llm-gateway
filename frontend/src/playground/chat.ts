import { ApiError, apiError, isRecord } from "../api";
import { sseData } from "../sse";

type ChatInput = {
  key: string;
  alias: string;
  system: string;
  user: string;
  stream: boolean;
  maxTokens: number | null;
  signal: AbortSignal;
  onDelta: (text: string) => void;
};

/** `requestId` is null only when the call was stopped before the gateway responded. */
export type ChatResult = { requestId: string | null; text: string; stopped: boolean };

/**
 * One chat call with a gateway key. Text reaches `onDelta` as it arrives (once, whole, when not
 * streaming). An HTTP error or a mid-stream error frame throws ApiError; a Stop resolves with
 * `stopped: true` and the text so far.
 */
export async function sendChat(input: ChatInput): Promise<ChatResult> {
  const { key, alias, system, user, stream, maxTokens, signal, onDelta } = input;
  const messages = [{ role: "user", content: user }];
  if (system) {
    messages.unshift({ role: "system", content: system });
  }
  let requestId: string | null = null;
  let text = "";
  const append = (delta: string) => {
    if (delta) {
      text += delta;
      onDelta(delta);
    }
  };
  try {
    const response = await fetch("/v1/chat/completions", {
      method: "POST",
      headers: { Authorization: `Bearer ${key}`, "Content-Type": "application/json" },
      body: JSON.stringify({
        model: alias,
        messages,
        stream,
        ...(maxTokens === null ? {} : { max_tokens: maxTokens }),
      }),
      signal,
    });
    requestId = response.headers.get("X-Request-ID");
    if (!response.ok) {
      throw await apiError(response, requestId);
    }
    if (!stream || !response.body) {
      append(messageContent(await response.json()));
    } else {
      for await (const payload of sseData(response.body)) {
        const chunk: unknown = JSON.parse(payload);
        if (isRecord(chunk) && isRecord(chunk.error)) {
          const { code, message } = chunk.error;
          throw new ApiError(
            response.status,
            typeof code === "string" ? code : null,
            typeof message === "string" ? message : "The stream failed.",
            requestId,
          );
        }
        append(deltaContent(chunk));
      }
    }
    return { requestId, text, stopped: false };
  } catch (error) {
    if (signal.aborted) {
      return { requestId, text, stopped: true };
    }
    throw error;
  }
}

function firstChoice(body: unknown): Record<string, unknown> | null {
  const choices = isRecord(body) && Array.isArray(body.choices) ? body.choices : [];
  const first: unknown = choices[0];
  return isRecord(first) ? first : null;
}

function messageContent(body: unknown): string {
  const message = firstChoice(body)?.message;
  return isRecord(message) && typeof message.content === "string" ? message.content : "";
}

/** Role-only, empty-choice and usage-only chunks carry no text. */
function deltaContent(chunk: unknown): string {
  const delta = firstChoice(chunk)?.delta;
  return isRecord(delta) && typeof delta.content === "string" ? delta.content : "";
}
