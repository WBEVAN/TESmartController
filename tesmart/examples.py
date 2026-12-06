"""Worked examples for every ``tesmartctl`` command.

Shown by ``tesmartctl <command> --help`` and ``tesmartctl examples``. Keeping
them here, rather than inline in the parser, means the help text and the
README describe the same invocations.
"""

from __future__ import annotations

# command -> list of (invocation, what it does)
EXAMPLES: dict[str, list[tuple[str, str]]] = {
    "status": [
        ("tesmartctl status", "active input, which inputs are enabled or disabled, local names, saved LAN settings"),
        ("tesmartctl status --no-network", "active input only; skips the four LAN queries"),
        ("tesmartctl --json status", "same data as one JSON object"),
        ("tesmartctl --host 192.168.1.10 status", "ask a switch at a different address"),
        ("tesmartctl --via auto status", "same, through a discovered HTTP listener (needs zeroconf)"),
    ],
    "input": [
        ("tesmartctl input", "print the active input"),
        ("tesmartctl input 3", "switch to HDMI 3 and read it back"),
        ("tesmartctl input Office", "switch by a local name set with `tesmartctl name`"),
        ("tesmartctl input 3 --no-verify", "send the switch command without reading back"),
        ("tesmartctl input next", "same as `tesmartctl rotate`"),
        ("tesmartctl input next --only 1,2,4", "rotate within that list only"),
        ("tesmartctl --json input 3", '{"requested": 3, "active_input": 3, ...}'),
        ("tesmartctl --via auto --mdns-name OfficeHDMI input 3", "find the listener on the LAN, then switch"),
    ],
    "discover": [
        ("tesmartctl discover", "browse for _wbevan-tesmart._tcp listeners (needs zeroconf)"),
        ("tesmartctl discover --mdns-name OfficeHDMI", "only that instance"),
        ("tesmartctl discover --save", "remember TESMART_VIA (and name) in the env file"),
        ("tesmartctl --json discover", "machine-readable list with base_url and TXT props"),
    ],
    "rotate": [
        ("tesmartctl next", "next input in the saved cycle"),
        ("tesmartctl previous", "previous input in the saved cycle"),
        ("tesmartctl cycle inputs 1,2,4", "remember which inputs next/previous walk"),
        ("tesmartctl cycle mode manual", "only move when next or previous is asked"),
        ("tesmartctl cycle mode automatic --every 15", "remember a 15s timer; does not start it"),
        ("tesmartctl cycle run", "step through the saved inputs until Ctrl-C (automatic mode)"),
        ("tesmartctl --via auto cycle run", "start the listener-owned cycle; Ctrl-C stops it"),
        ("tesmartctl cycle show", "print mode, interval, and inputs"),
    ],
    "next": [
        ("tesmartctl next", "next input in the saved cycle"),
        ("tesmartctl next --only 1,3", "this step only; does not change the saved list"),
    ],
    "previous": [
        ("tesmartctl previous", "previous input in the saved cycle"),
        ("tesmartctl previous --only 1,2,4", "this step only; does not change the saved list"),
    ],
    "peek": [
        ("tesmartctl peek 3", "show input 3 for 5 seconds, then come back"),
        ("tesmartctl peek Office --seconds 10", "by local name, for 10 seconds"),
        ("tesmartctl peek 3 --seconds 8 --save", "and make 8 seconds the default"),
        ("tesmartctl status", "shows the saved peek duration"),
    ],
    "cycle": [
        ("tesmartctl cycle inputs 1,2,4", "save the inputs to walk; stored locally, not on the switch"),
        ("tesmartctl cycle mode manual", "use next and previous"),
        ("tesmartctl cycle mode automatic --every 15", "advance every 15 seconds when `cycle run` is going"),
        ("tesmartctl cycle run", "start the automatic loop (Ctrl-C to stop)"),
        ("tesmartctl cycle show", "mode, interval, and input list"),
        ("tesmartctl cycle clear", "forget the list; the cycle becomes every input"),
        ("tesmartctl status", "shows the mode and whether a list is saved"),
    ],
    "buzzer": [
        ("tesmartctl buzzer off", "mute the beep on input change"),
        ("tesmartctl buzzer on", "unmute (also accepts 1/0, true/false, mute/unmute)"),
    ],
    "led": [
        ("tesmartctl led 10", "front-panel display goes dark after 10 seconds"),
        ("tesmartctl led 30", "after 30 seconds"),
        ("tesmartctl led never", "stays on"),
    ],
    "autodetect": [
        ("tesmartctl autodetect on", "switch follows a newly connected/powered source"),
        ("tesmartctl autodetect off", "stay on the selected input"),
    ],
    "net": [
        ("tesmartctl net show", "IP, port, gateway, mask stored in the switch"),
        (
            "tesmartctl net set --ip 192.168.1.50 --gateway 192.168.1.1 --mask 255.255.255.0",
            "without --yes: prints the risk notice and refuses (warning 1 of 2)",
        ),
        (
            "tesmartctl net set --ip 192.168.1.50 --gateway 192.168.1.1 --mask 255.255.255.0 --yes",
            "warns again, logs current and new settings, writes, reads back; exit 0 only if every value is stored (at your own risk)",
        ),
        (
            "tesmartctl net set --ip 192.168.1.50 --yes --save-default",
            "also make 192.168.1.50 the CLI default host once the read-back confirms it",
        ),
        ("tesmartctl net set --tcp-port 5001 --yes", "change the switch's own listen port"),
    ],
    "net set": [
        (
            "tesmartctl net set --ip 192.168.1.50 --gateway 192.168.1.1 --mask 255.255.255.0",
            "without --yes: prints the risk notice and refuses (warning 1 of 2)",
        ),
        (
            "tesmartctl net set --ip 192.168.1.50 --gateway 192.168.1.1 --mask 255.255.255.0 --yes",
            "warns again, writes, reads back each value; then power-cycle (at your own risk)",
        ),
        ("tesmartctl net set --ip 192.168.1.50 --yes --save-default", "and update the CLI default host"),
    ],
    "install": [
        ("tesmartctl install", "answer the server or client questions; nothing is saved until the last yes"),
        ("tesmartctl --host 192.168.1.50 install", "start from that switch address instead of the saved one"),
        ("tesmartctl --env-file ./tesmart.env install", "read and write a configuration file in this directory"),
        ("tesmartctl install --import office.json", "start from a portable dump, then confirm or adjust"),
        ("tesmartctl quickstart", "after a server install, start the listener from the saved address"),
        ("sudo tesmartctl service install", "after install+quickstart check: run the listener at boot (pip is enough)"),
    ],
    "service": [
        ("sudo tesmartctl service install", "systemd (Ubuntu) or launchd (macOS) boot service; no git clone"),
        ("sudo tesmartctl service install --mesh", "same, with quickstart --mesh"),
        ("tesmartctl service show --mesh", "print the rendered unit/plist without writing"),
        ("tesmartctl service status", "is the boot service loaded?"),
        ("sudo tesmartctl service uninstall", "stop, disable, and remove the unit/daemon"),
    ],
    "quickstart": [
        ("tesmartctl install", "configure the server or a client; then start the server with quickstart"),
        ("tesmartctl quickstart", "start the server from the address, port, browser UI, and mDNS options saved by install"),
        ("tesmartctl quickstart --mesh", "start with mesh so peers for this switch elect one TCP owner"),
        ("tesmartctl quickstart --mesh --mesh-instance-name OfficeHDMI", "same, with this listener's own name in the mesh"),
        ("tesmartctl quickstart --mesh --mesh-instance-name OfficeHDMI2 --mesh-group-name OfficeHDMI-mesh", "join (or create) the group OfficeHDMI-mesh; refused if that group is for a different switch"),
        ("tesmartctl --env-file ./tesmart.env quickstart", "use a configuration file in this directory"),
    ],
    "mesh": [
        ("tesmartctl mesh status", "browse mesh peers for this switch; query a live /mesh when found"),
        ("tesmartctl --via auto mesh status", "ask the resolved listener for its live mesh snapshot"),
        ("tesmartctl --via auto --mesh-group-name OfficeHDMI1-mesh status", "follow the mesh group, whichever host is proxy"),
    ],
    "mesh status": [
        ("tesmartctl mesh status", "browse mesh peers for this switch; query a live /mesh when found"),
        ("tesmartctl --via http://192.168.1.20:8080 mesh status", "query that listener's /mesh"),
    ],
    "config": [
        ("tesmartctl config show", "effective host/port/serial/inputs and where each came from"),
        ("tesmartctl config set host 192.168.1.50", "persist the switch address"),
        ("tesmartctl config set inputs 16", "for a 16x1 switch"),
        ("tesmartctl config set serial /dev/tty.usbserial-A1", "use RS232 instead of LAN"),
        ("tesmartctl config unset serial", "back to LAN"),
        ("tesmartctl config path", "print the env file location"),
        ("tesmartctl config export office.json", "portable dump including names, messages, and kit prefs"),
        ("tesmartctl config import office.json", "replace this computer's env file from that dump"),
    ],
    "config set": [
        ("tesmartctl config set host 192.168.1.50", "persist the switch address"),
        ("tesmartctl config set port 5000", "TCP port of the switch"),
        ("tesmartctl config set inputs 16", "for a 16x1 switch"),
        ("tesmartctl config set serial /dev/tty.usbserial-A1", "use RS232 instead of LAN"),
    ],
    "config export": [
        ("tesmartctl config export", "print the portable JSON dump on stdout"),
        ("tesmartctl config export office.json", "write the dump to a file"),
        ("tesmartctl config export office.json --no-kit", "omit kit look/feel prefs"),
    ],
    "config import": [
        ("tesmartctl config import office.json", "replace the env file (and kit prefs) from the dump"),
        ("tesmartctl config import office.json --merge", "keep existing env keys the dump does not set"),
        ("tesmartctl install --import office.json", "seed install from the dump, then confirm or adjust"),
    ],
    "disable": [
        ("tesmartctl disable 4", "ignore input 4 on this computer"),
        ("tesmartctl disable Office", "same, by the local name"),
        ("tesmartctl --via auto disable 4", "ignore input 4 on the listener found by mDNS"),
    ],
    "enable": [
        ("tesmartctl enable 4", "allow input 4 again on this computer"),
        ("tesmartctl enable Office", "same, by the local name"),
        ("tesmartctl --via auto enable 4", "allow input 4 on the listener found by mDNS"),
    ],
    "name": [
        ("tesmartctl name set 2 Office", "label input 2 (stored locally, not on the switch)"),
        ('tesmartctl name set 1 "Living room"', "labels can contain spaces"),
        ("tesmartctl name list", "show all labels"),
        ("tesmartctl name unset 1", "remove a label"),
        ("tesmartctl input Office", "labels can be used wherever an input number is accepted"),
    ],
    "name set": [
        ("tesmartctl name set 2 Office", "label input 2"),
        ('tesmartctl name set 1 "Living room"', "labels can contain spaces"),
    ],
    "banner": [
        ('tesmartctl banner "Door unlocked"', "show on the kit/panel LCD for 8 seconds (needs listen --http)"),
        ("tesmartctl banner Meeting in 5 --seconds 12", "timed message; words join into one line"),
        ('tesmartctl banner "Stay on camera" --sticky', "keep showing until dismissed"),
        ("tesmartctl banner", "print the last message"),
        ("tesmartctl banner --history", "list up to 10 recent messages"),
        ("tesmartctl banner --show", "put the last message back on the LCD"),
        ("tesmartctl banner --dismiss", "hide it; keep history"),
        ("tesmartctl banner --clear", "erase last message and history"),
        ("tesmartctl banner --listen 7272 Hello", "talk to a listener on another port"),
        ("tesmartctl --json banner Hello", "same, as JSON"),
    ],
    "raw": [
        ("tesmartctl raw AA BB 03 10 00 EE", "query active input; reply AA BB 03 11 <n-1> EE"),
        ("tesmartctl raw AA BB 03 01 03 EE", "switch to input 3"),
        ("tesmartctl raw AA BB 03 02 00 EE", "mute buzzer"),
        ("tesmartctl raw AA BB 03 10 00 EE --listen 3", "wait 3 s collecting replies"),
    ],
    "monitor": [
        ("tesmartctl monitor", "print a line each time the input changes (Ctrl-C to stop)"),
        ("tesmartctl --json monitor", 'one {"active_input": n} per change'),
    ],
    "listen": [
        ("tesmartctl listen", "read commands from stdin: get, set 3, 3, next, peek 3, quit"),
        ("printf 'get\\nset 3\\nquit\\n' | tesmartctl listen", "scripted session"),
        ("tesmartctl listen --bind 9753", "raw TCP on this computer only, 127.0.0.1:9753"),
        ("tesmartctl listen --bind 0.0.0.0:9753", "raw TCP on every interface"),
        ("echo set 4 | nc -w 3 127.0.0.1 9753", "client for the TCP mode; prints the input the switch reports"),
        ("tesmartctl listen --http 8080", "HTTP on http://127.0.0.1:8080/"),
        ("curl http://127.0.0.1:8080/input", '{"active_input": 2}'),
        ("curl http://127.0.0.1:8080/input/3", "switch to 3"),
        ("curl http://127.0.0.1:8080/input/Office", "switch by local name"),
        ("curl http://127.0.0.1:8080/rotate", "next input"),
        ("curl http://127.0.0.1:8080/peek/3", "show 3 briefly, then back; replies once back"),
        ("curl 'http://127.0.0.1:8080/peek?input=Office&seconds=10'", "same, by name, for 10 seconds"),
        ("curl http://127.0.0.1:8080/peek/once", "the next /input, /next, or /previous peeks, then later changes stick"),
        ("curl http://127.0.0.1:8080/peek/always", "every plain input change peeks until /peek/off"),
        ("curl http://127.0.0.1:8080/peek/off", "plain input changes stick again"),
        ("curl http://127.0.0.1:8080/status", "input, names and LAN settings"),
        ("curl 'http://127.0.0.1:8080/input/3?format=text'", "plain `3` instead of JSON"),
        (
            "curl -X POST http://127.0.0.1:8080/banner -H 'Content-Type: application/json' -d '{\"text\":\"Door unlocked\",\"seconds\":8}'",
            "LCD banner message (also: tesmartctl banner …)",
        ),
        ("tesmartctl listen --http 0.0.0.0:8080", "HTTP on every interface; other devices use this computer's address (no authentication)"),
        ("tesmartctl listen --http 8080 --panel", "also serve /panel and the floating /kit UI"),
        ("tesmartctl listen --http 8080 --panel --mesh", "HTTP panel with mesh (oldest peer owns the switch)"),
        ("tesmartctl listen --http 8080 --panel --mesh --mesh-instance-name OfficeHDMI1", "instance OfficeHDMI1; group name defaults to OfficeHDMI1-mesh"),
        ("tesmartctl listen --http 8080 --panel --mesh --mesh-instance-name OfficeHDMI2 --mesh-group-name OfficeHDMI1-mesh", "join the group OfficeHDMI1-mesh (or create it); refused if it is for a different switch"),
        (
            "tesmartctl listen --simulate --http 8080 --panel",
            "same pages, but input, peek, and cycle stay on this computer and are not sent to a switch",
        ),
        (
            "tesmartctl quickstart --simulate",
            "start the saved listener in simulator mode",
        ),
        ("curl http://127.0.0.1:8080/api/state", "panel API: everything the panel shows, as JSON"),
        ("curl -X POST http://127.0.0.1:8080/api/kit-window -H 'Content-Type: application/json' -d '{}'", "open /kit without browser chrome on this host"),
    ],
    "kit": [
        ("pip install 'tesmartctl[kit]'", "install frameless pywebview backend"),
        ("tesmartctl kit", "frameless window for http://127.0.0.1:8080/kit?app=1 (needs listen --panel)"),
        ("tesmartctl kit --listen 7272", "same, when the listener is on port 7272"),
        (
            "tesmartctl kit 'http://172.16.0.131:7272/kit?app=1'",
            "frameless window on this machine, talking to a remote listener (quote the URL)",
        ),
        ("tesmartctl kit --prefer webview", "force frameless pywebview"),
        ("tesmartctl kit --prefer chromium", "Chrome/Edge --app (still has OS title bar on macOS)"),
        ("tesmartctl kit --fresh", "ignore the remembered position, size, on-top and peek mode for this launch"),
        ("tesmartctl kit --reset", "delete kit.json then open fresh (off-screen after unplugging a monitor)"),
        ("tesmartctl --via auto kit --reset", "same, discovering the listener via mDNS"),
        ("tesmartctl --via auto kit --mdns-name OfficeHDMI", "same, only that instance (sticky to that host)"),
        ("tesmartctl --via auto kit --mesh-group-name OfficeHDMI-mesh", "same, following the mesh group wherever its proxy runs"),
        ("tesmartctl --debug --via auto kit", "print the chosen address and why the connection failed"),
        (
            "tesmartctl --debug --netdebug --via auto kit",
            "same, plus local interfaces, default route, and saved host/via",
        ),
    ],
}

GLOBAL_EXAMPLES: list[tuple[str, str]] = [
    ("tesmartctl status", "everything the switch will report"),
    ("tesmartctl input 3", "switch to HDMI 3"),
    ("tesmartctl rotate", "next input"),
    ("tesmartctl name set 2 Office", "label input 2 locally"),
    ("tesmartctl install", "guided setup for a server or a client"),
    ("tesmartctl quickstart", "start the listener from the address saved by install"),
    ("tesmartctl config set host 192.168.1.50", "save the switch address"),
    ("tesmartctl listen --http 8080", "control via http://127.0.0.1:8080/input/3"),
    ('tesmartctl banner "Door unlocked"', "LCD message on kit/panel (needs listen --http)"),
    ("tesmartctl --version", "print the tesmartctl version"),
    ("tesmartctl --debug --netdebug --via auto status", "debug log plus this machine's interfaces and saved network settings"),
    ("tesmartctl <command> --help", "flags and more examples for one command"),
    ("tesmartctl examples", "every example in one place"),
]


def format_examples(pairs: list[tuple[str, str]], indent: str = "  ") -> str:
    """Render ``(command, note)`` pairs as aligned lines."""
    if not pairs:
        return ""
    width = min(max(len(command) for command, _ in pairs), 60)
    lines = []
    for command, note in pairs:
        if len(command) > width:
            lines.append(f"{indent}{command}")
            lines.append(f"{indent}{'':<{width}}  # {note}")
        else:
            lines.append(f"{indent}{command:<{width}}  # {note}")
    return "\n".join(lines)


def epilog_for(command: str) -> str:
    """Epilog text for a subparser, or an empty string."""
    pairs = EXAMPLES.get(command)
    return f"examples:\n{format_examples(pairs)}" if pairs else ""


def all_examples_text() -> str:
    sections = []
    for command in (
        "status", "input", "rotate", "next", "previous", "peek", "cycle", "buzzer", "led", "autodetect",
        "net", "config", "install", "service", "quickstart", "name", "banner", "raw", "monitor", "listen", "kit",
    ):
        sections.append(f"{command}\n{format_examples(EXAMPLES[command])}")
    return "\n\n".join(sections)
