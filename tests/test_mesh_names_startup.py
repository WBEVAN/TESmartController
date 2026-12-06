"""Startup order and name semantics behind ``--mesh-instance-name`` / ``--mesh-group-name``.

Two things are pinned here:

* ``serve_http`` checks an explicit group name against the LAN *before* it
  writes anything, so a refused name is never saved.
* How a group is named and announced is unchanged: the first proxy names it
  (explicit name, else ``{instance}-mesh``), a joiner adopts the proxy's group
  name but keeps its own instance name, and the advert keys and API fields keep
  their existing names.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from tesmart import config
from tesmart.mdns import build_properties
from tesmart.mesh import MeshController, default_mesh_mdns_name, read_mesh_mdns_name
from tesmart.web import serve_http

SWITCH_ID = "tcp:10.0.0.8:5000"
GROUP_KEY = "TESMART_HTTP_MESH_MDNS_NAME"


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in list(os.environ):
        if key.startswith("TESMART_"):
            monkeypatch.delenv(key, raising=False)


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "env"
    monkeypatch.setenv("TESMART_ENV_FILE", str(path))
    config.write_env_file(
        path,
        {"TESMART_HOST": "10.0.0.8", "TESMART_PORT": "5000", "TESMART_MDNS_NAME": "OfficeHDMI2"},
    )
    return path


def _controller(env: Path, **kwargs) -> MeshController:
    return MeshController(
        env_file=str(env),
        switch_id=SWITCH_ID,
        started_at=1000,
        browse_fn=lambda: [],
        **kwargs,
    )


# ------------------------------------------------------- serve_http startup order


class _Reached(Exception):
    """Raised by the stand-in MeshController: validation already passed."""


@pytest.fixture
def reach_controller(monkeypatch: pytest.MonkeyPatch):
    def boom(*_a, **_k):
        raise _Reached

    monkeypatch.setattr("tesmart.mesh.MeshController", boom)


def test_a_refused_group_name_is_not_saved(env, monkeypatch, capsys, reach_controller):
    before = env.read_text(encoding="utf-8")
    monkeypatch.setattr(
        "tesmart.mesh.validate_group_name",
        lambda *_a, **_k: "mesh group 'Other-mesh' already exists for switch tcp:9.9.9.9:5000",
    )
    code = serve_http(None, "127.0.0.1", 7272, str(env), mesh=True, mesh_mdns_name="Other-mesh")
    assert code == 1
    assert "already exists" in capsys.readouterr().err
    assert env.read_text(encoding="utf-8") == before
    assert GROUP_KEY not in config.read_env_file(env)
    assert "TESMART_HTTP_MESH" not in config.read_env_file(env)


def test_an_accepted_group_name_is_checked_against_this_switch_then_saved(env, monkeypatch, reach_controller):
    seen: list[tuple[str, dict]] = []

    def accept(name, **kwargs):
        seen.append((name, kwargs))
        return None

    monkeypatch.setattr("tesmart.mesh.validate_group_name", accept)
    with pytest.raises(_Reached):
        serve_http(None, "127.0.0.1", 7272, str(env), mesh=True, mesh_mdns_name="OfficeHDMI-mesh")
    assert seen == [("OfficeHDMI-mesh", {"switch_id": SWITCH_ID})]
    saved = config.read_env_file(env)
    assert saved[GROUP_KEY] == "OfficeHDMI-mesh"
    assert saved["TESMART_HTTP_MESH"] == "1"
    # The instance name is a different setting and is left alone.
    assert saved["TESMART_MDNS_NAME"] == "OfficeHDMI2"


def test_an_automatic_group_name_is_not_checked_or_pre_saved(env, monkeypatch, reach_controller):
    def forbidden(*_a, **_k):
        raise AssertionError("no explicit group name, so nothing to validate")

    monkeypatch.setattr("tesmart.mesh.validate_group_name", forbidden)
    with pytest.raises(_Reached):
        serve_http(None, "127.0.0.1", 7272, str(env), mesh=True)
    saved = config.read_env_file(env)
    assert GROUP_KEY not in saved
    assert saved["TESMART_HTTP_MESH"] == "1"


def test_mesh_on_a_serial_switch_stops_before_any_name_check(tmp_path, monkeypatch, capsys, reach_controller):
    """Mesh needs a TCP switch; a serial one is refused before names matter."""
    serial_env = tmp_path / "serial-env"
    serial_env.write_text("TESMART_SERIAL=/dev/ttyUSB0\n", encoding="utf-8")
    monkeypatch.setenv("TESMART_ENV_FILE", str(serial_env))
    called: list[str] = []
    monkeypatch.setattr("tesmart.mesh.validate_group_name", lambda *a, **k: called.append("x"))
    code = serve_http(None, "127.0.0.1", 7272, str(serial_env), mesh=True, mesh_mdns_name="OfficeHDMI-mesh")
    assert code == 1
    assert called == []
    assert capsys.readouterr().err.startswith("error:")
    assert GROUP_KEY not in config.read_env_file(serial_env)


# ----------------------------------------------- how a group is named (unchanged)


def test_the_first_proxy_uses_the_explicit_group_name(env):
    controller = _controller(env, mesh_mdns_name="OfficeHDMI-mesh")
    controller.set_identity(mdns_name="OfficeHDMI2", base_url="http://10.0.0.2:7272")
    controller._become_proxy(reason="test")
    snapshot = controller.snapshot()
    assert snapshot["role"] == "proxy"
    assert snapshot["mesh_mdns_name"] == "OfficeHDMI-mesh"
    assert snapshot["mdns_name"] == "OfficeHDMI2"
    assert read_mesh_mdns_name(str(env)) == "OfficeHDMI-mesh"


def test_the_first_proxy_derives_the_group_name_from_its_instance_name(env):
    controller = _controller(env)
    controller.set_identity(mdns_name="OfficeHDMI1", base_url="http://10.0.0.1:7272")
    controller._become_proxy(reason="test")
    assert controller.snapshot()["mesh_mdns_name"] == "OfficeHDMI1-mesh"
    assert read_mesh_mdns_name(str(env)) == "OfficeHDMI1-mesh"
    # The instance name setting is untouched by naming the group.
    assert config.read_env_file(env)["TESMART_MDNS_NAME"] == "OfficeHDMI2"


@pytest.mark.parametrize(
    ("instance", "expected"),
    [
        ("OfficeHDMI1", "OfficeHDMI1-mesh"),
        ("Office.HDMI", "Office-HDMI-mesh"),
        ("OfficeHDMI-mesh", "OfficeHDMI-mesh-alias"),
        ("OFFICE-MESH", "OFFICE-MESH-alias"),
        ("", "tesmart-mesh"),
        (None, "tesmart-mesh"),
    ],
)
def test_default_group_name(instance, expected):
    assert default_mesh_mdns_name(instance) == expected


def test_a_group_name_equal_to_the_instance_name_is_replaced(env):
    controller = _controller(env, mesh_mdns_name="officehdmi-mesh")
    controller.set_identity(mdns_name="OfficeHDMI-mesh", base_url="http://10.0.0.1:7272")
    controller._become_proxy(reason="test")
    assert controller.snapshot()["mesh_mdns_name"] == "OfficeHDMI-mesh-alias"


def test_a_saved_group_name_survives_a_restart(env):
    config.write_env_file(env, {**config.read_env_file(env), GROUP_KEY: "OfficeHDMI-mesh"})
    controller = _controller(env)
    controller.set_identity(mdns_name="OfficeHDMI3", base_url="http://10.0.0.3:7272")
    controller._become_proxy(reason="test")
    assert controller.snapshot()["mesh_mdns_name"] == "OfficeHDMI-mesh"


def test_an_explicit_group_name_beats_the_saved_one(env):
    config.write_env_file(env, {**config.read_env_file(env), GROUP_KEY: "Old-mesh"})
    controller = _controller(env, mesh_mdns_name="New-mesh")
    controller.set_identity(mdns_name="OfficeHDMI3", base_url="http://10.0.0.3:7272")
    controller._become_proxy(reason="test")
    assert controller.snapshot()["mesh_mdns_name"] == "New-mesh"


def test_a_joiner_adopts_the_proxys_group_name_and_keeps_its_instance_name(env):
    def fake_http(base, path, *, method="GET", body=None):
        if path == "/mesh/join":
            return {"accepted": True, "mesh_mdns_name": "OfficeHDMI1-mesh", "generation": 2}
        if path == "/api/config":
            return {
                "bundle": {
                    "format": "tesmartctl-config",
                    "version": 1,
                    "env": {
                        "TESMART_HOST": "10.0.0.8",
                        "TESMART_PORT": "5000",
                        "TESMART_MDNS_NAME": "OfficeHDMI1",
                        "TESMART_HTTP_MESH_MDNS_NAME": "OfficeHDMI1-mesh",
                    },
                    "kit": None,
                    "messages": [],
                }
            }
        raise AssertionError(path)

    # This node was started with its own, different, group name.
    joiner = _controller(env, mesh_mdns_name="Mine-mesh", request_json=fake_http)
    joiner.set_identity(mdns_name="OfficeHDMI2", base_url="http://10.0.0.2:7272")
    joiner._join("http://10.0.0.1:7272")
    snapshot = joiner.snapshot()
    assert snapshot["role"] == "client"
    assert snapshot["mesh_mdns_name"] == "OfficeHDMI1-mesh"
    saved = config.read_env_file(env)
    assert saved[GROUP_KEY] == "OfficeHDMI1-mesh"
    assert saved["TESMART_MDNS_NAME"] == "OfficeHDMI2"


# -------------------------------------------- how a group is announced (unchanged)


def test_a_mesh_advert_keeps_its_existing_keys():
    props = build_properties(
        version="0.0.7.0",
        panel=True,
        input_count=8,
        mesh=True,
        switch_id=SWITCH_ID,
        started_at=1000,
        uptime_sec=5,
        role="proxy",
        mesh_name="OfficeHDMI-mesh",
        link="up",
    )
    assert props == {
        "path": "/",
        "version": "0.0.7.0",
        "panel": "1",
        "inputs": "8",
        "proto": "http",
        "domain": props["domain"],
        "switch": SWITCH_ID,
        "mesh": "1",
        "started": "1000",
        "uptime": "5",
        "role": "proxy",
        "mesh_name": "OfficeHDMI-mesh",
        "link": "up",
    }


def test_the_group_record_is_still_marked_kind_mesh():
    props = build_properties(
        version="0.0.7.0", panel=True, input_count=8, mesh=True, switch_id=SWITCH_ID,
        role="proxy", mesh_name="OfficeHDMI-mesh", kind="mesh",
    )
    assert props["kind"] == "mesh"
    assert props["mesh_name"] == "OfficeHDMI-mesh"


def test_a_standalone_advert_carries_no_group_keys():
    props = build_properties(version="0.0.7.0", panel=True, input_count=8, switch_id=SWITCH_ID)
    assert props["switch"] == SWITCH_ID
    for key in ("mesh", "mesh_name", "role", "started", "uptime", "kind"):
        assert key not in props


def test_status_api_fields_keep_their_names(env):
    controller = _controller(env, mesh_mdns_name="OfficeHDMI-mesh")
    controller.set_identity(mdns_name="OfficeHDMI2", base_url="http://10.0.0.2:7272")
    snapshot = controller.snapshot()
    assert {"mdns_name", "mesh_mdns_name"} <= set(snapshot)
