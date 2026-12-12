// @vitest-environment jsdom
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { DeploymentHealth } from "../src/usage/deployment-health";

const fetchMock = vi.fn<typeof fetch>();
const NOTE = "State is per worker and held in memory: it resets on restart and is not shared.";
const dep = (id: string, state: string, wait: number | null, failures = 0) => ({
  deployment_id: id,
  provider: "p1",
  state,
  consecutive_failures: failures,
  probe_in_seconds: wait,
});

afterEach(() => {
  cleanup();
  fetchMock.mockReset();
  vi.unstubAllGlobals();
});

function serve(response: Response) {
  fetchMock.mockResolvedValue(response);
  vi.stubGlobal("fetch", fetchMock);
}
const show = (onUnauthorized = vi.fn()) =>
  render(<DeploymentHealth token="t" onUnauthorized={onUnauthorized} />);

describe("deployment health", () => {
  it("shows loading, then open and closed states as text with the per-worker caption", async () => {
    serve(
      Response.json({
        note: NOTE,
        deployments: [
          dep("a", "open", 12.5, 3),
          dep("b", "closed", null),
          dep("c", "probe_due", null, 3),
        ],
      }),
    );
    show();
    expect(screen.getByText(/Loading deployment health/)).toBeTruthy();
    expect(await screen.findByText("open, probe in 12.5 s")).toBeTruthy();
    expect(screen.getByText("closed")).toBeTruthy();
    expect(screen.getByText("probe due")).toBeTruthy();
    expect(screen.getByText(/per worker.*resets on restart/i)).toBeTruthy();
    expect(String(fetchMock.mock.calls[0]?.[0])).toBe("/admin/health/deployments");
  });

  it("shows an empty state", async () => {
    serve(Response.json({ note: NOTE, deployments: [] }));
    show();
    expect(await screen.findByText("No deployments in the catalog.")).toBeTruthy();
  });

  it("treats a malformed body as an error", async () => {
    serve(Response.json({ note: NOTE, deployments: [{ deployment_id: "a" }] }));
    show();
    expect((await screen.findByRole("alert")).textContent).toContain("unexpected");
  });

  it("shows a gateway error", async () => {
    serve(Response.json({ error: { message: "boom", code: "x" } }, { status: 500 }));
    show();
    expect((await screen.findByRole("alert")).textContent).toContain("boom");
  });

  it("signs out on 401", async () => {
    serve(Response.json({ error: { message: "no" } }, { status: 401 }));
    const onUnauthorized = vi.fn();
    show(onUnauthorized);
    await waitFor(() => expect(onUnauthorized).toHaveBeenCalled());
  });
});
