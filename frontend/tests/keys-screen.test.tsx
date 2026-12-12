// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { KeysScreen } from "../src/keys/keys-screen";

const fetchMock = vi.fn<typeof fetch>();
const unauthorized = vi.fn();
const SECRET = "gw_secret_value_123";
const KEY = {
  id: 7,
  name: "ci",
  prefix: "gw_secret_",
  created_at: "2026-12-11T09:30:00.123456Z",
  last_used_at: null,
  revoked_at: null,
};

afterEach(() => {
  cleanup();
  fetchMock.mockReset();
  vi.unstubAllGlobals();
});

function serve(...bodies: unknown[]) {
  for (const body of bodies) {
    fetchMock.mockResolvedValueOnce(Response.json(body));
  }
  vi.stubGlobal("fetch", fetchMock);
  return render(<KeysScreen token="adm" active onUnauthorized={unauthorized} />);
}

describe("keys screen", () => {
  it("shows a new secret once, copies it and dismisses it", async () => {
    const writeText = vi.fn<(text: string) => Promise<void>>().mockResolvedValue();
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    serve({ data: [] }, { ...KEY, secret: SECRET }, { data: [KEY] });

    expect(await screen.findByText("No keys yet.")).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Key name"), { target: { value: "  ci " } });
    fireEvent.click(screen.getByRole("button", { name: "Create key" }));

    expect(await screen.findAllByText(SECRET)).toHaveLength(1);
    expect(await screen.findByText("Never used")).toBeTruthy();
    expect(screen.getByText("2026-12-11 09:30:00 UTC")).toBeTruthy();
    expect(fetchMock).toHaveBeenCalledWith("/admin/keys", {
      method: "POST",
      headers: { Authorization: "Bearer adm", "Content-Type": "application/json" },
      body: '{"name":"ci"}',
    });

    fireEvent.click(screen.getByRole("button", { name: "Copy" }));
    expect(await screen.findByText("Copied.")).toBeTruthy();
    expect(writeText).toHaveBeenCalledWith(SECRET);

    fireEvent.click(screen.getByRole("button", { name: "Dismiss" }));
    expect(screen.queryByText(SECRET)).toBeNull();
  });

  it("revokes only after confirmation and refreshes the row", async () => {
    serve({ data: [KEY] }, { ...KEY, revoked_at: "2026-12-11T10:00:00Z" });

    fireEvent.click(await screen.findByRole("button", { name: "Revoke ci" }));
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(document.activeElement).toBe(screen.getByRole("button", { name: "Confirm revoke" }));
    expect(screen.getByText("Active")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Confirm revoke" }));

    expect(await screen.findByText("Revoked 2026-12-11 10:00:00 UTC")).toBeTruthy();
    expect(fetchMock).toHaveBeenLastCalledWith("/admin/keys/7", {
      method: "DELETE",
      headers: { Authorization: "Bearer adm" },
    });
    expect(screen.queryByRole("button", { name: "Revoke ci" })).toBeNull();
    expect(document.activeElement?.id).toBe("key-row-7");
  });

  it("returns focus to the Revoke button after Cancel", async () => {
    serve({ data: [KEY] });

    fireEvent.click(await screen.findByRole("button", { name: "Revoke ci" }));
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));

    expect(document.activeElement).toBe(screen.getByRole("button", { name: "Revoke ci" }));
  });

  it("sends configured limits and shows the limits the gateway returns", async () => {
    const limited = { ...KEY, rate_limit_per_minute: 30, budget: "1.50" };
    serve({ data: [] }, { ...limited, secret: SECRET }, { data: [limited, KEY] });

    fireEvent.change(await screen.findByLabelText("Key name"), { target: { value: "ci" } });
    fireEvent.change(screen.getByLabelText("Requests per minute (optional)"), {
      target: { value: "30" },
    });
    fireEvent.change(screen.getByLabelText("Spending cap (optional)"), {
      target: { value: " 1.50 " },
    });
    fireEvent.click(screen.getByRole("button", { name: "Create key" }));

    expect(await screen.findByText("30/min, cap 1.50")).toBeTruthy();
    expect(screen.getByLabelText("Requests per minute (optional)")).toHaveProperty("value", "");
    expect(screen.getByLabelText("Spending cap (optional)")).toHaveProperty("value", "");
    expect(screen.getByText("None")).toBeTruthy();
    expect(fetchMock).toHaveBeenCalledWith("/admin/keys", {
      method: "POST",
      headers: { Authorization: "Bearer adm", "Content-Type": "application/json" },
      body: '{"name":"ci","rate_limit_per_minute":30,"budget":"1.50"}',
    });
  });

  it("shows a held amount as text and omits it when nothing is held", async () => {
    serve({
      data: [
        { ...KEY, held_amount: "0.0042" },
        { ...KEY, id: 8, name: "idle", held_amount: "0" },
      ],
    });

    expect(await screen.findByText("held (unreconciled) 0.0042")).toBeTruthy();
    expect(screen.getAllByText(/held \(unreconciled\)/)).toHaveLength(1);
  });

  it("reloads when the tab becomes visible and keeps a fresh secret", async () => {
    const used = { ...KEY, last_used_at: "2026-12-11T11:00:00Z" };
    const view = serve({ data: [] }, { ...KEY, secret: SECRET }, { data: [KEY] }, { data: [used] });

    fireEvent.change(await screen.findByLabelText("Key name"), { target: { value: "ci" } });
    fireEvent.click(screen.getByRole("button", { name: "Create key" }));
    expect(await screen.findByText("Never used")).toBeTruthy();

    view.rerender(<KeysScreen token="adm" active={false} onUnauthorized={unauthorized} />);
    expect(fetchMock).toHaveBeenCalledTimes(3);
    view.rerender(<KeysScreen token="adm" active onUnauthorized={unauthorized} />);

    expect(await screen.findByText("2026-12-11 11:00:00 UTC")).toBeTruthy();
    expect(screen.getAllByText(SECRET)).toHaveLength(1);
  });
});
