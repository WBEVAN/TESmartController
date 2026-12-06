"""Every accepted network change leaves a confirmation log.

The log says what the switch held, what it was told to hold, who accepted, and
what it reported afterwards. It is written before the switch is touched, and a
change that cannot be logged is refused.
"""

from __future__ import annotations

import json
import os
import stat
import threading
from datetime import datetime
from pathlib import Path

import pytest

from tesmart import cli, notices
from tesmart.netlog import (
    LOG_FILE_NAME,
    Acceptance,
    ConfirmedNetworkWriter,
    NetworkChangeLog,
    NetworkLogError,
)
from tesmart.panel import PanelError, _action_network_set
from tesmart.simulate import SimulatedSwitch
from tesmart.switch import NetworkConfig, NetworkWriteResult, SwitchError

CURRENT = {"ip": "192.168.1.10", "port": "5000", "gateway": "192.168.1.1", "mask": "255.255.255.0"}


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in list(os.environ):
        if key.startswith("TESMART_"):
            monkeypatch.delenv(key, raising=False)


@pytest.fixture
def env_file(tmp_path: Path) -> Path:
    path = tmp_path / "env"
    path.write_text("TESMART_HOST=192.168.1.10\n", encoding="utf-8")
    return path


def _entries(env_file: Path) -> list[dict]:
    log = env_file.parent / LOG_FILE_NAME
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]


def _block_the_log(env_file: Path) -> None:
    """Make the log file impossible to open for writing."""
    (env_file.parent / LOG_FILE_NAME).mkdir()


class FakeSwitch:
    endpoint = "tcp://192.168.1.10:5000"
    simulated = False

    def __init__(self, *, verified: bool = True, fail: Exception | None = None, on_write=None) -> None:
        self.verified = verified
        self.fail = fail
        self.on_write = on_write
        self.writes: list[dict[str, str]] = []
        self.reads_fail = False

    def get_network_config(self) -> NetworkConfig:
        if self.reads_fail:
            raise SwitchError("no reply")
        return NetworkConfig(**CURRENT)

    def write_network_config(self, **values: str) -> NetworkWriteResult:
        self.writes.append(dict(values))
        if self.on_write:
            self.on_write()
        if self.fail:
            raise self.fail
        stored = {**CURRENT, **(values if self.verified else {k: "9.9.9.9" for k in values})}
        return NetworkWriteResult(
            requested=dict(values),
            acknowledged={key: True for key in values},
            stored=stored,
            verified={key: self.verified for key in values},
        )


# ------------------------------------------------------------------ the log itself


def test_the_log_sits_next_to_the_env_file(env_file):
    assert NetworkChangeLog(str(env_file)).path == env_file.parent / LOG_FILE_NAME


def test_the_acceptance_entry_records_current_requested_and_new_settings(env_file):
    log = NetworkChangeLog(str(env_file))
    change_id = log.record_acceptance(
        acceptance=Acceptance.from_cli(),
        endpoint="tcp://192.168.1.10:5000",
        simulated=False,
        current=CURRENT,
        requested={"ip": "192.168.1.50"},
    )
    (entry,) = _entries(env_file)
    assert entry["event"] == "accepted"
    assert entry["change_id"] == change_id
    assert entry["current"] == CURRENT
    assert entry["requested"] == {"ip": "192.168.1.50"}
    # Settings not being changed carry over, so "new" is the full resulting state.
    assert entry["new"] == {**CURRENT, "ip": "192.168.1.50"}
    assert entry["switch"] == "tcp://192.168.1.10:5000"
    assert entry["simulated"] is False
    assert entry["source"] == "cli"
    assert entry["acknowledged"] == ["--yes"]
    assert entry["notice"] == notices.network_risk_text()
    assert datetime.fromisoformat(entry["time"]).tzinfo is not None
    for key in ("user", "machine", "tesmartctl"):
        assert key in entry


def test_a_switch_that_reports_nothing_is_logged_as_null(env_file):
    log = NetworkChangeLog(str(env_file))
    log.record_acceptance(
        acceptance=Acceptance.from_cli(),
        endpoint=None,
        simulated=False,
        current={"ip": "192.168.1.10"},
        requested={"port": "5001"},
    )
    (entry,) = _entries(env_file)
    assert entry["current"] == {"ip": "192.168.1.10", "port": None, "gateway": None, "mask": None}
    assert entry["new"]["port"] == "5001"


def test_entries_are_appended_one_json_object_per_line(env_file):
    log = NetworkChangeLog(str(env_file))
    for ip in ("10.0.0.1", "10.0.0.2"):
        log.record_acceptance(
            acceptance=Acceptance.from_cli(), endpoint=None, simulated=False,
            current=CURRENT, requested={"ip": ip},
        )
    assert [entry["requested"]["ip"] for entry in _entries(env_file)] == ["10.0.0.1", "10.0.0.2"]


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")
def test_the_log_is_private_to_its_owner(env_file):
    log = NetworkChangeLog(str(env_file))
    log.record_acceptance(
        acceptance=Acceptance.from_cli(), endpoint=None, simulated=False, current=CURRENT, requested={"ip": "10.0.0.1"}
    )
    assert stat.S_IMODE(log.path.stat().st_mode) == 0o600


def test_a_missing_config_directory_is_created(tmp_path):
    env = tmp_path / "nested" / "dir" / "env"
    log = NetworkChangeLog(str(env))
    log.record_acceptance(
        acceptance=Acceptance.from_cli(), endpoint=None, simulated=False, current=CURRENT, requested={"ip": "10.0.0.1"}
    )
    assert log.path.exists()


def test_a_panel_acceptance_records_both_acknowledgements_and_the_client(env_file):
    log = NetworkChangeLog(str(env_file))
    log.record_acceptance(
        acceptance=Acceptance.from_panel("10.0.0.7"), endpoint=None, simulated=False,
        current=CURRENT, requested={"ip": "10.0.0.1"},
    )
    (entry,) = _entries(env_file)
    assert entry["source"] == "panel"
    assert entry["acknowledged"] == ["confirm", "accept_risk"]
    assert entry["client"] == "10.0.0.7"


# --------------------------------------------------------------- the writer's order


def test_the_acceptance_is_on_disk_before_the_switch_is_written(env_file):
    seen_at_write: list[list[str]] = []
    switch = FakeSwitch(on_write=lambda: seen_at_write.append([e["event"] for e in _entries(env_file)]))
    ConfirmedNetworkWriter(NetworkChangeLog(str(env_file))).write(
        switch, {"ip": "192.168.1.50"}, Acceptance.from_cli()
    )
    assert seen_at_write == [["accepted"]]
    assert [entry["event"] for entry in _entries(env_file)] == ["accepted", "result"]


def test_the_result_entry_is_linked_to_the_acceptance_and_records_the_read_back(env_file):
    confirmed = ConfirmedNetworkWriter(NetworkChangeLog(str(env_file))).write(
        FakeSwitch(), {"ip": "192.168.1.50", "mask": "255.255.0.0"}, Acceptance.from_cli()
    )
    accepted, result = _entries(env_file)
    assert result["change_id"] == accepted["change_id"] == confirmed.change_id
    assert result["outcome"] == "confirmed"
    assert result["stored"]["ip"] == "192.168.1.50"
    assert result["verified"] == {"ip": True, "mask": True}
    assert result["acknowledged"] == {"ip": True, "mask": True}
    assert result["error"] is None
    assert confirmed.warnings == []
    assert confirmed.log_file == str(env_file.parent / LOG_FILE_NAME)


def test_a_mismatch_is_logged_as_a_mismatch(env_file):
    confirmed = ConfirmedNetworkWriter(NetworkChangeLog(str(env_file))).write(
        FakeSwitch(verified=False), {"ip": "192.168.1.50"}, Acceptance.from_cli()
    )
    _accepted, result = _entries(env_file)
    assert result["outcome"] == "mismatch"
    assert result["verified"] == {"ip": False}
    assert result["stored"]["ip"] == "9.9.9.9"
    assert confirmed.result.all_verified is False


def test_when_the_current_settings_cannot_be_read_nothing_is_written_or_logged(env_file):
    switch = FakeSwitch()
    switch.reads_fail = True
    with pytest.raises(SwitchError):
        ConfirmedNetworkWriter(NetworkChangeLog(str(env_file))).write(
            switch, {"ip": "192.168.1.50"}, Acceptance.from_cli()
        )
    assert switch.writes == []
    assert _entries(env_file) == []


def test_a_change_that_cannot_be_logged_is_refused_before_the_switch_is_touched(env_file):
    _block_the_log(env_file)
    switch = FakeSwitch()
    with pytest.raises(NetworkLogError):
        ConfirmedNetworkWriter(NetworkChangeLog(str(env_file))).write(
            switch, {"ip": "192.168.1.50"}, Acceptance.from_cli()
        )
    assert switch.writes == []


def test_a_failed_write_is_logged_with_what_the_switch_now_holds(env_file):
    switch = FakeSwitch(fail=SwitchError("timed out waiting for OK"))
    with pytest.raises(SwitchError, match="timed out"):
        ConfirmedNetworkWriter(NetworkChangeLog(str(env_file))).write(
            switch, {"ip": "192.168.1.50"}, Acceptance.from_cli()
        )
    accepted, result = _entries(env_file)
    assert accepted["event"] == "accepted"
    assert result["outcome"] == "failed"
    assert "timed out" in result["error"]
    assert result["stored"] == CURRENT
    assert result["change_id"] == accepted["change_id"]


def test_losing_the_result_entry_is_reported_but_does_not_hide_the_write(env_file, monkeypatch):
    def refuse(self, *_a, **_k):
        raise NetworkLogError("disk full")

    monkeypatch.setattr(NetworkChangeLog, "record_outcome", refuse)
    confirmed = ConfirmedNetworkWriter(NetworkChangeLog(str(env_file))).write(
        FakeSwitch(), {"ip": "192.168.1.50"}, Acceptance.from_cli()
    )
    assert confirmed.result.all_verified is True
    assert len(confirmed.warnings) == 1
    assert "disk full" in confirmed.warnings[0]
    assert [entry["event"] for entry in _entries(env_file)] == ["accepted"]


# ------------------------------------------------------------------------ net set


def _net(env_file: Path, switch, *argv: str, json_output: bool = False) -> int:
    prefix = ["--env-file", str(env_file)] + (["--json"] if json_output else [])
    args = cli.build_parser().parse_args([*prefix, "net", "set", *argv])
    return cli.cmd_net(switch, args)


def test_net_set_without_yes_writes_nothing_and_logs_nothing(env_file, capsys):
    switch = SimulatedSwitch(input_count=8)
    before = switch.get_network_config().to_dict()
    assert _net(env_file, switch, "--ip", "192.168.1.50") == 2
    assert switch.get_network_config().to_dict() == before
    assert _entries(env_file) == []
    assert "WARNING (1 of 2)" in capsys.readouterr().err


def test_net_set_with_yes_logs_the_current_and_new_settings(env_file, capsys):
    switch = SimulatedSwitch(input_count=8)
    before = switch.get_network_config().to_dict()
    assert _net(env_file, switch, "--ip", "192.168.1.50", "--gateway", "192.168.1.1", "--yes") == 0
    accepted, result = _entries(env_file)
    assert accepted["source"] == "cli"
    assert accepted["acknowledged"] == ["--yes"]
    assert accepted["simulated"] is True
    assert accepted["current"] == before
    assert accepted["requested"] == {"ip": "192.168.1.50", "gateway": "192.168.1.1"}
    assert accepted["new"] == {**before, "ip": "192.168.1.50", "gateway": "192.168.1.1"}
    assert result["outcome"] == "confirmed"
    assert switch.get_network_config().ip == "192.168.1.50"
    out = capsys.readouterr()
    assert "Confirmation log:" in out.out
    assert str(env_file.parent / LOG_FILE_NAME) in out.out
    assert accepted["change_id"] in out.out


def test_net_set_logs_only_what_is_being_changed_but_records_the_whole_new_state(env_file):
    switch = SimulatedSwitch(input_count=8)
    before = switch.get_network_config().to_dict()
    assert _net(env_file, switch, "--tcp-port", "5001", "--yes") == 0
    accepted, _result = _entries(env_file)
    assert accepted["requested"] == {"port": "5001"}
    assert accepted["new"] == {**before, "port": "5001"}


def test_net_set_json_output_points_at_the_log(env_file, capsys):
    switch = SimulatedSwitch(input_count=8)
    assert _net(env_file, switch, "--ip", "192.168.1.50", "--yes", json_output=True) == 0
    payload = json.loads(capsys.readouterr().out)
    accepted, _result = _entries(env_file)
    assert payload["confirmation_log"] == {
        "change_id": accepted["change_id"],
        "file": str(env_file.parent / LOG_FILE_NAME),
    }
    assert payload["all_verified"] is True


def test_net_set_refuses_when_the_log_cannot_be_written(env_file, capsys):
    _block_the_log(env_file)
    switch = SimulatedSwitch(input_count=8)
    before = switch.get_network_config().to_dict()
    assert _net(env_file, switch, "--ip", "192.168.1.50", "--yes") == 1
    assert switch.get_network_config().to_dict() == before
    err = capsys.readouterr().err
    assert "confirmation log" in err
    assert "Nothing was written to the switch" in err


def test_two_changes_make_two_linked_pairs(env_file):
    switch = SimulatedSwitch(input_count=8)
    _net(env_file, switch, "--ip", "192.168.1.50", "--yes")
    _net(env_file, switch, "--ip", "192.168.1.60", "--yes")
    entries = _entries(env_file)
    assert [entry["event"] for entry in entries] == ["accepted", "result", "accepted", "result"]
    assert entries[0]["change_id"] != entries[2]["change_id"]
    # The second change starts from what the first one stored.
    assert entries[2]["current"]["ip"] == "192.168.1.50"
    assert entries[2]["new"]["ip"] == "192.168.1.60"


# ------------------------------------------------------------------------- panel


class _Server:
    def __init__(self, switch, env_file: Path) -> None:
        self.switch = switch
        self.lock = threading.Lock()
        self.env_file = str(env_file)


class _Handler:
    def __init__(self, switch, env_file: Path, client: str = "10.0.0.7") -> None:
        self.server = _Server(switch, env_file)
        self.client_address = (client, 51234)


def test_the_panel_logs_the_acceptance_with_the_client_address(env_file):
    switch = SimulatedSwitch(input_count=8)
    before = switch.get_network_config().to_dict()
    payload = _action_network_set(
        _Handler(switch, env_file),
        {"ip": "192.168.1.50", "confirm": True, "accept_risk": True},
    )
    accepted, result = _entries(env_file)
    assert accepted["source"] == "panel"
    assert accepted["acknowledged"] == ["confirm", "accept_risk"]
    assert accepted["client"] == "10.0.0.7"
    assert accepted["current"] == before
    assert accepted["new"] == {**before, "ip": "192.168.1.50"}
    assert result["outcome"] == "confirmed"
    assert payload["all_verified"] is True
    assert payload["confirmation_log"] == {
        "change_id": accepted["change_id"],
        "file": str(env_file.parent / LOG_FILE_NAME),
    }
    assert "log_warnings" not in payload


@pytest.mark.parametrize("missing", ["confirm", "accept_risk"])
def test_the_panel_logs_nothing_until_both_acknowledgements_are_given(env_file, missing):
    switch = SimulatedSwitch(input_count=8)
    before = switch.get_network_config().to_dict()
    body = {"ip": "192.168.1.50", "confirm": True, "accept_risk": True}
    body[missing] = False
    with pytest.raises(PanelError):
        _action_network_set(_Handler(switch, env_file), body)
    assert _entries(env_file) == []
    assert switch.get_network_config().to_dict() == before


def test_the_panel_refuses_when_the_log_cannot_be_written(env_file):
    _block_the_log(env_file)
    switch = SimulatedSwitch(input_count=8)
    before = switch.get_network_config().to_dict()
    with pytest.raises(PanelError, match="Nothing was written to the switch"):
        _action_network_set(
            _Handler(switch, env_file),
            {"ip": "192.168.1.50", "confirm": True, "accept_risk": True},
        )
    assert switch.get_network_config().to_dict() == before
