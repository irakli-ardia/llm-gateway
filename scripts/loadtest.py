"""Load-test a gateway the harness builds itself: mock upstream, throwaway DB, loopback only.

    make loadtest            (N=requests C=concurrency, defaults 200 and 10)

The app is created here with an `httpx.MockTransport` upstream, a random admin token and a
temporary database, then served on 127.0.0.1 (ephemeral port). No `.env`, real key, existing
database or other gateway is read or contacted, so no request can reach a real provider.
Sends non-streaming chats from a throwaway key, then exits non-zero unless the ledger recorded
exactly what was sent. Clients ignore proxy environment variables (`trust_env=False`).
"""

import argparse
import math
import secrets
import sys
import tempfile
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import httpx
import uvicorn
from fastapi import FastAPI

from app.config import Settings
from app.main import create_app
from app.seed import migrate
from tests.mock_serve import reply

BODY = {"model": "smart-chat", "messages": [{"role": "user", "content": "ping"}]}


def mock_app(db: Path, admin_token: str) -> FastAPI:
    migrate(db)
    settings = Settings("mock-placeholder-key", admin_token, db)
    return create_app(settings, httpx.MockTransport(reply))


@contextmanager
def serve(app: FastAPI) -> Iterator[str]:
    """Run `app` on 127.0.0.1 with an OS-chosen port; yields its base URL."""
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        if not thread.is_alive():
            raise SystemExit("The local mock gateway failed to start.")
        time.sleep(0.01)
    port = server.servers[0].sockets[0].getsockname()[1]
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(10)


def _json(response: httpx.Response) -> Any:
    try:
        response.raise_for_status()
        return response.json()
    except (httpx.HTTPStatusError, ValueError):
        raise SystemExit(f"Unexpected response from the mock gateway: HTTP {response.status_code}")


def _dig(data: Any, kind: type, *path: str) -> Any:
    """`data[path...]`, which must be a `kind`; otherwise a concise error that names only the path."""
    value = data
    for key in path:
        value = value.get(key) if isinstance(value, dict) else None
    if not isinstance(value, kind) or isinstance(value, bool):
        raise SystemExit(f"Malformed response from the mock gateway: bad {'.'.join(path)}")
    return value


def _today() -> date:
    return datetime.now(UTC).date()


def percentile(sorted_ms: list[float], p: int) -> float:
    return sorted_ms[max(0, math.ceil(p / 100 * len(sorted_ms)) - 1)]


def run(client: httpx.Client, admin: dict[str, str], total: int, workers: int) -> dict[str, Any]:
    """`client` must already point at the harness's own gateway; returns the report."""
    first_day = _today()  # the usage window must cover both days if the run crosses UTC midnight
    created = _json(client.post("/admin/keys", headers=admin, json={"name": "loadtest"}))
    key_id = _dig(created, int, "id")
    auth = {"Authorization": f"Bearer {_dig(created, str, 'secret')}"}

    def one(_: int) -> tuple[int, float]:
        start = time.perf_counter()
        try:
            status = client.post("/v1/chat/completions", headers=auth, json=BODY).status_code
        except httpx.HTTPError as exc:
            raise SystemExit(f"Request to the mock gateway failed: {type(exc).__name__}") from None
        return status, (time.perf_counter() - start) * 1000

    begin = time.perf_counter()
    with ThreadPoolExecutor(workers) as pool:
        results = list(pool.map(one, range(total)))
    elapsed = time.perf_counter() - begin
    latencies = sorted(ms for _, ms in results)
    params = {"key_id": key_id, "from": first_day.isoformat(), "to": _today().isoformat()}
    usage = _json(client.get("/admin/usage", headers=admin, params=params))
    totals = _dig(usage, dict, "totals")
    sent = _dig(totals, int, "requests")
    if sent != total or _dig(totals, int, "in_flight") != 0:
        raise SystemExit(f"Ledger mismatch: sent {total}, ledger totals {totals}")
    errors: dict[int, int] = {}
    for status, _ in results:
        if status != 200:
            errors[status] = errors.get(status, 0) + 1
    return {
        "sent": total,
        "errors": errors,
        "requests_per_second": total / elapsed if elapsed else 0.0,
        "latency_ms": {p: percentile(latencies, p) for p in (50, 95, 99)},
        "ledger": totals,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--requests", type=int, default=200)
    parser.add_argument("--concurrency", type=int, default=10)
    args = parser.parse_args(argv)
    if args.requests < 1 or args.concurrency < 1:
        raise SystemExit("--requests and --concurrency must be at least 1.")
    token = secrets.token_hex(16)
    with tempfile.TemporaryDirectory() as tmp, serve(mock_app(Path(tmp) / "load.db", token)) as url:
        with httpx.Client(base_url=url, timeout=30, trust_env=False) as client:
            report = run(client, {"Authorization": f"Bearer {token}"}, args.requests, args.concurrency)
    print(f"sent {report['sent']}  errors {report['errors'] or 0}")
    print(f"{report['requests_per_second']:.1f} req/s")
    for p, ms in report["latency_ms"].items():
        print(f"p{p} {ms:.1f} ms")
    print(f"ledger matches: {report['ledger']}")
    if report["errors"]:
        print("FAILED: some chat requests did not return 200.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
