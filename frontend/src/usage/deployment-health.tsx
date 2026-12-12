import { type ReactNode, useEffect, useState } from "react";
import { ApiError, apiFetch, describe, isRecord } from "../api";

type Props = { token: string; onUnauthorized: () => void };
type Row = { id: string; provider: string; state: string; failures: number; wait: number | null };
type Health = { note: string; rows: Row[] };

const bad = () => new Error("The gateway returned unexpected health data.");

function parseRow(raw: unknown): Row {
  if (
    !isRecord(raw) ||
    typeof raw.deployment_id !== "string" ||
    typeof raw.provider !== "string" ||
    typeof raw.state !== "string" ||
    typeof raw.consecutive_failures !== "number" ||
    !(raw.probe_in_seconds === null || typeof raw.probe_in_seconds === "number")
  ) {
    throw bad();
  }
  return {
    id: raw.deployment_id,
    provider: raw.provider,
    state: raw.state,
    failures: raw.consecutive_failures,
    wait: raw.probe_in_seconds,
  };
}

async function fetchHealth(token: string, signal: AbortSignal): Promise<Health> {
  const { data } = await apiFetch("/admin/health/deployments", { token, signal });
  if (!isRecord(data) || typeof data.note !== "string" || !Array.isArray(data.deployments)) {
    throw bad();
  }
  return { note: data.note, rows: data.deployments.map(parseRow) };
}

function stateText({ state, wait }: Row): string {
  if (state === "open") {
    return wait === null ? "open" : `open, probe in ${wait} s`;
  }
  return state === "probe_due" ? "probe due" : state;
}

export function DeploymentHealth({ token, onUnauthorized }: Props) {
  const [health, setHealth] = useState<Health | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const abort = new AbortController();
    setHealth(null);
    setError(null);
    fetchHealth(token, abort.signal).then(setHealth, (e: unknown) => {
      if (abort.signal.aborted) {
        return;
      }
      if (e instanceof ApiError && e.status === 401) {
        onUnauthorized();
      } else {
        setError(describe(e));
      }
    });
    return () => abort.abort();
  }, [token, onUnauthorized]);

  let body: ReactNode;
  if (error) {
    body = <p role="alert">Could not load deployment health: {error}</p>;
  } else if (health === null) {
    body = <p aria-live="polite">Loading deployment health…</p>;
  } else if (health.rows.length === 0) {
    body = <p>No deployments in the catalog.</p>;
  } else {
    body = (
      <table>
        <caption>{health.note}</caption>
        <thead>
          <tr>
            <th scope="col">Deployment</th>
            <th scope="col">Provider</th>
            <th scope="col">State</th>
            <th scope="col">Consecutive failures</th>
          </tr>
        </thead>
        <tbody>
          {health.rows.map((r) => (
            <tr key={r.id}>
              <td>{r.id}</td>
              <td>{r.provider}</td>
              <td>{stateText(r)}</td>
              <td>{r.failures}</td>
            </tr>
          ))}
        </tbody>
      </table>
    );
  }
  return (
    <>
      <h3>Deployment health</h3>
      <div className="scroll">{body}</div>
    </>
  );
}
