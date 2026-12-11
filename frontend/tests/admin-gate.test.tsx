// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App } from "../src/app";

const fetchMock = vi.fn<typeof fetch>();

afterEach(() => {
  cleanup();
  fetchMock.mockReset();
  vi.unstubAllGlobals();
});

function signIn(token: string) {
  fireEvent.change(screen.getByLabelText("Admin token"), { target: { value: token } });
  fireEvent.click(screen.getByRole("button", { name: "Continue" }));
}

describe("admin gate", () => {
  it("requires a token before calling the admin API", () => {
    vi.stubGlobal("fetch", fetchMock);
    render(<App />);

    expect(screen.getByRole("button", { name: "Continue" })).toHaveProperty("disabled", true);
    signIn("   ");

    expect(fetchMock).not.toHaveBeenCalled();
    expect(screen.getByLabelText("Admin token")).toBeTruthy();
  });

  it("opens the console with the token and returns to the gate on an admin 401", async () => {
    const envelope = {
      error: { message: "Bad.", type: "x", param: null, code: "invalid_admin_token" },
    };
    fetchMock.mockResolvedValueOnce(Response.json(envelope, { status: 401 }));
    vi.stubGlobal("fetch", fetchMock);
    render(<App />);

    signIn("adm-token");

    expect(await screen.findByRole("alert")).toHaveProperty(
      "textContent",
      "The admin token was rejected. Enter it again.",
    );
    expect(screen.getByLabelText("Admin token")).toHaveProperty("value", "");
    expect(fetchMock).toHaveBeenCalledWith("/admin/keys", {
      method: "GET",
      headers: { Authorization: "Bearer adm-token" },
    });
  });

  it("shows the keys screen when the token is accepted", async () => {
    fetchMock.mockResolvedValueOnce(Response.json({ data: [] }));
    vi.stubGlobal("fetch", fetchMock);
    render(<App />);

    signIn("adm-token");

    expect(await screen.findByText("No keys yet.")).toBeTruthy();
    expect(screen.queryByLabelText("Admin token")).toBeNull();
  });
});
