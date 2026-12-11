/** An error response from the gateway, with the OpenAI envelope fields when it sent one. */
export class ApiError extends Error {
  readonly status: number;
  readonly code: string | null;
  readonly requestId: string | null;

  constructor(status: number, code: string | null, message: string, requestId: string | null) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.requestId = requestId;
  }
}

export function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

type Options = { token: string; method?: string; body?: unknown; signal?: AbortSignal };

/** Calls the gateway with a bearer credential; resolves to the parsed JSON body or throws ApiError. */
export async function apiFetch(
  path: string,
  { token, method = "GET", body, signal }: Options,
): Promise<{ data: unknown; requestId: string | null }> {
  const headers: Record<string, string> = { Authorization: `Bearer ${token}` };
  const init: RequestInit = { method, headers };
  if (body !== undefined) {
    headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(body);
  }
  if (signal) {
    init.signal = signal;
  }
  const response = await fetch(path, init);
  const requestId = response.headers.get("X-Request-ID");
  if (!response.ok) {
    throw await apiError(response, requestId);
  }
  return { data: await response.json(), requestId };
}

export async function apiError(response: Response, requestId: string | null): Promise<ApiError> {
  const fallback = `HTTP ${response.status}${response.statusText ? ` ${response.statusText}` : ""}`;
  let parsed: unknown = null;
  try {
    parsed = await response.json();
  } catch {
    // not JSON (a proxy error page, for example): keep the status line
  }
  const error = isRecord(parsed) && isRecord(parsed.error) ? parsed.error : {};
  const code = typeof error.code === "string" ? error.code : null;
  const message = typeof error.message === "string" ? error.message : fallback;
  return new ApiError(response.status, code, message, requestId);
}

/** A user-facing message: the gateway's message with its status and code, or any other error's. */
export function describe(error: unknown): string {
  if (error instanceof ApiError) {
    return `${error.message} (HTTP ${error.status}${error.code ? `, ${error.code}` : ""})`;
  }
  return error instanceof Error ? error.message : String(error);
}
