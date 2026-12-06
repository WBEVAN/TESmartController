"""Mesh uptime and start time when the wall clock is stepped after startup.

Boards without a real-time clock (Luckfox) start ``tesmartctl`` while the wall
clock still holds a stale boot value, then NTP steps it forward. Uptime must
come from the monotonic clock, the advertised start time must follow the
corrected wall clock, and elections must not treat the rebooted board as the
oldest node.
"""

from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from tesmart import config
from tesmart.mesh import MeshController, elect_proxy
from tesmart.process_clock import ProcessClock

SWITCH_ID = "tcp:10.0.0.8:5000"
STALE_BOOT = datetime(2023, 9, 19, 16, 57, 26, tzinfo=timezone.utc).timestamp()
REAL_NOW = datetime(2026, 12, 6, 21, 57, 26, tzinfo=timezone.utc).timestamp()


class _Clocks:
    """Monotonic and wall clocks the test can advance and step independently."""

    def __init__(self, *, wall: float) -> None:
        self.mono = 500.0
        self.wall = wall

    def monotonic(self) -> float:
        return self.mono

    def time(self) -> float:
        return self.wall

    def advance(self, seconds: float) -> None:
        self.mono += seconds
        self.wall += seconds

    def process_clock(self, **kwargs) -> ProcessClock:
        return ProcessClock(monotonic=self.monotonic, wall=self.time, **kwargs)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in list(os.environ):
        if key.startswith("TESMART_"):
            monkeypatch.delenv(key, raising=False)


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "env"
    monkeypatch.setenv("TESMART_ENV_FILE", str(path))
    config.write_env_file(path, {"TESMART_HOST": "10.0.0.8", "TESMART_PORT": "5000"})
    return path


def test_uptime_ignores_a_wall_clock_step() -> None:
    clocks = _Clocks(wall=STALE_BOOT)
    clock = clocks.process_clock()
    clocks.advance(10)
    clocks.wall = REAL_NOW
    clocks.advance(5)
    assert clock.uptime_sec() == 15
    assert clock.started_at_ms() == int((REAL_NOW + 5 - 15) * 1000)


def test_a_reported_uptime_keeps_ageing() -> None:
    clocks = _Clocks(wall=REAL_NOW)
    reported = clocks.process_clock(already_up_sec=3600)
    clocks.advance(60)
    assert reported.uptime_sec() == 3660
    assert reported.started_at_ms() == int((REAL_NOW - 3600) * 1000)


def test_snapshot_corrects_after_ntp(env: Path) -> None:
    clocks = _Clocks(wall=STALE_BOOT)
    controller = MeshController(
        env_file=str(env),
        switch_id=SWITCH_ID,
        clock=clocks.process_clock(),
        browse_fn=lambda: [],
    )
    clocks.advance(3)
    clocks.wall = REAL_NOW
    clocks.advance(2)
    snap = controller.snapshot()
    assert snap["uptime"] == 5
    assert snap["started_at"] == int((REAL_NOW + 2 - 5) * 1000)


def test_join_sends_uptime(env: Path) -> None:
    sent: list[dict] = []

    def fake_http(base: str, path: str, *, method: str = "GET", body: dict | None = None) -> dict:
        if path == "/mesh/join":
            sent.append(dict(body or {}))
            return {"accepted": True, "mesh_mdns_name": "Office-mesh", "generation": 2}
        if path == "/api/config":
            return {"bundle": {"version": 1, "env": {}, "kit": None, "messages": []}}
        raise AssertionError(path)

    clocks = _Clocks(wall=STALE_BOOT)
    client = MeshController(
        env_file=str(env),
        switch_id=SWITCH_ID,
        clock=clocks.process_clock(),
        browse_fn=lambda: [],
        request_json=fake_http,
    )
    client.set_identity(mdns_name="Board", base_url="http://10.0.0.2:7272")
    clocks.advance(7)
    client._join("http://10.0.0.1:7272")
    assert sent[0]["uptime"] == 7


def test_proxy_roster_uses_reported_uptime_over_stale_start(env: Path) -> None:
    proxy = MeshController(env_file=str(env), switch_id=SWITCH_ID, browse_fn=lambda: [])
    proxy.set_identity(mdns_name="Proxy", base_url="http://10.0.0.1:7272")
    proxy._become_proxy(reason="test")
    proxy.handle_join(
        {
            "switch_id": SWITCH_ID,
            "node_id": "board",
            "mdns_name": "Board",
            "base_url": "http://10.0.0.2:7272",
            "started_at": int(STALE_BOOT * 1000),
            "uptime": 30,
        }
    )
    board = next(p for p in proxy.snapshot()["peers"] if p.get("node_id") == "board")
    assert board["uptime"] >= 30
    # Started roughly 30 s ago on the proxy's clock, not in 2023.
    assert board["started_at"] > int(STALE_BOOT * 1000) + 365 * 86_400_000
    proxy.handle_leave({"node_id": "board"})
    assert "board" not in proxy._client_clocks


def test_proxy_roster_keeps_start_from_clients_without_uptime(env: Path) -> None:
    proxy = MeshController(env_file=str(env), switch_id=SWITCH_ID, browse_fn=lambda: [])
    proxy.set_identity(mdns_name="Proxy", base_url="http://10.0.0.1:7272")
    proxy._become_proxy(reason="test")
    proxy.handle_join(
        {
            "switch_id": SWITCH_ID,
            "node_id": "old",
            "base_url": "http://10.0.0.3:7272",
            "started_at": 2000,
        }
    )
    old = next(p for p in proxy.snapshot()["peers"] if p.get("node_id") == "old")
    assert old["started_at"] == 2000


def test_rebooted_board_does_not_win_orphan_election() -> None:
    now = REAL_NOW * 1000
    peers = [
        {
            "mdns_name": "LongLived",
            "url": "http://10.0.0.1:7272",
            "started_at": int(now - 3600_000),
            "uptime": 3600,
            "role": "client",
        }
    ]
    kwargs = dict(
        self_started=int(STALE_BOOT * 1000),
        self_name="Rebooted",
        self_url="http://10.0.0.2:7272",
    )
    assert elect_proxy(peers, **kwargs).get("self") is True
    winner = elect_proxy(peers, **kwargs, self_uptime=5)
    assert winner["mdns_name"] == "LongLived"


def test_refreshed_txt_carries_monotonic_uptime(env: Path) -> None:
    from tesmart.web import _refresh_mesh_advertise

    clocks = _Clocks(wall=STALE_BOOT)
    controller = MeshController(
        env_file=str(env),
        switch_id=SWITCH_ID,
        clock=clocks.process_clock(),
        browse_fn=lambda: [],
    )
    controller.set_identity(mdns_name="Board", base_url="http://10.0.0.2:7272")
    published: list[dict] = []
    advertisement = SimpleNamespace(update_properties=published.append)
    server = SimpleNamespace(switch=SimpleNamespace(input_count=8, simulated=True))
    clocks.advance(4)
    clocks.wall = REAL_NOW
    clocks.advance(1)
    _refresh_mesh_advertise(advertisement, controller, True, server, claim_alias=False)
    props = published[-1]
    assert props["uptime"] == "5"
    assert props["started"] == str(int((REAL_NOW + 1 - 5) * 1000))
