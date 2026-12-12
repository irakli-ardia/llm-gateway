import { type FormEvent, useCallback, useEffect, useRef, useState } from "react";
import { ApiError, apiFetch, describe, isRecord } from "../api";

type Key = {
  id: number;
  name: string;
  prefix: string;
  createdAt: string;
  lastUsedAt: string | null;
  revokedAt: string | null;
  rateLimit: number | null;
  budget: string | null;
  held: string | null;
};

// `active` is false while the console shows another tab; becoming true reloads the list.
type Props = { token: string; active: boolean; onUnauthorized: () => void };

const nullableString = (value: unknown) => typeof value === "string" || value === null;

function parseKey(value: unknown): Key {
  if (
    !isRecord(value) ||
    typeof value.id !== "number" ||
    typeof value.name !== "string" ||
    typeof value.prefix !== "string" ||
    typeof value.created_at !== "string" ||
    !nullableString(value.last_used_at) ||
    !nullableString(value.revoked_at)
  ) {
    throw new Error("The gateway returned an unexpected key.");
  }
  return {
    id: value.id,
    name: value.name,
    prefix: value.prefix,
    createdAt: value.created_at,
    lastUsedAt: typeof value.last_used_at === "string" ? value.last_used_at : null,
    revokedAt: typeof value.revoked_at === "string" ? value.revoked_at : null,
    rateLimit: typeof value.rate_limit_per_minute === "number" ? value.rate_limit_per_minute : null,
    budget: typeof value.budget === "string" ? value.budget : null,
    held:
      typeof value.held_amount === "string" && Number(value.held_amount) > 0
        ? value.held_amount
        : null,
  };
}

/** "2026-12-11T09:30:00.123Z" → "2026-12-11 09:30:00 UTC"; the gateway always sends UTC. */
const utc = (iso: string) => `${iso.slice(0, 19).replace("T", " ")} UTC`;

const limits = (key: Key) =>
  [key.rateLimit !== null && `${key.rateLimit}/min`, key.budget !== null && `cap ${key.budget}`]
    .filter(Boolean)
    .join(", ") || "None";

export function KeysScreen({ token, active, onUnauthorized }: Props) {
  const [keys, setKeys] = useState<Key[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [name, setName] = useState("");
  const [rateLimit, setRateLimit] = useState("");
  const [budget, setBudget] = useState("");
  const [created, setCreated] = useState<{ name: string; secret: string } | null>(null);
  const [copyStatus, setCopyStatus] = useState("");
  const [confirming, setConfirming] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  const confirmRef = useRef<HTMLButtonElement>(null);
  const returnTo = useRef<number | null>(null);

  const fail = useCallback(
    (error: unknown, show: (message: string) => void) => {
      if (error instanceof ApiError && error.status === 401) {
        onUnauthorized();
      } else {
        show(describe(error));
      }
    },
    [onUnauthorized],
  );

  const load = useCallback(async () => {
    setLoadError(null);
    try {
      const { data } = await apiFetch("/admin/keys", { token });
      if (!isRecord(data) || !Array.isArray(data.data)) {
        throw new Error("The gateway returned an unexpected key list.");
      }
      setKeys(data.data.map(parseKey));
    } catch (error) {
      fail(error, setLoadError);
    }
  }, [token, fail]);

  useEffect(() => {
    if (active) {
      void load();
    }
  }, [active, load]);

  useEffect(() => {
    if (confirming !== null) {
      confirmRef.current?.focus();
    } else if (returnTo.current !== null) {
      const id = returnTo.current;
      returnTo.current = null;
      (
        document.getElementById(`revoke-${id}`) ?? document.getElementById(`key-row-${id}`)
      )?.focus();
    }
  }, [confirming]);

  function stopConfirming(id: number) {
    returnTo.current = id;
    setConfirming(null);
  }

  async function create(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setActionError(null);
    try {
      const { data } = await apiFetch("/admin/keys", {
        token,
        method: "POST",
        body: {
          name: name.trim(),
          ...(rateLimit.trim() && { rate_limit_per_minute: Number(rateLimit) }),
          ...(budget.trim() && { budget: budget.trim() }),
        },
      });
      const key = parseKey(data);
      if (!isRecord(data) || typeof data.secret !== "string") {
        throw new Error("The gateway returned no secret for the new key.");
      }
      setCreated({ name: key.name, secret: data.secret });
      setCopyStatus("");
      setName("");
      setRateLimit("");
      setBudget("");
      await load();
    } catch (error) {
      fail(error, setActionError);
    } finally {
      setBusy(false);
    }
  }

  async function revoke(id: number) {
    setBusy(true);
    setActionError(null);
    try {
      const { data } = await apiFetch(`/admin/keys/${id}`, { token, method: "DELETE" });
      const key = parseKey(data);
      setKeys((current) => current?.map((k) => (k.id === key.id ? key : k)) ?? null);
      stopConfirming(id);
    } catch (error) {
      fail(error, setActionError);
    } finally {
      setBusy(false);
    }
  }

  async function copy(secret: string) {
    try {
      await navigator.clipboard.writeText(secret);
      setCopyStatus("Copied.");
    } catch {
      setCopyStatus("Copy failed. Select the key and copy it manually.");
    }
  }

  function action(key: Key) {
    if (key.revokedAt) {
      return "—";
    }
    if (confirming === key.id) {
      return (
        <>
          Revoke {key.name}?{" "}
          <button
            type="button"
            ref={confirmRef}
            disabled={busy}
            onClick={() => void revoke(key.id)}
          >
            Confirm revoke
          </button>{" "}
          <button type="button" onClick={() => stopConfirming(key.id)}>
            Cancel
          </button>
        </>
      );
    }
    return (
      <button
        type="button"
        id={`revoke-${key.id}`}
        aria-label={`Revoke ${key.name}`}
        onClick={() => setConfirming(key.id)}
      >
        Revoke
      </button>
    );
  }

  function list() {
    if (loadError) {
      return (
        <div role="alert">
          <p>Could not load keys: {loadError}</p>
          <button type="button" onClick={() => void load()}>
            Retry
          </button>
        </div>
      );
    }
    if (keys === null) {
      return <p role="status">Loading keys…</p>;
    }
    if (keys.length === 0) {
      return <p>No keys yet.</p>;
    }
    return (
      <div style={{ overflowX: "auto" }}>
        <table>
          <thead>
            <tr>
              <th scope="col">Name</th>
              <th scope="col">Prefix</th>
              <th scope="col">Created</th>
              <th scope="col">Last used</th>
              <th scope="col">Limits</th>
              <th scope="col">Status</th>
              <th scope="col">Action</th>
            </tr>
          </thead>
          <tbody>
            {keys.map((key) => (
              <tr key={key.id} id={`key-row-${key.id}`} tabIndex={-1}>
                <td>{key.name}</td>
                <td>
                  <code>{key.prefix}</code>
                </td>
                <td>{utc(key.createdAt)}</td>
                <td>{key.lastUsedAt ? utc(key.lastUsedAt) : "Never used"}</td>
                <td>
                  {limits(key)}
                  {key.held !== null && <div>held (unreconciled) {key.held}</div>}
                </td>
                <td>{key.revokedAt ? `Revoked ${utc(key.revokedAt)}` : "Active"}</td>
                <td>{action(key)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    );
  }

  return (
    <section aria-labelledby="keys-heading">
      <h2 id="keys-heading">Gateway keys</h2>
      <form onSubmit={create}>
        <label htmlFor="key-name">Key name</label>{" "}
        <input
          id="key-name"
          maxLength={100}
          value={name}
          onChange={(event) => setName(event.target.value)}
        />{" "}
        <label htmlFor="key-rate">Requests per minute (optional)</label>{" "}
        <input
          id="key-rate"
          type="number"
          min={1}
          step={1}
          value={rateLimit}
          onChange={(event) => setRateLimit(event.target.value)}
        />{" "}
        <label htmlFor="key-budget">Spending cap (optional)</label>{" "}
        <input
          id="key-budget"
          inputMode="decimal"
          value={budget}
          onChange={(event) => setBudget(event.target.value)}
        />{" "}
        <button type="submit" disabled={busy || !name.trim()}>
          Create key
        </button>
      </form>
      {actionError && <p role="alert">{actionError}</p>}
      {created && (
        <section aria-label="New key secret">
          <p>
            New key <strong>{created.name}</strong>. Copy the secret now: it is shown only once.
          </p>
          <code>{created.secret}</code>{" "}
          <button type="button" onClick={() => void copy(created.secret)}>
            Copy
          </button>{" "}
          <button type="button" onClick={() => setCreated(null)}>
            Dismiss
          </button>
          <p role="status">{copyStatus}</p>
        </section>
      )}
      {list()}
    </section>
  );
}
