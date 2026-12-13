// @vitest-environment jsdom
import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { DailyChart } from "../src/usage/daily-chart";
import { RequestsTable } from "../src/usage/requests-table";
import {
  type Filters,
  fetchRequests,
  fetchUsage,
  parseRequests,
  parseUsage,
} from "../src/usage/usage-api";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const TOTALS = {
  requests: 2,
  in_flight: 0,
  incomplete: 1,
  input_tokens: 10,
  output_tokens: null,
  total_tokens: 10,
  cost: "0.0000001",
  currency: "USD",
  estimated_requests: 0,
  estimated_cost: null,
};
const ROW = {
  id: "r1",
  key_id: 1,
  alias: "fast",
  started_at: "2026-12-10T23:59:59.999000Z",
  latency_ms: 120,
  provider: "mock",
  http_status: 200,
  outcome: "error",
  error_code: "upstream_unavailable",
  input_tokens: null,
  output_tokens: null,
  cost: null,
  currency: "USD",
  usage_estimated: false,
  estimated_input_tokens: null,
  estimated_output_tokens: null,
  estimated_cost: null,
};
const FILTERS: Filters = {
  from: "2026-12-05",
  to: "2026-12-11",
  keyId: "",
  model: "",
  status: "",
  groupBy: "day",
};

describe("usage api", () => {
  it("narrows a usage body and treats missing groups as null", () => {
    const usage = parseUsage({
      aliases: ["fast"],
      totals: TOTALS,
      series: [{ date: "2026-12-10", requests: 2 }],
      providers: [{ provider: "mock", failed: 1, succeeded: 1, cancelled: 0, error_rate: 0.5 }],
    });
    expect(usage.groups).toBeNull();
    expect(usage.totals.cost).toBe("0.0000001");
    expect(usage.providers[0]?.errorRate).toBe(0.5);
  });

  it("parses other, treats it as null when missing and rejects a malformed one", () => {
    const base = { aliases: [], totals: TOTALS, series: [], providers: [] };
    expect(parseUsage(base).other).toBeNull();
    expect(parseUsage({ ...base, other: null }).other).toBeNull();
    const other = parseUsage({
      ...base,
      other: { group_count: 3, totals: TOTALS, series: [] },
    }).other;
    expect(other?.groupCount).toBe(3);
    expect(other?.series).toEqual([]);
    expect(() =>
      parseUsage({ ...base, other: { group_count: 3, totals: TOTALS, series: [{}] } }),
    ).toThrow();
    expect(other?.totals.requests).toBe(2);
    expect(() => parseUsage({ ...base, other: { group_count: "3", totals: TOTALS } })).toThrow(
      /group_count/,
    );
    expect(() => parseUsage({ ...base, other: 5 })).toThrow();
  });

  it("rejects malformed bodies instead of passing them on", () => {
    expect(() => parseUsage({ aliases: [], totals: { ...TOTALS, requests: "2" } })).toThrow(
      /requests/,
    );
    expect(() => parseRequests({ data: [{ ...ROW, cost: 1 }], next_before: null })).toThrow(/cost/);
    expect(() => parseRequests([])).toThrow();
    expect(() => parseUsage({ aliases: [], totals: { ...TOTALS, estimated_cost: 1 } })).toThrow(
      /estimated_cost/,
    );
    expect(() =>
      parseRequests({ data: [{ ...ROW, usage_estimated: "yes" }], next_before: null }),
    ).toThrow(/usage_estimated/);
  });

  it("encodes the cursor and filters in the query string", async () => {
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValue(Response.json({ data: [], next_before: null }));
    vi.stubGlobal("fetch", fetchMock);
    await fetchRequests("adm", { ...FILTERS, model: "a&b" }, "2026-12-10T00:00:00Z|5");
    const url = String(fetchMock.mock.calls[0]?.[0]);
    expect(url).toContain("model=a%26b");
    expect(url).toContain("before=2026-12-10T00%3A00%3A00Z%7C5");
    expect(url).not.toContain("status=");
  });

  it("sends status to the requests list only", async () => {
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockImplementation(() => Promise.resolve(Response.json({ data: [], next_before: null })));
    vi.stubGlobal("fetch", fetchMock);
    await fetchRequests("adm", { ...FILTERS, status: "in_flight" }, null);
    expect(String(fetchMock.mock.calls[0]?.[0])).toContain("status=in_flight");
    await fetchUsage("adm", { ...FILTERS, status: "in_flight" }).catch(() => undefined);
    expect(String(fetchMock.mock.calls[1]?.[0])).not.toContain("status=");
  });
});

describe("usage parts", () => {
  it("draws a bar per day and the same numbers in a table", () => {
    render(
      <DailyChart
        series={[
          { date: "2026-12-10", requests: 3 },
          { date: "2026-12-11", requests: 0 },
        ]}
      />,
    );
    expect(screen.getByRole("img", { name: "Requests per day" })).toBeTruthy();
    expect(screen.getByRole("cell", { name: "2026-12-10" })).toBeTruthy();
    expect(screen.getAllByRole("cell", { name: "3" })).toHaveLength(1);
  });

  it("shows outcome as symbol plus text and unknown values as a dash", () => {
    render(<RequestsTable rows={parseRequests({ data: [ROW], next_before: null }).rows} />);
    expect(screen.getByText("✗ error (upstream_unavailable)")).toBeTruthy();
    expect(screen.getByText("2026-12-10 23:59:59")).toBeTruthy();
    expect(screen.getByText("— / —")).toBeTruthy();
  });

  it("marks estimated usage as text and keeps it out of the reported cells", () => {
    const row = {
      ...ROW,
      outcome: "cancelled",
      usage_estimated: true,
      estimated_input_tokens: 7,
      estimated_output_tokens: 3,
      estimated_cost: "0.0001",
    };
    render(<RequestsTable rows={parseRequests({ data: [row], next_before: null }).rows} />);

    expect(screen.getByText("— / —")).toBeTruthy();
    expect(
      screen.getByText(/7 \/ 3 tokens, 0\.0001 USD \(estimated, not provider-reported\)/),
    ).toBeTruthy();
  });
});
