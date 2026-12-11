import { defineConfig } from "vite";

// The console calls the gateway on the same origin; in development Vite forwards to uvicorn.
export default defineConfig({
  server: { proxy: { "/v1": "http://127.0.0.1:8000", "/admin": "http://127.0.0.1:8000" } },
});
