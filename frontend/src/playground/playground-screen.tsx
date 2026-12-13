import { type FormEvent, useEffect, useRef, useState } from "react";
import { ApiError, apiFetch, describe, isRecord } from "../api";
import { sendChat } from "./chat";
import { RequestDetail } from "./request-detail";

type Props = { token: string; onUnauthorized: () => void };

/** Empty means no cap (null); anything else must be a positive safe integer (1e3 is 1000) or it is undefined. */
function parseMaxTokens(text: string): number | null | undefined {
  if (text.trim() === "") {
    return null;
  }
  // Number() alone would also take 0x10 or 0b11 as a number.
  const value = /^\d+(\.\d+)?(e\d+)?$/i.test(text.trim()) ? Number(text) : Number.NaN;
  return Number.isSafeInteger(value) && value >= 1 ? value : undefined;
}

/** What the last call left behind: its request ID (null if stopped before headers) and how it ended. */
type Outcome = { requestId: string | null; stopped: boolean };

async function loadModels(key: string): Promise<string[]> {
  const { data } = await apiFetch("/v1/models", { token: key });
  if (!isRecord(data) || !Array.isArray(data.data)) {
    throw new Error("The gateway returned an unexpected model list.");
  }
  return data.data.flatMap((m: unknown) => (isRecord(m) && typeof m.id === "string" ? [m.id] : []));
}

/** Sends chat calls with a pasted gateway key, kept in this screen's state only. */
export function PlaygroundScreen({ token, onUnauthorized }: Props) {
  const [key, setKey] = useState("");
  const [models, setModels] = useState<string[] | null>(null);
  const [modelsError, setModelsError] = useState<string | null>(null);
  const [alias, setAlias] = useState("");
  const [system, setSystem] = useState("");
  const [user, setUser] = useState("");
  const [stream, setStream] = useState(true);
  const [maxTokens, setMaxTokens] = useState("");
  const [maxTokensError, setMaxTokensError] = useState(false);
  const [running, setRunning] = useState<AbortController | null>(null);
  const [output, setOutput] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [outcome, setOutcome] = useState<Outcome | null>(null);

  const active = useRef<AbortController | null>(null);
  useEffect(() => () => active.current?.abort(), []);

  const keyVersion = useRef(0);

  function changeKey(next: string) {
    keyVersion.current += 1;
    setKey(next);
    setModels(null);
    setModelsError(null);
    setAlias("");
  }

  async function fetchModels() {
    setModelsError(null);
    const version = keyVersion.current;
    try {
      const found = await loadModels(key.trim());
      if (version === keyVersion.current) {
        setModels(found);
        setAlias(found[0] ?? "");
      }
    } catch (failure) {
      if (version === keyVersion.current) {
        setModels(null);
        setModelsError(describe(failure));
      }
    }
  }

  async function send(event: FormEvent) {
    event.preventDefault();
    const cap = parseMaxTokens(maxTokens);
    setMaxTokensError(cap === undefined);
    if (cap === undefined) {
      return;
    }
    const controller = new AbortController();
    active.current = controller;
    setRunning(controller);
    setOutput("");
    setError(null);
    setOutcome(null);
    try {
      const result = await sendChat({
        key: key.trim(),
        alias,
        system,
        user,
        stream,
        maxTokens: cap,
        signal: controller.signal,
        onDelta: (delta) => setOutput((text) => text + delta),
      });
      setOutcome({ requestId: result.requestId, stopped: result.stopped });
    } catch (failure) {
      setError(describe(failure));
      if (
        failure instanceof ApiError &&
        !["invalid_api_key", "too_many_failed_attempts", "request_too_large"].includes(
          failure.code ?? "",
        )
      ) {
        setOutcome({ requestId: failure.requestId, stopped: false });
      }
    } finally {
      setRunning(null);
    }
  }

  const ready = key.trim() !== "" && alias !== "" && user.trim() !== "" && running === null;

  return (
    <section aria-labelledby="playground-heading">
      <h2 id="playground-heading">Playground</h2>
      <p>
        <label htmlFor="gateway-key">Gateway key</label>{" "}
        <input
          id="gateway-key"
          type="password"
          autoComplete="off"
          value={key}
          onChange={(event) => changeKey(event.target.value)}
        />{" "}
        <button type="button" disabled={!key.trim()} onClick={() => void fetchModels()}>
          Load models
        </button>
      </p>
      {modelsError && <p role="alert">Could not load models: {modelsError}</p>}
      {models?.length === 0 && <p>No models available.</p>}
      <form onSubmit={send}>
        <p>
          <label htmlFor="model">Model</label>{" "}
          <select
            id="model"
            value={alias}
            disabled={!models?.length}
            onChange={(event) => setAlias(event.target.value)}
          >
            {models?.map((m) => (
              <option key={m}>{m}</option>
            ))}
          </select>{" "}
          <label>
            <input
              type="checkbox"
              checked={stream}
              onChange={(event) => setStream(event.target.checked)}
            />{" "}
            Stream
          </label>{" "}
          <label htmlFor="max-tokens">Max tokens (optional)</label>{" "}
          <input
            id="max-tokens"
            type="text"
            inputMode="numeric"
            value={maxTokens}
            onChange={(event) => {
              setMaxTokens(event.target.value);
              setMaxTokensError(false);
            }}
            aria-invalid={maxTokensError}
          />
          {maxTokensError && (
            <span role="alert"> Max tokens must be a whole number of at least 1.</span>
          )}
        </p>
        <p>
          <label htmlFor="system-prompt">System prompt (optional)</label>
          <br />
          <textarea
            id="system-prompt"
            rows={2}
            value={system}
            onChange={(event) => setSystem(event.target.value)}
          />
        </p>
        <p>
          <label htmlFor="user-prompt">Message</label>
          <br />
          <textarea
            id="user-prompt"
            rows={4}
            value={user}
            onChange={(event) => setUser(event.target.value)}
          />
        </p>
        <button type="submit" disabled={!ready}>
          Send
        </button>{" "}
        <button type="button" disabled={running === null} onClick={() => running?.abort()}>
          Stop
        </button>
      </form>
      <h3>Response</h3>
      <div aria-live="polite" aria-busy={running !== null} style={{ whiteSpace: "pre-wrap" }}>
        {running && !output && <p role="status">Waiting for the gateway…</p>}
        {output}
      </div>
      {error && <p role="alert">The call failed: {error}</p>}
      {outcome?.stopped && (
        <p role="status">
          {outcome.requestId
            ? "Stopped. The text above is what arrived before Stop."
            : "Stopped before the gateway responded; there is no request to show."}
        </p>
      )}
      {outcome?.requestId && (
        <RequestDetail
          key={outcome.requestId}
          token={token}
          requestId={outcome.requestId}
          onUnauthorized={onUnauthorized}
        />
      )}
    </section>
  );
}
