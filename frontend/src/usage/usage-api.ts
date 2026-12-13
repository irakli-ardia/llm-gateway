import { apiFetch, isRecord } from "../api";

export type Filters = {
  from: string;
  to: string;
  keyId: string;
  model: string;
  status: string;
  groupBy: "day" | "model" | "key";
};

export type Totals = {
  requests: number;
  inFlight: number;
  incomplete: number;
  inputTokens: number | null;
  outputTokens: number | null;
  totalTokens: number | null;
  cost: string | null;
  currency: string | null;
  estimatedRequests: number;
  estimatedCost: string | null;
};

export type Day = { date: string; requests: number };
export type Group = { key: string | number | null; totals: Totals; series: Day[] };
export type Other = { groupCount: number; totals: Totals; series: Day[] };
export type Provider = {
  provider: string;
  failed: number;
  succeeded: number;
  cancelled: number;
  errorRate: number | null;
};

export type Usage = {
  aliases: string[];
  totals: Totals;
  series: Day[];
  groups: Group[] | null;
  other: Other | null;
  providers: Provider[];
};

export type RequestRow = {
  id: string;
  keyId: number | null;
  alias: string | null;
  startedAt: string;
  latencyMs: number | null;
  provider: string | null;
  httpStatus: number | null;
  outcome: string | null;
  errorCode: string | null;
  inputTokens: number | null;
  outputTokens: number | null;
  cost: string | null;
  currency: string | null;
  usageEstimated: boolean;
  estimatedInputTokens: number | null;
  estimatedOutputTokens: number | null;
  estimatedCost: string | null;
};

export type RequestPage = { rows: RequestRow[]; nextBefore: string | null };

type Guard<T> = (value: unknown) => value is T;
const isText: Guard<string> = (v) => typeof v === "string";
const isNumber: Guard<number> = (v) => typeof v === "number";
const isFlag: Guard<boolean> = (v) => typeof v === "boolean";
const orNull =
  <T>(is: Guard<T>): Guard<T | null> =>
  (v): v is T | null =>
    v === null || is(v);
const isKey: Guard<string | number | null> = (v) => v === null || isText(v) || isNumber(v);

function field<T>(row: Record<string, unknown>, name: string, is: Guard<T>): T {
  const value = row[name];
  if (is(value)) {
    return value;
  }
  throw new Error(`The gateway returned unexpected usage data (${name}).`);
}

function record(value: unknown): Record<string, unknown> {
  if (!isRecord(value)) {
    throw new Error("The gateway returned unexpected usage data.");
  }
  return value;
}

function list<T>(value: unknown, parse: (row: unknown) => T): T[] {
  if (!Array.isArray(value)) {
    throw new Error("The gateway returned unexpected usage data.");
  }
  return value.map(parse);
}

function parseTotals(value: unknown): Totals {
  const t = record(value);
  return {
    requests: field(t, "requests", isNumber),
    inFlight: field(t, "in_flight", isNumber),
    incomplete: field(t, "incomplete", isNumber),
    inputTokens: field(t, "input_tokens", orNull(isNumber)),
    outputTokens: field(t, "output_tokens", orNull(isNumber)),
    totalTokens: field(t, "total_tokens", orNull(isNumber)),
    cost: field(t, "cost", orNull(isText)),
    currency: field(t, "currency", orNull(isText)),
    estimatedRequests: field(t, "estimated_requests", isNumber),
    estimatedCost: field(t, "estimated_cost", orNull(isText)),
  };
}

function parseDay(value: unknown): Day {
  const d = record(value);
  return { date: field(d, "date", isText), requests: field(d, "requests", isNumber) };
}

function parseOther(value: unknown): Other | null {
  if (value === undefined || value === null) {
    return null;
  }
  const o = record(value);
  return {
    groupCount: field(o, "group_count", isNumber),
    totals: parseTotals({ in_flight: 0, ...record(o.totals) }),
    series: list(o.series, parseDay),
  };
}

export function parseUsage(body: unknown): Usage {
  const b = record(body);
  const groups = b.groups;
  return {
    aliases: list(b.aliases, (a) => {
      if (typeof a !== "string") {
        throw new Error("The gateway returned unexpected usage data (aliases).");
      }
      return a;
    }),
    totals: parseTotals(b.totals),
    series: list(b.series, parseDay),
    groups:
      groups === undefined
        ? null
        : list(groups, (g) => {
            const r = record(g);
            return {
              key: field(r, "key", isKey),
              totals: parseTotals({ in_flight: 0, ...record(r.totals) }),
              series: list(r.series, parseDay),
            };
          }),
    other: parseOther(b.other),
    providers: list(b.providers, (p) => {
      const r = record(p);
      return {
        provider: field(r, "provider", isText),
        failed: field(r, "failed", isNumber),
        succeeded: field(r, "succeeded", isNumber),
        cancelled: field(r, "cancelled", isNumber),
        errorRate: field(r, "error_rate", orNull(isNumber)),
      };
    }),
  };
}

export function parseRequests(body: unknown): RequestPage {
  const b = record(body);
  return {
    rows: list(b.data, (row) => {
      const r = record(row);
      return {
        id: field(r, "id", isText),
        keyId: field(r, "key_id", orNull(isNumber)),
        alias: field(r, "alias", orNull(isText)),
        startedAt: field(r, "started_at", isText),
        latencyMs: field(r, "latency_ms", orNull(isNumber)),
        provider: field(r, "provider", orNull(isText)),
        httpStatus: field(r, "http_status", orNull(isNumber)),
        outcome: field(r, "outcome", orNull(isText)),
        errorCode: field(r, "error_code", orNull(isText)),
        inputTokens: field(r, "input_tokens", orNull(isNumber)),
        outputTokens: field(r, "output_tokens", orNull(isNumber)),
        cost: field(r, "cost", orNull(isText)),
        currency: field(r, "currency", orNull(isText)),
        usageEstimated: field(r, "usage_estimated", isFlag),
        estimatedInputTokens: field(r, "estimated_input_tokens", orNull(isNumber)),
        estimatedOutputTokens: field(r, "estimated_output_tokens", orNull(isNumber)),
        estimatedCost: field(r, "estimated_cost", orNull(isText)),
      };
    }),
    nextBefore: field(b, "next_before", orNull(isText)),
  };
}

function query(f: Filters, extra: Record<string, string>): string {
  const params = new URLSearchParams({ from: f.from, to: f.to, ...extra });
  if (f.keyId) {
    params.set("key_id", f.keyId);
  }
  if (f.model) {
    params.set("model", f.model);
  }
  return params.toString();
}

export async function fetchUsage(token: string, f: Filters, signal?: AbortSignal): Promise<Usage> {
  const { data } = await apiFetch(`/admin/usage?${query(f, { group_by: f.groupBy })}`, {
    token,
    ...(signal && { signal }),
  });
  return parseUsage(data);
}

export async function fetchRequests(
  token: string,
  f: Filters,
  before: string | null,
  signal?: AbortSignal,
): Promise<RequestPage> {
  const extra = {
    ...(before !== null && { before }),
    ...(f.status && { status: f.status }),
  };
  const { data } = await apiFetch(`/admin/requests?${query(f, extra)}`, {
    token,
    ...(signal && { signal }),
  });
  return parseRequests(data);
}
