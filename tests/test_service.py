"""Boot service render / refuse helpers (no root required)."""

from __future__ import annotations

import os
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


def test_build_exec_args_mesh_and_env() -> None:
    args = build_exec_args(
        Path("/opt/bin/tesmartctl"),
        mesh=True,
        mesh_mdns_name="OfficeHDMI-mesh",
        env_file="/home/u/.config/tesmartctl/env",
    )
    assert args == [
        "/opt/bin/tesmartctl",
        "--env-file",
        "/home/u/.config/tesmartctl/env",
        "quickstart",
        "--mesh",
        "--mesh-mdns-name",
        "OfficeHDMI-mesh",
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
    options = ServiceOptions(mesh=True, mesh_mdns_name="OfficeHDMI-mesh")
    text = render_launchd_plist(identity, options)
    assert "REPLACE_" not in text
    assert "<string>wbevan</string>" in text
    assert "<string>/Users/wbevan/.local/bin/tesmartctl</string>" in text
    assert "<string>quickstart</string>" in text
    assert "<string>--mesh</string>" in text
    assert "<string>--mesh-mdns-name</string>" in text
    assert "<string>OfficeHDMI-mesh</string>" in text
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
        mesh_mdns_name = None
        env_file = None
        dry_run = False
        no_start = False
        force = False

    assert run_service_command(Args()) == 2
    assert "sudo" in capsys.readouterr().err
