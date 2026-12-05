"""Idle LAN recovery: CallbackHub probes without user command traffic."""

from __future__ import annotations

import threading
import time

import pytest

from tesmart import callbacks as callbacks_mod
from tesmart.callbacks import CallbackHub
from tesmart.events import EventHub
from tesmart.switch import SwitchError, TesmartSwitch
from tesmart.transport import TcpTransport, TransportError
from tests.support.kvm_emulator import KvmEmulator


@pytest.fixture
def short_backoffs(monkeypatch):
    monkeypatch.setattr(callbacks_mod, "LINK_PROBE_BACKOFFS", (0.05, 0.1, 0.2))


@pytest.fixture
def emulator():
    emu = KvmEmulator().start()
    try:
        yield emu
    finally:
        emu.stop()


def _open_switch(emu: KvmEmulator) -> TesmartSwitch:
    before = emu.accepts
    transport = TcpTransport(emu.host, emu.listen_port, connect_timeout=0.4)
    switch = TesmartSwitch(
        transport,
        input_count=8,
        reply_timeout=0.4,
        command_interval=0.0,
    )
    emu.wait_accepts(before + 1)
    return switch


def _wait_until(predicate, *, timeout: float = 3.0, label: str = "condition") -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.02)
    raise AssertionError(f"timed out waiting for {label}")


def _start_hub(switch: TesmartSwitch) -> tuple[CallbackHub, EventHub, threading.Lock]:
    events = EventHub()
    lock = threading.Lock()
    hub = CallbackHub(switch, lock, None, events=events, outbound_http=False)
    hub.start()
    return hub, events, lock


def test_idle_recover_after_dead_session(emulator: KvmEmulator, short_backoffs):
    switch = _open_switch(emulator)
    hub, events, lock = _start_hub(switch)
    sub = events.subscribe()
    try:
        with lock:
            assert switch.get_active_input(retries=0) == 3
        accepts_before = emulator.accepts

        emulator.kill_clients()
        time.sleep(0.05)

        _wait_until(lambda: hub._link_down, timeout=2.0, label="link_down after kill")

        # No user commands — watcher probe must reconnect.
        _wait_until(lambda: not hub._link_down, timeout=3.0, label="link restored while idle")
        emulator.wait_accepts(accepts_before + 1, timeout=2.0)

        online = []
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline:
            try:
                item = sub.get(timeout=0.05)
            except Exception:
                continue
            if item and item.get("event") == "online":
                online.append(item)
                break
        assert online, "expected online event from link-probe"
        assert online[0].get("source") == "link-probe"
        assert switch._transport.connected
    finally:
        events.unsubscribe(sub)
        hub.stop()
        switch.close()


def test_idle_offline_stays_down(emulator: KvmEmulator, short_backoffs):
    switch = _open_switch(emulator)
    hub, _events, lock = _start_hub(switch)
    try:
        with lock:
            assert switch.get_active_input(retries=0) == 3
        accepts_before = emulator.accepts

        emulator.go_offline()
        _wait_until(lambda: hub._link_down, timeout=2.0, label="link_down after offline")

        # Several probe attempts should fail without a new accept.
        time.sleep(0.6)
        assert hub._link_down
        assert emulator.accepts == accepts_before
        assert not emulator.online
    finally:
        hub.stop()
        switch.close()


def test_idle_offline_then_online_recovers(emulator: KvmEmulator, short_backoffs):
    switch = _open_switch(emulator)
    hub, events, lock = _start_hub(switch)
    sub = events.subscribe()
    try:
        with lock:
            assert switch.get_active_input(retries=0) == 3
        accepts_before = emulator.accepts

        emulator.go_offline()
        _wait_until(lambda: hub._link_down, timeout=2.0, label="link_down")

        emulator.go_online()
        # Still no user commands.
        _wait_until(lambda: not hub._link_down, timeout=3.0, label="idle recover after go_online")
        emulator.wait_accepts(accepts_before + 1, timeout=2.0)
        assert switch._transport.connected

        got_online = False
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline:
            try:
                item = sub.get(timeout=0.05)
            except Exception:
                continue
            if item and item.get("event") == "online" and item.get("source") == "link-probe":
                got_online = True
                break
        assert got_online
    finally:
        events.unsubscribe(sub)
        hub.stop()
        switch.close()


def _drain_online(sub, *, timeout: float = 1.0) -> list[dict]:
    found: list[dict] = []
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            item = sub.get(timeout=0.05)
        except Exception:
            continue
        if item and item.get("event") == "online":
            found.append(item)
    return found


def test_command_bombard_clears_link_down_fast(emulator: KvmEmulator, monkeypatch):
    """Successful commands while link_down clear hub state without waiting for the probe."""
    # Keep the idle probe from winning the race during this test.
    monkeypatch.setattr(callbacks_mod, "LINK_PROBE_BACKOFFS", (30.0, 30.0, 30.0))
    switch = _open_switch(emulator)
    hub, events, lock = _start_hub(switch)
    sub = events.subscribe()
    stop = threading.Event()
    ok = {"n": 0}

    def worker() -> None:
        n = 0
        while not stop.is_set():
            n += 1
            target = (n % 8) + 1
            if not lock.acquire(timeout=0.5):
                continue
            try:
                reported = switch.set_input(target, verify=True)
                # Mirror HTTP listener: successful set notifies the hub.
                hub.note_active(reported, source="command")
                ok["n"] += 1
            except (TransportError, SwitchError):
                pass
            finally:
                lock.release()

    threads = [threading.Thread(target=worker, daemon=True) for _ in range(3)]
    for t in threads:
        t.start()
    try:
        _wait_until(lambda: ok["n"] >= 5, timeout=2.0, label="bombard warm-up")
        _drain_online(sub, timeout=0.2)

        emulator.kill_clients()
        # Under load, link_down may be set and cleared in the same blink — wait for
        # command-path online (probe backoff is 30s so it cannot win this race).
        command_online = None
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            try:
                item = sub.get(timeout=0.05)
            except Exception:
                continue
            if item and item.get("event") == "online" and item.get("source") == "command":
                command_online = item
                break
        assert command_online is not None, "expected online from successful command traffic"
        assert not hub._link_down
        assert switch._transport.connected
    finally:
        stop.set()
        for t in threads:
            t.join(timeout=2.0)
        events.unsubscribe(sub)
        hub.stop()
        switch.close()


def test_probe_recovers_after_bombard_stops(emulator: KvmEmulator, short_backoffs):
    """Bombard → drop → keep failing → stop traffic → idle probe restores when switch returns."""
    switch = _open_switch(emulator)
    hub, events, lock = _start_hub(switch)
    sub = events.subscribe()
    stop = threading.Event()
    fails = {"n": 0}

    def worker() -> None:
        n = 0
        while not stop.is_set():
            n += 1
            target = (n % 8) + 1
            if not lock.acquire(timeout=0.5):
                continue
            try:
                reported = switch.set_input(target, verify=True)
                hub.note_active(reported, source="command")
            except (TransportError, SwitchError):
                fails["n"] += 1
            finally:
                lock.release()

    threads = [threading.Thread(target=worker, daemon=True) for _ in range(3)]
    for t in threads:
        t.start()
    try:
        time.sleep(0.3)
        _drain_online(sub, timeout=0.2)

        emulator.go_offline()
        _wait_until(lambda: hub._link_down, timeout=2.0, label="link_down")
        _wait_until(lambda: fails["n"] >= 3, timeout=2.0, label="bombard failures while down")

        stop.set()
        for t in threads:
            t.join(timeout=2.0)

        # Idle: no more commands. Bring the switch back — probe must recover.
        assert hub._link_down
        emulator.go_online()
        _wait_until(lambda: not hub._link_down, timeout=3.0, label="idle probe after bombard stopped")
        assert switch._transport.connected

        online = _drain_online(sub, timeout=1.0)
        assert any(item.get("source") == "link-probe" for item in online), online
    finally:
        stop.set()
        for t in threads:
            t.join(timeout=1.0)
        events.unsubscribe(sub)
        hub.stop()
        switch.close()
