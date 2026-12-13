// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { UsageScreen } from "../src/usage/usage-screen";

const fetchMock = vi.fn<typeof fetch>();
const TOTALS = {
  requests: 2,
  in_flight: 0,
  incomplete: 0,
  input_tokens: 10,
  output_tokens: 5,
  total_tokens: 15,
  cost: "0.0000003",
  currency: "USD",
  estimated_requests: 1,
  estimated_cost: "0.0000009",
};
const USAGE = {
  aliases: ["smart-chat"],
  totals: TOTALS,
  series: [{ date: "2026-12-11", requests: 2 }],
  providers: [{ provider: "p1", failed: 1, succeeded: 1, cancelled: 0, error_rate: 0.5 }],
};
const row = (id: string) => ({
  id,
  key_id: 1,
  alias: "smart-chat",
  started_at: "2026-12-11T09:30:00Z",
  latency_ms: 10,
  provider: "p1",
  http_status: 200,
  outcome: "success",
  error_code: null,
  input_tokens: 1,
  output_tokens: 2,
  cost: "0.0000001",
  currency: "USD",
  usage_estimated: false,
  estimated_input_tokens: null,
  estimated_output_tokens: null,
  estimated_cost: null,
});
const health = () => Response.json({ note: "State is per worker.", deployments: [] });
const KEYS = { data: [{ id: 1, name: "ci" }] };

afterEach(() => {
  cleanup();
  fetchMock.mockReset();
  vi.unstubAllGlobals();
});

/** Routes by path so the order of the three parallel calls does not matter. */
function serve(handlers: Record<string, () => Response>) {
  const routes: Record<string, () => Response> = {
    "/admin/health/deployments": health,
    ...handlers,
  };
  fetchMock.mockImplementation((input) => {
    const path = String(input).split("?")[0] ?? "";
    const handler = routes[path];
    return Promise.resolve(handler ? handler() : new Response("{}", { status: 404 }));
  });
  vi.stubGlobal("fetch", fetchMock);
}

const requestRows = () =>
  within(screen.getByRole("table", { name: "Recent requests, newest first" })).getAllByRole("row");
const urls = () => fetchMock.mock.calls.map(([input]) => String(input));

describe("usage screen", () => {
  it("shows totals, chart, providers and requests", async () => {
    serve({
      "/admin/usage": () => Response.json(USAGE),
      "/admin/requests": () => Response.json({ data: [row("r1")], next_before: null }),
      "/admin/keys": () => Response.json(KEYS),
    });
    render(<UsageScreen token="adm" onUnauthorized={vi.fn()} />);

    expect(screen.getByRole("status").textContent).toContain("Loading");
    expect(await screen.findByText("0.0000003 USD")).toBeTruthy();
    expect(screen.getByText("50.0%")).toBeTruthy();
    expect(screen.getByText("Estimated cost (not provider-reported)")).toBeTruthy();
    expect(screen.getByText("0.0000009 USD")).toBeTruthy();
    expect(screen.getByRole("img", { name: "Requests per day" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Load more" })).toBeNull();
  });

  it("shows deployment health on the usage screen", async () => {
    serve({
      "/admin/usage": () => Response.json(USAGE),
      "/admin/requests": () => Response.json({ data: [row("r1")], next_before: null }),
      "/admin/keys": () => Response.json(KEYS),
      "/admin/health/deployments": () =>
        Response.json({
          note: "State is per worker.",
          deployments: [
            {
              deployment_id: "d1",
              provider: "p1",
              state: "open",
              consecutive_failures: 3,
              probe_in_seconds: 7.5,
            },
          ],
        }),
    });
    render(<UsageScreen token="adm" onUnauthorized={vi.fn()} />);

    expect(await screen.findByText("open, probe in 7.5 s")).toBeTruthy();
    expect(screen.getByText("d1")).toBeTruthy();
    expect(screen.getByText("State is per worker.")).toBeTruthy();
  });

  it("explains an empty result differently with and without filters", async () => {
    const empty = { ...USAGE, totals: { ...TOTALS, requests: 0 }, providers: [] };
    serve({
      "/admin/usage": () => Response.json(empty),
      "/admin/requests": () => Response.json({ data: [], next_before: null }),
      "/admin/keys": () => Response.json(KEYS),
    });
    render(<UsageScreen token="adm" onUnauthorized={vi.fn()} />);

    expect(await screen.findByText("No requests yet.")).toBeTruthy();
    fireEvent.change(await screen.findByLabelText("Model"), { target: { value: "smart-chat" } });
    expect(await screen.findByText("No requests match these filters.")).toBeTruthy();
    await waitFor(() => expect(urls().some((u) => u.includes("model=smart-chat"))).toBe(true));
  });

  it("refetches on grouping change and shows the group table", async () => {
    const grouped = { ...USAGE, groups: [{ key: 1, totals: TOTALS, series: USAGE.series }] };
    let body: unknown = USAGE;
    serve({
      "/admin/usage": () => Response.json(body),
      "/admin/requests": () => Response.json({ data: [row("r1")], next_before: null }),
      "/admin/keys": () => Response.json(KEYS),
    });
    render(<UsageScreen token="adm" onUnauthorized={vi.fn()} />);
    await screen.findByText("0.0000003 USD");

    body = grouped;
    fireEvent.change(screen.getByLabelText("Group by"), { target: { value: "key" } });

    expect(await screen.findByRole("table", { name: "Usage by key" })).toBeTruthy();
    expect(urls().some((u) => u.includes("group_by=key"))).toBe(true);
  });

  it("shows an Other row for overflowed models and none when other is null", async () => {
    const group = { key: "fast", totals: TOTALS, series: USAGE.series };
    const other = {
      group_count: 7,
      totals: { ...TOTALS, requests: 9, total_tokens: 90 },
      series: USAGE.series,
    };
    let body: unknown = { ...USAGE, groups: [group], other };
    serve({
      "/admin/usage": () => Response.json(body),
      "/admin/requests": () => Response.json({ data: [row("r1")], next_before: null }),
      "/admin/keys": () => Response.json(KEYS),
    });
    render(<UsageScreen token="adm" onUnauthorized={vi.fn()} />);
    const label = await screen.findByText("Other (7 models)");
    const tr = label.closest("tr");
    if (!tr) {
      throw new Error("Other row missing");
    }
    const cells = within(tr).getAllByRole("cell");
    expect(cells.map((c) => c.textContent)).toEqual([
      "Other (7 models)",
      "9",
      "90",
      "0.0000003 USD",
    ]);
    expect(screen.getByText("fast")).toBeTruthy();

    body = { ...USAGE, groups: [group], other: null };
    fireEvent.change(screen.getByLabelText("Group by"), { target: { value: "model" } });
    await waitFor(() => expect(screen.queryByText(/^Other \(/)).toBeNull());
  });

  it("appends the next page and resets it when a filter changes", async () => {
    const pages = [
      { data: [row("r1")], next_before: "c1" },
      { data: [row("r2")], next_before: null },
    ];
    serve({
      "/admin/usage": () => Response.json(USAGE),
      "/admin/requests": () =>
        Response.json(pages.shift() ?? { data: [row("r1")], next_before: null }),
      "/admin/keys": () => Response.json(KEYS),
    });
    render(<UsageScreen token="adm" onUnauthorized={vi.fn()} />);

    fireEvent.click(await screen.findByRole("button", { name: "Load more" }));
    await waitFor(() => expect(requestRows()).toHaveLength(3));
    expect(urls().some((u) => u.includes("before=c1"))).toBe(true);
    expect(screen.queryByRole("button", { name: "Load more" })).toBeNull();

    fireEvent.change(screen.getByLabelText("Group by"), { target: { value: "model" } });
    await waitFor(() => expect(requestRows()).toHaveLength(2));
  });

  it("disables Load more while a page loads and drops it after a filter change", async () => {
    let release: (r: Response) => void = () => {};
    let calls = 0;
    serve({
      "/admin/usage": () => Response.json(USAGE),
      "/admin/requests": () =>
        calls++ === 0
          ? Response.json({ data: [row("r1")], next_before: "c1" })
          : Response.json({ data: [row("n1")], next_before: null }),
      "/admin/keys": () => Response.json(KEYS),
    });
    render(<UsageScreen token="adm" onUnauthorized={vi.fn()} />);
    const button = await screen.findByRole("button", { name: "Load more" });
    fetchMock.mockImplementationOnce(
      () =>
        new Promise<Response>((resolve) => {
          release = resolve;
        }),
    );
    fireEvent.click(button);
    expect(button.hasAttribute("disabled")).toBe(true);

    fireEvent.change(screen.getByLabelText("Group by"), { target: { value: "model" } });
    await waitFor(() => expect(requestRows()).toHaveLength(2));
    release(Response.json({ data: [row("stale")], next_before: null }));
    await new Promise((r) => setTimeout(r, 0));
    expect(requestRows()).toHaveLength(2);
  });

  it("filters the requests table by status without changing the totals", async () => {
    let empty = false;
    serve({
      "/admin/usage": () => Response.json(USAGE),
      "/admin/requests": () =>
        Response.json({ data: empty ? [] : [row("r1"), row("r2")], next_before: "c1" }),
      "/admin/keys": () => Response.json(KEYS),
    });
    render(<UsageScreen token="adm" onUnauthorized={vi.fn()} />);
    await screen.findByText("0.0000003 USD");
    const select = screen.getByLabelText("Status");
    const options = within(select)
      .getAllByRole("option")
      .map((o) => o.textContent);
    expect(options).toEqual([
      "All statuses",
      "Success",
      "Error",
      "Cancelled",
      "Rejected",
      "In flight",
    ]);

    const usageCalls = () => urls().filter((u) => u.includes("/admin/usage")).length;
    const before = usageCalls();
    empty = true;
    fireEvent.change(select, { target: { value: "rejected" } });
    expect(await screen.findByText("No requests with this status.")).toBeTruthy();
    expect(usageCalls()).toBe(before);
    expect(screen.queryByText("Loading usage…")).toBeNull();
    expect(screen.getByRole("img", { name: "Requests per day" })).toBeTruthy();
    expect(screen.getByText("0.0000003 USD")).toBeTruthy();
    expect(screen.getByText("50.0%")).toBeTruthy();
    const withStatus = urls().filter((u) => u.includes("status=rejected"));
    expect(withStatus).toHaveLength(1);
    expect(withStatus[0]).toContain("/admin/requests");
    expect(withStatus[0]).not.toContain("before=");
  });

  it("words an empty table by whether a status is selected", async () => {
    serve({
      "/admin/usage": () => Response.json(USAGE),
      "/admin/requests": () => Response.json({ data: [], next_before: null }),
      "/admin/keys": () => Response.json(KEYS),
    });
    render(<UsageScreen token="adm" onUnauthorized={vi.fn()} />);
    expect(await screen.findByText("No requests in this range.")).toBeTruthy();
    expect(screen.queryByText("No requests with this status.")).toBeNull();
    fireEvent.change(screen.getByLabelText("Status"), { target: { value: "error" } });
    expect(await screen.findByText("No requests with this status.")).toBeTruthy();
  });

  it("restarts at page 1 when the status changes", async () => {
    serve({
      "/admin/usage": () => Response.json(USAGE),
      "/admin/requests": () => Response.json({ data: [row("r1")], next_before: "c1" }),
      "/admin/keys": () => Response.json(KEYS),
    });
    render(<UsageScreen token="adm" onUnauthorized={vi.fn()} />);
    fireEvent.click(await screen.findByRole("button", { name: "Load more" }));
    await waitFor(() => expect(requestRows()).toHaveLength(3));
    fireEvent.change(screen.getByLabelText("Status"), { target: { value: "error" } });
    await waitFor(() => expect(requestRows()).toHaveLength(2));
    const last =
      urls()
        .filter((u) => u.includes("/admin/requests"))
        .at(-1) ?? "";
    expect(last).toContain("status=error");
    expect(last).not.toContain("before=");
  });

  it("recovers the requests list after a status change without refetching usage", async () => {
    let fail = true;
    serve({
      "/admin/usage": () => Response.json(USAGE),
      "/admin/requests": () =>
        fail
          ? Response.json({ error: { message: "list down", code: "x" } }, { status: 500 })
          : Response.json({ data: [row("r1")], next_before: null }),
      "/admin/keys": () => Response.json(KEYS),
    });
    render(<UsageScreen token="adm" onUnauthorized={vi.fn()} />);
    expect((await screen.findByRole("alert")).textContent).toContain("list down");
    expect(screen.getByText("0.0000003 USD")).toBeTruthy();
    const usageCalls = () => urls().filter((u) => u.includes("/admin/usage")).length;
    const before = usageCalls();

    fail = false;
    fireEvent.change(screen.getByLabelText("Status"), { target: { value: "error" } });
    await waitFor(() => expect(requestRows()).toHaveLength(2));
    expect(screen.queryByRole("alert")).toBeNull();
    expect(usageCalls()).toBe(before);
  });

  it("keeps a usage error when a status change loads the requests", async () => {
    serve({
      "/admin/usage": () =>
        Response.json({ error: { message: "usage down", code: "x" } }, { status: 500 }),
      "/admin/requests": () => Response.json({ data: [row("r1")], next_before: null }),
      "/admin/keys": () => Response.json(KEYS),
    });
    render(<UsageScreen token="adm" onUnauthorized={vi.fn()} />);
    expect((await screen.findByRole("alert")).textContent).toContain("usage down");
    await waitFor(() => expect(requestRows()).toHaveLength(2));

    fireEvent.change(screen.getByLabelText("Status"), { target: { value: "error" } });
    await waitFor(() => expect(requestRows()).toHaveLength(2));
    expect(screen.getByRole("alert").textContent).toContain("usage down");
    expect(screen.queryByText("Loading usage…")).toBeNull();
  });

  it("retries every failed source", async () => {
    let fail = true;
    const down = () => Response.json({ error: { message: "down", code: "x" } }, { status: 500 });
    serve({
      "/admin/usage": () => (fail ? down() : Response.json(USAGE)),
      "/admin/requests": () =>
        fail ? down() : Response.json({ data: [row("r1")], next_before: null }),
      "/admin/keys": () => Response.json(KEYS),
    });
    render(<UsageScreen token="adm" onUnauthorized={vi.fn()} />);
    await waitFor(() => expect(screen.getAllByRole("alert")).toHaveLength(2));

    fail = false;
    fireEvent.click(screen.getAllByRole("button", { name: "Retry" })[0] as HTMLElement);
    expect(await screen.findByText("0.0000003 USD")).toBeTruthy();
    await waitFor(() => expect(requestRows()).toHaveLength(2));
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("shows an error with Retry and recovers", async () => {
    let fail = true;
    serve({
      "/admin/usage": () =>
        fail
          ? Response.json({ error: { message: "boom", code: "x" } }, { status: 500 })
          : Response.json(USAGE),
      "/admin/requests": () => Response.json({ data: [], next_before: null }),
      "/admin/keys": () => Response.json(KEYS),
    });
    render(<UsageScreen token="adm" onUnauthorized={vi.fn()} />);

    expect((await screen.findByRole("alert")).textContent).toContain("boom");
    fail = false;
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByText("0.0000003 USD")).toBeTruthy();
  });

  it("shows the error state, not a crash, for a malformed response", async () => {
    serve({
      "/admin/usage": () => Response.json({ nonsense: true }),
      "/admin/requests": () => Response.json({ data: [], next_before: null }),
      "/admin/keys": () => Response.json(KEYS),
    });
    render(<UsageScreen token="adm" onUnauthorized={vi.fn()} />);
    expect((await screen.findByRole("alert")).textContent).toContain("unexpected usage data");
  });

  it("signs out on 401", async () => {
    const onUnauthorized = vi.fn();
    serve({
      "/admin/usage": () => Response.json({ error: { message: "no" } }, { status: 401 }),
      "/admin/requests": () => Response.json({ error: { message: "no" } }, { status: 401 }),
      "/admin/keys": () => Response.json(KEYS),
    });
    render(<UsageScreen token="bad" onUnauthorized={onUnauthorized} />);
    await waitFor(() => expect(onUnauthorized).toHaveBeenCalled());
  });
});
