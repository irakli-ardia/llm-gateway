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

  it("rejects malformed bodies instead of passing them on", () => {
    expect(() => parseUsage({ aliases: [], totals: { ...TOTALS, requests: "2" } })).toThrow(
      /requests/,
    );
    expect(() => parseRequests({ data: [{ ...ROW, cost: 1 }], next_before: null })).toThrow(/cost/);
    expect(() => parseRequests([])).toThrow();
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
});
