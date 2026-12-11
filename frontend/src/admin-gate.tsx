import { type FormEvent, useState } from "react";

type Props = { rejected: boolean; onSubmit: (token: string) => void };

/** Asks for the admin token; the console keeps it in memory only, so a reload asks again. */
export function AdminGate({ rejected, onSubmit }: Props) {
  const [token, setToken] = useState("");

  function submit(event: FormEvent) {
    event.preventDefault();
    const value = token.trim();
    if (value) {
      onSubmit(value);
    }
  }

  return (
    <form onSubmit={submit}>
      <h2>Admin sign-in</h2>
      {rejected && <p role="alert">The admin token was rejected. Enter it again.</p>}
      <label htmlFor="admin-token">Admin token</label>{" "}
      <input
        id="admin-token"
        type="password"
        autoComplete="off"
        required
        value={token}
        onChange={(event) => setToken(event.target.value)}
      />{" "}
      <button type="submit" disabled={!token.trim()}>
        Continue
      </button>
    </form>
  );
}
