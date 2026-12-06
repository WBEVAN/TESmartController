"""Mesh instance name / group name flags, deprecation warnings, switch check."""

from __future__ import annotations

import pytest

from tesmart import cli
from tesmart.mdns import DiscoveredListener, MdnsError
from tesmart.mesh import (
    MeshError,
    group_name_switch_error,
    resolve_mesh_names,
    validate_group_name,
)

SWITCH = "tcp:172.16.0.222:5000"
OTHER_SWITCH = "tcp:10.9.9.9:5000"


def _group_ad(name: str, switch: str) -> DiscoveredListener:
    """The group name's own advertisement (``kind=mesh``)."""
    return DiscoveredListener(
        instance_name=name,
        port=7272,
        addresses=("172.16.0.131",),
        properties={
            "mesh": "1",
            "switch": switch,
            "role": "proxy",
            "kind": "mesh",
            "mesh_name": name,
        },
    )


def _peer_ad(name: str, group: str, switch: str, role: str = "client") -> DiscoveredListener:
    return DiscoveredListener(
        instance_name=name,
        port=7273,
        addresses=("172.16.0.132",),
        properties={"mesh": "1", "switch": switch, "role": role, "mesh_name": group},
    )


# --- resolve_mesh_names ------------------------------------------------------


def test_new_flags_are_used_without_warnings() -> None:
    names = resolve_mesh_names(
        mesh_on=True, instance_name="OfficeHDMI2", group_name="OfficeHDMI-mesh"
    )
    assert names.instance_name == "OfficeHDMI2"
    assert names.group_name == "OfficeHDMI-mesh"
    assert names.warnings == ()


def test_group_name_is_optional_and_stays_auto_generated() -> None:
    names = resolve_mesh_names(mesh_on=True, instance_name="OfficeHDMI")
    assert names.instance_name == "OfficeHDMI"
    assert names.group_name is None  # the proxy builds {instance}-mesh as before
    assert names.warnings == ()


def test_blank_names_count_as_not_given() -> None:
    names = resolve_mesh_names(mesh_on=True, instance_name="  ", group_name="")
    assert names.instance_name is None
    assert names.group_name is None


def test_old_mesh_mdns_name_still_works_and_warns() -> None:
    names = resolve_mesh_names(mesh_on=True, legacy_group_name="OfficeHDMI-mesh")
    assert names.group_name == "OfficeHDMI-mesh"
    assert len(names.warnings) == 1
    assert "--mesh-mdns-name is deprecated" in names.warnings[0]
    assert "--mesh-group-name OfficeHDMI-mesh" in names.warnings[0]


def test_old_mdns_name_on_a_mesh_listener_still_works_and_warns() -> None:
    names = resolve_mesh_names(mesh_on=True, legacy_instance_name="OfficeHDMI")
    assert names.instance_name == "OfficeHDMI"
    assert len(names.warnings) == 1
    assert "--mdns-name is deprecated for mesh listeners" in names.warnings[0]
    assert "--mesh-instance-name OfficeHDMI" in names.warnings[0]


def test_new_and_old_flag_with_the_same_value_only_warns() -> None:
    names = resolve_mesh_names(
        mesh_on=True,
        instance_name="officehdmi",
        legacy_instance_name="OfficeHDMI",
        group_name="G-mesh",
        legacy_group_name="g-mesh",
    )
    assert names.instance_name == "officehdmi"
    assert names.group_name == "G-mesh"
    assert len(names.warnings) == 2


def test_new_and_old_flag_that_disagree_is_an_error() -> None:
    with pytest.raises(MeshError, match="--mesh-group-name.*conflicts with --mesh-mdns-name"):
        resolve_mesh_names(mesh_on=True, group_name="A-mesh", legacy_group_name="B-mesh")
    with pytest.raises(MeshError, match="--mesh-instance-name.*conflicts with --mdns-name"):
        resolve_mesh_names(mesh_on=True, instance_name="A", legacy_instance_name="B")


def test_standalone_listener_keeps_plain_mdns_name_without_a_warning() -> None:
    names = resolve_mesh_names(mesh_on=False, legacy_instance_name="Office")
    assert names.instance_name == "Office"
    assert names.group_name is None
    assert names.warnings == ()


def test_new_flags_without_mesh_are_ignored_with_a_warning() -> None:
    names = resolve_mesh_names(
        mesh_on=False,
        instance_name="OfficeHDMI2",
        group_name="OfficeHDMI-mesh",
        legacy_group_name="Old-mesh",
    )
    assert names.instance_name is None
    assert names.group_name is None
    joined = " | ".join(names.warnings)
    assert "--mesh-instance-name OfficeHDMI2 has no effect without --mesh" in joined
    assert "--mesh-group-name OfficeHDMI-mesh has no effect without --mesh" in joined
    assert "--mesh-mdns-name Old-mesh is deprecated" in joined


# --- group name must belong to this switch ----------------------------------


def test_group_for_the_same_switch_is_accepted() -> None:
    ads = [_group_ad("OfficeHDMI-mesh", SWITCH), _peer_ad("OfficeHDMI2", "OfficeHDMI-mesh", SWITCH)]
    assert group_name_switch_error(ads, group_name="OfficeHDMI-mesh", switch_id=SWITCH) is None


def test_group_not_on_the_lan_yet_is_accepted_so_the_first_proxy_creates_it() -> None:
    assert group_name_switch_error([], group_name="OfficeHDMI-mesh", switch_id=SWITCH) is None


def test_group_name_for_a_different_switch_is_refused() -> None:
    ads = [_group_ad("OfficeHDMI-mesh", OTHER_SWITCH)]
    message = group_name_switch_error(ads, group_name="OfficeHDMI-mesh", switch_id=SWITCH)
    assert message is not None
    assert OTHER_SWITCH in message
    assert SWITCH in message
    assert "--mesh-group-name" in message


def test_group_name_match_is_case_insensitive_and_uses_peer_mesh_name_too() -> None:
    # Only a peer is visible (the group name's own ad has not shown up yet).
    ads = [_peer_ad("Other1", "officehdmi-MESH", OTHER_SWITCH, role="proxy")]
    assert group_name_switch_error(ads, group_name="OfficeHDMI-mesh", switch_id=SWITCH)


def test_other_groups_do_not_matter() -> None:
    ads = [_group_ad("Lab-mesh", OTHER_SWITCH)]
    assert group_name_switch_error(ads, group_name="OfficeHDMI-mesh", switch_id=SWITCH) is None


def test_validate_group_name_does_not_block_when_browse_fails(
    capsys: pytest.CaptureFixture[str],
) -> None:
    def boom() -> list[DiscoveredListener]:
        raise MdnsError("zeroconf missing")

    assert validate_group_name("OfficeHDMI-mesh", switch_id=SWITCH, browse_fn=boom) is None
    assert "could not check mesh group" in capsys.readouterr().err


def test_validate_group_name_reports_a_mismatch() -> None:
    result = validate_group_name(
        "OfficeHDMI-mesh",
        switch_id=SWITCH,
        browse_fn=lambda: [_group_ad("OfficeHDMI-mesh", OTHER_SWITCH)],
    )
    assert result and "already exists for switch" in result


# --- CLI flags ---------------------------------------------------------------


def test_parser_accepts_the_new_flags_on_listen_and_quickstart() -> None:
    parser = cli.build_parser()
    listen = parser.parse_args(
        [
            "listen",
            "--http",
            "7272",
            "--mesh",
            "--mesh-instance-name",
            "OfficeHDMI2",
            "--mesh-group-name",
            "OfficeHDMI-mesh",
        ]
    )
    assert listen.mesh_instance_name == "OfficeHDMI2"
    assert listen.mesh_group_name == "OfficeHDMI-mesh"
    quick = parser.parse_args(
        ["quickstart", "--mesh", "--mesh-instance-name", "A", "--mesh-group-name", "A-mesh"]
    )
    assert quick.mesh_instance_name == "A"
    assert quick.mesh_group_name == "A-mesh"


def test_parser_defaults_leave_both_names_unset() -> None:
    args = cli.build_parser().parse_args(["listen", "--http", "7272", "--mesh"])
    assert args.mesh_instance_name is None
    assert args.mesh_group_name is None
    assert args.mesh_mdns_name is None


def test_resolve_mesh_names_helper_prints_warnings(
    capsys: pytest.CaptureFixture[str],
) -> None:
    args = cli.build_parser().parse_args(
        ["listen", "--http", "7272", "--mesh", "--mdns-name", "OfficeHDMI", "--mesh-mdns-name", "G-mesh"]
    )
    names = cli._resolve_mesh_names(args, mesh_on=True)
    assert names.instance_name == "OfficeHDMI"
    assert names.group_name == "G-mesh"
    err = capsys.readouterr().err
    assert "warning: --mdns-name is deprecated for mesh listeners" in err
    assert "warning: --mesh-mdns-name is deprecated" in err


def test_client_flags_both_set_the_listener_name() -> None:
    parser = cli.build_parser()
    old = parser.parse_args(["--via", "auto", "--mdns-name", "OfficeHDMI", "status"])
    new = parser.parse_args(["--via", "auto", "--mesh-group-name", "OfficeHDMI-mesh", "status"])
    assert old.mdns_name == "OfficeHDMI"
    assert new.mdns_name == "OfficeHDMI-mesh"


def test_kit_accepts_either_client_flag_after_the_command() -> None:
    parser = cli.build_parser()
    by_group = parser.parse_args(["--via", "auto", "kit", "--mesh-group-name", "OfficeHDMI-mesh"])
    by_name = parser.parse_args(["--via", "auto", "kit", "--mdns-name", "OfficeHDMI"])
    bare = parser.parse_args(["--via", "auto", "kit"])
    assert by_group.mdns_name == "OfficeHDMI-mesh"
    assert by_name.mdns_name == "OfficeHDMI"
    assert bare.mdns_name is None


def test_kit_and_global_client_flags_accept_the_same_name_twice() -> None:
    args = cli.build_parser().parse_args(
        ["--via", "auto", "--mdns-name", "OfficeHDMI-mesh", "kit", "--mesh-group-name", "officehdmi-mesh"]
    )
    assert args.mdns_name == "officehdmi-mesh"


def test_client_flags_with_different_names_are_an_error(
    capsys: pytest.CaptureFixture[str],
) -> None:
    parser = cli.build_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(["--via", "auto", "--mdns-name", "A", "--mesh-group-name", "B", "status"])
    assert "use only one of --mdns-name and --mesh-group-name" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        parser.parse_args(["--via", "auto", "kit", "--mdns-name", "A", "--mesh-group-name", "B"])


def test_listen_and_quickstart_keep_their_own_meanings() -> None:
    parser = cli.build_parser()
    listen = parser.parse_args(
        ["listen", "--http", "7272", "--mesh", "--mesh-group-name", "G-mesh", "--mesh-instance-name", "A"]
    )
    assert listen.mesh_group_name == "G-mesh"
    assert listen.mesh_instance_name == "A"
    assert listen.mdns_name is None
    quick = parser.parse_args(["quickstart", "--mesh", "--mesh-group-name", "G-mesh"])
    assert quick.mesh_group_name == "G-mesh"


def test_resolve_mesh_names_helper_exits_on_conflict() -> None:
    args = cli.build_parser().parse_args(
        [
            "listen",
            "--http",
            "7272",
            "--mesh",
            "--mesh-group-name",
            "A-mesh",
            "--mesh-mdns-name",
            "B-mesh",
        ]
    )
    with pytest.raises(SystemExit) as excinfo:
        cli._resolve_mesh_names(args, mesh_on=True)
    assert "conflicts with --mesh-mdns-name" in str(excinfo.value)


# --- resolver edge cases -----------------------------------------------------


def test_no_flags_at_all_resolves_to_nothing_for_either_mode() -> None:
    for mesh_on in (True, False):
        names = resolve_mesh_names(mesh_on=mesh_on)
        assert (names.instance_name, names.group_name, names.warnings) == (None, None, ())


def test_names_are_trimmed() -> None:
    names = resolve_mesh_names(mesh_on=True, instance_name="  OfficeHDMI2 ", group_name=" OfficeHDMI-mesh  ")
    assert (names.instance_name, names.group_name) == ("OfficeHDMI2", "OfficeHDMI-mesh")


def test_old_and_new_flag_compare_case_insensitively() -> None:
    names = resolve_mesh_names(
        mesh_on=True, group_name="OfficeHDMI-mesh", legacy_group_name="officehdmi-MESH"
    )
    assert names.group_name == "OfficeHDMI-mesh"  # the new flag's spelling wins
    assert len(names.warnings) == 1


def test_instance_name_conflict_names_both_flags() -> None:
    with pytest.raises(MeshError) as raised:
        resolve_mesh_names(mesh_on=True, instance_name="A", legacy_instance_name="B")
    message = str(raised.value)
    assert "--mesh-instance-name" in message
    assert "--mdns-name" in message


def test_group_name_conflict_names_both_flags() -> None:
    with pytest.raises(MeshError) as raised:
        resolve_mesh_names(mesh_on=True, group_name="A-mesh", legacy_group_name="B-mesh")
    message = str(raised.value)
    assert "--mesh-group-name" in message
    assert "--mesh-mdns-name" in message
    assert "use only --mesh-group-name" in message


def test_old_group_flag_without_mesh_is_flagged_as_having_no_effect() -> None:
    names = resolve_mesh_names(mesh_on=False, legacy_group_name="OfficeHDMI-mesh")
    assert names.group_name is None
    assert len(names.warnings) == 1
    assert "--mesh-mdns-name" in names.warnings[0]
    assert "--mesh" in names.warnings[0]


def test_warning_text_tells_the_user_what_to_use_instead() -> None:
    names = resolve_mesh_names(
        mesh_on=True, legacy_instance_name="OfficeHDMI2", legacy_group_name="OfficeHDMI-mesh"
    )
    text = "\n".join(names.warnings)
    assert "--mesh-instance-name OfficeHDMI2" in text
    assert "--mesh-group-name OfficeHDMI-mesh" in text
    assert "deprecated" in text


# --- switch check edge cases -------------------------------------------------


def test_blank_group_name_is_never_a_problem() -> None:
    assert group_name_switch_error([_group_ad("X-mesh", OTHER_SWITCH)], group_name="  ", switch_id=SWITCH) is None


def test_group_name_dots_are_normalised_like_the_advert_name() -> None:
    problem = group_name_switch_error(
        [_group_ad("Office-HDMI-mesh", OTHER_SWITCH)], group_name="Office.HDMI-mesh", switch_id=SWITCH
    )
    assert problem is not None


def test_a_group_advert_without_a_switch_cannot_disagree() -> None:
    advert = DiscoveredListener(
        instance_name="Old-mesh",
        port=7272,
        addresses=("172.16.0.131",),
        properties={"mesh": "1", "kind": "mesh", "mesh_name": "Old-mesh"},
    )
    assert group_name_switch_error([advert], group_name="Old-mesh", switch_id=SWITCH) is None


def test_refusal_names_the_group_both_switches_and_the_way_out() -> None:
    problem = group_name_switch_error(
        [_group_ad("OfficeHDMI-mesh", OTHER_SWITCH)], group_name="OfficeHDMI-mesh", switch_id=SWITCH
    )
    assert problem is not None
    assert "OfficeHDMI-mesh" in problem
    assert OTHER_SWITCH in problem
    assert SWITCH in problem
    assert "--mesh-group-name" in problem
    assert "TESMART_HOST" in problem


def test_one_disagreeing_advert_is_enough_to_refuse() -> None:
    adverts = [
        _group_ad("OfficeHDMI-mesh", SWITCH),
        _peer_ad("Rogue", "OfficeHDMI-mesh", OTHER_SWITCH),
    ]
    assert group_name_switch_error(adverts, group_name="OfficeHDMI-mesh", switch_id=SWITCH) is not None


def test_no_adverts_means_the_group_is_free_to_create() -> None:
    assert group_name_switch_error([], group_name="OfficeHDMI-mesh", switch_id=SWITCH) is None


def test_validate_group_name_browses_the_lan_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, float] = {}

    def fake_browse(*, timeout: float):
        seen["timeout"] = timeout
        return [_group_ad("OfficeHDMI-mesh", OTHER_SWITCH)]

    monkeypatch.setattr("tesmart.mesh.browse", fake_browse)
    problem = validate_group_name("OfficeHDMI-mesh", switch_id=SWITCH)
    assert problem is not None
    assert seen["timeout"] > 0


def test_validate_group_name_accepts_a_free_name(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("tesmart.mesh.browse", lambda *, timeout: [])
    assert validate_group_name("OfficeHDMI-mesh", switch_id=SWITCH) is None


# --- service flags -----------------------------------------------------------


@pytest.mark.parametrize("action", ["install", "show"])
def test_service_commands_accept_the_new_flags(action: str) -> None:
    args = cli.build_parser().parse_args(
        ["service", action, "--mesh-instance-name", "OfficeHDMI2", "--mesh-group-name", "OfficeHDMI-mesh"]
    )
    assert args.mesh_instance_name == "OfficeHDMI2"
    assert args.mesh_group_name == "OfficeHDMI-mesh"
    assert args.mesh_mdns_name is None
    assert args.mesh is False  # either name implies it later


@pytest.mark.parametrize("action", ["install", "show"])
def test_service_commands_still_accept_the_old_flag(action: str) -> None:
    args = cli.build_parser().parse_args(["service", action, "--mesh-mdns-name", "OfficeHDMI-mesh"])
    assert args.mesh_mdns_name == "OfficeHDMI-mesh"
    assert args.mesh_group_name is None


# --- help and documentation stay in step with the parser --------------------


def _example_lines() -> list[tuple[str, str]]:
    from tesmart.examples import EXAMPLES, GLOBAL_EXAMPLES

    lines = [(cmd, text) for cmd, pairs in EXAMPLES.items() for text, _ in pairs]
    lines += [("global", text) for text, _ in GLOBAL_EXAMPLES]
    return lines


def _parseable(text: str) -> list[str] | None:
    """argv for a plain ``tesmartctl …`` line, or None for shell pipelines etc."""
    import shlex

    if any(token in text for token in ("|", ">", "<", "&", "curl ", "pip ", "printf", "echo ", " nc ", "[", "…", "...")):
        return None
    text = text.removeprefix("sudo ").strip()
    if not text.startswith("tesmartctl "):
        return None
    try:
        return shlex.split(text)[1:]
    except ValueError:
        return None


def _parses(argv: list[str]) -> bool:
    import contextlib
    import io

    sink = io.StringIO()
    try:
        with contextlib.redirect_stderr(sink), contextlib.redirect_stdout(sink):
            cli.build_parser().parse_args(argv)
    except SystemExit as exc:
        return exc.code in (0, None)
    return True


def test_every_worked_example_parses() -> None:
    broken = []
    for where, text in _example_lines():
        argv = _parseable(text)
        if argv is not None and not _parses(argv):
            broken.append(f"[{where}] {text}")
    assert broken == []


def test_examples_table_has_no_duplicate_command_keys() -> None:
    """A repeated key silently drops the first list, hiding its examples."""
    import ast
    from pathlib import Path

    import tesmart.examples as examples

    tree = ast.parse(Path(examples.__file__).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.AnnAssign) and getattr(node.target, "id", "") == "EXAMPLES":
            keys = [key.value for key in node.value.keys if isinstance(key, ast.Constant)]
            repeated = sorted({key for key in keys if keys.count(key) > 1})
            assert repeated == []
            return
    raise AssertionError("EXAMPLES not found")


def test_listen_and_quickstart_help_show_the_new_flags() -> None:
    from tesmart.examples import EXAMPLES

    for command in ("listen", "quickstart"):
        shown = " ".join(text for text, _ in EXAMPLES[command])
        assert "--mesh-instance-name" in shown, command
        assert "--mesh-group-name" in shown, command


def test_no_example_teaches_the_deprecated_flag() -> None:
    assert [text for _, text in _example_lines() if "--mesh-mdns-name" in text] == []


def test_mesh_examples_for_clients_use_the_group_name_flag() -> None:
    texts = [text for _, text in _example_lines()]
    assert any("--via auto --mesh-group-name" in text for text in texts)
    assert any(" kit " in f"{text} " and "--mesh-group-name" in text for text in texts)


def test_commands_in_the_mesh_docs_parse() -> None:
    """Fenced ``tesmartctl`` lines that mention mesh or names must be runnable."""
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent / "Docs"
    files = [
        "mesh.md",
        "mdns.md",
        "service-ubuntu.md",
        "service-macos.md",
        "wiki/Mesh.md",
        "wiki/CLI-Reference.md",
        "wiki/Floating-Kit.md",
    ]
    broken = []
    for name in files:
        path = root / name
        if not path.exists():
            continue
        in_fence = False
        for number, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if raw.strip().startswith("```"):
                in_fence = not in_fence
                continue
            if not in_fence:
                continue
            line = re.sub(r"\s+#.*$", "", raw.strip())
            if "mesh" not in line and "--mdns-name" not in line:
                continue
            if "<" in line or "\\" in line or "$(" in line:
                continue
            argv = _parseable(line)
            if argv is not None and not _parses(argv):
                broken.append(f"{name}:{number}  {line}")
    assert broken == []
