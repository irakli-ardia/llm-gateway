import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, apiFetch, describe, isRecord } from "../api";
import { DailyChart } from "./daily-chart";
import { RequestsTable } from "./requests-table";
import {
  type Filters,
  fetchRequests,
  fetchUsage,
  type Group,
  type RequestRow,
  type Totals,
  type Usage,
} from "./usage-api";
import "./usage.css";

type Props = { token: string; onUnauthorized: () => void };
type KeyOption = { id: number; name: string };
type Loaded = { usage: Usage; rows: RequestRow[]; nextBefore: string | null };

const GROUPINGS = [
  ["day", "Day"],
  ["model", "Model"],
  ["key", "Key"],
] as const;

const day = (offset: number) =>
  new Date(Date.now() + offset * 86_400_000).toISOString().slice(0, 10);
const initial = (): Filters => ({
  from: day(-6),
  to: day(0),
  keyId: "",
  model: "",
  groupBy: "day",
});
const num = (value: number | null) => (value === null ? "—" : value.toLocaleString("en-US"));
const percent = (rate: number | null) => (rate === null ? "—" : `${(rate * 100).toFixed(1)}%`);

async function fetchKeys(token: string): Promise<KeyOption[]> {
  const { data } = await apiFetch("/admin/keys", { token });
  if (!isRecord(data) || !Array.isArray(data.data)) {
    return [];
  }
  return data.data.flatMap((k: unknown) =>
    isRecord(k) && typeof k.id === "number" && typeof k.name === "string"
      ? [{ id: k.id, name: k.name }]
      : [],
  );
}

function Tiles({ totals }: { totals: Totals }) {
  const cost = totals.cost === null ? "—" : `${totals.cost} ${totals.currency ?? ""}`.trim();
  const tiles: [string, string][] = [
    ["Requests", num(totals.requests)],
    ["In flight", num(totals.inFlight)],
    ["Incomplete usage", num(totals.incomplete)],
    ["Input tokens", num(totals.inputTokens)],
    ["Output tokens", num(totals.outputTokens)],
    ["Total tokens", num(totals.totalTokens)],
    ["Cost", cost],
  ];
  return (
    <dl className="tiles">
      {tiles.map(([label, value]) => (
        <div key={label}>
          <dt>{label}</dt>
          <dd>{value}</dd>
        </div>
      ))}
    </dl>
  );
}

function Groups({ groups, by, keys }: { groups: Group[]; by: string; keys: KeyOption[] }) {
  const label = (key: Group["key"]) => {
    if (key === null) {
      return "(none)";
    }
    return by === "key" ? (keys.find((k) => k.id === key)?.name ?? `Key ${key}`) : String(key);
  };
  return (
    <table>
      <caption>Usage by {by}</caption>
      <thead>
        <tr>
          <th scope="col">{by === "key" ? "Key" : "Model"}</th>
          <th scope="col">Requests</th>
          <th scope="col">Tokens</th>
          <th scope="col">Cost</th>
        </tr>
      </thead>
      <tbody>
        {groups.map((g) => (
          <tr key={String(g.key)}>
            <td>{label(g.key)}</td>
            <td>{num(g.totals.requests)}</td>
            <td>{num(g.totals.totalTokens)}</td>
            <td>{g.totals.cost === null ? "—" : `${g.totals.cost} ${g.totals.currency ?? ""}`}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

export function UsageScreen({ token, onUnauthorized }: Props) {
  // `attempt` makes Retry a new query; the effect re-runs because the whole object changes.
  const [query, setQuery] = useState({ filters: initial(), attempt: 0 });
  const { filters } = query;
  const [aliases, setAliases] = useState<string[]>([]);
  const [keys, setKeys] = useState<KeyOption[]>([]);
  const [data, setData] = useState<Loaded | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [moreError, setMoreError] = useState<string | null>(null);
  const [loadingMore, setLoadingMore] = useState(false);
  // A Load more answer is dropped when the query changed while it was in flight.
  const latest = useRef(query);
  latest.current = query;

  const fail = useCallback(
    (e: unknown, show: (message: string) => void) => {
      if (e instanceof ApiError && e.status === 401) {
        onUnauthorized();
      } else {
        show(describe(e));
      }
    },
    [onUnauthorized],
  );

  useEffect(() => {
    const abort = new AbortController();
    setData(null);
    setError(null);
    setMoreError(null);
    setLoadingMore(false);
    Promise.all([
      fetchUsage(token, query.filters, abort.signal),
      fetchRequests(token, query.filters, null, abort.signal),
    ]).then(
      ([usage, page]) => {
        setAliases(usage.aliases);
        setData({ usage, rows: page.rows, nextBefore: page.nextBefore });
      },
      (e: unknown) => abort.signal.aborted || fail(e, setError),
    );
    return () => abort.abort();
  }, [token, query, fail]);

  useEffect(() => {
    fetchKeys(token).then(setKeys, () => setKeys([]));
  }, [token]);

  async function more() {
    if (data?.nextBefore == null || loadingMore) {
      return;
    }
    const started = query;
    setMoreError(null);
    setLoadingMore(true);
    try {
      const page = await fetchRequests(token, filters, data.nextBefore);
      if (latest.current === started) {
        setData((d) => d && { ...d, rows: [...d.rows, ...page.rows], nextBefore: page.nextBefore });
      }
    } catch (e) {
      if (latest.current === started) {
        fail(e, setMoreError);
      }
    } finally {
      if (latest.current === started) {
        setLoadingMore(false);
      }
    }
  }

  const set = (patch: Partial<Filters>) =>
    setQuery((q) => ({ ...q, filters: { ...q.filters, ...patch } }));
  const filtered = filters.keyId !== "" || filters.model !== "";

  function body() {
    if (error) {
      return (
        <div role="alert">
          <p>Could not load usage: {error}</p>
          <button type="button" onClick={() => setQuery((q) => ({ ...q, attempt: q.attempt + 1 }))}>
            Retry
          </button>
        </div>
      );
    }
    if (data === null) {
      return <p role="status">Loading usage…</p>;
    }
    const { usage, rows, nextBefore } = data;
    if (usage.totals.requests === 0 && rows.length === 0) {
      return <p>{filtered ? "No requests match these filters." : "No requests yet."}</p>;
    }
    return (
      <>
        <Tiles totals={usage.totals} />
        <h3>Requests per day</h3>
        <DailyChart series={usage.series} />
        {usage.groups && <Groups groups={usage.groups} by={filters.groupBy} keys={keys} />}
        <h3>Provider error rates</h3>
        {usage.providers.length === 0 ? (
          <p>No provider attempts in this range.</p>
        ) : (
          <table>
            <caption>Failed attempts per provider (cancelled excluded)</caption>
            <thead>
              <tr>
                <th scope="col">Provider</th>
                <th scope="col">Failed</th>
                <th scope="col">Succeeded</th>
                <th scope="col">Cancelled</th>
                <th scope="col">Error rate</th>
              </tr>
            </thead>
            <tbody>
              {usage.providers.map((p) => (
                <tr key={p.provider}>
                  <td>{p.provider}</td>
                  <td>{p.failed}</td>
                  <td>{p.succeeded}</td>
                  <td>{p.cancelled}</td>
                  <td>{percent(p.errorRate)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        <h3>Recent requests</h3>
        <div className="scroll">
          <RequestsTable rows={rows} />
        </div>
        {moreError && <p role="alert">Could not load more: {moreError}</p>}
        {nextBefore !== null && (
          <button type="button" disabled={loadingMore} onClick={() => void more()}>
            Load more
          </button>
        )}
      </>
    );
  }

  return (
    <section aria-labelledby="usage-heading">
      <h2 id="usage-heading">Usage</h2>
      <form className="filters" onSubmit={(e) => e.preventDefault()}>
        <label>
          From (UTC)
          <input
            type="date"
            value={filters.from}
            max={filters.to}
            onChange={(e) => e.target.value && set({ from: e.target.value })}
          />
        </label>
        <label>
          To (UTC)
          <input
            type="date"
            value={filters.to}
            min={filters.from}
            onChange={(e) => e.target.value && set({ to: e.target.value })}
          />
        </label>
        <label>
          Key
          <select value={filters.keyId} onChange={(e) => set({ keyId: e.target.value })}>
            <option value="">All keys</option>
            {keys.map((k) => (
              <option key={k.id} value={String(k.id)}>
                {k.name}
              </option>
            ))}
          </select>
        </label>
        <label>
          Model
          <select value={filters.model} onChange={(e) => set({ model: e.target.value })}>
            <option value="">All models</option>
            {aliases.map((a) => (
              <option key={a} value={a}>
                {a}
              </option>
            ))}
          </select>
        </label>
        <label>
          Group by
          <select
            value={filters.groupBy}
            onChange={(e) => {
              const choice = GROUPINGS.find(([value]) => value === e.target.value);
              if (choice) {
                set({ groupBy: choice[0] });
              }
            }}
          >
            {GROUPINGS.map(([value, text]) => (
              <option key={value} value={value}>
                {text}
              </option>
            ))}
          </select>
        </label>
      </form>
      {body()}
    </section>
  );
}
