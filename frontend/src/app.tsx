import { useCallback, useState } from "react";
import { AdminGate } from "./admin-gate";
import { KeysScreen } from "./keys/keys-screen";
import { PlaygroundScreen } from "./playground/playground-screen";
import { UsageScreen } from "./usage/usage-screen";

const TABS = ["Keys", "Playground", "Usage"] as const;

export function App() {
  const [token, setToken] = useState<string | null>(null);
  const [rejected, setRejected] = useState(false);
  const [tab, setTab] = useState<(typeof TABS)[number]>("Keys");
  // Stable so screens can list it as an effect dependency without refetching on every render.
  const signOut = useCallback(() => {
    setToken(null);
    setRejected(true);
  }, []);

  return (
    <main>
      <h1>LLM Gateway console</h1>
      {token === null ? (
        <AdminGate
          rejected={rejected}
          onSubmit={(value) => {
            setRejected(false);
            setToken(value);
          }}
        />
      ) : (
        <>
          <nav aria-label="Console sections">
            {TABS.map((name) => (
              <button
                key={name}
                type="button"
                aria-pressed={tab === name}
                onClick={() => setTab(name)}
              >
                {name}
              </button>
            ))}
          </nav>
          {/* Both stay mounted so the Playground keeps its key and output across tab switches. */}
          <div hidden={tab !== "Keys"}>
            <KeysScreen token={token} active={tab === "Keys"} onUnauthorized={signOut} />
          </div>
          <div hidden={tab !== "Playground"}>
            <PlaygroundScreen token={token} onUnauthorized={signOut} />
          </div>
          {/* Mounted only while shown so every visit reads fresh numbers. */}
          {tab === "Usage" && <UsageScreen token={token} onUnauthorized={signOut} />}
        </>
      )}
    </main>
  );
}
