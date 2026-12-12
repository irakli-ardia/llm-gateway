import { useCallback, useEffect, useState } from "react";
import { ApiError, apiFetch, describe, isRecord } from "../api";

type Attempt = {
  attemptNo: number;
  deploymentId: string;
  upstreamStatus: number | null;
  outcome: string;
  errorCode: string | null;
  injected: boolean;
  latencyMs: number;
  inputTokens: number | null;
  outputTokens: number | null;
  cost: string | null;
};

type Detail = {
  outcome: string | null;
  httpStatus: number | null;
  errorCode: string | null;
  provider: string | null;
  deploymentId: string | null;
  latencyMs: number | null;
  usageComplete: boolean | null;
  inputTokens: number | null;
  outputTokens: number | null;
  cost: string | null;
  currency: string | null;
  usageEstimated: boolean;
  estimatedInputTokens: number | null;
  estimatedOutputTokens: number | null;
  estimatedCost: string | null;
  attempts: Attempt[];
};

type Props = { token: string; requestId: string; onUnauthorized: () => void };

type Guard<T> = (value: unknown) => value is T;
const isText: Guard<string> = (v) => typeof v === "string";
const isNumber: Guard<number> = (v) => typeof v === "number";
const isFlag: Guard<boolean> = (v) => typeof v === "boolean";
const orNull =
  <T,>(is: Guard<T>): Guard<T | null> =>
  (v): v is T | null =>
    v === null || is(v);

function field<T>(row: Record<string, unknown>, name: string, is: Guard<T>): T {
  const value = row[name];
  if (is(value)) {
    return value;
  }
  throw new Error(`The gateway returned an unexpected request detail (${name}).`);
}

function parseAttempt(row: unknown): Attempt {
  if (!isRecord(row)) {
    throw new Error("The gateway returned an unexpected attempt.");
  }
  return {
    attemptNo: field(row, "attempt_no", isNumber),
    deploymentId: field(row, "deployment_id", isText),
    upstreamStatus: field(row, "upstream_status", orNull(isNumber)),
    outcome: field(row, "outcome", isText),
    errorCode: field(row, "error_code", orNull(isText)),
    injected: field(row, "injected", isFlag),
    latencyMs: field(row, "latency_ms", isNumber),
    inputTokens: field(row, "input_tokens", orNull(isNumber)),
    outputTokens: field(row, "output_tokens", orNull(isNumber)),
    cost: field(row, "cost", orNull(isText)),
  };
}

function parseDetail(row: unknown): Detail {
  if (!isRecord(row) || !Array.isArray(row.attempts)) {
    throw new Error("The gateway returned an unexpected request detail.");
  }
  return {
    outcome: field(row, "outcome", orNull(isText)),
    httpStatus: field(row, "http_status", orNull(isNumber)),
    errorCode: field(row, "error_code", orNull(isText)),
    provider: field(row, "provider", orNull(isText)),
    deploymentId: field(row, "deployment_id", orNull(isText)),
    latencyMs: field(row, "latency_ms", orNull(isNumber)),
    usageComplete: field(row, "usage_complete", orNull(isFlag)),
    inputTokens: field(row, "input_tokens", orNull(isNumber)),
    outputTokens: field(row, "output_tokens", orNull(isNumber)),
    cost: field(row, "cost", orNull(isText)),
    currency: field(row, "currency", orNull(isText)),
    usageEstimated: field(row, "usage_estimated", isFlag),
    estimatedInputTokens: field(row, "estimated_input_tokens", orNull(isNumber)),
    estimatedOutputTokens: field(row, "estimated_output_tokens", orNull(isNumber)),
    estimatedCost: field(row, "estimated_cost", orNull(isText)),
    attempts: row.attempts.map(parseAttempt),
  };
}

const show = (value: string | number | null) => (value === null ? "unknown" : String(value));

/** Derived from null-ness only; the console does no money math. */
function usageLabel(detail: Detail): string {
  if (detail.usageComplete) {
    return detail.attempts.length === 0 ? "no upstream attempts" : "complete";
  }
  const known = [detail.inputTokens, detail.outputTokens, detail.cost].some((v) => v !== null);
  return known ? "partial usage" : "usage not reported";
}

/** The recorded accounting for one request, read from the admin API. */
export function RequestDetail({ token, requestId, onUnauthorized }: Props) {
  const [detail, setDetail] = useState<Detail | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      const { data } = await apiFetch(`/admin/requests/${encodeURIComponent(requestId)}`, {
        token,
      });
      setDetail(parseDetail(data));
    } catch (failure) {
      if (failure instanceof ApiError && failure.status === 401) {
        onUnauthorized();
      } else {
        setError(describe(failure));
      }
    }
  }, [token, requestId, onUnauthorized]);

  useEffect(() => {
    void load();
  }, [load]);

  const refresh = (
    <button type="button" onClick={() => void load()}>
      Refresh
    </button>
  );

  function body() {
    if (error) {
      return (
        <p role="alert">
          Could not load the request detail: {error} {refresh}
        </p>
      );
    }
    if (detail === null) {
      return <p role="status">Loading the request detail…</p>;
    }
    if (detail.outcome === null) {
      return (
        <p role="status">The gateway has not finished recording this request yet. {refresh}</p>
      );
    }
    const cost = detail.cost === null ? "unknown" : `${detail.cost} ${detail.currency ?? ""}`;
    return (
      <>
        <dl>
          <dt>Outcome</dt>
          <dd>
            {detail.outcome} (HTTP {show(detail.httpStatus)}
            {detail.errorCode ? `, ${detail.errorCode}` : ""})
          </dd>
          <dt>Provider</dt>
          <dd>{show(detail.provider)}</dd>
          <dt>Deployment</dt>
          <dd>{show(detail.deploymentId)}</dd>
          <dt>Usage</dt>
          <dd>{usageLabel(detail)}</dd>
          <dt>Tokens (input / output)</dt>
          <dd>
            {show(detail.inputTokens)} / {show(detail.outputTokens)}
          </dd>
          <dt>Cost</dt>
          <dd>{cost}</dd>
          {detail.usageEstimated && (
            <>
              <dt>Estimated usage</dt>
              <dd>
                {show(detail.estimatedInputTokens)} / {show(detail.estimatedOutputTokens)} tokens,{" "}
                {detail.estimatedCost === null
                  ? "unknown"
                  : `${detail.estimatedCost} ${detail.currency ?? ""}`.trim()}{" "}
                <em>estimated, not provider-reported</em>
              </dd>
            </>
          )}
          <dt>Latency</dt>
          <dd>{detail.latencyMs === null ? "unknown" : `${detail.latencyMs} ms`}</dd>
        </dl>
        {detail.attempts.length > 0 && (
          <div style={{ overflowX: "auto" }}>
            <table>
              <caption>Attempts</caption>
              <thead>
                <tr>
                  <th scope="col">#</th>
                  <th scope="col">Deployment</th>
                  <th scope="col">Outcome</th>
                  <th scope="col">Upstream status</th>
                  <th scope="col">Latency</th>
                  <th scope="col">Tokens</th>
                  <th scope="col">Cost</th>
                </tr>
              </thead>
              <tbody>
                {detail.attempts.map((a) => (
                  <tr key={a.attemptNo}>
                    <td>{a.attemptNo}</td>
                    <td>{a.deploymentId}</td>
                    <td>
                      {a.outcome}
                      {a.errorCode ? ` (${a.errorCode})` : ""}
                      {a.injected ? ", injected" : ""}
                    </td>
                    <td>{show(a.upstreamStatus)}</td>
                    <td>{a.latencyMs} ms</td>
                    <td>
                      {show(a.inputTokens)} / {show(a.outputTokens)}
                    </td>
                    <td>{show(a.cost)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {refresh}
      </>
    );
  }

  return (
    <section aria-labelledby="detail-heading">
      <h3 id="detail-heading">
        Request <code>{requestId}</code>
      </h3>
      {body()}
    </section>
  );
}
