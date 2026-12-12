import json
from pathlib import Path

from fastapi.testclient import TestClient
from test_breaker import Clock

from app.chat.breaker import COOLDOWN, THRESHOLD, Breaker, breaker_for
from app.chat.catalog import load_catalog
from app.config import Settings
from app.main import create_app

PATH = "/admin/health/deployments"
ADMIN = {"Authorization": "Bearer admin-test-token"}


def test_status_is_read_only_around_the_cooldown() -> None:
    clock = Clock()
    breaker = Breaker(threshold=2, cooldown=10, clock=clock)
    assert breaker.status("d") == ("closed", 0, None)
    breaker.failure("d")
    assert breaker.status("d") == ("closed", 1, None)
    breaker.failure("d")
    clock.now = 4
    for _ in range(3):
        assert breaker.status("d") == ("open", 2, 6)
    clock.now = 10
    for _ in range(3):  # looking never consumes the probe
        assert breaker.status("d") == ("probe_due", 2, None)
    assert breaker.allow("d")  # the one probe is still available
    assert not breaker.allow("d")


def test_requires_the_admin_token(client: TestClient, add_key) -> None:  # type: ignore[no-untyped-def]
    assert client.get(PATH).status_code == 401
    assert client.get(PATH, headers={"Authorization": f"Bearer {add_key()}"}).status_code == 401
    assert client.get(PATH, headers=ADMIN).status_code == 200


def test_lists_every_deployment_with_state(db: Path) -> None:
    app = create_app(Settings("upstream-secret-key", "admin-test-token", db))
    with TestClient(app) as client:
        ids = [d.id for m in load_catalog().models for d in m.deployments]
        body = client.get(PATH, headers=ADMIN).json()
        assert [d["deployment_id"] for d in body["deployments"]] == ids
        assert {d["state"] for d in body["deployments"]} == {"closed"}
        assert "per worker" in body["note"] and "memory" in body["note"]
        breaker = breaker_for(app.state.engine)
        for _ in range(THRESHOLD):
            breaker.failure(ids[0])
        first = client.get(PATH, headers=ADMIN).json()["deployments"][0]
        assert first["state"] == "open" and first["consecutive_failures"] == THRESHOLD
        assert 0 < first["probe_in_seconds"] <= COOLDOWN
        assert first["provider"] == "kodikrouter"
        text = json.dumps(client.get(PATH, headers=ADMIN).json())
        assert "upstream-secret-key" not in text and "admin-test-token" not in text
