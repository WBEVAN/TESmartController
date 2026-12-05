"""TCP session death: reconnect when the peer is up, fail fast when it is off.

Uses the basic KVM emulator in ``tests.support.kvm_emulator``.
"""

from __future__ import annotations

import time

import pytest

from tesmart.switch import SwitchError, TesmartSwitch
from tesmart.transport import TcpTransport, TransportError
from tests.support.kvm_emulator import KvmEmulator


@pytest.fixture
def emulator():
    emu = KvmEmulator().start()
    try:
        yield emu
    finally:
        emu.stop()


def _open_switch(emu: KvmEmulator, *, expect_accept: int | None = None) -> TesmartSwitch:
    before = emu.accepts
    transport = TcpTransport(emu.host, emu.listen_port, connect_timeout=0.5)
    switch = TesmartSwitch(
        transport,
        input_count=8,
        reply_timeout=0.5,
        command_interval=0.0,
    )
    emu.wait_accepts(expect_accept if expect_accept is not None else before + 1)
    return switch


def test_a_healthy_baseline(emulator: KvmEmulator):
    switch = _open_switch(emulator)
    try:
        assert emulator.accepts == 1
        assert switch.get_active_input(retries=0) == 3
        assert switch.set_input(5, verify=True) == 5
        assert switch.get_active_input(retries=0) == 5
        assert emulator.accepts == 1
    finally:
        switch.close()


def test_b_dead_session_recovers_while_switch_up(emulator: KvmEmulator):
    switch = _open_switch(emulator)
    try:
        assert switch.get_active_input(retries=0) == 3
        assert emulator.accepts == 1

        emulator.kill_clients()
        time.sleep(0.05)

        assert switch.get_active_input(retries=0) == 3
        emulator.wait_accepts(2)
        assert emulator.accepts == 2

        assert switch.set_input(4, verify=True) == 4
        assert emulator.accepts == 2
    finally:
        switch.close()


def test_c_dead_session_recovers_repeatedly(emulator: KvmEmulator):
    switch = _open_switch(emulator)
    try:
        assert switch.get_active_input(retries=0) == 3

        emulator.kill_clients()
        time.sleep(0.05)
        assert switch.get_active_input(retries=0) == 3
        emulator.wait_accepts(2)

        emulator.kill_clients()
        time.sleep(0.05)
        assert switch.set_input(6, verify=True) == 6
        emulator.wait_accepts(3)
        assert emulator.accepts == 3
        assert switch.get_active_input(retries=0) == 6
        assert emulator.accepts == 3
    finally:
        switch.close()


def test_d_switch_down_fails_fast_without_reconnect(emulator: KvmEmulator):
    switch = _open_switch(emulator)
    try:
        assert switch.get_active_input(retries=0) == 3
        accepts_before = emulator.accepts

        emulator.go_offline()
        time.sleep(0.05)
        assert not emulator.online

        with pytest.raises((TransportError, SwitchError)):
            switch.get_active_input(retries=0)

        with pytest.raises(TransportError):
            switch.set_input(2, verify=True)

        time.sleep(0.1)
        assert emulator.accepts == accepts_before
        assert not emulator.online
    finally:
        switch.close()


def test_e_switch_down_then_up_recovers_same_transport(emulator: KvmEmulator):
    switch = _open_switch(emulator)
    try:
        assert switch.get_active_input(retries=0) == 3
        accepts_after_first = emulator.accepts

        emulator.go_offline()
        time.sleep(0.05)
        with pytest.raises((TransportError, SwitchError)):
            switch.get_active_input(retries=0)

        emulator.go_online()
        assert emulator.online
        assert emulator.listen_port  # same bound port retained

        assert switch.get_active_input(retries=1) == 3
        emulator.wait_accepts(accepts_after_first + 1)
        assert switch.set_input(7, verify=True) == 7
    finally:
        switch.close()
