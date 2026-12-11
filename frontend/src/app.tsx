import { useCallback, useState } from "react";
import { AdminGate } from "./admin-gate";
import { KeysScreen } from "./keys/keys-screen";

export function App() {
  const [token, setToken] = useState<string | null>(null);
  const [rejected, setRejected] = useState(false);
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
        <KeysScreen token={token} onUnauthorized={signOut} />
      )}
    </main>
  );
}
