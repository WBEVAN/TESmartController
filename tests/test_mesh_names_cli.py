"""The commands pass the mesh instance / group names through correctly.

``cmd_listen`` and ``cmd_quickstart`` are driven with ``serve_http`` replaced by
a recorder, so these tests check exactly what a listener would be told: its own
instance name, the group name (or ``None`` for the auto ``-mesh`` name), and
whether mesh is on. Client commands (``--via auto``, ``kit``, ``discover``) are
checked for the one name they follow.
"""

from __future__ import annotations

import os
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from tesmart import cli
from tesmart.mesh import mesh_enabled, write_mesh_enabled


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in list(os.environ):
        if key.startswith("TESMART_"):
            monkeypatch.delenv(key, raising=False)


@pytest.fixture
def env_file(tmp_path: Path) -> Path:
    path = tmp_path / "env"
    path.write_text(
        "TESMART_HOST=10.0.0.8\n"
        "TESMART_PORT=5000\n"
        "TESMART_HTTP=0.0.0.0:7272\n"
        "TESMART_HTTP_MDNS=1\n"
        "TESMART_MDNS_NAME=SavedName\n",
        encoding="utf-8",
    )
    return path


@pytest.fixture
def served(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    """Record each ``serve_http`` call instead of starting a server."""
    calls: list[dict] = []

    def fake(switch, host, port, env_file, **kwargs):  # noqa: ANN001
        calls.append({"switch": switch, "host": host, "port": port, "env_file": env_file, **kwargs})
        return 0

    monkeypatch.setattr(cli, "serve_http", fake)
    return calls


def _listen(env_file: Path, *argv: str) -> int:
    args = cli.build_parser().parse_args(
        ["--env-file", str(env_file), "listen", "--http", "127.0.0.1:7272", *argv]
    )
    return cli.cmd_listen(None, args)


def _quickstart(env_file: Path, *argv: str, global_flags: tuple[str, ...] = ()) -> int:
    args = cli.build_parser().parse_args(
        ["--env-file", str(env_file), *global_flags, "quickstart", *argv]
    )
    return cli.cmd_quickstart(args)


def _warnings(capsys: pytest.CaptureFixture[str]) -> list[str]:
    return [line for line in capsys.readouterr().err.splitlines() if line.startswith("warning:")]


# --------------------------------------------------------------------------- listen


def test_listen_passes_both_new_names(served, env_file, capsys):
    assert _listen(env_file, "--mesh", "--mesh-instance-name", "OfficeHDMI2", "--mesh-group-name", "OfficeHDMI-mesh") == 0
    (call,) = served
    assert call["mesh"] is True
    assert call["mdns_name"] == "OfficeHDMI2"
    assert call["mesh_mdns_name"] == "OfficeHDMI-mesh"
    assert _warnings(capsys) == []


def test_listen_group_name_is_optional_and_stays_automatic(served, env_file, capsys):
    _listen(env_file, "--mesh", "--mesh-instance-name", "OfficeHDMI1")
    (call,) = served
    assert (call["mdns_name"], call["mesh_mdns_name"]) == ("OfficeHDMI1", None)
    assert _warnings(capsys) == []


def test_listen_group_name_without_instance_name(served, env_file, capsys):
    _listen(env_file, "--mesh", "--mesh-group-name", "OfficeHDMI-mesh")
    (call,) = served
    assert (call["mdns_name"], call["mesh_mdns_name"]) == (None, "OfficeHDMI-mesh")
    assert _warnings(capsys) == []


def test_listen_mesh_with_no_names_is_fully_automatic(served, env_file, capsys):
    _listen(env_file, "--mesh")
    (call,) = served
    assert call["mesh"] is True
    assert (call["mdns_name"], call["mesh_mdns_name"]) == (None, None)
    assert _warnings(capsys) == []


def test_listen_old_flags_still_work_but_warn_to_move(served, env_file, capsys):
    # `listen` takes its own --mdns-name after the command.
    assert _listen(env_file, "--mesh", "--mdns-name", "OfficeHDMI2", "--mesh-mdns-name", "OfficeHDMI-mesh") == 0
    (call,) = served
    assert (call["mdns_name"], call["mesh_mdns_name"]) == ("OfficeHDMI2", "OfficeHDMI-mesh")
    warnings = _warnings(capsys)
    assert any("--mesh-instance-name OfficeHDMI2" in line for line in warnings)
    assert any("--mesh-group-name OfficeHDMI-mesh" in line for line in warnings)


def test_listen_new_flag_matching_old_flag_only_warns(served, env_file, capsys):
    assert _listen(env_file, "--mesh", "--mdns-name", "OfficeHDMI2", "--mesh-instance-name", "OfficeHDMI2") == 0
    (call,) = served
    assert call["mdns_name"] == "OfficeHDMI2"
    assert len(_warnings(capsys)) == 1


def test_listen_new_flag_disagreeing_with_old_flag_refuses_to_start(served, env_file):
    args = cli.build_parser().parse_args(
        ["--env-file", str(env_file), "listen", "--http", "127.0.0.1:7272",
         "--mesh", "--mesh-group-name", "A-mesh", "--mesh-mdns-name", "B-mesh"]
    )
    with pytest.raises(SystemExit) as raised:
        cli.cmd_listen(None, args)
    assert "conflicts" in str(raised.value)
    assert served == []


def test_standalone_listener_keeps_plain_mdns_name_without_a_warning(served, env_file, capsys):
    assert _listen(env_file, "--no-mesh", "--mdns-name", "Office") == 0
    (call,) = served
    assert call["mesh"] is False
    assert call["mdns_name"] == "Office"
    assert call["mesh_mdns_name"] is None
    assert _warnings(capsys) == []


def test_mesh_names_without_mesh_are_ignored_with_a_warning(served, env_file, capsys):
    _listen(env_file, "--no-mesh", "--mesh-instance-name", "OfficeHDMI2", "--mesh-group-name", "OfficeHDMI-mesh")
    (call,) = served
    assert call["mesh"] is False
    assert (call["mdns_name"], call["mesh_mdns_name"]) == (None, None)
    warnings = _warnings(capsys)
    assert len(warnings) == 2
    assert all("--mesh" in line for line in warnings)


def test_no_mesh_clears_a_saved_mesh_setting(served, env_file):
    write_mesh_enabled(True, str(env_file))
    assert mesh_enabled(str(env_file)) is True
    _listen(env_file, "--no-mesh")
    assert mesh_enabled(str(env_file)) is False


# ------------------------------------------------------------------------ quickstart


def test_quickstart_mesh_instance_name_overrides_the_saved_name(served, env_file, capsys):
    _quickstart(env_file, "--simulate", "--mesh", "--mesh-instance-name", "OfficeHDMI2",
                "--mesh-group-name", "OfficeHDMI-mesh")
    (call,) = served
    assert call["mesh"] is True
    assert call["mdns_name"] == "OfficeHDMI2"
    assert call["mesh_mdns_name"] == "OfficeHDMI-mesh"
    assert _warnings(capsys) == []


def test_quickstart_mesh_keeps_the_saved_instance_name_when_none_given(served, env_file):
    _quickstart(env_file, "--simulate", "--mesh", "--mesh-group-name", "OfficeHDMI-mesh")
    (call,) = served
    assert call["mdns_name"] == "SavedName"
    assert call["mesh_mdns_name"] == "OfficeHDMI-mesh"


def test_quickstart_mesh_group_name_stays_automatic_by_default(served, env_file):
    _quickstart(env_file, "--simulate", "--mesh")
    (call,) = served
    assert (call["mdns_name"], call["mesh_mdns_name"]) == ("SavedName", None)


def test_quickstart_mesh_does_not_open_the_switch_itself(served, env_file, monkeypatch):
    """The mesh controller decides who owns the TCP session, not quickstart."""

    def forbidden(*_a, **_k):
        raise AssertionError("mesh quickstart must not open a transport")

    monkeypatch.setattr(cli, "open_transport", forbidden)
    _quickstart(env_file, "--mesh", "--mesh-instance-name", "OfficeHDMI2")
    (call,) = served
    assert call["switch"] is None
    assert callable(call["open_switch"])
    assert call["mdns_name"] == "OfficeHDMI2"


def test_quickstart_old_mesh_flags_still_work_but_warn(served, env_file, capsys):
    _quickstart(env_file, "--simulate", "--mesh", "--mesh-mdns-name", "OfficeHDMI-mesh",
                global_flags=("--mdns-name", "OfficeHDMI2"))
    (call,) = served
    assert (call["mdns_name"], call["mesh_mdns_name"]) == ("OfficeHDMI2", "OfficeHDMI-mesh")
    assert len(_warnings(capsys)) == 2


def test_quickstart_conflicting_names_refuse_to_start(served, env_file):
    with pytest.raises(SystemExit) as raised:
        _quickstart(env_file, "--simulate", "--mesh", "--mesh-instance-name", "A", global_flags=("--mdns-name", "B"))
    assert "conflicts" in str(raised.value)
    assert served == []


class _Transport:
    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False


def test_quickstart_without_mesh_ignores_mesh_names_with_a_warning(served, env_file, monkeypatch, capsys):
    monkeypatch.setattr(cli, "open_transport", lambda _settings: _Transport())
    monkeypatch.setattr(cli, "TesmartSwitch", lambda _transport, **_kw: object())
    _quickstart(env_file, "--mesh-instance-name", "OfficeHDMI2", "--mesh-group-name", "OfficeHDMI-mesh")
    (call,) = served
    assert call["mesh"] is False
    assert call["mdns_name"] == "SavedName"
    assert call["mesh_mdns_name"] is None
    assert len(_warnings(capsys)) == 2


def test_quickstart_without_mesh_keeps_plain_mdns_name_quiet(served, env_file, monkeypatch, capsys):
    monkeypatch.setattr(cli, "open_transport", lambda _settings: _Transport())
    monkeypatch.setattr(cli, "TesmartSwitch", lambda _transport, **_kw: object())
    _quickstart(env_file)
    (call,) = served
    assert (call["mesh"], call["mdns_name"], call["mesh_mdns_name"]) == (False, "SavedName", None)
    assert _warnings(capsys) == []


# ------------------------------------------------------------------ client commands


@pytest.fixture
def via_calls(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    """Stand in for the LAN lookup and the remote command."""
    calls: list[dict] = []

    def resolve(**kwargs):
        calls.append(kwargs)
        return "http://10.0.0.1:7272"

    monkeypatch.setattr("tesmart.via_client.resolve_base_url", resolve)
    monkeypatch.setattr("tesmart.via_client.run_via_command", lambda *_a, **_k: 0)
    return calls


@pytest.mark.parametrize("flag", ["--mdns-name", "--mesh-group-name"])
def test_via_auto_follows_the_given_name(via_calls, env_file, flag):
    assert cli.main(["--env-file", str(env_file), "--via", "auto", flag, "OfficeHDMI-mesh", "status"]) == 0
    assert via_calls[0]["mdns_name"] == "OfficeHDMI-mesh"
    assert via_calls[0]["via"] == "auto"


def test_via_auto_without_a_name_leaves_the_choice_to_the_saved_default(via_calls, env_file):
    assert cli.main(["--env-file", str(env_file), "--via", "auto", "status"]) == 0
    assert via_calls[0]["mdns_name"] is None


@pytest.fixture
def kit_urls(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    urls: list[str] = []

    def fake_open(url, **_kwargs):
        urls.append(url)
        return {}

    monkeypatch.setattr("tesmart.kit_window.open_kit_window", fake_open)
    return urls


def _kit(env_file: Path, *argv: str) -> int:
    args = cli.build_parser().parse_args(["--env-file", str(env_file), *argv])
    return cli.cmd_kit(args)


def _query(url: str) -> dict[str, list[str]]:
    return parse_qs(urlsplit(url).query)


@pytest.mark.parametrize(
    "argv",
    [
        ["--via", "auto", "--mesh-group-name", "OfficeHDMI-mesh", "kit"],
        ["--via", "auto", "--mdns-name", "OfficeHDMI-mesh", "kit"],
        ["--via", "auto", "kit", "--mesh-group-name", "OfficeHDMI-mesh"],
        ["--via", "auto", "kit", "--mdns-name", "OfficeHDMI-mesh"],
    ],
)
def test_auto_kit_start_binds_to_the_group_name(via_calls, kit_urls, env_file, argv):
    assert _kit(env_file, *argv) == 0
    assert via_calls[0]["mdns_name"] == "OfficeHDMI-mesh"
    (url,) = kit_urls
    query = _query(url)
    assert query["mdns"] == ["OfficeHDMI-mesh"]
    # --via auto keeps browsing, so the kit can follow the group to a new proxy.
    assert query["discover"] == ["1"]


def test_auto_kit_start_uses_the_saved_name_when_none_is_given(via_calls, kit_urls, env_file):
    with open(env_file, "a", encoding="utf-8") as handle:
        handle.write("TESMART_CLIENT_MDNS_NAME=SavedGroup-mesh\n")
    assert _kit(env_file, "--via", "auto", "kit") == 0
    (url,) = kit_urls
    assert _query(url)["mdns"] == ["SavedGroup-mesh"]


def test_kit_name_flags_do_not_make_up_a_name_when_unused(kit_urls, env_file):
    assert _kit(env_file, "kit", "http://10.0.0.1:7272/kit") == 0
    (url,) = kit_urls
    assert "mdns" not in _query(url)


def test_discover_accepts_the_name_in_either_position():
    parser = cli.build_parser()
    assert parser.parse_args(["discover", "--mdns-name", "OfficeHDMI"]).mdns_name == "OfficeHDMI"
    assert parser.parse_args(["discover", "--mesh-group-name", "OfficeHDMI-mesh"]).mdns_name == "OfficeHDMI-mesh"
    assert parser.parse_args(["--mdns-name", "OfficeHDMI", "discover"]).mdns_name == "OfficeHDMI"
    assert parser.parse_args(["discover"]).mdns_name is None


def test_discover_with_two_different_names_is_an_error(capsys):
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["discover", "--mdns-name", "A", "--mesh-group-name", "B"])
    assert "conflicts" in capsys.readouterr().err


def test_name_given_after_the_command_wins_over_the_global_one():
    args = cli.build_parser().parse_args(["--mdns-name", "Global", "discover", "--mesh-group-name", "Closest-mesh"])
    assert args.mdns_name == "Closest-mesh"


def test_discover_filters_by_the_group_name(monkeypatch, env_file, capsys):
    seen: dict = {}

    def fake_discover(*, name, timeout):
        seen["name"] = name
        return []

    monkeypatch.setattr("tesmart.via_client.discover_services", fake_discover)
    args = cli.build_parser().parse_args(
        ["--env-file", str(env_file), "discover", "--mesh-group-name", "OfficeHDMI-mesh"]
    )
    assert cli.cmd_discover(args) == 1  # nothing found, which is fine here
    assert seen["name"] == "OfficeHDMI-mesh"
