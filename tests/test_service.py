"""Boot service render / refuse helpers (no root required)."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from tesmart.service import (
    ServiceError,
    ServiceIdentity,
    ServiceOptions,
    build_exec_args,
    check_env_file,
    render_launchd_plist,
    render_systemd_unit,
    require_root,
    resolve_service_user,
    run_service_command,
)


def test_resolve_tesmartctl_prefers_argv0(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tesmart.service import resolve_tesmartctl_for_user

    fake = tmp_path / "tesmartctl"
    fake.write_text("#!/bin/sh\n", encoding="utf-8")
    fake.chmod(0o755)
    monkeypatch.setattr(sys, "argv", [str(fake), "service", "install"])
    assert resolve_tesmartctl_for_user("nobody") == fake.resolve()


def test_build_exec_args_mesh_and_env() -> None:
    args = build_exec_args(
        Path("/opt/bin/tesmartctl"),
        mesh=True,
        mesh_instance_name="OfficeHDMI2",
        mesh_group_name="OfficeHDMI-mesh",
        env_file="/home/u/.config/tesmartctl/env",
    )
    assert args == [
        "/opt/bin/tesmartctl",
        "--env-file",
        "/home/u/.config/tesmartctl/env",
        "quickstart",
        "--mesh",
        "--mesh-instance-name",
        "OfficeHDMI2",
        "--mesh-group-name",
        "OfficeHDMI-mesh",
    ]


def test_build_exec_args_either_mesh_name_implies_mesh() -> None:
    only_group = build_exec_args(Path("/opt/bin/tesmartctl"), mesh_group_name="OfficeHDMI-mesh")
    assert only_group == [
        "/opt/bin/tesmartctl",
        "quickstart",
        "--mesh",
        "--mesh-group-name",
        "OfficeHDMI-mesh",
    ]
    only_instance = build_exec_args(Path("/opt/bin/tesmartctl"), mesh_instance_name="OfficeHDMI")
    assert only_instance == [
        "/opt/bin/tesmartctl",
        "quickstart",
        "--mesh",
        "--mesh-instance-name",
        "OfficeHDMI",
    ]
    # No names: the group name is auto-generated ({instance}-mesh), so no flag.
    assert build_exec_args(Path("/opt/bin/tesmartctl"), mesh=True) == [
        "/opt/bin/tesmartctl",
        "quickstart",
        "--mesh",
    ]


def test_render_systemd_unit_fills_placeholders() -> None:
    identity = ServiceIdentity(
        user="wbevan",
        group="wbevan",
        home=Path("/home/wbevan"),
        tesmartctl=Path("/home/wbevan/.local/bin/tesmartctl"),
        env_file=Path("/home/wbevan/.config/tesmartctl/env"),
    )
    options = ServiceOptions(mesh=True)
    text = render_systemd_unit(identity, options)
    assert "REPLACE_" not in text
    assert "User=wbevan" in text
    assert "Group=wbevan" in text
    assert "Environment=HOME=/home/wbevan" in text
    assert (
        "ExecStart=/home/wbevan/.local/bin/tesmartctl quickstart --mesh" in text
    )


def test_render_launchd_plist_fills_placeholders() -> None:
    identity = ServiceIdentity(
        user="wbevan",
        group="staff",
        home=Path("/Users/wbevan"),
        tesmartctl=Path("/Users/wbevan/.local/bin/tesmartctl"),
        env_file=Path("/Users/wbevan/.config/tesmartctl/env"),
        path_env="/Users/wbevan/.local/bin:/usr/bin:/bin",
    )
    options = ServiceOptions(
        mesh=True, mesh_instance_name="OfficeHDMI2", mesh_group_name="OfficeHDMI-mesh"
    )
    text = render_launchd_plist(identity, options)
    assert "REPLACE_" not in text
    assert "<string>wbevan</string>" in text
    assert "<string>/Users/wbevan/.local/bin/tesmartctl</string>" in text
    assert "<string>quickstart</string>" in text
    assert "<string>--mesh</string>" in text
    assert "<string>--mesh-instance-name</string>" in text
    assert "<string>OfficeHDMI2</string>" in text
    assert "<string>--mesh-group-name</string>" in text
    assert "<string>OfficeHDMI-mesh</string>" in text
    assert "--mesh-mdns-name" not in text
    assert "<string>/Users/wbevan/Library/Logs/tesmartctl/stdout.log</string>" in text


def test_require_root_refuses_non_root(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("tesmart.service._euid", lambda: 501)
    with pytest.raises(ServiceError, match="sudo"):
        require_root(action="install")


def test_resolve_service_user_from_sudo_user(monkeypatch: pytest.MonkeyPatch) -> None:
    me = os.environ.get("USER") or os.environ.get("LOGNAME")
    if not me or me == "root":
        pytest.skip("need a non-root USER for this test")
    monkeypatch.setenv("SUDO_USER", me)
    monkeypatch.delenv("TESMART_SERVICE_USER", raising=False)
    user, group, home = resolve_service_user()
    assert user == me
    assert group
    assert home.is_dir()


def test_resolve_service_user_refuses_root_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SUDO_USER", raising=False)
    monkeypatch.delenv("TESMART_SERVICE_USER", raising=False)

    def getenv(key: str, default: str | None = None) -> str | None:
        return None

    with pytest.raises(ServiceError, match="refusing to install as root"):
        resolve_service_user(getenv=getenv)


def test_check_env_file_requires_absolute(tmp_path: Path) -> None:
    with pytest.raises(ServiceError, match="absolute"):
        check_env_file(tmp_path, "nobody", "relative/env")


def test_check_env_file_warns_when_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("tesmart.service._euid", lambda: 501)
    missing = tmp_path / "env"
    path = check_env_file(tmp_path, "nobody", str(missing))
    assert path == missing
    err = capsys.readouterr().err
    assert "env file not found" in err


def test_run_service_install_without_root_exits_2(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("tesmart.service._euid", lambda: 501)

    class Args:
        service_command = "install"
        mesh = True
        mesh_instance_name = None
        mesh_group_name = None
        mesh_mdns_name = None
        env_file = None
        dry_run = False
        no_start = False
        force = False

    assert run_service_command(Args()) == 2
    assert "sudo" in capsys.readouterr().err


def test_service_show_old_mesh_mdns_name_warns_and_maps_to_group_name(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    captured: dict[str, ServiceOptions] = {}

    def fake_show(options: ServiceOptions) -> int:
        captured["options"] = options
        return 0

    class Args:
        service_command = "show"
        mesh = False
        mesh_instance_name = None
        mesh_group_name = None
        mesh_mdns_name = "OfficeHDMI-mesh"
        env_file = None

    monkeypatch.setattr("tesmart.service.show_service", fake_show)
    assert run_service_command(Args()) == 0
    options = captured["options"]
    assert options.mesh is True
    assert options.mesh_group_name == "OfficeHDMI-mesh"
    err = capsys.readouterr().err
    assert "--mesh-mdns-name is deprecated" in err
    assert "--mesh-group-name OfficeHDMI-mesh" in err


def test_service_show_conflicting_group_names_exit_2(
    capsys: pytest.CaptureFixture[str],
) -> None:
    class Args:
        service_command = "show"
        mesh = True
        mesh_instance_name = None
        mesh_group_name = "A-mesh"
        mesh_mdns_name = "B-mesh"
        env_file = None

    assert run_service_command(Args()) == 2
    assert "conflicts with --mesh-mdns-name" in capsys.readouterr().err


# --- real parsed arguments through run_service_command ----------------------


def _show_options(monkeypatch: pytest.MonkeyPatch, *argv: str) -> tuple[int, ServiceOptions | None]:
    """Run ``tesmartctl service show …`` and return the options it would render."""
    from tesmart import cli

    captured: dict[str, ServiceOptions] = {}

    def fake_show(options: ServiceOptions) -> int:
        captured["options"] = options
        return 0

    monkeypatch.setattr("tesmart.service.show_service", fake_show)
    args = cli.build_parser().parse_args(["service", "show", *argv])
    return run_service_command(args), captured.get("options")


def test_service_with_no_mesh_flags_is_not_a_mesh_service(monkeypatch: pytest.MonkeyPatch) -> None:
    code, options = _show_options(monkeypatch)
    assert code == 0
    assert (options.mesh, options.mesh_instance_name, options.mesh_group_name) == (False, None, None)


def test_service_mesh_flag_alone_leaves_both_names_automatic(monkeypatch: pytest.MonkeyPatch) -> None:
    code, options = _show_options(monkeypatch, "--mesh")
    assert code == 0
    assert (options.mesh, options.mesh_instance_name, options.mesh_group_name) == (True, None, None)


def test_service_instance_name_alone_implies_mesh(monkeypatch: pytest.MonkeyPatch) -> None:
    _code, options = _show_options(monkeypatch, "--mesh-instance-name", "OfficeHDMI2")
    assert (options.mesh, options.mesh_instance_name, options.mesh_group_name) == (True, "OfficeHDMI2", None)


def test_service_group_name_alone_implies_mesh(monkeypatch: pytest.MonkeyPatch) -> None:
    _code, options = _show_options(monkeypatch, "--mesh-group-name", "OfficeHDMI-mesh")
    assert (options.mesh, options.mesh_instance_name, options.mesh_group_name) == (True, None, "OfficeHDMI-mesh")


def test_service_takes_both_names(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _code, options = _show_options(
        monkeypatch, "--mesh-instance-name", "OfficeHDMI2", "--mesh-group-name", "OfficeHDMI-mesh"
    )
    assert (options.mesh, options.mesh_instance_name, options.mesh_group_name) == (
        True,
        "OfficeHDMI2",
        "OfficeHDMI-mesh",
    )
    assert "warning" not in capsys.readouterr().err


def test_service_new_and_old_group_flag_with_the_same_value_warns_once(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code, options = _show_options(
        monkeypatch, "--mesh-group-name", "OfficeHDMI-mesh", "--mesh-mdns-name", "OfficeHDMI-mesh"
    )
    assert code == 0
    assert options.mesh_group_name == "OfficeHDMI-mesh"
    assert capsys.readouterr().err.count("warning:") == 1


def test_service_conflicting_names_are_refused_before_anything_is_installed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from tesmart import cli

    installed: list[ServiceOptions] = []
    monkeypatch.setattr("tesmart.service.install_service", lambda options: installed.append(options) or 0)
    args = cli.build_parser().parse_args(
        ["service", "install", "--mesh-group-name", "A-mesh", "--mesh-mdns-name", "B-mesh"]
    )
    assert run_service_command(args) == 2
    assert installed == []
    assert "conflicts" in capsys.readouterr().err


def test_service_install_passes_the_resolved_names_on(monkeypatch: pytest.MonkeyPatch) -> None:
    from tesmart import cli

    installed: list[ServiceOptions] = []
    monkeypatch.setattr("tesmart.service.install_service", lambda options: installed.append(options) or 0)
    args = cli.build_parser().parse_args(
        ["service", "install", "--dry-run", "--mesh-instance-name", "OfficeHDMI2", "--mesh-group-name", "OfficeHDMI-mesh"]
    )
    assert run_service_command(args) == 0
    (options,) = installed
    assert options.dry_run is True
    assert (options.mesh, options.mesh_instance_name, options.mesh_group_name) == (
        True,
        "OfficeHDMI2",
        "OfficeHDMI-mesh",
    )


def test_render_systemd_unit_carries_both_names() -> None:
    identity = ServiceIdentity(
        user="wbevan",
        group="wbevan",
        home=Path("/home/wbevan"),
        tesmartctl=Path("/home/wbevan/.local/bin/tesmartctl"),
        env_file=Path("/home/wbevan/.config/tesmartctl/env"),
    )
    options = ServiceOptions(
        mesh=True, mesh_instance_name="OfficeHDMI2", mesh_group_name="OfficeHDMI-mesh"
    )
    text = render_systemd_unit(identity, options)
    assert (
        "ExecStart=/home/wbevan/.local/bin/tesmartctl quickstart --mesh "
        "--mesh-instance-name OfficeHDMI2 --mesh-group-name OfficeHDMI-mesh"
    ) in text
    assert "--mesh-mdns-name" not in text
