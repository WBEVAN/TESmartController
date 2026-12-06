"""``tesmartctl`` command-line interface.

Connection settings are resolved by :mod:`tesmart.config` in this order:
command-line flag, env file (``~/.config/tesmartctl/env``), environment
variable (``TESMART_HOST`` / ``TESMART_PORT`` / ``TESMART_SERIAL`` /
``TESMART_INPUTS``), built-in default.  Use ``tesmartctl config set host ...``
to persist a default.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
from typing import Any

from . import config, notices
from .config_bundle import BundleError
from .version import package_version
from .banner import DEFAULT_FROM as BANNER_DEFAULT_FROM
from .banner import DEFAULT_SECONDS as BANNER_DEFAULT_SECONDS
from .banner import MAX_FROM as BANNER_MAX_FROM
from .banner import MAX_SECONDS as BANNER_MAX_SECONDS
from .banner import MAX_TEXT as BANNER_MAX_TEXT
from .banner import MIN_SECONDS as BANNER_MIN_SECONDS
from .examples import GLOBAL_EXAMPLES, all_examples_text, epilog_for, format_examples
from .listener import parse_bind, serve_stdio, serve_tcp
from .netlog import Acceptance, ConfirmedNetworkWriter, NetworkChangeLog, NetworkLogError
from .peek import Peeker
from .web import serve_http
from .protocol import LedTimeout, parse_frames, parse_hex_string
from .switch import SwitchError, TesmartSwitch, parse_input_list
from .transport import (
    DEFAULT_BAUD_RATE,
    DEFAULT_TCP_PORT,
    SerialTransport,
    TcpTransport,
    Transport,
    TransportError,
)


# --- argument parsing -------------------------------------------------------


def _bool_arg(text: str) -> bool:
    lowered = text.strip().lower()
    if lowered in {"on", "1", "true", "yes", "enable", "enabled", "unmute"}:
        return True
    if lowered in {"off", "0", "false", "no", "disable", "disabled", "mute"}:
        return False
    raise argparse.ArgumentTypeError(f"expected on/off, got {text!r}")


def _led_timeout_arg(text: str) -> LedTimeout:
    try:
        return LedTimeout.from_text(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def _only_arg(text: str) -> tuple[int, ...]:
    try:
        return parse_input_list(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def _bind_arg(text: str) -> tuple[str, int]:
    try:
        return parse_bind(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


class _ClientNameAction(argparse.Action):
    """Store a client listener name for ``--mdns-name`` or ``--mesh-group-name``.

    Both flags write the same ``mdns_name`` value, because a client follows a
    listener by one name: an instance name (sticky) or a mesh group name (follows
    whoever is proxy). Giving both with different values is an error.
    """

    def __call__(self, parser, namespace, values, option_string=None):
        new = str(values).strip()
        current = getattr(namespace, self.dest, None)
        if current and str(current).strip().casefold() != new.casefold():
            parser.error(
                f"{option_string} {new!r} conflicts with the listener name already given "
                f"({current!r}); use only one of --mdns-name and --mesh-group-name"
            )
        setattr(namespace, self.dest, new)


_RAW = argparse.RawDescriptionHelpFormatter
_SHARED: list[argparse.ArgumentParser] = []


def _shared_flags() -> argparse.ArgumentParser:
    """``--debug`` and ``--version``, accepted before or after the command.

    ``default=SUPPRESS`` so a subparser does not clear a ``--debug`` that was
    already set on the main parser.
    """
    shared = argparse.ArgumentParser(add_help=False)
    shared.add_argument(
        "--debug",
        action="store_true",
        default=argparse.SUPPRESS,
        help="print the chosen listener address and connection errors on the console",
    )
    shared.add_argument(
        "--netdebug",
        action="store_true",
        default=argparse.SUPPRESS,
        help="with --debug, also print local interfaces, the default-route source, "
        "and saved host/via settings",
    )
    shared.add_argument(
        "--version",
        action="version",
        version=f"tesmartctl {package_version()}",
        help="print the tesmartctl version and exit",
    )
    return shared


def _add(sub: argparse._SubParsersAction, name: str, help: str, **kwargs: object) -> argparse.ArgumentParser:
    """``add_parser`` with the command's worked examples appended to ``--help``."""
    return sub.add_parser(
        name,
        help=help,
        epilog=epilog_for(name),
        formatter_class=_RAW,
        parents=_SHARED,
        **kwargs,
    )


def build_parser() -> argparse.ArgumentParser:
    shared = _shared_flags()
    _SHARED[:] = [shared]
    parser = argparse.ArgumentParser(
        prog="tesmartctl",
        description="Control a TESmart 8x1 / 16x1 HDMI switch over LAN or RS232.",
        epilog="examples:\n" + format_examples(GLOBAL_EXAMPLES),
        formatter_class=_RAW,
        parents=[shared],
    )
    conn = parser.add_argument_group(
        "connection",
        "Precedence: flag > env file > environment variable > default. "
        "Persist defaults with `tesmartctl config set`.",
    )
    conn.add_argument(
        "--host", default=None,
        help=f"switch IP/hostname (default {config.DEFAULT_HOST}, env TESMART_HOST)",
    )
    conn.add_argument(
        "--port", type=int, default=None,
        help=f"TCP port (default {DEFAULT_TCP_PORT}, env TESMART_PORT)",
    )
    conn.add_argument(
        "--serial", default=None,
        help="serial device (e.g. /dev/tty.usbserial-xxx); overrides --host (env TESMART_SERIAL)",
    )
    conn.add_argument("--baud", type=int, default=DEFAULT_BAUD_RATE, help=argparse.SUPPRESS)
    conn.add_argument(
        "--inputs", type=int, default=None,
        help=f"number of inputs on the switch (default {config.DEFAULT_INPUTS}, env TESMART_INPUTS)",
    )
    conn.add_argument(
        "--env-file", default=None,
        help=f"settings file (default {config.DEFAULT_ENV_FILE}, env {config.ENV_FILE_VAR})",
    )
    conn.add_argument(
        "--timeout", type=float, default=1.5,
        help="seconds to wait for a reply (default 1.5)",
    )
    conn.add_argument(
        "--via",
        default=None,
        metavar="auto|URL",
        help="talk through an HTTP listener instead of the switch: "
             "'auto' browses mDNS (_wbevan-tesmart._tcp), or pass http://host:port",
    )
    conn.add_argument(
        "--mdns-name", "--mesh-group-name",
        dest="mdns_name",
        action=_ClientNameAction,
        default=None,
        metavar="NAME",
        help="with --via auto: which listener to use when several exist. Give an instance "
             "name to stay on that host, or a mesh group name (e.g. OfficeHDMI-mesh) to "
             "follow whichever host is proxy. Both flags are the same; "
             f"env {config.MDNS_NAME_KEY} is the saved default",
    )
    parser.add_argument("--json", action="store_true", help="emit machine-readable JSON")

    sub = parser.add_subparsers(dest="command", required=True, metavar="<command>")

    _add(sub, "status", "show every readable parameter").add_argument(
        "--no-network", action="store_true", help="skip the ASCII network-config queries"
    )

    p_input = _add(sub, "input", "get or set the active input")
    p_input.add_argument("number", nargs="?", help="input to select (1-N or a local name), or 'next' to rotate; omit to read")
    p_input.add_argument("--no-verify", action="store_true", help="do not read back after switching")
    p_input.add_argument(
        "--only", type=_only_arg, default=None, metavar="LIST",
        help="with 'next', rotate only through these inputs, e.g. 1,2,4",
    )

    p_rotate = _add(
        sub, "rotate",
        "switch to the next input (wraps after the last; the switch cannot report which inputs have a signal)",
    )
    p_rotate.add_argument(
        "--only", type=_only_arg, default=None, metavar="LIST",
        help="rotate only through these inputs, e.g. 1,2,4",
    )
    p_rotate.add_argument(
        "--save", action="store_true",
        help="store --only as the rotate cycle used by later rotate commands and by status",
    )
    p_rotate.add_argument(
        "--clear", action="store_true",
        help="forget the saved cycle so rotate walks every input; does not change the switch",
    )

    for step_name, step_help in (
        ("next", "move to the next input in the saved cycle"),
        ("previous", "move to the previous input in the saved cycle"),
    ):
        step = _add(sub, step_name, step_help)
        step.add_argument(
            "--only", type=_only_arg, default=None, metavar="LIST",
            help="use this list for this step only; does not change the saved cycle",
        )

    p_peek = _add(sub, "peek", "show another input for a few seconds, then come back (not a cycle)")
    p_peek.add_argument("number", help="input to look at (1-N or a local name)")
    p_peek.add_argument(
        "--seconds", type=int, default=None, metavar="S",
        help=f"how long to stay there (default {config.DEFAULT_PEEK_SECONDS}, or the saved value)",
    )
    p_peek.add_argument("--save", action="store_true", help="store --seconds as the default for later peeks")

    p_disable = _add(sub, "disable", "ignore an input for selection, peek, and next/previous")
    p_disable.add_argument("input", help="input number (1-N) or a local name")
    p_enable = _add(sub, "enable", "allow an input for selection, peek, and next/previous")
    p_enable.add_argument("input", help="input number (1-N) or a local name")

    p_cycle = _add(sub, "cycle", "choose the inputs to cycle and whether that happens automatically or by next/previous")
    cycle_sub = p_cycle.add_subparsers(dest="cycle_command", required=True, metavar="<show|inputs|mode|clear|run>")
    cycle_sub.add_parser("show", help="print the saved cycle, mode, and interval")
    p_cycle_inputs = cycle_sub.add_parser("inputs", help="save the inputs next/previous/automatic walk, e.g. 1,2,4")
    p_cycle_inputs.add_argument("list", type=_only_arg, help="comma-separated inputs, e.g. 1,2,4")
    p_cycle_mode = cycle_sub.add_parser("mode", help="manual (next/previous) or automatic (timed)")
    p_cycle_mode.add_argument("mode", choices=["manual", "automatic", "auto"])
    p_cycle_mode.add_argument("--every", type=int, metavar="SECONDS", help="seconds between steps when mode is automatic")
    cycle_sub.add_parser("clear", help="forget the saved input list; the cycle becomes every input")
    cycle_sub.add_parser("run", help="step through the saved inputs on the timer (mode must be automatic)")

    _add(sub, "buzzer", "mute/unmute the buzzer (write-only)").add_argument(
        "state", type=_bool_arg, help="on|off"
    )
    _add(sub, "led", "set front-panel LED timeout (write-only)").add_argument(
        "timeout", type=_led_timeout_arg, help="never|10|30"
    )
    _add(sub, "autodetect", "enable/disable auto input detection (write-only)").add_argument(
        "state", type=_bool_arg, help="on|off"
    )

    p_net = _add(sub, "net", "read or write LAN settings (ASCII protocol)")
    net_sub = p_net.add_subparsers(dest="net_command", required=True, metavar="<show|set>")
    net_sub.add_parser("show", help="read IP, port, gateway, mask")
    p_net_set = net_sub.add_parser(
        "set", help="write LAN settings (applied after power cycle)",
        epilog=epilog_for("net set"), formatter_class=_RAW,
    )
    p_net_set.add_argument("--ip", help="new IP address for the switch")
    p_net_set.add_argument("--tcp-port", dest="net_port", help="TCP listen port for the switch itself")
    p_net_set.add_argument("--gateway", help="default gateway, e.g. 192.168.1.1")
    p_net_set.add_argument("--mask", help="subnet mask, e.g. 255.255.255.0")
    p_net_set.add_argument(
        "--yes", action="store_true",
        help="required: you accept that a bad value can make the switch unreachable, that only RS232 can "
             "recover it, and that you do this at your own risk with no liability on this software. "
             "The current and new settings are recorded in network-changes.jsonl beside the env file "
             "before anything is written",
    )
    p_net_set.add_argument(
        "--save-default", action="store_true",
        help="after the switch acknowledges, store the new --ip (and --tcp-port) as the CLI default",
    )

    p_cfg = _add(sub, "config", "show or persist CLI defaults (no connection needed)")
    cfg_sub = p_cfg.add_subparsers(
        dest="config_command",
        required=True,
        metavar="<show|set|unset|path|export|import>",
    )
    cfg_sub.add_parser("show", help="print effective settings and where each came from")
    cfg_sub.add_parser("path", help="print the env file location")
    p_cfg_set = cfg_sub.add_parser(
        "set", help="persist a default, e.g. `config set host 192.168.1.50`",
        epilog=epilog_for("config set"), formatter_class=_RAW,
    )
    p_cfg_set.add_argument("name", choices=sorted(config.SETTINGS))
    p_cfg_set.add_argument("value")
    cfg_sub.add_parser("unset", help="remove a persisted default").add_argument(
        "name", choices=sorted(config.SETTINGS)
    )
    p_cfg_export = cfg_sub.add_parser(
        "export",
        help="write a portable JSON dump of this listener (env file, messages, kit prefs)",
        epilog=epilog_for("config export"),
        formatter_class=_RAW,
    )
    p_cfg_export.add_argument(
        "file",
        nargs="?",
        default="-",
        help="output path (default: write JSON to stdout)",
    )
    p_cfg_export.add_argument(
        "--no-kit",
        action="store_true",
        help="omit kit.json look/feel prefs from the dump",
    )
    p_cfg_import = cfg_sub.add_parser(
        "import",
        help="replace this computer's env file (and kit prefs) from a portable JSON dump",
        epilog=epilog_for("config import"),
        formatter_class=_RAW,
    )
    p_cfg_import.add_argument("file", help="path to a tesmartctl-config JSON file")
    p_cfg_import.add_argument(
        "--merge",
        action="store_true",
        help="keep existing env keys that the dump does not set (default: replace the env file)",
    )
    p_cfg_import.add_argument(
        "--no-kit",
        action="store_true",
        help="do not write kit.json even if the dump includes kit prefs",
    )

    p_name = _add(sub, "name", "label an input locally (stored in the env file, not on the switch)")
    name_sub = p_name.add_subparsers(dest="name_command", required=True, metavar="<list|set|unset>")
    name_sub.add_parser("list", help="show saved input names")
    p_name_set = name_sub.add_parser(
        "set", help="name an input, e.g. `name set 2 Office`",
        epilog=epilog_for("name set"), formatter_class=_RAW,
    )
    p_name_set.add_argument("number", type=int, help="input number (1-N)")
    p_name_set.add_argument("label", nargs="+", help="display name; not sent to the switch")
    name_sub.add_parser("unset", help="remove a local input name").add_argument("number", type=int)

    p_banner = _add(
        sub,
        "banner",
        "show a brief LCD message via a running listen --http (kit / panel)",
    )
    p_banner.add_argument(
        "text",
        nargs="*",
        help="message to show (omit to read the last message); quote phrases with spaces",
    )
    p_banner.add_argument(
        "--seconds", "-s",
        type=int,
        default=None,
        metavar="N",
        help=f"how long to show it ({BANNER_MIN_SECONDS}-{BANNER_MAX_SECONDS}; default {BANNER_DEFAULT_SECONDS})",
    )
    p_banner.add_argument(
        "--sticky",
        action="store_true",
        help="keep showing until dismissed (ignores --seconds)",
    )
    p_banner.add_argument(
        "--from",
        dest="from_label",
        default=None,
        metavar="LABEL",
        help=f"status-line label on the kit (default {BANNER_DEFAULT_FROM}; max {BANNER_MAX_FROM} chars)",
    )
    banner_action = p_banner.add_mutually_exclusive_group()
    banner_action.add_argument(
        "--show",
        action="store_true",
        help="put the last message back on the LCD (no new text)",
    )
    banner_action.add_argument(
        "--dismiss",
        action="store_true",
        help="hide the LCD message; keep history",
    )
    banner_action.add_argument(
        "--clear",
        action="store_true",
        help="erase the last message and history",
    )
    banner_action.add_argument(
        "--history",
        action="store_true",
        help="list up to 10 recent messages (newest first)",
    )
    p_banner.add_argument(
        "--listen",
        type=int,
        default=8080,
        metavar="PORT",
        help="listener HTTP port (default 8080)",
    )
    p_banner.add_argument(
        "--url",
        default=None,
        metavar="URL",
        help="listener base URL, e.g. http://127.0.0.1:8080 (overrides --listen)",
    )

    p_raw = _add(sub, "raw", "send arbitrary hex bytes and print the reply")
    p_raw.add_argument("hex", nargs="+", help='bytes, e.g. "AA BB 03 10 00 EE"')
    p_raw.add_argument("--listen", type=float, default=None, help="seconds to collect replies")

    _add(sub, "monitor", "print the input number whenever the switch reports a change")

    _add(sub, "examples", "print worked examples for every command (no connection needed)")

    p_install = _add(
        sub,
        "install",
        "ask the questions that set up a server or a client (writes the env file only after you confirm)",
    )
    p_install.add_argument(
        "--import",
        dest="import_file",
        metavar="FILE",
        help="start from a portable config JSON (from `config export`); confirm, then adjust",
    )
    p_service = _add(
        sub,
        "service",
        "install or remove the boot service (systemd on Ubuntu, launchd on macOS; no git clone needed)",
    )
    service_sub = p_service.add_subparsers(
        dest="service_command", required=True, metavar="<install|uninstall|status|show>"
    )
    p_service_install = service_sub.add_parser(
        "install",
        help="write and enable the system unit/daemon (requires sudo)",
        epilog=epilog_for("service"),
        formatter_class=_RAW,
        parents=_SHARED,
    )
    p_service_install.add_argument(
        "--mesh",
        action="store_true",
        help="append --mesh to quickstart in the service ExecStart / ProgramArguments",
    )
    p_service_install.add_argument(
        "--mesh-instance-name",
        metavar="NAME",
        default=None,
        help="append --mesh-instance-name NAME: this listener's own name in the mesh (implies --mesh)",
    )
    p_service_install.add_argument(
        "--mesh-group-name",
        metavar="NAME",
        default=None,
        help="append --mesh-group-name NAME: the mesh group to join or create; "
             "omit for {instance}-mesh (implies --mesh)",
    )
    p_service_install.add_argument(
        "--mesh-mdns-name",
        metavar="NAME",
        default=None,
        help="deprecated: use --mesh-group-name",
    )
    p_service_install.add_argument(
        "--dry-run",
        action="store_true",
        help="print the rendered unit/plist; do not write or enable",
    )
    p_service_install.add_argument(
        "--no-start",
        action="store_true",
        help="install and enable, but do not start the listener yet",
    )
    p_service_install.add_argument(
        "--force",
        action="store_true",
        help="on Linux, allow non-Ubuntu hosts that still use systemd",
    )
    p_service_uninstall = service_sub.add_parser(
        "uninstall",
        help="stop, disable, and remove the system unit/daemon (requires sudo)",
        epilog=epilog_for("service"),
        formatter_class=_RAW,
        parents=_SHARED,
    )
    p_service_uninstall.add_argument(
        "--force",
        action="store_true",
        help="on Linux, allow non-Ubuntu hosts that still use systemd",
    )
    p_service_status = service_sub.add_parser(
        "status",
        help="show whether the boot service is loaded",
        epilog=epilog_for("service"),
        formatter_class=_RAW,
        parents=_SHARED,
    )
    p_service_status.add_argument(
        "--force",
        action="store_true",
        help="on Linux, allow non-Ubuntu hosts that still use systemd",
    )
    p_service_show = service_sub.add_parser(
        "show",
        help="print the rendered unit/plist for this host (no root required)",
        epilog=epilog_for("service"),
        formatter_class=_RAW,
        parents=_SHARED,
    )
    p_service_show.add_argument(
        "--mesh",
        action="store_true",
        help="include --mesh in the rendered ExecStart / ProgramArguments",
    )
    p_service_show.add_argument(
        "--mesh-instance-name",
        metavar="NAME",
        default=None,
        help="include --mesh-instance-name NAME: this listener's own name in the mesh (implies --mesh)",
    )
    p_service_show.add_argument(
        "--mesh-group-name",
        metavar="NAME",
        default=None,
        help="include --mesh-group-name NAME: the mesh group to join or create; "
             "omit for {instance}-mesh (implies --mesh)",
    )
    p_service_show.add_argument(
        "--mesh-mdns-name",
        metavar="NAME",
        default=None,
        help="deprecated: use --mesh-group-name",
    )
    p_quick = _add(
        sub,
        "quickstart",
        "start the HTTP listener from the address, panel, and mDNS options saved by install",
    )
    p_quick.add_argument(
        "--simulate",
        action="store_true",
        help="simulate input changes, peek, and cycle on this computer and do not talk to an HDMI switch",
    )

    p_listen = _add(sub, "listen", "stay running and accept commands to read or change the active input")
    listen_mode = p_listen.add_mutually_exclusive_group()
    listen_mode.add_argument(
        "--bind",
        default=None,
        type=_bind_arg,
        metavar="[HOST:]PORT",
        help="raw TCP, one line per command (e.g. 127.0.0.1:9753 or just 9753)",
    )
    listen_mode.add_argument(
        "--http",
        default=None,
        type=_bind_arg,
        metavar="[HOST:]PORT",
        help="HTTP with URL params, e.g. http://127.0.0.1:8080/input?set=3",
    )
    p_listen.add_argument(
        "--panel",
        action="store_true",
        help="with --http: also serve a browser control panel at /panel (off by default)",
    )
    mdns_mode = p_listen.add_mutually_exclusive_group()
    mdns_mode.add_argument(
        "--mdns",
        action="store_true",
        help="with --http: advertise via mDNS/DNS-SD (_wbevan-tesmart._tcp); needs zeroconf",
    )
    mdns_mode.add_argument(
        "--no-mdns",
        action="store_true",
        help="with --http: do not advertise (default when bound to loopback)",
    )
    p_listen.add_argument(
        "--simulate",
        action="store_true",
        help="simulate input changes, peek, and cycle on this computer and do not talk to an HDMI switch",
    )
    listen_mesh = p_listen.add_mutually_exclusive_group()
    listen_mesh.add_argument(
        "--mesh",
        action="store_true",
        help="with --http: join a mesh for this TCP switch (oldest peer owns the switch connection). "
             "Without this flag the listener stays standalone even if TESMART_HTTP_MESH=1 is in the env file",
    )
    listen_mesh.add_argument(
        "--no-mesh",
        action="store_true",
        help="with --http: force standalone (clear TESMART_HTTP_MESH for this env file)",
    )
    quick_mesh = p_quick.add_mutually_exclusive_group()
    quick_mesh.add_argument(
        "--mesh",
        action="store_true",
        help="opt in to mesh for this quickstart (required; TESMART_HTTP_MESH in the env "
             "file alone does not start mesh). Persists TESMART_HTTP_MESH=1 when used",
    )
    quick_mesh.add_argument(
        "--no-mesh",
        action="store_true",
        help="force standalone and clear TESMART_HTTP_MESH in the env file",
    )
    p_listen.add_argument(
        "--mesh-instance-name",
        default=None,
        metavar="NAME",
        help="with --mesh: this listener's own name in the mesh, unique per host "
             "(default: this computer's hostname)",
    )
    p_listen.add_argument(
        "--mesh-group-name",
        default=None,
        metavar="NAME",
        help="with --mesh: the mesh group to join, or to create when no group with that name "
             "exists yet. Omit it to get {instance}-mesh from the first proxy's instance name. "
             "A group name already used for a different switch is refused "
             "(env TESMART_HTTP_MESH_MDNS_NAME)",
    )
    p_listen.add_argument(
        "--mesh-mdns-name",
        default=None,
        metavar="NAME",
        help="deprecated: use --mesh-group-name",
    )
    p_quick.add_argument(
        "--mesh-instance-name",
        default=None,
        metavar="NAME",
        help="with --mesh: this listener's own name in the mesh, unique per host "
             "(default: the mDNS name saved by install)",
    )
    p_quick.add_argument(
        "--mesh-group-name",
        default=None,
        metavar="NAME",
        help="with --mesh: the mesh group to join, or to create when no group with that name "
             "exists yet. Omit it to get {instance}-mesh from the first proxy's instance name. "
             "A group name already used for a different switch is refused",
    )
    p_quick.add_argument(
        "--mesh-mdns-name",
        default=None,
        metavar="NAME",
        help="deprecated: use --mesh-group-name",
    )
    p_listen.add_argument(
        "--mdns-name",
        default=None,
        metavar="NAME",
        help="with --http: mDNS instance name (default: this computer's hostname; "
             "same as the global --mdns-name flag). For a mesh listener use --mesh-instance-name",
    )
    p_listen.description = (
        "Without --bind or --http, commands are read from stdin. "
        "HTTP on a non-loopback bind advertises via mDNS when zeroconf is installed "
        "(see --mdns / --no-mdns)."
    )

    p_discover = _add(
        sub,
        "discover",
        "browse the LAN for tesmartctl HTTP listeners (mDNS / DNS-SD)",
    )
    p_discover.add_argument(
        "--timeout",
        type=float,
        default=None,
        metavar="S",
        help="seconds to browse (default 2)",
    )
    p_discover.add_argument(
        "--mdns-name", "--mesh-group-name",
        dest="mdns_name",
        action=_ClientNameAction,
        default=argparse.SUPPRESS,
        metavar="NAME",
        help="only show this listener: an instance name, or a mesh group name "
        "(e.g. OfficeHDMI-mesh). Same as the global --mdns-name / --mesh-group-name flags; "
        "either position works",
    )
    p_discover.add_argument(
        "--save",
        action="store_true",
        help="remember the chosen base URL (and --mdns-name) in the env file",
    )

    p_mesh = _add(
        sub,
        "mesh",
        "show mesh status for this switch (mDNS browse and optional live /mesh)",
    )
    mesh_sub = p_mesh.add_subparsers(dest="mesh_command", required=True, metavar="<status>")
    mesh_sub.add_parser(
        "status",
        help="browse mesh peers for this TCP switch; query a live listener when --via is set",
        epilog=epilog_for("mesh status"),
        formatter_class=_RAW,
    )

    p_kit = _add(
        sub,
        "kit",
        "open the floating HDMI kit without browser chrome (needs listen --panel running)",
    )
    p_kit.add_argument(
        "url",
        nargs="?",
        default=None,
        help="full kit URL in quotes, e.g. 'http://host:8080/kit?app=1'; "
        "default http://127.0.0.1:<listen>/kit?app=1",
    )
    p_kit.add_argument(
        "--listen",
        type=int,
        default=8080,
        metavar="PORT",
        help="listener HTTP port when URL is omitted (default 8080)",
    )
    p_kit.add_argument(
        "--prefer",
        choices=("auto", "chromium", "webview"),
        default="auto",
        help="window backend: Chromium --app, pywebview, or auto (default)",
    )
    p_kit.add_argument(
        "--ports",
        type=int,
        default=None,
        metavar="N",
        help="force N input buttons for layout preview (e.g. 16); does not change the switch",
    )
    p_kit.add_argument("--width", type=int, default=None, help="window width (default fits the kit deck)")
    p_kit.add_argument("--height", type=int, default=None, help="window height (default fits the kit deck)")
    p_kit.add_argument(
        "--fresh",
        action="store_true",
        help="ignore remembered position, Always on top, view size and peek mode for this launch "
        "(use if the kit opens oddly; new changes are saved over the old ones)",
    )
    p_kit.add_argument(
        "--reset",
        action="store_true",
        help="delete saved kit prefs (~/.config/tesmartctl/kit.json) then open like --fresh "
        "(use when the window opens off-screen after unplugging a monitor)",
    )
    p_kit.add_argument(
        "--mdns-name", "--mesh-group-name",
        dest="mdns_name",
        action=_ClientNameAction,
        default=argparse.SUPPRESS,
        metavar="NAME",
        help="with --via auto: attach only to this listener. An instance name stays on "
        "that host; a mesh group name (e.g. OfficeHDMI-mesh) follows whoever is proxy. "
        "Same as the global --mdns-name / --mesh-group-name flags; either position works",
    )

    return parser


# --- helpers ----------------------------------------------------------------


def resolve_settings(args: argparse.Namespace) -> config.Settings:
    return config.resolve(
        args.env_file, host=args.host, port=args.port, serial=args.serial, inputs=args.inputs
    )


def open_transport(settings: config.Settings) -> Transport:
    if settings.serial:
        return SerialTransport(settings.serial, DEFAULT_BAUD_RATE)
    return TcpTransport(settings.host, settings.port)


def emit(args: argparse.Namespace, data: dict[str, Any], text: str) -> None:
    if args.json:
        print(json.dumps(data, indent=2))
    else:
        print(text)


def _named(number: object, name: object) -> str:
    if number is None:
        return "unknown (no reply)"
    return f"{number} ({name})" if name else str(number)


def _render_status(status: dict[str, Any]) -> str:
    lines = [f"Endpoint:      {status['endpoint']}"]
    lines.append(
        f"Active input:  {_named(status['active_input'], status.get('active_name'))} of {status['input_count']}"
    )
    if "enabled" in status or "disabled" in status:
        enabled_text, disabled_text = config.format_input_enablement(
            status.get("enabled") or [],
            status.get("disabled") or [],
            status.get("names"),
        )
        lines.append(f"Enabled:       {enabled_text}")
        lines.append(f"Disabled:      {disabled_text}")
    names = status.get("names") or {}
    if names:
        lines.append("Input names (stored locally, not on the switch):")
        for number, label in names.items():
            lines.append(f"  {number:<2} {label}")
    network = status.get("network")
    if network:
        lines.append("Network (persisted; applied after power cycle):")
        lines.append(f"  IP:          {network['ip'] or 'n/a'}")
        lines.append(f"  Port:        {network['port'] or 'n/a'}")
        lines.append(f"  Gateway:     {network['gateway'] or 'n/a'}")
        lines.append(f"  Mask:        {network['mask'] or 'n/a'}")
    if status.get("unsolicited_reports"):
        lines.append(f"Unsolicited input reports seen: {status['unsolicited_reports']}")
    rotate = status.get("rotate") or {}
    cycle = rotate.get("cycle") or []
    cycle_text = ", ".join(str(number) for number in cycle) if cycle else "none"
    chosen = "chosen inputs" if rotate.get("configured") else "all inputs"
    if rotate.get("mode") == "automatic":
        lines.append(
            f"Cycle:         automatic every {rotate.get('seconds')}s; {cycle_text} ({chosen}); start with `cycle run`"
        )
    else:
        lines.append(f"Cycle:         manual (next/previous); {cycle_text} ({chosen})")
    peek = status.get("peek") or {}
    if peek:
        lines.append(f"Peek:          {peek.get('seconds')}s on another input, then back (`peek N`)")
    last_sent = status.get("last_sent") or {}
    if any(value is not None for value in last_sent.values()):
        lines.append("Last sent (local; switch cannot report these):")
        if last_sent.get("buzzer") is not None:
            lines.append(f"  Buzzer:      {'on' if last_sent['buzzer'] else 'off'}")
        if last_sent.get("led_timeout") is not None:
            lines.append(f"  LED timeout: {last_sent['led_timeout']}")
        if last_sent.get("auto_detect") is not None:
            lines.append(f"  Auto-detect: {'on' if last_sent['auto_detect'] else 'off'}")
    else:
        lines.append("Last sent:     (none yet — buzzer / LED / auto-detect are write-only on the switch)")
    return "\n".join(lines)


# --- command handlers -------------------------------------------------------


def _names(args: argparse.Namespace) -> dict[int, str]:
    return config.read_names(args.env_file)


def cmd_status(switch: TesmartSwitch, args: argparse.Namespace) -> int:
    status = switch.read_status(include_network=not args.no_network).to_dict()
    config.apply_names(status, _names(args), include_map=True)
    status["last_sent"] = config.read_last_sent(args.env_file)
    status.update(config.input_enablement(switch.input_count, args.env_file))
    status["rotate"] = config.rotate_info(args.env_file, input_count=switch.input_count)
    status["peek"] = config.peek_info(args.env_file)
    emit(args, status, _render_status(status))
    return 0


def _ignored_disabled(args: argparse.Namespace, number: int, names: dict[int, str]) -> int:
    data = {"ignored": True, "input": number, "reason": "disabled"}
    config.apply_names(data, names)
    emit(args, data, f"Input {_named(number, names.get(number))} is disabled. Selection ignored.")
    return 0


def cmd_peek(switch: TesmartSwitch, args: argparse.Namespace) -> int:
    names = _names(args)
    number = config.resolve_named_input(args.number, input_count=switch.input_count, names=names)
    if not config.input_is_enabled(number, args.env_file):
        return _ignored_disabled(args, number, names)
    if args.save:
        if args.seconds is None:
            print("error: --save needs --seconds, for example --seconds 8 --save", file=sys.stderr)
            return 2
        config.set_peek_seconds(args.seconds, args.env_file)
    seconds = args.seconds if args.seconds is not None else config.read_peek_seconds(args.env_file)
    peeker = Peeker(switch)
    started = peeker.start(number, seconds)
    if not args.json:
        print(
            f"Peeking at {_named(started['peeked'], names.get(started['peeked']))} for {seconds}s, "
            f"then back to {_named(started['previous'], names.get(started['previous']))} (Ctrl-C returns now)",
            flush=True,
        )
    result = peeker.wait()
    data = config.apply_names(result.to_dict(), names)
    current = _named(result.active_input, data.get("active_name"))
    if result.interrupted:
        emit(args, data, f"Input was changed to {current} during the peek; left as is")
        return 1
    emit(args, data, f"Active input: {current}")
    return 0


def _emit_rotate(switch: TesmartSwitch, args: argparse.Namespace) -> int:
    if getattr(args, "clear", False):
        if args.only is not None or getattr(args, "save", False):
            print("error: --clear does not take --only or --save", file=sys.stderr)
            return 2
        path = config.clear_rotate(args.env_file)
        emit(args, {"rotate": config.rotate_info(args.env_file, input_count=switch.input_count)}, f"Cleared saved rotate cycle in {path}")
        return 0
    if getattr(args, "save", False) and args.only is None:
        print("error: --save needs --only, for example --only 1,2,4 --save", file=sys.stderr)
        return 2
    if getattr(args, "save", False):
        config.set_rotate(args.only, args.env_file, input_count=switch.input_count)
    only = args.only if args.only is not None else config.read_rotate(args.env_file)
    only = config.enabled_cycle(switch.input_count, only, args.env_file)
    previous, reported = switch.rotate(only, direction=getattr(args, "direction", 1))
    data = {"previous": previous, "requested": reported, "active_input": reported}
    config.apply_names(data, _names(args))
    current = _named(reported, data.get("active_name"))
    if reported == previous:
        emit(args, data, f"Active input: {current}")
    else:
        emit(args, data, f"Active input: {current} (was {_named(previous, data.get('previous_name'))})")
    return 0 if reported is not None else 1


def cmd_rotate(switch: TesmartSwitch, args: argparse.Namespace) -> int:
    return _emit_rotate(switch, args)


def cmd_next(switch: TesmartSwitch, args: argparse.Namespace) -> int:
    args.direction = 1
    return _emit_rotate(switch, args)


def cmd_previous(switch: TesmartSwitch, args: argparse.Namespace) -> int:
    args.direction = -1
    return _emit_rotate(switch, args)


def _cycle_summary(env_file: str | None, input_count: int) -> tuple[dict, str]:
    info = config.rotate_info(env_file, input_count=input_count)
    cycle_text = ", ".join(str(number) for number in info["cycle"])
    chosen = "chosen inputs" if info["configured"] else "all inputs"
    if info["mode"] == "automatic":
        text = f"automatic every {info['seconds']}s; {cycle_text} ({chosen})"
    else:
        text = f"manual (next/previous); {cycle_text} ({chosen})"
    return info, text


def cmd_cycle_config(args: argparse.Namespace) -> int:
    """Saved cycle settings. Does not talk to the switch."""
    settings = resolve_settings(args)
    if args.cycle_command == "show":
        info, text = _cycle_summary(args.env_file, settings.inputs)
        emit(args, {"rotate": info, "env_file": str(settings.env_file)}, text)
        return 0
    if args.cycle_command == "clear":
        path = config.clear_rotate(args.env_file)
        info, text = _cycle_summary(args.env_file, settings.inputs)
        emit(args, {"rotate": info, "env_file": str(path)}, f"Cleared saved inputs in {path}\n{text}")
        return 0
    if args.cycle_command == "inputs":
        path = config.set_rotate(args.list, args.env_file, input_count=settings.inputs)
        info, text = _cycle_summary(args.env_file, settings.inputs)
        emit(args, {"rotate": info, "env_file": str(path)}, f"Saved cycle inputs in {path}\n{text}")
        return 0
    path = config.set_cycle_mode(args.mode, args.env_file, seconds=args.every)
    info, text = _cycle_summary(args.env_file, settings.inputs)
    emit(args, {"rotate": info, "env_file": str(path)}, f"Saved cycle mode in {path}\n{text}")
    return 0


def cmd_cycle_run(switch: TesmartSwitch, args: argparse.Namespace) -> int:
    info = config.rotate_info(args.env_file, input_count=switch.input_count)
    if info["mode"] != "automatic":
        print(
            "error: cycle mode is manual. Use `next` and `previous`, or `cycle mode automatic --every 10`.",
            file=sys.stderr,
        )
        return 2
    seconds = info["seconds"] or config.DEFAULT_CYCLE_SECONDS
    cycle_text = ", ".join(str(number) for number in info["cycle"])
    print(f"Cycling {cycle_text} every {seconds}s (Ctrl-C to stop).", file=sys.stderr)
    try:
        while True:
            args.direction = 1
            args.only = None
            args.save = False
            args.clear = False
            _emit_rotate(switch, args)
            time.sleep(seconds)
    except KeyboardInterrupt:
        print(file=sys.stderr)
        return 0


def cmd_input(switch: TesmartSwitch, args: argparse.Namespace) -> int:
    if args.number is None:
        if args.only is not None:
            print("error: --only applies to 'input next' or 'rotate'", file=sys.stderr)
            return 2
        active = switch.get_active_input()
        data = {"active_input": active}
        config.apply_names(data, _names(args))
        emit(args, data, f"Active input: {_named(active, data.get('active_name'))}")
        return 0
    if args.number.lower() == "next":
        return _emit_rotate(switch, args)
    try:
        number = config.resolve_named_input(args.number, input_count=switch.input_count, names=_names(args))
    except config.ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if not config.input_is_enabled(number, args.env_file):
        return _ignored_disabled(args, number, _names(args))
    if args.only is not None:
        print("error: --only applies to 'input next' or 'rotate'", file=sys.stderr)
        return 2
    reported = switch.set_input(number, verify=not args.no_verify)
    data = {"requested": number, "active_input": reported}
    config.apply_names(data, _names(args))
    requested = _named(number, data.get("requested_name"))
    if reported is None:
        emit(args, data, f"Sent switch to input {requested} (not verified)")
    elif reported == number:
        emit(args, data, f"Active input: {_named(reported, data.get('active_name'))}")
    else:
        emit(args, data, f"Requested input {requested} but switch reports {_named(reported, data.get('active_name'))}")
        return 1
    return 0


def cmd_buzzer(switch: TesmartSwitch, args: argparse.Namespace) -> int:
    switch.set_buzzer(args.state)
    last_sent = config.update_last_sent({"buzzer": args.state}, args.env_file)
    emit(
        args,
        {"buzzer": args.state, "last_sent": last_sent},
        f"Buzzer {'unmuted' if args.state else 'muted'} (remembered locally)",
    )
    return 0


def cmd_led(switch: TesmartSwitch, args: argparse.Namespace) -> int:
    switch.set_led_timeout(args.timeout)
    described = args.timeout.describe()
    last_sent = config.update_last_sent({"led_timeout": described}, args.env_file)
    emit(
        args,
        {"led_timeout": described, "last_sent": last_sent},
        f"LED timeout set to {described} (remembered locally)",
    )
    return 0


def cmd_autodetect(switch: TesmartSwitch, args: argparse.Namespace) -> int:
    switch.set_auto_detect(args.state)
    last_sent = config.update_last_sent({"auto_detect": args.state}, args.env_file)
    emit(
        args,
        {"auto_detect": args.state, "last_sent": last_sent},
        f"Auto input detection {'enabled' if args.state else 'disabled'} (remembered locally)",
    )
    return 0


def cmd_net(switch: TesmartSwitch, args: argparse.Namespace) -> int:
    if args.net_command == "show":
        config = switch.get_network_config().to_dict()
        text = "\n".join(f"{key:<8} {value or 'n/a'}" for key, value in config.items())
        emit(args, config, text)
        return 0

    values = {k: v for k, v in (("ip", args.ip), ("port", args.net_port), ("gateway", args.gateway), ("mask", args.mask)) if v}
    if not values:
        print("error: nothing to set; pass --ip/--tcp-port/--gateway/--mask", file=sys.stderr)
        return 2
    summary = ", ".join(f"{key}={value}" for key, value in values.items())
    if not args.yes:
        print(
            f"WARNING (1 of 2): refusing to write {summary} without --yes.\n"
            f"{notices.network_risk_text()}\n"
            "Re-run with --yes to accept this and continue.",
            file=sys.stderr,
        )
        return 2
    print(
        f"WARNING (2 of 2): writing {summary} to the switch now.\n{notices.network_risk_text()}",
        file=sys.stderr,
    )
    # The acceptance is logged (current and new settings) before the switch is touched.
    writer = ConfirmedNetworkWriter(NetworkChangeLog(args.env_file))
    try:
        confirmed = writer.write(switch, values, Acceptance.from_cli())
    except NetworkLogError as exc:
        print(f"error: {exc}\nNothing was written to the switch.", file=sys.stderr)
        return 1
    result = confirmed.result
    for warning in confirmed.warnings:
        print(f"warning: {warning}", file=sys.stderr)
    lines = []
    for key in values:
        ack = "OK" if result.acknowledged.get(key) else "NO ACK"
        check = "stored" if result.verified.get(key) else "MISMATCH"
        lines.append(f"{key:<8} {ack:<7} read back: {result.stored.get(key) or 'n/a':<18} {check}")
    if result.all_verified:
        lines.append("Confirmed: the switch reports the new values. " + notices.NETWORK_AFTER_WRITE)
    else:
        lines.append(
            "NOT confirmed: the read-back differs from what was requested. Do not power-cycle until "
            "`net show` reports the values you expect."
        )
    saved: dict[str, str] = {}
    if args.save_default and result.all_verified:
        if args.ip:
            saved["host"] = args.ip
        if args.net_port:
            saved["port"] = args.net_port
        for name, value in saved.items():
            path = config.set_default(name, value, args.env_file)
        if saved:
            lines.append(f"Saved default {', '.join(f'{k}={v}' for k, v in saved.items())} to {path}")
    elif args.save_default:
        lines.append("Not saving defaults because the switch did not confirm every value.")
    lines.append(f"Confirmation log: {confirmed.log_file} (change {confirmed.change_id})")
    data = result.to_dict()
    data["saved_defaults"] = saved
    data["confirmation_log"] = confirmed.log_summary()
    emit(args, data, "\n".join(lines))
    return 0 if result.all_verified else 1


def cmd_raw(switch: TesmartSwitch, args: argparse.Namespace) -> int:
    payload = parse_hex_string(" ".join(args.hex))
    reply = switch.send_raw(payload, listen=args.listen)
    frames, rest = parse_frames(reply)
    data = {
        "sent": payload.hex(" ").upper(),
        "received": reply.hex(" ").upper(),
        "frames": [{"command": f"0x{f.command:02X}", "value": f"0x{f.value:02X}", "terminator": f"0x{f.terminator:02X}"} for f in frames],
        "ascii": rest.decode("ascii", errors="replace") if rest else "",
    }
    lines = [f"Sent:     {data['sent']}", f"Received: {data['received'] or '(nothing)'}"]
    for frame in frames:
        note = f" -> input {frame.input_number}" if frame.is_input_report else ""
        lines.append(f"  frame cmd=0x{frame.command:02X} value=0x{frame.value:02X} term=0x{frame.terminator:02X}{note}")
    if rest:
        lines.append(f"  ascii: {data['ascii']!r}")
    emit(args, data, "\n".join(lines))
    return 0


def cmd_monitor(switch: TesmartSwitch, args: argparse.Namespace) -> int:
    print(f"Listening on {switch.endpoint} for input changes (Ctrl-C to stop)...", file=sys.stderr)
    try:
        for number in switch.monitor():
            emit(args, {"active_input": number}, f"Active input: {number}")
            sys.stdout.flush()
    except KeyboardInterrupt:
        pass
    return 0


def _cli_mesh_flag(args: argparse.Namespace, *, listen: bool = False) -> bool | None:
    """Resolve ``--mesh`` / ``--no-mesh`` for serve_http.

    Mesh is a confirmed opt-in: only an explicit ``--mesh`` enables it for
    ``listen`` and ``quickstart``. A leftover ``TESMART_HTTP_MESH=1`` in the env
    file must not start mesh. ``--no-mesh`` → False (and clears the env flag at
    the call site). ``listen`` is unused but kept for call-site clarity.
    """
    del listen  # both listen and quickstart require explicit --mesh
    if getattr(args, "no_mesh", False):
        return False
    if getattr(args, "mesh", False):
        return True
    return False


def _resolve_mesh_names(args: argparse.Namespace, *, mesh_on: bool):
    """Resolve instance and group names for ``listen`` / ``quickstart``.

    ``--mesh-instance-name`` and ``--mesh-group-name`` are the supported flags.
    The old ``--mdns-name`` (for a mesh listener) and ``--mesh-mdns-name`` still
    work, but print a warning that names the flag to move to. A new flag that
    contradicts its old equivalent is an error.
    """
    from .mesh import MeshError, resolve_mesh_names

    try:
        names = resolve_mesh_names(
            mesh_on=mesh_on,
            instance_name=getattr(args, "mesh_instance_name", None),
            group_name=getattr(args, "mesh_group_name", None),
            legacy_instance_name=getattr(args, "mdns_name", None),
            legacy_group_name=getattr(args, "mesh_mdns_name", None),
        )
    except MeshError as exc:
        raise SystemExit(f"error: {exc}") from exc
    for message in names.warnings:
        print(f"warning: {message}", file=sys.stderr)
    return names


def cmd_quickstart(args: argparse.Namespace) -> int:
    """Open the switch and serve HTTP using the listener saved by install.

    When that listener is not saved, ask to run ``install`` and then start.
    """
    from .install import run_install
    from .mesh import mesh_enabled
    from .quickstart import Quickstart, run_quickstart

    def configure() -> int:
        return run_install(env_file=args.env_file, settings=resolve_settings(args))

    def serve(ready: Quickstart) -> int:
        settings = resolve_settings(args)
        mesh_flag = _cli_mesh_flag(args)
        if mesh_flag is False and getattr(args, "no_mesh", False):
            from .mesh import write_mesh_enabled

            write_mesh_enabled(False, args.env_file)
        # quickstart: mesh only with explicit --mesh (never infer from env)
        use_mesh = mesh_enabled(args.env_file, flag=True if mesh_flag else False)
        names = _resolve_mesh_names(args, mesh_on=use_mesh)
        # Standalone quickstart keeps the mDNS name saved by install; only a mesh
        # listener takes its instance name from the command line.
        instance_name = (names.instance_name if use_mesh else None) or ready.mdns_name

        def open_live():
            transport = open_transport(settings)
            # Keep the transport open for the life of the listener; serve_http
            # owns the switch until exit. Store on the switch for close later.
            switch = TesmartSwitch(transport, input_count=settings.inputs, reply_timeout=args.timeout)
            switch._mesh_owned_transport = transport  # type: ignore[attr-defined]
            return switch

        if getattr(args, "simulate", False):
            from .simulate import SimulatedSwitch

            switch = SimulatedSwitch(input_count=settings.inputs)
            try:
                return serve_http(
                    switch,
                    ready.host,
                    ready.port,
                    args.env_file,
                    panel_enabled=ready.panel,
                    mdns=ready.mdns,
                    mdns_name=instance_name,
                    mesh=True if use_mesh else False,
                    mesh_mdns_name=names.group_name,
                    open_switch=lambda: SimulatedSwitch(input_count=settings.inputs),
                )
            finally:
                switch.close()
        if use_mesh:
            return serve_http(
                None,
                ready.host,
                ready.port,
                args.env_file,
                panel_enabled=ready.panel,
                mdns=ready.mdns,
                mdns_name=instance_name,
                mesh=True,
                mesh_mdns_name=names.group_name,
                open_switch=open_live,
            )
        with open_transport(settings) as transport:
            switch = TesmartSwitch(transport, input_count=settings.inputs, reply_timeout=args.timeout)
            return serve_http(
                switch,
                ready.host,
                ready.port,
                args.env_file,
                panel_enabled=ready.panel,
                mdns=ready.mdns,
                mdns_name=ready.mdns_name,
                mesh=False,
                mesh_mdns_name=None,
            )

    return run_quickstart(args.env_file, configure=configure, serve=serve)


def cmd_listen(switch: TesmartSwitch | None, args: argparse.Namespace) -> int:
    if args.http is not None:
        host, port = args.http
        if args.mdns:
            mdns: bool | None = True
        elif args.no_mdns:
            mdns = False
        else:
            mdns = None
        # listen: --mesh required to join; env alone must not pull a standalone
        # process into the mesh. --no-mesh clears the persisted env flag.
        mesh_flag = _cli_mesh_flag(args, listen=True)
        if mesh_flag is False and getattr(args, "no_mesh", False):
            from .mesh import write_mesh_enabled

            write_mesh_enabled(False, args.env_file)
        names = _resolve_mesh_names(args, mesh_on=bool(mesh_flag))
        return serve_http(
            switch,
            host,
            port,
            args.env_file,
            panel_enabled=args.panel,
            mdns=mdns,
            mdns_name=names.instance_name,
            mesh=True if mesh_flag else False,
            mesh_mdns_name=names.group_name,
            open_switch=getattr(args, "_open_switch", None),
        )
    if getattr(switch, "simulated", False):
        print(
            "Simulated switch: input changes, peek, and cycle stay on this computer "
            "and are not sent to an HDMI switch.",
            file=sys.stderr,
        )
    if args.mdns or args.no_mdns:
        raise SystemExit("--mdns / --no-mdns need --http")
    if args.panel:
        raise SystemExit("--panel needs --http PORT")
    if args.bind is None:
        return serve_stdio(switch, as_json=args.json, env_file=args.env_file)
    host, port = args.bind
    return serve_tcp(switch, host, port, as_json=args.json, env_file=args.env_file)


def cmd_mesh(args: argparse.Namespace) -> int:
    """Mesh membership for this computer's switch (no switch TCP required)."""
    from . import via_client
    from .mdns import DEFAULT_BROWSE_TIMEOUT, MdnsError, browse
    from .mesh import (
        MeshError,
        format_mesh_status_text,
        mesh_enabled,
        peer_from_listener,
        same_switch,
        same_switch_standalones,
        switch_id_from_env,
    )

    if args.mesh_command != "status":
        print(f"error: unknown mesh command {args.mesh_command!r}", file=sys.stderr)
        return 2

    try:
        switch_id = switch_id_from_env(args.env_file)
    except MeshError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    local_enabled = mesh_enabled(args.env_file)
    timeout = float(args.timeout) if args.timeout is not None else DEFAULT_BROWSE_TIMEOUT
    peers: list[dict] = []
    services: list = []
    browse_error: str | None = None
    try:
        services = browse(timeout=timeout)
        for service in services:
            peer = peer_from_listener(service)
            if peer is None:
                continue
            if same_switch(peer["switch_id"], switch_id):
                peers.append(peer)
    except MdnsError as exc:
        browse_error = str(exc)

    conflicts = same_switch_standalones(services, switch_id=switch_id)

    live: dict | None = None
    live_url: str | None = None
    live_error: str | None = None
    via = getattr(args, "via", None)
    if via:
        try:
            live_url = via_client.resolve_base_url(
                via=via,
                mdns_name=args.mdns_name,
                env_file=args.env_file,
                timeout=max(timeout, 2.0),
                remember=False,
            )
            live = via_client.request_json(live_url, "/mesh", timeout=8.0)
        except Exception as exc:  # noqa: BLE001 - surface as status text
            live_error = str(exc)
    elif peers:
        from .mesh import prefer_live_peer_url

        # Prefer a listener on this computer so LIVE matches where the CLI runs;
        # otherwise the advertised proxy (mesh-wide view).
        live_url = prefer_live_peer_url(peers)
        if live_url:
            try:
                live = via_client.request_json(live_url, "/mesh", timeout=8.0)
            except Exception as exc:  # noqa: BLE001
                live_error = str(exc)

    live_peers = list((live or {}).get("peers") or [])
    # Unique mesh members: prefer the live snapshot; fall back to mDNS browse.
    member_count = len(live_peers) if live_peers else len(peers)
    only_member = member_count == 1
    mesh_mdns = str((live or {}).get("mesh_mdns_name") or "").strip() or None
    if not mesh_mdns:
        for peer in peers:
            name = str(peer.get("mesh_mdns_name") or "").strip()
            if name:
                mesh_mdns = name
                break
    payload = {
        "switch_id": switch_id,
        "local_mesh_enabled": local_enabled,
        "mesh_mdns_name": mesh_mdns,
        "peers": peers,
        "peer_count": len(peers),
        "member_count": member_count,
        "only_member": only_member,
        "live": live,
        "live_url": live_url,
        "conflicts": [
            {
                "instance_name": item.instance_name,
                "base_url": item.base_url,
                "switch_id": switch_id,
            }
            for item in conflicts
        ],
    }
    if browse_error:
        payload["browse_error"] = browse_error
    if live_error:
        payload["live_error"] = live_error

    if args.json:
        emit(args, payload, "")
        return 0 if live_error is None or live is not None else 1

    text = format_mesh_status_text(
        switch_id=switch_id,
        local_enabled=local_enabled,
        services=services,
        peers=peers,
        live=live,
        live_url=live_url,
        browse_error=browse_error,
        live_error=live_error,
    )
    emit(args, payload, text)
    return 0 if (live is not None or peers or local_enabled) and live_error is None else (0 if not live_error else 1)


def cmd_discover(args: argparse.Namespace) -> int:
    """Browse for HTTP listeners. Does not need a switch connection."""
    from . import via_client
    from .mdns import DEFAULT_BROWSE_TIMEOUT, MdnsError, pick_listener

    timeout = float(args.timeout) if args.timeout is not None else DEFAULT_BROWSE_TIMEOUT
    try:
        services = via_client.discover_services(name=args.mdns_name, timeout=timeout)
    except MdnsError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if not services:
        print("error: no tesmartctl HTTP listeners found on the LAN", file=sys.stderr)
        return 1
    payload = {
        "listeners": [item.to_dict() for item in services],
        "count": len(services),
    }
    if args.save:
        try:
            chosen = pick_listener(
                services,
                name=args.mdns_name,
                prefer_url=config.read_client_via_url(args.env_file),
            )
        except MdnsError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        path = config.remember_client_listener(
            chosen.base_url,
            args.env_file,
            mdns_name=chosen.instance_name,
        )
        payload["saved"] = {"via": chosen.base_url, "mdns_name": chosen.instance_name, "env_file": str(path)}
    from .mdns import (
        describe_listener,
        discover_switch_conflicts,
        format_discover_text,
        group_discover_listeners,
    )

    grouped = group_discover_listeners(services)
    conflicts = discover_switch_conflicts(grouped)
    payload["mesh"] = [
        {
            "mesh_name": group.get("mesh_name"),
            "switch_id": group.get("switch_id"),
            "alias": group["alias"].to_dict() if group.get("alias") is not None else None,
            "members": [item.to_dict() for item in group.get("members") or []],
        }
        for group in grouped.get("mesh") or []
    ]
    payload["standalone"] = []
    for item in grouped.get("standalone") or []:
        entry = item.to_dict()
        hit = conflicts.get(item.instance_name)
        if hit:
            entry["conflict"] = hit
        payload["standalone"].append(entry)
    if conflicts:
        payload["switch_conflicts"] = [
            {
                "instance_name": name,
                "switch_id": info["switch_id"],
                "mesh_name": info["mesh_name"],
            }
            for name, info in sorted(conflicts.items())
        ]

    if args.json:
        emit(args, payload, "")
        return 0

    from .debug import log

    for item in services:
        log(f"browse {describe_listener(item)}")
    lines = [format_discover_text(services)]
    if args.save and payload.get("saved"):
        saved = payload["saved"]
        lines.append(
            f"Saved via={saved['via']} mdns_name={saved['mdns_name']} in {saved['env_file']}"
        )
    emit(args, payload, "\n".join(lines))
    return 0


def cmd_kit(args: argparse.Namespace) -> int:
    """Open /kit without browser chrome. Does not need a switch connection."""
    from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

    from . import kit_prefs, kit_window

    fresh = bool(args.fresh or args.reset)
    if args.reset:
        try:
            path = kit_prefs.KitPrefs.reset_file()
        except OSError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        print(f"Cleared kit prefs ({path})", file=sys.stderr)

    discover = False
    if (args.url or "").strip():
        url = args.url.strip()
    else:
        base, discover = _kit_listener_base(args)
        if base:
            url = f"{base}/kit?app=1"
        else:
            url = "http://127.0.0.1:9/kit?app=1"
            discover = True
    if discover and "discover=" not in url:
        sep = "&" if "?" in url else "?"
        url = f"{url}{sep}discover=1"
    if not url.startswith(("http://", "https://")):
        raise SystemExit("kit URL must be an absolute http(s) address")
    if "app=1" not in url and "app=" not in url:
        sep = "&" if "?" in url else "?"
        url = f"{url}{sep}app=1"
    if args.ports is not None and (args.ports < 8 or args.ports > 32):
        raise SystemExit("--ports must be between 8 and 32")
    mdns_name = (getattr(args, "mdns_name", None) or "").strip()
    # --via auto is bound to a name even when it comes from the env file.
    # The kit URL has to carry it so a later reconnect can reject a different one.
    if not mdns_name and (getattr(args, "via", None) or "").strip().lower() == "auto":
        mdns_name = (config.read_client_mdns_name(getattr(args, "env_file", None)) or "").strip()
    kit_debug = bool(getattr(args, "debug", False) or getattr(args, "netdebug", False))
    if args.ports is not None or fresh or mdns_name or kit_debug:
        parts = urlsplit(url)
        query = dict(parse_qsl(parts.query, keep_blank_values=True))
        if args.ports is not None:
            query["ports"] = str(args.ports)
        if fresh:
            query["fresh"] = "1"
        if mdns_name:
            query["mdns"] = mdns_name
        if kit_debug:
            # Level 2 dumps full /api/state JSON on every poll (see kit.js).
            query["debug"] = "2"
        url = urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment))
    width = args.width if args.width is not None else kit_window.DEFAULT_WIDTH
    height = args.height if args.height is not None else kit_window.DEFAULT_HEIGHT
    try:
        # Webview owns this process (Cocoa needs the main thread). Chromium returns.
        from .debug import log

        log(f"kit url {url} discover={discover}")
        if kit_debug:
            kit_window._probe_live(url, timeout=max(float(args.timeout), 2.0))
        result = kit_window.open_kit_window(
            url,
            width=width,
            height=height,
            prefer=args.prefer,
            block=True,
            fresh=fresh,
            debug=kit_debug,
            netdebug=bool(getattr(args, "netdebug", False)),
        )
    except kit_window.KitWindowError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        # Quit the Dock kit window (macOS) so Ctrl-C does not leave it orphaned.
        if sys.platform == "darwin":
            try:
                from . import kit_macos

                kit_macos.quit_kit_app()
            except (OSError, ImportError):
                pass
        print(file=sys.stderr)
        return 0
    # Stay quiet on success — the window is the feedback. Still emit JSON when asked.
    if getattr(args, "json", False):
        emit(args, result, "")
    return 0


def _kit_listener_base(args: argparse.Namespace) -> tuple[str | None, bool]:
    """Listener base for ``tesmartctl kit``, and whether to keep browsing.

    ``--via auto`` stays in discover mode for the life of the window, including
    when the first browse already found a listener. If that listener later
    stops, the kit browses again and follows the same mDNS name to a new host
    or port without a client restart. A typed ``--via http://…`` URL does not.
    """
    via = (getattr(args, "via", None) or "").strip().lower()
    if via != "auto":
        return _listener_base_url(args, default_port=args.listen), False
    from . import config, via_client
    from .mdns import MdnsError

    try:
        base = via_client.resolve_base_url(
            via="auto",
            mdns_name=args.mdns_name,
            env_file=args.env_file,
            timeout=max(float(args.timeout), 2.0),
        )
    except MdnsError as exc:
        from .debug import log

        saved = (config.read_client_via_url(args.env_file) or "").strip().rstrip("/") or None
        # Never hand a dead sticky via to the boot deck — it sits on
        # "Connection refused" for that host forever. Discover with no target.
        if saved:
            from .kit_window import _probe_live

            ok, _detail = _probe_live(f"{saved}/kit", timeout=0.8)
            if ok:
                log(f"browse failed: {exc}; using reachable saved via {saved}")
                return saved, True
            log(f"browse failed: {exc}; ignoring dead saved via {saved}")
        else:
            log(f"browse failed: {exc}; waiting for advertise")
        print(
            "listener not advertising; the kit will stay open and attach when it appears",
            file=sys.stderr,
        )
        return None, True
    return base, True


def _listener_base_url(args: argparse.Namespace, *, default_port: int | None = None) -> str:
    """Resolve banner/kit listener URL: explicit --url, --via, else loopback."""
    raw = (getattr(args, "url", None) or "").strip()
    if raw:
        if not raw.startswith(("http://", "https://")):
            raise SystemExit("URL must be an absolute http(s) address")
        return raw.rstrip("/")
    via = getattr(args, "via", None)
    if via:
        from . import via_client
        from .mdns import MdnsError

        try:
            return via_client.resolve_base_url(
                via=via,
                mdns_name=args.mdns_name,
                env_file=args.env_file,
                timeout=max(float(args.timeout), 2.0),
            )
        except MdnsError as exc:
            raise SystemExit(f"error: {exc}") from exc
    port = default_port if default_port is not None else getattr(args, "listen", 8080)
    return f"http://127.0.0.1:{port}"


def _banner_base_url(args: argparse.Namespace) -> str:
    return _listener_base_url(args)


def _banner_request(base: str, method: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
    """GET/POST the listener ``/banner`` route (works without ``--panel``)."""
    url = f"{base}/banner"
    data = None
    headers = {"Accept": "application/json"}
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=5.0) as response:
            raw = response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            payload = json.loads(exc.read().decode("utf-8"))
            detail = str(payload.get("error") or payload)
        except (json.JSONDecodeError, UnicodeDecodeError, TypeError, AttributeError):
            detail = str(exc.reason or "")
        raise SystemExit(f"listener returned HTTP {exc.code}" + (f": {detail}" if detail else "")) from exc
    except urllib.error.URLError as exc:
        raise SystemExit(
            f"cannot reach {url} ({exc.reason}). "
            "Start `tesmartctl listen --http PORT` (add --panel for kit/panel)."
        ) from exc
    try:
        payload = json.loads(raw) if raw.strip() else {}
    except json.JSONDecodeError as exc:
        raise SystemExit(f"listener returned non-JSON from {url}") from exc
    if not isinstance(payload, dict):
        raise SystemExit(f"listener returned unexpected payload from {url}")
    return payload


def _render_banner(banner: dict[str, Any] | None) -> str:
    if not banner:
        return "No LCD message"
    text = banner.get("text") or ""
    from_label = banner.get("from") or BANNER_DEFAULT_FROM
    mode = banner.get("mode") or "timed"
    showing = banner.get("showing")
    if mode == "sticky":
        state = "showing" if showing else "hidden"
        return f"Banner [{from_label}]: {text!r} (sticky, {state})"
    remaining = banner.get("remaining")
    if showing and remaining is not None:
        return f"Banner [{from_label}]: {text!r} (timed, {remaining}s left)"
    seconds = banner.get("seconds")
    if showing:
        return f"Banner [{from_label}]: {text!r} (timed, {seconds}s)"
    return f"Banner [{from_label}]: {text!r} (timed, hidden; was {seconds}s)"


def _render_banner_history(history: list[Any]) -> str:
    if not history:
        return "No message history"
    lines: list[str] = []
    for item in history:
        if not isinstance(item, dict):
            continue
        when = item.get("at_iso") or ""
        mode = item.get("mode") or "timed"
        text = item.get("text") or ""
        from_label = item.get("from") or BANNER_DEFAULT_FROM
        if mode == "sticky":
            lines.append(f"{when}  [{from_label}] sticky  {text}")
        else:
            seconds = item.get("seconds")
            lines.append(f"{when}  [{from_label}] {seconds}s  {text}")
    return "\n".join(lines) if lines else "No message history"


def cmd_banner(args: argparse.Namespace) -> int:
    """Talks to a running ``listen --http``; does not need a switch connection."""
    text = " ".join(args.text).strip() if args.text else ""
    action_count = sum(bool(flag) for flag in (args.show, args.dismiss, args.clear, args.history))
    if text and action_count:
        raise SystemExit("pass a message, or one of --show / --dismiss / --clear / --history, not both")
    if args.sticky and args.seconds is not None:
        raise SystemExit("use --sticky or --seconds, not both")
    if args.seconds is not None and (args.seconds < BANNER_MIN_SECONDS or args.seconds > BANNER_MAX_SECONDS):
        raise SystemExit(f"--seconds must be between {BANNER_MIN_SECONDS} and {BANNER_MAX_SECONDS}")
    if text and len(text) > BANNER_MAX_TEXT:
        raise SystemExit(f"text must be at most {BANNER_MAX_TEXT} characters")
    from_label = getattr(args, "from_label", None)
    if from_label is not None and len(str(from_label).strip()) > BANNER_MAX_FROM:
        raise SystemExit(f"--from must be at most {BANNER_MAX_FROM} characters")
    if from_label is not None and not text and not args.show:
        raise SystemExit("--from applies when sending a message (or use --show after a message that set it)")

    base = _banner_base_url(args)
    if args.history:
        payload = _banner_request(base, "GET")
        history = payload.get("banner_history") or []
        emit(args, payload, _render_banner_history(history if isinstance(history, list) else []))
        return 0
    if args.clear:
        payload = _banner_request(base, "POST", {"clear": True})
        emit(args, payload, "Cleared LCD message and history")
        return 0
    if args.dismiss:
        payload = _banner_request(base, "POST", {"dismiss": True})
        emit(args, payload, "Dismissed LCD message")
        return 0
    if args.show:
        payload = _banner_request(base, "POST", {"show": True})
        emit(args, payload, _render_banner(payload.get("banner")))
        return 0
    if text:
        body: dict[str, Any] = {"text": text}
        if args.sticky:
            body["sticky"] = True
        elif args.seconds is not None:
            body["seconds"] = args.seconds
        if from_label is not None:
            body["from"] = str(from_label).strip()
        payload = _banner_request(base, "POST", body)
        emit(args, payload, _render_banner(payload.get("banner")))
        return 0
    if args.sticky or args.seconds is not None or from_label is not None:
        raise SystemExit("pass a message with --seconds / --sticky / --from, or omit flags to read the last message")
    payload = _banner_request(base, "GET")
    emit(args, payload, _render_banner(payload.get("banner")))
    return 0


def cmd_set_enabled(args: argparse.Namespace, *, enabled: bool) -> int:
    """Runs without a device connection. Enablement never leaves this machine."""
    settings = resolve_settings(args)
    names = config.read_names(args.env_file)
    try:
        number = config.resolve_named_input(args.input, input_count=settings.inputs, names=names)
        path = config.set_input_enabled(number, enabled, args.env_file, input_count=settings.inputs)
    except config.ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    label = names.get(number)
    who = f"Input {number}" + (f" ({label})" if label else "")
    word = "enabled" if enabled else "disabled"
    emit(
        args,
        {"input": number, "enabled": enabled, "env_file": str(path)},
        f"{who} {word}.",
    )
    return 0


def cmd_name(args: argparse.Namespace) -> int:
    """Runs without a device connection. Names never leave this machine."""
    settings = resolve_settings(args)
    if args.name_command == "list":
        names = config.read_names(args.env_file)
        data = {"names": {str(number): label for number, label in names.items()}, "env_file": str(settings.env_file)}
        if not names:
            emit(args, data, f"No input names in {settings.env_file}")
        else:
            lines = [f"{number:<2} {label}" for number, label in names.items()]
            emit(args, data, "\n".join(lines))
        return 0
    if args.name_command == "unset":
        path = config.unset_input_name(args.number, args.env_file)
        emit(args, {"removed": args.number, "env_file": str(path)}, f"Removed name for input {args.number} from {path}")
        return 0
    label = " ".join(args.label)
    path = config.set_input_name(args.number, label, args.env_file, input_count=settings.inputs)
    stored = config.lookup_name(args.number, env_file=args.env_file)
    emit(args, {"input": args.number, "name": stored, "env_file": str(path)}, f"Named input {args.number} {stored!r} in {path}")
    return 0


def cmd_config(args: argparse.Namespace) -> int:
    """Runs without a device connection."""
    if args.config_command == "path":
        print(config.env_file_path(args.env_file))
        return 0
    if args.config_command == "set":
        path = config.set_default(args.name, args.value, args.env_file)
        emit(args, {"saved": {args.name: args.value}, "env_file": str(path)}, f"Saved {args.name}={args.value} to {path}")
        return 0
    if args.config_command == "unset":
        path = config.unset_default(args.name, args.env_file)
        emit(args, {"removed": args.name, "env_file": str(path)}, f"Removed {args.name} from {path}")
        return 0
    if args.config_command == "export":
        from .config_bundle import dump_bundle, export_bundle, summarize_bundle, write_bundle

        bundle = export_bundle(args.env_file, include_kit=not args.no_kit)
        summary = summarize_bundle(bundle)
        if args.file in {None, "", "-"}:
            sys.stdout.write(dump_bundle(bundle))
            return 0
        path = write_bundle(args.file, bundle)
        emit(
            args,
            {"exported": str(path), "summary": summary, "bundle": bundle},
            f"Exported listener configuration to {path}",
        )
        return 0
    if args.config_command == "import":
        from .config_bundle import apply_bundle, load_bundle

        bundle = load_bundle(args.file)
        result = apply_bundle(
            bundle,
            args.env_file,
            include_kit=not args.no_kit,
            replace=not args.merge,
        )
        summary = result["summary"]
        lines = [
            f"Imported listener configuration into {result['env_file']}",
            f"  keys:       {result['keys']}",
            f"  messages:   {summary.get('messages', 0)}",
            f"  names:      {summary.get('names', 0)}",
            f"  callbacks:  {summary.get('callbacks', 0)}",
            f"  kit prefs:  {'written' if result['kit_written'] else 'unchanged'}",
        ]
        emit(args, result, "\n".join(lines))
        return 0
    settings = resolve_settings(args)
    data = settings.to_dict()
    width = max(
        len(name)
        for name in (*config.SETTINGS, "listen", "http port", "panel", "mdns", "client via", "client mdns")
    )
    lines = [f"Env file: {settings.env_file}{'' if settings.env_file.exists() else ' (not present)'}"]
    for name in config.SETTINGS:
        value = data[name]
        lines.append(f"  {name:<{width}}  {value if value is not None else '-':<22} ({settings.sources[name]})")
    spec = config.read_http_spec(args.env_file)
    if spec:
        data["listen"] = spec
        lines.append(f"  {'listen':<{width}}  {spec}")
        if spec != config.HTTP_OFF:
            http_port = config.read_http_port(args.env_file)
            if http_port is not None:
                data["http_port"] = http_port
                lines.append(f"  {'http port':<{width}}  {http_port}")
            panel_choice = config.read_http_panel(args.env_file)
            panel = "yes" if panel_choice is not False else "no"
            mdns_choice = config.read_http_mdns(args.env_file)
            mdns_name = config.read_mdns_name(args.env_file)
            if mdns_choice and mdns_name:
                mdns_text = mdns_name
            elif mdns_choice is False:
                mdns_text = "off"
            else:
                mdns_text = "-"
            data["panel"] = panel
            data["mdns"] = mdns_text
            lines.append(f"  {'panel':<{width}}  {panel}")
            lines.append(f"  {'mdns':<{width}}  {mdns_text}")
    if config.client_connection_active(args.env_file):
        client_via = config.read_client_via_url(args.env_file) or "-"
        client_name = config.read_client_mdns_name(args.env_file) or "-"
        data["client_via"] = client_via
        data["client_mdns"] = client_name
        lines.append(f"  {'client via':<{width}}  {client_via}")
        lines.append(f"  {'client mdns':<{width}}  {client_name}")
    emit(args, data, "\n".join(lines))
    return 0


HANDLERS = {
    "status": cmd_status,
    "input": cmd_input,
    "rotate": cmd_rotate,
    "next": cmd_next,
    "previous": cmd_previous,
    "peek": cmd_peek,
    "cycle": cmd_cycle_run,
    "buzzer": cmd_buzzer,
    "led": cmd_led,
    "autodetect": cmd_autodetect,
    "net": cmd_net,
    "raw": cmd_raw,
    "monitor": cmd_monitor,
    "listen": cmd_listen,
}


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    from .debug import log, log_network, set_enabled, set_netdebug

    netdebug = bool(getattr(args, "netdebug", False))
    debugging = bool(getattr(args, "debug", False)) or netdebug
    set_enabled(debugging)
    set_netdebug(netdebug)
    if debugging:
        log(f"tesmartctl {package_version()} python {sys.version.split()[0]} {sys.platform}")
    if netdebug:
        log_network(
            getattr(args, "env_file", None),
            host=getattr(args, "host", None),
            port=getattr(args, "port", None),
        )
    try:
        if args.command == "config":
            return cmd_config(args)
        if args.command == "name":
            return cmd_name(args)
        if args.command in {"enable", "disable"} and not args.via:
            return cmd_set_enabled(args, enabled=args.command == "enable")
        if args.command == "discover":
            return cmd_discover(args)
        if args.command == "mesh":
            return cmd_mesh(args)
        if args.command == "banner":
            return cmd_banner(args)
        if args.command == "kit":
            return cmd_kit(args)
        if args.command == "cycle" and args.cycle_command != "run":
            return cmd_cycle_config(args)
        if args.command == "examples":
            print(all_examples_text())
            return 0
        if args.command == "install":
            from .install import run_install

            return run_install(
                env_file=args.env_file,
                settings=resolve_settings(args),
                import_file=getattr(args, "import_file", None),
            )
        if args.command == "service":
            from .service import run_service_command

            return run_service_command(args)
        if args.command == "quickstart":
            return cmd_quickstart(args)
        if args.command == "listen" and getattr(args, "simulate", False):
            from .simulate import SimulatedSwitch

            settings = resolve_settings(args)
            switch = SimulatedSwitch(input_count=settings.inputs)
            try:
                return cmd_listen(switch, args)
            finally:
                switch.close()

        if args.command == "listen" and args.http is not None:
            # Only an explicit --mesh opens without a local TCP session (client role).
            if _cli_mesh_flag(args, listen=True) is True:
                settings = resolve_settings(args)

                def open_live():
                    transport = open_transport(settings)
                    switch = TesmartSwitch(
                        transport, input_count=settings.inputs, reply_timeout=args.timeout
                    )
                    switch._mesh_owned_transport = transport  # type: ignore[attr-defined]
                    return switch

                args._open_switch = open_live
                return cmd_listen(None, args)

        if args.via:
            from . import via_client
            from .mdns import MdnsError

            supported = {"status", "input", "rotate", "next", "previous", "peek", "cycle", "enable", "disable"}
            if args.command not in supported:
                print(
                    f"error: --via does not support `{args.command}`; "
                    "use status, input, rotate, next, previous, peek, cycle run, enable, disable "
                    "(banner/kit accept --via without going through this path)",
                    file=sys.stderr,
                )
                return 2
            if args.command == "cycle" and args.cycle_command != "run":
                print(
                    "error: --via cycle only supports `cycle run` (config stays on this computer)",
                    file=sys.stderr,
                )
                return 2
            try:
                base = via_client.resolve_base_url(
                    via=args.via,
                    mdns_name=args.mdns_name,
                    env_file=args.env_file,
                    timeout=max(float(args.timeout), 2.0),
                )
            except MdnsError as exc:
                print(f"error: {exc}", file=sys.stderr)
                return 1
            return via_client.run_via_command(args, base)

        settings = resolve_settings(args)
        with open_transport(settings) as transport:
            switch = TesmartSwitch(transport, input_count=settings.inputs, reply_timeout=args.timeout)
            return HANDLERS[args.command](switch, args)
    except (TransportError, SwitchError, config.ConfigError, BundleError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
