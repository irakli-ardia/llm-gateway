import type { RequestRow } from "./usage-api";

const SYMBOLS: Record<string, string> = { success: "✓", error: "✗", cancelled: "–", rejected: "⊘" };

function outcome(row: RequestRow): string {
  if (row.outcome === null) {
    return "… in flight";
  }
  return `${SYMBOLS[row.outcome] ?? "?"} ${row.outcome}`;
}

const dash = (value: string | number | null) => (value === null ? "—" : String(value));

export function RequestsTable({ rows }: { rows: RequestRow[] }) {
  return (
    <table>
      <caption>Recent requests, newest first</caption>
      <thead>
        <tr>
          <th scope="col">Started (UTC)</th>
          <th scope="col">Model</th>
          <th scope="col">Provider</th>
          <th scope="col">Outcome</th>
          <th scope="col">Latency</th>
          <th scope="col">Tokens in/out</th>
          <th scope="col">Cost</th>
        </tr>
      </thead>
      <tbody>
        {rows.map((r) => (
          <tr key={r.id}>
            <td>{r.startedAt.slice(0, 19).replace("T", " ")}</td>
            <td>{dash(r.alias)}</td>
            <td>{dash(r.provider)}</td>
            <td>{r.errorCode ? `${outcome(r)} (${r.errorCode})` : outcome(r)}</td>
            <td>{r.latencyMs === null ? "—" : `${r.latencyMs} ms`}</td>
            <td>
              {dash(r.inputTokens)} / {dash(r.outputTokens)}
            </td>
            <td>
              {r.cost === null ? "—" : `${r.cost} ${r.currency ?? ""}`.trim()}
              {r.usageEstimated && (
                <small style={{ display: "block" }}>
                  {dash(r.estimatedInputTokens)} / {dash(r.estimatedOutputTokens)} tokens,{" "}
                  {r.estimatedCost === null ? "—" : `${r.estimatedCost} ${r.currency ?? ""}`.trim()}{" "}
                  (estimated, not provider-reported)
                </small>
              )}
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}
