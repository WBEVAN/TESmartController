"""Server mesh: one TCP switch owner among several HTTP listeners.

With ``--mesh`` / ``TESMART_HTTP_MESH=1``, listeners that target the same
TCP switch elect the oldest process as **proxy**. Younger peers join as
**mesh clients**, pull configuration from the proxy, and relay switch and
shared-state HTTP routes. Serial switches are out of scope.

See ``Docs/mesh.md``.
"""

from __future__ import annotations

import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable

from . import config
from .config_bundle import apply_bundle, export_bundle, parse_bundle, summarize_bundle
from .mdns import DiscoveredListener, MdnsError, browse
from .process_clock import ProcessClock
from .switch import SwitchError
from .version import package_version

HTTP_MESH_KEY = "TESMART_HTTP_MESH"
HTTP_MESH_PROXY_KEY = "TESMART_HTTP_MESH_PROXY"
HTTP_MESH_MDNS_NAME_KEY = "TESMART_HTTP_MESH_MDNS_NAME"

ROLE_PROXY = "proxy"
ROLE_CLIENT = "client"

# Env keys that stay on each host. Mesh config pull adopts shared switch /
# panel state from the proxy, but must not rewrite this process's instance
# mDNS name, HTTP bind, or client-via prefs. Only ``TESMART_HTTP_MESH_MDNS_NAME``
# (the shared failover alias) is mesh identity that should converge.
MESH_LOCAL_ENV_KEYS = frozenset(
    {
        config.MDNS_NAME_KEY,
        config.HTTP_KEY,
        config.HTTP_MDNS_KEY,
        HTTP_MESH_PROXY_KEY,
        config.VIA_KEY,
        config.CLIENT_VIA_KEY,
        config.CLIENT_MDNS_NAME_KEY,
    }
)

# mDNS / discover: does this process own a live TCP session to the HDMI switch?
LINK_UP = "up"
LINK_DOWN = "down"


def switch_link_state(switch: Any) -> str:
    """``up`` when this process owns a local switch session, else ``down``.

    Mesh clients use :class:`ProxySwitch` (HTTP to the proxy) — that is ``down``
    here even though the *proxy* may have the cable. Discover shows ``link`` on
    the proxy row so operators can see a promote that never opened TCP.
    """
    if switch is None:
        return LINK_DOWN
    if bool(getattr(switch, "mesh_remote", False) or getattr(switch, "proxy_url", None)):
        return LINK_DOWN
    if bool(getattr(switch, "simulated", False)):
        return LINK_UP
    transport = getattr(switch, "_mesh_owned_transport", None)
    if transport is None:
        transport = getattr(switch, "_transport", None)
    if transport is None:
        # TesmartSwitch still present — treat as up unless proven remote.
        return LINK_UP
    sock = getattr(transport, "_sock", None)
    if sock is not None:
        try:
            # Fileno fails after close.
            sock.fileno()
            return LINK_UP
        except (OSError, ValueError):
            return LINK_DOWN
    return LINK_UP
ROLE_OFF = "off"


def default_mesh_mdns_name(instance_name: str | None) -> str:
    """Failover DNS-SD name when none is configured: ``{instance}-mesh``."""
    base = (instance_name or "").strip().replace(".", "-") or "tesmart"
    # Instance already ends with ``-mesh`` → avoid colliding with itself.
    if base.casefold().endswith("-mesh"):
        return f"{base}-alias"
    return f"{base}-mesh"


def read_mesh_mdns_name(env_file: str | None = None) -> str | None:
    raw = config.read_env_file(config.env_file_path(env_file)).get(HTTP_MESH_MDNS_NAME_KEY, "")
    text = str(raw or "").strip().replace(".", "-")
    return text or None


def apply_mesh_shared_config(bundle: dict[str, Any], env_file: str | None = None) -> dict[str, Any]:
    """Apply a proxy config bundle without overwriting this host's instance identity.

    Shared: switch host/port, names, banners, callbacks, cycle, peek, mesh flag,
    and the failover alias ``TESMART_HTTP_MESH_MDNS_NAME``.

    Local (preserved): ``TESMART_MDNS_NAME``, HTTP bind / mDNS enable, via prefs,
    and ``TESMART_HTTP_MESH_PROXY``.
    """
    parsed = parse_bundle(bundle)
    path = config.env_file_path(env_file)
    local = config.read_env_file(path)
    incoming = dict(parsed["env"])
    for key in MESH_LOCAL_ENV_KEYS:
        incoming.pop(key, None)
        if key in local:
            incoming[key] = local[key]
    # Mesh peers stay meshed; alias comes from join / ensure_mesh_mdns_name.
    incoming[HTTP_MESH_KEY] = local.get(HTTP_MESH_KEY) or incoming.get(HTTP_MESH_KEY) or "1"
    alias = (local.get(HTTP_MESH_MDNS_NAME_KEY) or incoming.get(HTTP_MESH_MDNS_NAME_KEY) or "").strip()
    if alias:
        incoming[HTTP_MESH_MDNS_NAME_KEY] = alias
    wrapped = {
        "format": parsed["format"],
        "version": parsed["version"],
        "env": incoming,
        "kit": None,
    }
    return apply_bundle(wrapped, env_file, include_kit=False, replace=True)


def write_mesh_mdns_name(name: str | None, env_file: str | None = None) -> None:
    path = config.env_file_path(env_file)
    values = config.read_env_file(path)
    text = (name or "").strip().replace(".", "-")
    if text:
        values[HTTP_MESH_MDNS_NAME_KEY] = text
    else:
        values.pop(HTTP_MESH_MDNS_NAME_KEY, None)
    config.write_env_file(path, values)

BrowseFn = Callable[[], list[DiscoveredListener]]


class MeshError(Exception):
    """Mesh join, election, or relay failed."""


def mesh_enabled(env_file: str | None = None, *, flag: bool | None = None) -> bool:
    """True when mesh should run for this process.

    ``flag=True`` / ``False`` come from CLI ``--mesh`` / ``--no-mesh`` and win
    over the env file. Listeners and quickstart always pass an explicit flag so
    a leftover ``TESMART_HTTP_MESH`` cannot start mesh without ``--mesh``.
    ``flag=None`` still reads the env (e.g. ``tesmartctl mesh status``).
    """
    if flag is True:
        return True
    if flag is False:
        return False
    raw = config.read_env_file(config.env_file_path(env_file)).get(HTTP_MESH_KEY, "").strip().lower()
    return raw in {"1", "true", "yes", "on"}


def write_mesh_enabled(enabled: bool, env_file: str | None = None) -> None:
    path = config.env_file_path(env_file)
    values = config.read_env_file(path)
    if enabled:
        values[HTTP_MESH_KEY] = "1"
    else:
        values.pop(HTTP_MESH_KEY, None)
        values.pop(HTTP_MESH_PROXY_KEY, None)
    config.write_env_file(path, values)


def write_mesh_proxy(url: str | None, env_file: str | None = None) -> None:
    path = config.env_file_path(env_file)
    values = config.read_env_file(path)
    if url:
        values[HTTP_MESH_PROXY_KEY] = url.rstrip("/")
    else:
        values.pop(HTTP_MESH_PROXY_KEY, None)
    config.write_env_file(path, values)


def switch_id_from_settings(
    *,
    host: str | None,
    port: int | None,
    serial: str | None = None,
) -> str:
    """Normalize the switch identity used for mesh grouping.

    Serial is out of scope: raises :class:`MeshError` when a serial device is set.
    """
    if serial and str(serial).strip():
        raise MeshError(
            "mesh mode supports TCP switches only; unset TESMART_SERIAL / --serial"
        )
    text_host = (host or "").strip()
    if not text_host:
        raise MeshError("mesh mode needs TESMART_HOST (TCP switch address)")
    try:
        port_i = int(port if port is not None else config.DEFAULT_TCP_PORT)
    except (TypeError, ValueError) as exc:
        raise MeshError(f"invalid switch port for mesh: {port!r}") from exc
    return f"tcp:{text_host}:{port_i}"


def switch_id_from_env(env_file: str | None = None) -> str:
    settings = config.resolve(env_file)
    return switch_id_from_settings(
        host=settings.host,
        port=settings.port,
        serial=settings.serial,
    )


def now_ms() -> int:
    return int(time.time() * 1000)


def parse_uptime(raw: object) -> int | None:
    """Advertised uptime seconds, or ``None`` when missing or malformed."""
    if raw is None or str(raw).strip() == "":
        return None
    try:
        value = int(float(raw))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return value if value >= 0 else None


def peer_from_listener(service: DiscoveredListener) -> dict[str, Any] | None:
    """Build a mesh peer dict from an mDNS hit, or None when not mesh-capable.

    Skips the shared mesh failover alias (``kind=mesh``) so election counts each
    process once under its instance name.
    """
    from .mdns import is_mesh_alias

    props = service.properties or {}
    if is_mesh_alias(service):
        return None
    if str(props.get("mesh") or "").strip() != "1":
        return None
    switch = str(props.get("switch") or "").strip()
    if not switch.startswith("tcp:"):
        return None
    try:
        started = int(float(props.get("started") or 0))
    except (TypeError, ValueError):
        started = 0
    uptime = parse_uptime(props.get("uptime"))
    role = str(props.get("role") or ROLE_CLIENT).strip().lower()
    if role not in {ROLE_PROXY, ROLE_CLIENT}:
        role = ROLE_CLIENT
    mesh_name = str(props.get("mesh_name") or "").strip() or None
    return {
        "mdns_name": service.instance_name,
        "url": service.base_url.rstrip("/"),
        "switch_id": switch,
        "started_at": started,
        "uptime": uptime,
        "role": role,
        "version": props.get("version"),
        "panel": props.get("panel") == "1",
        "mesh_mdns_name": mesh_name,
    }


def find_mesh_alias_owner(
    services: list[DiscoveredListener],
    *,
    mesh_name: str | None,
    switch_id: str | None = None,
) -> dict[str, Any] | None:
    """Return the peer dict for whoever currently advertises the mesh failover alias.

    Used when this process fails to claim ``…-mesh``: the alias already on the
    LAN is the live proxy, even if a stale instance peer mis-advertises
    ``role=proxy``.
    """
    from .mdns import is_mesh_alias

    want = (mesh_name or "").strip()
    if not want:
        return None
    for service in services:
        if not is_mesh_alias(service):
            continue
        if service.instance_name.casefold() != want.casefold():
            continue
        props = service.properties or {}
        switch = str(props.get("switch") or "").strip()
        if switch_id and switch and not same_switch(switch, switch_id):
            continue
        try:
            started = int(float(props.get("started") or 0))
        except (TypeError, ValueError):
            started = 0
        uptime = parse_uptime(props.get("uptime"))
        return {
            "mdns_name": service.instance_name,
            "url": service.base_url.rstrip("/"),
            "switch_id": switch or None,
            "started_at": started,
            "uptime": uptime,
            "role": ROLE_PROXY,
            "mesh_mdns_name": want,
            "alias": True,
        }
    return None


def same_switch(left: str, right: str) -> bool:
    return (left or "").strip().casefold() == (right or "").strip().casefold()


@dataclass(frozen=True)
class MeshNames:
    """Instance and group names for one listener start, plus deprecation warnings."""

    instance_name: str | None
    group_name: str | None
    warnings: tuple[str, ...] = ()


def _name_or_none(value: object) -> str | None:
    text = str(value or "").strip()
    return text or None


def _same_name(left: str, right: str) -> bool:
    return left.casefold() == right.casefold()


def resolve_mesh_names(
    *,
    mesh_on: bool,
    instance_name: object = None,
    group_name: object = None,
    legacy_instance_name: object = None,
    legacy_group_name: object = None,
) -> MeshNames:
    """Resolve the listener's instance and group names from the CLI.

    ``instance_name`` / ``group_name`` are ``--mesh-instance-name`` /
    ``--mesh-group-name``. ``legacy_instance_name`` / ``legacy_group_name`` are
    the old ``--mdns-name`` / ``--mesh-mdns-name``; they still work but add a
    warning that says which new flag to use.

    The group name stays optional: when it is ``None`` the proxy builds
    ``{instance}-mesh`` as before. Without ``--mesh`` the new flags are ignored
    (with a warning) and ``--mdns-name`` keeps its plain, non-mesh meaning.

    Raises :class:`MeshError` when a new flag and its old equivalent disagree.
    """
    instance = _name_or_none(instance_name)
    group = _name_or_none(group_name)
    old_instance = _name_or_none(legacy_instance_name)
    old_group = _name_or_none(legacy_group_name)
    warnings: list[str] = []

    if not mesh_on:
        if instance:
            warnings.append(
                f"--mesh-instance-name {instance} has no effect without --mesh; "
                "add --mesh, or use --mdns-name for a standalone listener"
            )
        if group:
            warnings.append(f"--mesh-group-name {group} has no effect without --mesh")
        if old_group:
            warnings.append(
                f"--mesh-mdns-name {old_group} is deprecated and has no effect without --mesh; "
                "use --mesh with --mesh-group-name"
            )
        return MeshNames(instance_name=old_instance, group_name=None, warnings=tuple(warnings))

    if old_group:
        warnings.append(
            f"--mesh-mdns-name is deprecated; use --mesh-group-name {old_group}"
        )
        if group and not _same_name(group, old_group):
            raise MeshError(
                f"--mesh-group-name {group!r} conflicts with --mesh-mdns-name {old_group!r}; "
                "use only --mesh-group-name"
            )
    if old_instance:
        warnings.append(
            f"--mdns-name is deprecated for mesh listeners; use --mesh-instance-name {old_instance}"
        )
        if instance and not _same_name(instance, old_instance):
            raise MeshError(
                f"--mesh-instance-name {instance!r} conflicts with --mdns-name {old_instance!r}; "
                "use only --mesh-instance-name"
            )
    return MeshNames(
        instance_name=instance or old_instance,
        group_name=group or old_group,
        warnings=tuple(warnings),
    )


def group_name_switch_error(
    services: list[DiscoveredListener],
    *,
    group_name: str,
    switch_id: str,
) -> str | None:
    """Why ``group_name`` cannot be used by a listener on ``switch_id``, or ``None``.

    A mesh group belongs to one switch. When the LAN already advertises this
    group name for a different switch, a listener must not join or re-create it.
    Matches the group name's own advertisement (``kind=mesh``) and any peer
    whose ``mesh_name`` TXT carries that group name. A group that is not on the
    LAN yet is fine: the first proxy creates it.
    """
    from .mdns import is_mesh_alias

    want = (group_name or "").strip().replace(".", "-")
    if not want:
        return None
    for service in services:
        props = service.properties or {}
        if is_mesh_alias(service):
            advertised = service.instance_name
        else:
            advertised = str(props.get("mesh_name") or "").strip()
        if not advertised or not _same_name(advertised, want):
            continue
        other = str(props.get("switch") or "").strip()
        if other and not same_switch(other, switch_id):
            return (
                f"mesh group {want!r} already exists for switch {other}, but this "
                f"listener targets {switch_id}. Pick a different --mesh-group-name, "
                "or point TESMART_HOST / TESMART_PORT at that group's switch."
            )
    return None


def validate_group_name(
    group_name: str,
    *,
    switch_id: str,
    browse_fn: "Callable[[], list[DiscoveredListener]] | None" = None,
    file=None,
) -> str | None:
    """Browse the LAN and return :func:`group_name_switch_error`, or ``None``.

    A failed browse cannot prove a mismatch, so it only warns and lets startup
    continue (mesh election itself needs the same browse).
    """
    lookup = browse_fn or (lambda: browse(timeout=2.0))
    try:
        services = lookup()
    except MdnsError as exc:
        print(
            f"warning: could not check mesh group {group_name!r} against this switch: "
            f"mDNS browse failed ({exc})",
            file=file if file is not None else sys.stderr,
        )
        return None
    return group_name_switch_error(services, group_name=group_name, switch_id=switch_id)


def effective_started_at(item: dict[str, Any], *, now: int | None = None) -> int:
    """Process start for ranking: prefer ``now - uptime`` when uptime is advertised.

    Wall-clock ``started_at`` alone is wrong when boards' clocks disagree.
    Refreshed ``uptime`` seconds let peers compare who has been up longer.
    Missing both sorts as *newest* so a blank TXT cannot beat a live proxy.
    """
    clock = int(now if now is not None else now_ms())
    sec = parse_uptime(item.get("uptime"))
    if sec is not None:
        return max(0, clock - sec * 1000)
    try:
        started = int(item.get("started_at") or 0)
    except (TypeError, ValueError):
        started = 0
    return started if started > 0 else (1 << 62)


def peer_rank(item: dict[str, Any], *, now: int | None = None) -> tuple:
    """Sort key for proxy election: oldest effective start wins.

    Uses :func:`effective_started_at` (uptime when present, else ``started_at``).
    Ties break on mDNS name, then base URL.
    """
    return (
        effective_started_at(item, now=now),
        str(item.get("mdns_name") or "").casefold(),
        str(item.get("url") or "").casefold(),
    )


def should_yield_to_proxy(
    *,
    self_started: int,
    self_name: str,
    self_url: str,
    other: dict[str, Any],
    self_uptime: int | None = None,
) -> bool:
    """True when another advertised proxy outranks this process by start/uptime."""
    self_peer = {
        "mdns_name": self_name,
        "url": (self_url or "").rstrip("/"),
        "started_at": self_started,
        "uptime": self_uptime,
    }
    now = now_ms()
    return peer_rank(other, now=now) < peer_rank(self_peer, now=now)


def elect_proxy(
    peers: list[dict[str, Any]],
    *,
    self_started: int,
    self_name: str,
    self_url: str,
    self_uptime: int | None = None,
) -> dict[str, Any]:
    """Pick the mesh proxy.

    If any LAN peer already advertises ``role=proxy``, join that peer (oldest
    proxy wins ties). That is what lets a restarted listener rejoin instead of
    stealing the role. Otherwise fall back to oldest start/uptime including
    self (first node / orphan recovery).

    Pass ``self_uptime`` (monotonic) whenever it is known: a board that booted
    with a stale wall clock has a ``self_started`` years in the past and would
    otherwise win every election.
    """
    now = now_ms()
    self_peer = {
        "mdns_name": self_name,
        "url": self_url.rstrip("/"),
        "started_at": self_started,
        "uptime": self_uptime,
        "role": ROLE_PROXY,
        "self": True,
    }

    lan_proxies = [
        peer
        for peer in peers
        if str(peer.get("role") or "").strip().lower() == ROLE_PROXY
    ]
    if lan_proxies:
        return min(lan_proxies, key=lambda peer: peer_rank(peer, now=now))

    return min([*peers, self_peer], key=lambda peer: peer_rank(peer, now=now))


def warn_non_mesh_same_switch(
    services: list[DiscoveredListener],
    *,
    switch_id: str,
    file=sys.stderr,
) -> list[str]:
    """Log and return instance names that look like the same switch without mesh."""
    warned = [
        service.instance_name
        for service in same_switch_standalones(services, switch_id=switch_id)
    ]
    for name in warned:
        print(
            f"warning: listener {name!r} advertises the same switch "
            f"({switch_id}) without mesh; prefer one mesh group or stop the other listener",
            file=file,
        )
    return warned


def same_switch_standalones(
    services: list[DiscoveredListener],
    *,
    switch_id: str,
) -> list[DiscoveredListener]:
    """Standalone (non-mesh) listeners that advertise the same HDMI switch."""
    from .mdns import is_mesh_alias

    hits: list[DiscoveredListener] = []
    for service in services:
        if is_mesh_alias(service):
            continue
        props = service.properties or {}
        other = str(props.get("switch") or "").strip()
        if not other or not same_switch(other, switch_id):
            continue
        if str(props.get("mesh") or "").strip() == "1":
            continue
        hits.append(service)
    return sorted(hits, key=lambda item: item.instance_name.casefold())


def live_url_is_local(live_url: str | None, peers: list[dict[str, Any]] | None = None) -> bool:
    """True when ``live_url`` points at a listener on this computer."""
    from urllib.parse import urlparse

    from .mdns import local_lan_ipv4s

    text = (live_url or "").strip().rstrip("/")
    if not text:
        return False
    try:
        parsed = urlparse(text)
    except Exception:
        return False
    host = (parsed.hostname or "").strip().lower()
    if not host:
        return False
    if host in {"127.0.0.1", "localhost", "::1"}:
        return True
    local_ips = {ip.casefold() for ip in local_lan_ipv4s()}
    if host.casefold() in local_ips:
        return True
    # Hostname match against browsed peers that themselves use a local IP.
    for peer in peers or []:
        url = str(peer.get("url") or "").rstrip("/")
        if not url:
            continue
        try:
            peer_host = (urlparse(url).hostname or "").strip().lower()
        except Exception:
            continue
        if peer_host.casefold() not in local_ips and peer_host not in {
            "127.0.0.1",
            "localhost",
            "::1",
        }:
            continue
        name = str(peer.get("mdns_name") or "").strip().casefold()
        if name and (host == name or host.startswith(f"{name}.")):
            return True
    return False


def prefer_live_peer_url(peers: list[dict[str, Any]]) -> str | None:
    """Pick which peer's ``/mesh`` to show for ``mesh status``.

    Prefer a listener on this computer (so LIVE matches where the CLI runs),
    then the advertised proxy, then any peer.
    """
    from urllib.parse import urlparse

    from .mdns import local_lan_ipv4s

    local_ips = {ip.casefold() for ip in local_lan_ipv4s()}

    def _host(url: str) -> str:
        try:
            return (urlparse(url).hostname or "").strip().lower()
        except Exception:
            return ""

    local_peers = []
    for peer in peers:
        url = str(peer.get("url") or "").rstrip("/")
        if not url:
            continue
        host = _host(url)
        if host in {"127.0.0.1", "localhost", "::1"} or host.casefold() in local_ips:
            local_peers.append(peer)
    if local_peers:
        # Prefer a local client/proxy that is not only the alias; any local works.
        preferred = next(
            (p for p in local_peers if str(p.get("role") or "") == ROLE_PROXY),
            local_peers[0],
        )
        return str(preferred.get("url") or "").rstrip("/") or None

    preferred = next((p for p in peers if p.get("role") == ROLE_PROXY), peers[0] if peers else None)
    if preferred is None:
        return None
    return str(preferred.get("url") or "").rstrip("/") or None


def format_mesh_status_text(
    *,
    switch_id: str,
    local_enabled: bool,
    services: list[DiscoveredListener],
    peers: list[dict[str, Any]],
    live: dict[str, Any] | None,
    live_url: str | None,
    browse_error: str | None = None,
    live_error: str | None = None,
    color: bool | None = None,
) -> str:
    """Human ``mesh status`` listing (MESH / conflicts / live), with optional color."""
    from datetime import datetime, timezone

    from .ansi import ansi_supported, paint
    from .mdns import group_discover_listeners

    enabled = ansi_supported() if color is None else bool(color)

    def _c(text: str, style: str | None) -> str:
        return paint(text, style, enabled=enabled)

    def _started_label(value: object, *, uptime: object | None = None) -> str:
        from .mdns import format_uptime

        bits: list[str] = []
        try:
            ms = int(value)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            ms = 0
        if ms > 0:
            bits.append(
                datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc).strftime(
                    "%Y-%m-%d %H:%M:%S UTC"
                )
            )
        up = format_uptime(uptime) if uptime is not None else ""
        if not up and ms > 0:
            up = format_uptime(max(0, int(time.time() - ms / 1000.0)))
        if up:
            bits.append(up)
        return " · ".join(bits) if bits else "unknown start"

    def _host_port(service: DiscoveredListener) -> str:
        host = service.hostname or (service.addresses[0] if service.addresses else "?")
        return f"{host}:{service.port}"

    live_peers = list((live or {}).get("peers") or [])
    member_count = len(live_peers) if live_peers else len(peers)
    only_member = member_count == 1
    conflicts = same_switch_standalones(services, switch_id=switch_id)

    # Prefer the live mesh alias, else TXT from any peer / alias for this switch.
    mesh_mdns = str((live or {}).get("mesh_mdns_name") or "").strip() or None
    if not mesh_mdns:
        for peer in peers:
            name = str(peer.get("mesh_mdns_name") or "").strip()
            if name:
                mesh_mdns = name
                break
    if not mesh_mdns:
        for service in services:
            props = service.properties or {}
            if not same_switch(str(props.get("switch") or ""), switch_id):
                continue
            name = str(props.get("mesh_name") or "").strip()
            if name:
                mesh_mdns = name
                break

    lines: list[str] = []

    # Verdict line.
    if not local_enabled and not peers and live is None and not conflicts:
        verdict = "Mesh: off on this computer, and no mesh listeners were found for this switch."
    elif browse_error and live is None:
        verdict = f"Mesh: could not browse the LAN ({browse_error})."
    elif live and only_member:
        name = live.get("mdns_name") or live_url or "this listener"
        verdict = (
            f"Mesh: only one listener for this switch — {name} is the proxy "
            "(no other mesh machines yet)."
        )
    elif live and live.get("role") == "proxy":
        others = max(0, member_count - 1)
        if live_url_is_local(live_url, peers):
            verdict = "Mesh: this computer is the proxy" + (
                f" with {others} other mesh machine(s)." if others else "."
            )
        else:
            name = live.get("mdns_name") or live_url or "another host"
            verdict = f"Mesh: proxy is {name}" + (
                f" with {others} other mesh machine(s)." if others else "."
            )
    elif live and live.get("role") == "client":
        if live_url_is_local(live_url, peers):
            verdict = (
                "Mesh: this computer is a mesh client; switch traffic goes through "
                f"{live.get('proxy') or 'the proxy'}."
            )
        else:
            verdict = (
                f"Mesh: viewing a mesh client ({live.get('mdns_name') or live_url}); "
                f"switch traffic goes through {live.get('proxy') or 'the proxy'}."
            )
    elif peers and only_member:
        name = peers[0].get("mdns_name") or peers[0].get("url") or "one listener"
        verdict = (
            f"Mesh: only one mesh listener found for this switch ({name}); "
            "it advertises as the proxy."
        )
    elif peers:
        verdict = f"Mesh: found {len(peers)} mesh listener(s) for this switch on the LAN."
    else:
        verdict = (
            "Mesh: "
            + ("enabled on this computer, but " if local_enabled else "")
            + "no mesh listeners are advertising for this switch yet."
        )
    if conflicts:
        verdict += f"  {_c(f'⚠ {len(conflicts)} standalone conflict(s)', 'warn')}"
    lines.append(verdict)
    lines.append("")
    lines.append(f"HDMI switch:   {_c(switch_id, 'dim')}")
    lines.append(
        "This computer: mesh is "
        + (
            _c("ON", "ok") + " (TESMART_HTTP_MESH / --mesh)"
            if local_enabled
            else _c("OFF", "dim")
        )
    )
    if mesh_mdns:
        lines.append(
            f"Failover mDNS: {_c(mesh_mdns, 'heading')}  "
            f"{_c('(pin this name for HA clients)', 'dim')}"
        )
    if only_member and (live or peers):
        lines.append("Members:       only one mesh listener")
    elif member_count:
        lines.append(f"Members:       {member_count} mesh listener(s)")

    # MESH block from browse (scoped to this switch).
    grouped = group_discover_listeners(services)
    mesh_groups = [
        group
        for group in grouped.get("mesh") or []
        if same_switch(str(group.get("switch_id") or ""), switch_id)
        or any(
            same_switch(str((m.properties or {}).get("switch") or ""), switch_id)
            for m in (group.get("members") or [])
        )
        or (
            group.get("alias") is not None
            and same_switch(
                str((group["alias"].properties or {}).get("switch") or ""),
                switch_id,
            )
        )
    ]

    lines.append("")
    if browse_error:
        lines.append(f"{_c('LAN browse', 'warn')}: failed — {browse_error}")
    elif mesh_groups or peers:
        lines.append(_c("MESH", "mesh"))
        if mesh_groups:
            for group in mesh_groups:
                name = group.get("mesh_name") or mesh_mdns or "(mesh)"
                lines.append(f"  {_c(str(name), 'heading')}  ·  {_c(switch_id, 'dim')}")
                alias = group.get("alias")
                if alias is not None:
                    lines.append(
                        f"    {_c('failover →', 'dim')} {alias.base_url:<28} {_host_port(alias)}"
                    )
                elif mesh_mdns:
                    lines.append(
                        f"    {_c('failover → (alias not advertised yet)', 'dim')}"
                    )
                members = list(group.get("members") or [])
                if not members:
                    lines.append(f"    {_c('(no instance peers visible yet)', 'dim')}")
                for item in members:
                    role = str((item.properties or {}).get("role") or "?").strip().lower()
                    if role == "proxy":
                        label, raw = _c("proxy", "proxy"), "proxy"
                    elif role == "client":
                        label, raw = _c("client", "client"), "client"
                    else:
                        label, raw = role or "?", role or "?"
                    pad = max(0, 7 - len(raw))
                    props = item.properties or {}
                    started = _started_label(props.get("started"), uptime=props.get("uptime"))
                    lines.append(
                        f"    {label}{' ' * pad} {item.instance_name:<18} "
                        f"{item.base_url:<28} {_host_port(item)}"
                    )
                    lines.append(f"            {_c(started, 'dim')}")
        else:
            # Browse returned peers via peer_from_listener but grouping missed them.
            for peer in sorted(
                peers,
                key=lambda item: (
                    0 if item.get("role") == "proxy" else 1,
                    str(item.get("mdns_name") or "").casefold(),
                ),
            ):
                role = str(peer.get("role") or "?")
                if role == "proxy":
                    label, raw = _c("proxy", "proxy"), "proxy"
                elif role == "client":
                    label, raw = _c("client", "client"), "client"
                else:
                    label, raw = role, role
                pad = max(0, 7 - len(raw))
                who = str(peer.get("mdns_name") or "(unnamed)")
                url = str(peer.get("url") or "—")
                lines.append(f"    {label}{' ' * pad} {who:<18} {url:<28}")
                lines.append(
                    f"            {_c(_started_label(peer.get('started_at'), uptime=peer.get('uptime')), 'dim')}"
                )
    else:
        lines.append(_c("MESH", "mesh"))
        lines.append(f"  {_c('(none advertising for this switch)', 'dim')}")

    if conflicts:
        lines.append("")
        lines.append(_c("CONFLICTS", "warn"))
        for item in conflicts:
            lines.append(
                f"  {_c('standalone', 'warn')} {item.instance_name:<16} "
                f"{item.base_url:<28} {_host_port(item)}"
            )
            lines.append(
                f"            {_c('same switch, mesh off — can fight over HDMI', 'warn')}"
            )

    if live_error and live is None:
        lines.append("")
        lines.append(f"{_c('LIVE', 'warn')}: could not reach the listener — {live_error}")
    elif live:
        lines.append("")
        local_live = live_url_is_local(live_url, peers)
        where = "this computer" if local_live else "remote listener"
        lines.append(f"{_c('LIVE', 'ok')}  {where} · {live_url}")
        role = str(live.get("role") or "").strip().lower()
        if role == "proxy":
            role_text = _c("proxy", "proxy") + " (owns the switch connection)"
        elif role == "client":
            role_text = _c("client", "client") + " (relays through the proxy)"
        else:
            role_text = role or "—"
        lines.append(f"  Role:         {role_text}")
        lines.append(f"  Instance:     {live.get('mdns_name') or '—'}")
        if live.get("mesh_mdns_name"):
            lines.append(
                f"  Failover mDNS: {_c(str(live.get('mesh_mdns_name')), 'heading')}"
            )
        link = str(live.get("link") or "").strip().lower()
        if link == LINK_UP:
            owner_note = (
                "this computer owns the session"
                if local_live
                else "answering listener owns the session"
            )
            lines.append(f"  Switch TCP:   {_c('up', 'proxy')}  ({owner_note})")
        elif link == LINK_DOWN:
            if role == "proxy":
                lines.append(
                    f"  Switch TCP:   {_c('down', 'warn')}  "
                    f"{_c('(proxy has no HDMI connection)', 'dim')}"
                )
            else:
                lines.append(
                    f"  Switch TCP:   {_c('down', 'dim')}  (relay — session is on the proxy)"
                )
        if live.get("proxy"):
            lines.append(f"  Proxy URL:    {live.get('proxy')}")
        lines.append(
            f"  Generation:   {live.get('generation')} "
            f"{_c('(increments when the proxy changes)', 'dim')}"
        )
        if only_member:
            lines.append(f"  Peers:        {_c('none — only member', 'dim')}")
        elif live_peers:
            lines.append("  Peers:")
            for peer in live_peers:
                who = peer.get("mdns_name") or peer.get("url") or "peer"
                peer_role = str(peer.get("role") or "?")
                if peer_role == "proxy":
                    role_bit = _c("proxy", "proxy")
                    raw = "proxy"
                elif peer_role == "client":
                    role_bit = _c("client", "client")
                    raw = "client"
                else:
                    role_bit = peer_role
                    raw = peer_role
                pad = max(0, 7 - len(raw))
                self_note = ""
                if peer.get("self"):
                    self_note = (
                        f"  {_c('(this computer)', 'dim')}"
                        if local_live
                        else f"  {_c('(answering listener)', 'dim')}"
                    )
                lines.append(f"    {role_bit}{' ' * pad} {who}{self_note}")

    return "\n".join(lines)


@dataclass
class MeshState:
    enabled: bool = False
    role: str = ROLE_OFF
    switch_id: str | None = None
    node_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    mdns_name: str | None = None
    mesh_mdns_name: str | None = None
    base_url: str | None = None
    proxy_url: str | None = None
    # Local HDMI TCP session: ``up`` / ``down`` (see :func:`switch_link_state`).
    link: str = LINK_DOWN
    generation: int = 1
    peers: list[dict[str, Any]] = field(default_factory=list)
    last_error: str | None = None


class MeshController:
    """Owns mesh role, peer list, join/leave, and failover watching."""

    def __init__(
        self,
        *,
        env_file: str | None,
        switch_id: str,
        started_at: int | None = None,
        clock: ProcessClock | None = None,
        mesh_mdns_name: str | None = None,
        browse_fn: BrowseFn | None = None,
        request_json: Callable[..., dict[str, Any]] | None = None,
        on_become_proxy: Callable[[], None] | None = None,
        on_become_client: Callable[[str], None] | None = None,
        on_event: Callable[[dict[str, Any]], None] | None = None,
        file=sys.stderr,
    ) -> None:
        self.env_file = env_file
        self.switch_id = switch_id
        # A fixed ``started_at`` without a clock pins the start time (tests);
        # otherwise uptime is monotonic and the start time follows the wall clock.
        if clock is None and started_at is None:
            clock = ProcessClock()
        self._clock = clock
        self._fixed_started_at = None if clock is not None else int(started_at or 0)
        self._browse = browse_fn or (lambda: browse(timeout=2.0))
        self._request_json = request_json
        self._on_become_proxy = on_become_proxy
        self._on_become_client = on_become_client
        self._on_event = on_event
        self._file = file
        self._lock = threading.RLock()
        initial_mesh_name = (mesh_mdns_name or read_mesh_mdns_name(env_file) or "").strip() or None
        self.state = MeshState(
            enabled=True,
            role=ROLE_PROXY,
            switch_id=switch_id,
            mesh_mdns_name=initial_mesh_name,
        )
        self._clients: dict[str, dict[str, Any]] = {}
        # Uptime each joined client reported, aged locally (node_id -> clock).
        self._client_clocks: dict[str, ProcessClock] = {}
        self._stop = threading.Event()
        self._watcher: threading.Thread | None = None
        self._generation = 1

    # --- snapshots -----------------------------------------------------------

    @property
    def started_at(self) -> int:
        """Process start (epoch ms) on the current wall clock."""
        if self._clock is not None:
            return self._clock.started_at_ms()
        return int(self._fixed_started_at or 0)

    def uptime_sec(self) -> int | None:
        """Monotonic seconds since start, or ``None`` when the start time is pinned."""
        return self._clock.uptime_sec() if self._clock is not None else None

    def set_switch_link(self, link: str) -> None:
        """Record whether this process currently owns HDMI TCP (for TXT + /mesh)."""
        value = LINK_UP if str(link).strip().lower() == LINK_UP else LINK_DOWN
        with self._lock:
            self.state.link = value

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            peers = [dict(item) for item in self._peer_list_locked()]
            return {
                "enabled": True,
                "role": self.state.role,
                "switch_id": self.state.switch_id,
                "started_at": self.started_at,
                "uptime": self.uptime_sec(),
                "node_id": self.state.node_id,
                "mdns_name": self.state.mdns_name,
                "mesh_mdns_name": self.state.mesh_mdns_name,
                "base_url": self.state.base_url,
                "proxy": self.state.proxy_url if self.state.role == ROLE_CLIENT else None,
                "link": self.state.link,
                "generation": self._generation,
                "peers": peers,
                "last_error": self.state.last_error,
            }

    def _peer_list_locked(self) -> list[dict[str, Any]]:
        """Joined clients + self, enriched with mDNS ``started_at`` / role from browse."""
        by_url: dict[str, dict[str, Any]] = {}

        def _put(entry: dict[str, Any]) -> None:
            url = str(entry.get("url") or "").rstrip("/")
            if not url:
                # Keep self / incomplete rows that only have a name.
                key = f"name:{(entry.get('mdns_name') or entry.get('node_id') or id(entry))}"
                by_url[key] = dict(entry)
                return
            existing = by_url.get(url)
            if existing is None:
                by_url[url] = dict(entry)
                return
            merged = dict(existing)
            for key, value in entry.items():
                if value is None or value == "":
                    continue
                if key == "started_at":
                    try:
                        incoming = int(value)
                    except (TypeError, ValueError):
                        continue
                    if incoming > 0:
                        merged["started_at"] = incoming
                    continue
                if key == "self":
                    merged["self"] = bool(existing.get("self")) or bool(value)
                    continue
                merged[key] = value
            by_url[url] = merged

        for peer in self.state.peers:
            _put({**peer, "self": False})
        for node_id, peer in self._clients.items():
            entry = {**peer, "role": peer.get("role") or ROLE_CLIENT, "self": False}
            reported = self._client_clocks.get(node_id)
            if reported is not None:
                entry["started_at"] = reported.started_at_ms()
                entry["uptime"] = reported.uptime_sec()
            _put(entry)

        self_started = self.started_at
        self_uptime = self.uptime_sec()
        if self.state.role == ROLE_PROXY and self.state.base_url:
            _put(
                {
                    "mdns_name": self.state.mdns_name,
                    "url": self.state.base_url,
                    "role": ROLE_PROXY,
                    "started_at": self_started,
                    "uptime": self_uptime,
                    "node_id": self.state.node_id,
                    "self": True,
                }
            )
        elif self.state.role == ROLE_CLIENT:
            if self.state.proxy_url:
                _put(
                    {
                        "url": self.state.proxy_url,
                        "role": ROLE_PROXY,
                        "self": False,
                    }
                )
            if self.state.base_url:
                _put(
                    {
                        "mdns_name": self.state.mdns_name,
                        "url": self.state.base_url,
                        "role": ROLE_CLIENT,
                        "started_at": self_started,
                        "uptime": self_uptime,
                        "node_id": self.state.node_id,
                        "self": True,
                    }
                )

        peers = list(by_url.values())
        peers.sort(
            key=lambda item: (
                0 if item.get("self") else 1,
                0 if str(item.get("role") or "") == ROLE_PROXY else 1,
                str(item.get("mdns_name") or item.get("url") or "").casefold(),
            )
        )
        return peers

    def publish_event(self, kind: str, **extra: Any) -> None:
        payload = {"event": "mesh", "kind": kind, "mesh": self.snapshot(), **extra}
        if self._on_event is not None:
            try:
                self._on_event(payload)
            except Exception:
                pass

    # --- discovery / election ------------------------------------------------

    def discover(self) -> list[dict[str, Any]]:
        try:
            services = self._browse()
        except MdnsError as exc:
            with self._lock:
                self.state.last_error = str(exc)
            print(f"warning: mesh browse failed: {exc}", file=self._file)
            return []
        warn_non_mesh_same_switch(services, switch_id=self.switch_id, file=self._file)
        peers: list[dict[str, Any]] = []
        for service in services:
            peer = peer_from_listener(service)
            if peer is None:
                continue
            if not same_switch(peer["switch_id"], self.switch_id):
                continue
            # Skip ourselves when the advertised URL matches.
            if self.state.base_url and peer["url"].rstrip("/") == self.state.base_url.rstrip("/"):
                continue
            if self.state.mdns_name and peer["mdns_name"].casefold() == self.state.mdns_name.casefold():
                continue
            peers.append(peer)
        with self._lock:
            self.state.peers = peers
        return peers

    def set_identity(self, *, mdns_name: str | None, base_url: str) -> None:
        with self._lock:
            self.state.mdns_name = mdns_name
            self.state.base_url = base_url.rstrip("/")
        # First proxy with no configured alias defaults to ``{instance}-mesh``.
        if self.state.role == ROLE_PROXY:
            self.ensure_mesh_mdns_name()

    def ensure_mesh_mdns_name(self, preferred: str | None = None) -> str | None:
        """Resolve and persist the shared failover DNS-SD name for this mesh.

        Returns ``None`` until an instance name (or env / join override) is known
        so startup does not permanently store a placeholder like ``tesmart-mesh``.
        """
        with self._lock:
            existing = (preferred or "").strip().replace(".", "-") or None
            if not existing:
                existing = (self.state.mesh_mdns_name or "").strip().replace(".", "-") or None
            if not existing:
                existing = read_mesh_mdns_name(self.env_file)
            if not existing:
                if not self.state.mdns_name:
                    return None
                existing = default_mesh_mdns_name(self.state.mdns_name)
            # Never collide with this process's instance name.
            if (
                self.state.mdns_name
                and existing.casefold() == self.state.mdns_name.casefold()
            ):
                existing = default_mesh_mdns_name(self.state.mdns_name)
            self.state.mesh_mdns_name = existing
        write_mesh_mdns_name(existing, self.env_file)
        return existing

    def _alias_url_is_self(self, url: str) -> bool:
        """True when the mesh alias resolves to this process (URL or node_id)."""
        want = (url or "").rstrip("/")
        if not want:
            return False
        with self._lock:
            self_url = (self.state.base_url or "").rstrip("/")
            node_id = self.state.node_id
        if self_url and want == self_url:
            return True
        try:
            payload = self._http(want, "/mesh")
        except MeshError:
            return False
        return bool(node_id) and str(payload.get("node_id") or "") == node_id

    def find_alias_owner_url(self) -> str | None:
        """Return the failover-alias URL from browse (no HTTP alive check)."""
        with self._lock:
            mesh_name = (self.state.mesh_mdns_name or "").strip() or None
            self_url = (self.state.base_url or "").rstrip("/")
        if not mesh_name:
            mesh_name = read_mesh_mdns_name(self.env_file)
        if not mesh_name:
            return None
        try:
            services = self._browse()
        except MdnsError as exc:
            print(f"warning: mesh browse failed: {exc}", file=self._file)
            return None
        owner = find_mesh_alias_owner(
            services, mesh_name=mesh_name, switch_id=self.switch_id
        )
        if owner is None:
            return None
        url = str(owner.get("url") or "").rstrip("/")
        if not url or (self_url and url == self_url):
            return None
        if self._alias_url_is_self(url):
            return None
        return url

    def find_live_proxy_url(self, *, require_alive: bool = True) -> str | None:
        """Return a proxy URL if one already owns this switch on the LAN.

        Prefers the shared ``…-mesh`` failover alias (authoritative), then any
        instance peer advertising ``role=proxy``. Used at startup **before**
        opening TCP or claiming the alias.

        When ``require_alive`` is False, the alias URL is returned even if HTTP
        probes fail — NonUniqueName already proved someone holds the name, so
        we must not ignore it and open a second HDMI session.
        """
        with self._lock:
            mesh_name = (self.state.mesh_mdns_name or "").strip() or None
            self_url = (self.state.base_url or "").rstrip("/")
        if not mesh_name:
            mesh_name = read_mesh_mdns_name(self.env_file)
        try:
            services = self._browse()
        except MdnsError as exc:
            print(f"warning: mesh browse failed: {exc}", file=self._file)
            services = []

        if mesh_name:
            owner = find_mesh_alias_owner(
                services, mesh_name=mesh_name, switch_id=self.switch_id
            )
            if owner is not None:
                url = str(owner.get("url") or "").rstrip("/")
                if url and not self._alias_url_is_self(url):
                    if self._proxy_alive(url):
                        return url
                    if not require_alive:
                        # Caller already knows the name is claimed (e.g. NonUniqueName)
                        # — return URL so we can stand down / retry join.
                        print(
                            f"  mesh: failover alias {mesh_name} points at {url} "
                            f"but HTTP is down; using it for stand-down/join retry",
                            file=self._file,
                        )
                        return url
                    print(
                        f"  mesh: failover alias {mesh_name} points at unreachable "
                        f"{url}; ignoring stale alias for election",
                        file=self._file,
                    )

        peers = []
        for service in services:
            peer = peer_from_listener(service)
            if peer is None:
                continue
            if not same_switch(peer["switch_id"], self.switch_id):
                continue
            if self_url and peer["url"].rstrip("/") == self_url:
                continue
            if self.state.mdns_name and peer["mdns_name"].casefold() == self.state.mdns_name.casefold():
                continue
            peers.append(peer)
        with self._lock:
            self.state.peers = peers

        lan_proxies = [
            peer
            for peer in peers
            if str(peer.get("role") or "").strip().lower() == ROLE_PROXY
            and str(peer.get("url") or "").rstrip("/")
        ]
        if not lan_proxies:
            return None
        best = min(lan_proxies, key=lambda peer: peer_rank(peer, now=now_ms()))
        url = str(best.get("url") or "").rstrip("/")
        if not url or (self_url and url == self_url):
            return None
        if require_alive and not self._proxy_alive(url):
            return None
        return url

    def try_join_alias_owner(self, *, require_alive: bool = True) -> bool:
        """If the shared ``…-mesh`` alias is held by another host, join it.

        Returns ``True`` after demoting to client.
        """
        url = self.find_live_proxy_url(require_alive=require_alive)
        if not url:
            return False
        with self._lock:
            mesh_name = (self.state.mesh_mdns_name or "").strip() or None
        if not mesh_name:
            mesh_name = read_mesh_mdns_name(self.env_file)
        print(
            f"  mesh: live proxy already on LAN at {url}"
            + (f" (alias {mesh_name})" if mesh_name else "")
            + "; joining",
            file=self._file,
        )
        try:
            self._join(url)
            return True
        except MeshError as exc:
            print(
                f"  mesh: join live proxy {url} failed ({exc})",
                file=self._file,
            )
            return False

    def stand_down_to_url(self, proxy_url: str, *, reason: str) -> None:
        """Demote to client and drop local HDMI TCP even if join HTTP failed.

        Stops dual-proxy HDMI ownership while the alias is claimed elsewhere.
        The watcher keeps retrying join until the peer answers.
        """
        url = (proxy_url or "").rstrip("/")
        if not url:
            return
        print(
            f"  mesh: standing down to {url} ({reason}); closing local switch TCP",
            file=self._file,
        )
        self._become_client(url, reason=reason)

    def handle_alias_claim_failed(self) -> bool:
        """Proxy could not register the mesh alias — join / stand down.

        NonUniqueName means someone else holds ``…-mesh``. We must not keep a
        second HDMI TCP session just because join HTTP is briefly failing.
        """
        with self._lock:
            if self.state.role != ROLE_PROXY:
                return False
        if self.try_join_alias_owner(require_alive=False):
            return True
        url = self.find_live_proxy_url(require_alive=False) or self.find_alias_owner_url()
        if url:
            self.stand_down_to_url(
                url,
                reason="alias-claimed-elsewhere",
            )
            return True
        print(
            "  mesh: mesh alias not registered and no owner URL on browse; "
            "staying proxy and will retry",
            file=self._file,
        )
        return False

    def bootstrap(self) -> str:
        """Elect role. Returns ``proxy`` or ``client``."""
        # Prefer the live failover alias over a stale role=proxy instance peer.
        if self.try_join_alias_owner():
            return ROLE_CLIENT
        peers = self.discover()
        winner = elect_proxy(
            peers,
            self_started=self.started_at,
            self_name=self.state.mdns_name or self.state.node_id,
            self_url=self.state.base_url or f"node:{self.state.node_id}",
            self_uptime=self.uptime_sec(),
        )
        if winner.get("self"):
            self._become_proxy(reason="elected")
            return ROLE_PROXY
        proxy_url = str(winner.get("url") or "").rstrip("/")
        if not proxy_url:
            self._become_proxy(reason="no-proxy-url")
            return ROLE_PROXY
        try:
            self._join(proxy_url)
            return ROLE_CLIENT
        except MeshError as exc:
            print(f"warning: mesh join failed ({exc})", file=self._file)
            if self.try_join_alias_owner():
                return ROLE_CLIENT
            print("  mesh: no live alias owner; becoming proxy", file=self._file)
            self._become_proxy(reason="join-failed")
            return ROLE_PROXY

    def _become_proxy(self, *, reason: str) -> None:
        with self._lock:
            self.state.role = ROLE_PROXY
            self.state.proxy_url = None
            self.state.last_error = None
            self._generation += 1
            generation = self._generation
        write_mesh_proxy(None, self.env_file)
        mesh_name = self.ensure_mesh_mdns_name()
        alias = f" mesh_mdns={mesh_name}" if mesh_name else ""
        print(
            f"  mesh: role=proxy generation={generation}{alias} ({reason})",
            file=self._file,
        )
        if self._on_become_proxy is not None:
            self._on_become_proxy()
        self.publish_event("role", reason=reason)

    def _become_client(self, proxy_url: str, *, reason: str) -> None:
        with self._lock:
            self.state.role = ROLE_CLIENT
            self.state.proxy_url = proxy_url.rstrip("/")
            self.state.last_error = None
        write_mesh_proxy(proxy_url, self.env_file)
        print(f"  mesh: role=client proxy={proxy_url} ({reason})", file=self._file)
        if self._on_become_client is not None:
            self._on_become_client(proxy_url)
        self.publish_event("role", reason=reason)

    def _http(self, base: str, path: str, *, method: str = "GET", body: dict | None = None) -> dict[str, Any]:
        # request_json raises SystemExit for CLI use. That must not kill the mesh
        # watcher thread — otherwise proxy death ends health checks forever and a
        # failed promote never retries opening TCP.
        try:
            if self._request_json is not None:
                return self._request_json(base, path, method=method, body=body)
            from .via_client import request_json

            return request_json(base, path, method=method, body=body, timeout=8.0)
        except SystemExit as exc:
            raise MeshError(str(exc) or "mesh http failed") from exc
        except MeshError:
            raise
        except Exception as exc:
            raise MeshError(f"mesh http failed: {exc}") from exc

    def _join(self, proxy_url: str) -> None:
        body = {
            "switch_id": self.switch_id,
            "started_at": self.started_at,
            "uptime": self.uptime_sec(),
            "mdns_name": self.state.mdns_name,
            "base_url": self.state.base_url,
            "node_id": self.state.node_id,
            "version": package_version(),
        }
        reply: dict[str, Any] | None = None
        last_exc: Exception | None = None
        # Peer HTTP can RST once while the other proxy is busy (alias retries);
        # a couple of quick retries avoids false dual-proxy stand-offs.
        for attempt in range(3):
            try:
                reply = self._http(proxy_url, "/mesh/join", method="POST", body=body)
                last_exc = None
                break
            except Exception as exc:
                last_exc = exc
                if attempt + 1 < 3:
                    time.sleep(0.4 * (attempt + 1))
                    continue
        if last_exc is not None:
            raise MeshError(str(last_exc)) from last_exc
        assert reply is not None
        if reply.get("error"):
            raise MeshError(str(reply["error"]))
        if reply.get("accepted") is False:
            raise MeshError(reply.get("message") or "join rejected")
        # Adopt the group's shared failover DNS-SD name from the proxy.
        learned = (
            str(reply.get("mesh_mdns_name") or "").strip()
            or str((reply.get("mesh") or {}).get("mesh_mdns_name") or "").strip()
        )
        if learned:
            self.ensure_mesh_mdns_name(learned)
        # Pull shared switch/panel config; keep this host's instance identity.
        try:
            config_payload = self._http(proxy_url, "/api/config")
            bundle = config_payload.get("bundle") or config_payload
            parsed = parse_bundle(bundle)
            apply_mesh_shared_config(parsed, self.env_file)
        except Exception as exc:
            print(f"warning: mesh config pull failed: {exc}", file=self._file)
        self._become_client(proxy_url, reason="joined")
        if reply.get("generation") is not None:
            with self._lock:
                try:
                    self._generation = int(reply["generation"])
                except (TypeError, ValueError):
                    pass

    # --- proxy-side join / leave ---------------------------------------------

    def handle_join(self, body: dict[str, Any]) -> dict[str, Any]:
        switch = str(body.get("switch_id") or "").strip()
        if not same_switch(switch, self.switch_id):
            return {
                "accepted": False,
                "message": f"switch_id mismatch (want {self.switch_id})",
            }
        with self._lock:
            if self.state.role != ROLE_PROXY:
                return {
                    "accepted": False,
                    "message": "this node is not the mesh proxy",
                    "proxy": self.state.proxy_url,
                }
            node_id = str(body.get("node_id") or uuid.uuid4().hex[:12])
            url = str(body.get("base_url") or "").rstrip("/")
            reported_uptime = parse_uptime(body.get("uptime"))
            entry = {
                "node_id": node_id,
                "mdns_name": body.get("mdns_name"),
                "url": url or None,
                "started_at": int(body.get("started_at") or 0),
                "role": ROLE_CLIENT,
                "version": body.get("version"),
                "last_seen": now_ms(),
            }
            if reported_uptime is not None:
                # Clients older than this field only send a wall-clock start.
                clock = ProcessClock(already_up_sec=reported_uptime)
                self._client_clocks[node_id] = clock
                entry["started_at"] = clock.started_at_ms()
                entry["uptime"] = reported_uptime
            else:
                self._client_clocks.pop(node_id, None)
            self._clients[node_id] = entry
            generation = self._generation
            digest = summarize_bundle(export_bundle(self.env_file, include_kit=False))
        mesh_name = self.ensure_mesh_mdns_name()
        self.publish_event("join", peer=entry)
        return {
            "accepted": True,
            "role": ROLE_PROXY,
            "generation": generation,
            "switch_id": self.switch_id,
            "proxy": self.state.base_url,
            "mesh_mdns_name": mesh_name,
            "config_digest": digest,
            "mesh": self.snapshot(),
        }

    def handle_leave(self, body: dict[str, Any]) -> dict[str, Any]:
        node_id = str(body.get("node_id") or "").strip()
        with self._lock:
            removed = self._drop_client_locked(node_id) if node_id else None
            if removed is None and body.get("base_url"):
                url = str(body.get("base_url")).rstrip("/")
                for key, peer in list(self._clients.items()):
                    if (peer.get("url") or "").rstrip("/") == url:
                        removed = self._drop_client_locked(key)
                        break
        if removed:
            self.publish_event("leave", peer=removed)
        return {"ok": True, "removed": bool(removed), "mesh": self.snapshot()}

    def _drop_client_locked(self, node_id: str) -> dict[str, Any] | None:
        self._client_clocks.pop(node_id, None)
        return self._clients.pop(node_id, None)

    def handle_proxy_leaving(self, body: dict[str, Any]) -> dict[str, Any]:
        """Proxy pushed that it is shutting down — elect immediately (do not wait for the watcher)."""
        switch = str(body.get("switch_id") or "").strip()
        if switch and not same_switch(switch, self.switch_id):
            return {
                "ok": False,
                "message": f"switch_id mismatch (want {self.switch_id})",
            }
        with self._lock:
            role = self.state.role
        if role != ROLE_CLIENT:
            return {"ok": True, "ignored": True, "role": role, "mesh": self.snapshot()}
        print(
            "  mesh: proxy announced it is leaving; electing now",
            file=self._file,
        )
        self.publish_event("proxy_leaving", source=body.get("from") or body.get("base_url"))
        new_role = self.bootstrap()
        if new_role == ROLE_PROXY:
            print("  mesh: this node won the election and is now the proxy", file=self._file)
        else:
            with self._lock:
                print(f"  mesh: joined new proxy {self.state.proxy_url}", file=self._file)
        return {"ok": True, "role": new_role, "mesh": self.snapshot()}

    def _client_notify_urls(self) -> list[str]:
        """URLs of mesh clients that should hear a proxy resign (join table + mDNS)."""
        urls: set[str] = set()
        with self._lock:
            self_url = (self.state.base_url or "").rstrip("/")
            for peer in self._clients.values():
                url = (peer.get("url") or "").rstrip("/")
                if url and url != self_url:
                    urls.add(url)
        for peer in self.discover():
            if str(peer.get("role") or "") != ROLE_CLIENT:
                continue
            url = (peer.get("url") or "").rstrip("/")
            if url and url != self_url:
                urls.add(url)
        return sorted(urls)

    def notify_clients_proxy_leaving(self) -> list[str]:
        """Push resign to every known mesh client. Returns URLs that were notified."""
        with self._lock:
            payload = {
                "switch_id": self.switch_id,
                "reason": "proxy_resigning",
                "from": self.state.base_url,
                "base_url": self.state.base_url,
                "mdns_name": self.state.mdns_name,
                "node_id": self.state.node_id,
                "started_at": self.started_at,
                "uptime": self.uptime_sec(),
            }
        notified: list[str] = []
        for url in self._client_notify_urls():
            try:
                self._http(url, "/mesh/proxy-leaving", method="POST", body=payload)
                notified.append(url)
            except Exception as exc:
                print(
                    f"warning: mesh could not push resign to {url}: {exc}",
                    file=self._file,
                )
        return notified

    def resign(self) -> dict[str, Any]:
        """Graceful leave so another peer can become proxy.

        Clients notify the proxy via ``/mesh/leave``. A resigning proxy
        **pushes** ``POST /mesh/proxy-leaving`` to known clients so they elect
        immediately; the watcher health check remains as a fallback.
        """
        with self._lock:
            role = self.state.role
            proxy = self.state.proxy_url
            payload = {
                "node_id": self.state.node_id,
                "base_url": self.state.base_url,
                "mdns_name": self.state.mdns_name,
                "switch_id": self.switch_id,
            }
        notified: list[str] = []
        if role == ROLE_CLIENT and proxy:
            try:
                self._http(proxy, "/mesh/leave", method="POST", body=payload)
            except Exception as exc:
                print(f"warning: mesh leave notify failed: {exc}", file=self._file)
        elif role == ROLE_PROXY:
            notified = self.notify_clients_proxy_leaving()
            if notified:
                print(
                    f"  mesh: proxy resigning — notified {len(notified)} client(s) to elect now",
                    file=self._file,
                )
            else:
                print(
                    "  mesh: proxy resigning — no clients to notify "
                    "(any survivors will still re-elect via the health check)",
                    file=self._file,
                )
        self.publish_event("leave", reason="resign", notified=notified)
        return {"ok": True, "notified": notified, "mesh": self.snapshot()}

    # --- failover watcher ----------------------------------------------------

    def start_watcher(self, *, interval: float = 3.0) -> None:
        if self._watcher is not None:
            return

        def loop() -> None:
            while not self._stop.wait(interval):
                try:
                    self.tick()
                except Exception as exc:  # noqa: BLE001
                    print(f"warning: mesh watcher: {exc}", file=self._file)

        self._watcher = threading.Thread(target=loop, name="tesmart-mesh", daemon=True)
        self._watcher.start()

    def stop(self) -> None:
        self._stop.set()
        try:
            self.resign()
        except Exception:
            pass

    def tick(self) -> None:
        with self._lock:
            role = self.state.role
            proxy = self.state.proxy_url
        if role == ROLE_CLIENT:
            peers = self.discover()
            lan_has_proxy = any(str(p.get("role") or "") == ROLE_PROXY for p in peers)
            remembered_dead = not proxy or not self._proxy_alive(proxy)
            # Orphan mesh: every visible peer is also a client (failover left nobody
            # owning the switch). Re-elect even if a stale proxy URL still answers HTTP.
            orphaned = bool(peers) and not lan_has_proxy
            if remembered_dead or orphaned:
                # Alias still claimed elsewhere → retry join; do not steal proxy.
                alias_url = self.find_alias_owner_url()
                if alias_url:
                    print(
                        f"  mesh: proxy HTTP down but alias still at {alias_url}; "
                        f"retrying join (not electing)",
                        file=self._file,
                    )
                    try:
                        self._join(alias_url)
                    except MeshError as exc:
                        print(f"  mesh: join retry failed ({exc})", file=self._file)
                    return
                why = "proxy unreachable" if remembered_dead else "no proxy on LAN (all clients)"
                print(f"  mesh: {why}; running election", file=self._file)
                role = self.bootstrap()
                if role == ROLE_PROXY:
                    print("  mesh: this node won the election and is now the proxy", file=self._file)
                else:
                    with self._lock:
                        print(
                            f"  mesh: joined new proxy {self.state.proxy_url}",
                            file=self._file,
                        )
            return
        # Proxy: if the shared …-mesh alias is already held by another live host,
        # we lost the claim — join that owner (avoids dual proxies after a bad promote).
        if self.try_join_alias_owner(require_alive=False):
            return
        peers = self.discover()
        # Fallback: another instance still advertises role=proxy; older start/uptime wins.
        other_proxies = [
            peer
            for peer in peers
            if str(peer.get("role") or "").strip().lower() == ROLE_PROXY
            and str(peer.get("url") or "").rstrip("/")
        ]
        if other_proxies:
            now = now_ms()
            best = min(other_proxies, key=lambda peer: peer_rank(peer, now=now))
            with self._lock:
                self_name = self.state.mdns_name or self.state.node_id
                self_url = self.state.base_url or f"node:{self.state.node_id}"
            self_started = self.started_at
            self_uptime = self.uptime_sec()
            if self_uptime is None and self_started:
                self_uptime = max(0, int((now - int(self_started)) / 1000))
            if should_yield_to_proxy(
                self_started=self_started,
                self_name=self_name,
                self_url=self_url,
                other=best,
                self_uptime=self_uptime,
            ):
                other_url = str(best.get("url") or "").rstrip("/")
                other_name = best.get("mdns_name") or other_url
                print(
                    f"  mesh: another proxy {other_name} outranks this node "
                    f"(started_at={best.get('started_at')} uptime={best.get('uptime')}); yielding",
                    file=self._file,
                )
                try:
                    self._join(other_url)
                    return
                except MeshError as exc:
                    print(
                        f"  mesh: yield to {other_url} failed ({exc}); "
                        f"standing down to avoid dual HDMI ownership",
                        file=self._file,
                    )
                    self.stand_down_to_url(other_url, reason="yield-http-failed")
                    return
        with self._lock:
            # Drop stale joined clients (no heartbeat for 60s) if they also vanished from mDNS.
            now = now_ms()
            live_urls = {p["url"].rstrip("/") for p in peers}
            for key, peer in list(self._clients.items()):
                last = int(peer.get("last_seen") or 0)
                url = (peer.get("url") or "").rstrip("/")
                if last and now - last > 60_000 and url and url not in live_urls:
                    self._drop_client_locked(key)

    def _proxy_alive(self, proxy_url: str) -> bool:
        try:
            payload = self._http(proxy_url, "/mesh")
        except Exception:
            return False
        if payload.get("error"):
            return False
        if str(payload.get("role") or "") != ROLE_PROXY:
            return False
        if not same_switch(str(payload.get("switch_id") or ""), self.switch_id):
            return False
        return True

    def touch_client(self, node_id: str | None) -> None:
        if not node_id:
            return
        with self._lock:
            peer = self._clients.get(node_id)
            if peer is not None:
                peer["last_seen"] = now_ms()


def client_proxy_url(server: Any) -> str | None:
    """Base URL of the mesh proxy when ``server`` is a mesh client, else ``None``."""
    mesh = getattr(server, "mesh", None)
    if mesh is None:
        return None
    try:
        snap = mesh.snapshot()
    except Exception:
        return None
    if str(snap.get("role") or "") != ROLE_CLIENT:
        return None
    url = (snap.get("proxy") or getattr(getattr(server, "switch", None), "proxy_url", None) or "").strip()
    return url.rstrip("/") or None


def forward_to_proxy(
    server: Any,
    path: str,
    *,
    method: str = "GET",
    body: dict[str, Any] | None = None,
    timeout: float = 15.0,
) -> dict[str, Any]:
    """HTTP JSON call to this mesh client's proxy. Raises :class:`MeshError` when not a client."""
    base = client_proxy_url(server)
    if not base:
        raise MeshError("not a mesh client")
    from .via_client import request_json

    try:
        return request_json(base, path, method=method, body=body, timeout=timeout)
    except Exception as exc:  # noqa: BLE001
        raise MeshError(f"mesh proxy request failed: {exc}") from exc


def hydrate_shared_runtime(server: Any, *, env_file: str | None = None) -> None:
    """Load mesh-shared banner history and peek-follow from the env into memory.

    Call after a mesh config pull and when promoting to proxy so failover does
    not drop messages / peek-follow that were only on the previous proxy.
    """
    path = env_file if env_file is not None else getattr(server, "env_file", None)
    board = getattr(server, "banner", None)
    if board is not None:
        try:
            history = config.read_banner_history(path)
            board.replace_history(history)
        except Exception:
            pass
    follow = getattr(server, "peek_follow", None)
    if follow is not None:
        try:
            mode = config.read_peek_follow(path)
        except Exception:
            mode = "off"
        try:
            seconds = config.read_peek_seconds(path) if mode != "off" else None
        except Exception:
            seconds = None
        try:
            follow.set_mode(mode, seconds)
        except Exception:
            pass


def sync_shared_state_from_proxy(server: Any, state: dict[str, Any]) -> None:
    """Copy proxy-owned peek-follow / banner / active into this client's memory."""
    peek = state.get("peek") if isinstance(state, dict) else None
    if isinstance(peek, dict):
        follow = peek.get("follow")
        if follow in {"off", "once", "always"}:
            seconds = peek.get("seconds")
            try:
                secs = int(seconds) if follow != "off" and seconds is not None else None
            except (TypeError, ValueError):
                secs = None
            try:
                server.peek_follow.set_mode(str(follow), secs)
            except Exception:
                pass
            try:
                config.set_peek_follow(str(follow), getattr(server, "env_file", None))
            except Exception:
                pass
            if secs is not None:
                try:
                    config.set_peek_seconds(int(secs), getattr(server, "env_file", None))
                except Exception:
                    pass
    hub = getattr(server, "callbacks", None)
    if hub is not None and isinstance(state, dict):
        active = state.get("active_input")
        try:
            number = int(active) if active is not None else None
        except (TypeError, ValueError):
            number = None
        if number is not None:
            try:
                hub._last_active = number
            except Exception:
                pass
    board = getattr(server, "banner", None)
    if board is not None and isinstance(state, dict) and "banner_history" in state:
        history = state.get("banner_history")
        if isinstance(history, list):
            try:
                board.replace_history(history)
            except Exception:
                pass


def mesh_txt_properties(
    *,
    enabled: bool,
    switch_id: str | None,
    started_at: int | None,
    role: str | None,
    mesh_name: str | None = None,
    kind: str | None = None,
) -> dict[str, str]:
    """Extra TXT keys when mesh is on."""
    if not enabled or not switch_id:
        return {}
    out = {
        "mesh": "1",
        "switch": switch_id,
        "started": str(int(started_at or now_ms())),
        "role": (role or ROLE_PROXY),
    }
    if mesh_name:
        out["mesh_name"] = str(mesh_name)
    if kind:
        out["kind"] = str(kind)
    return out


class ProxySwitch:
    """TesmartSwitch-shaped facade that talks to the mesh proxy over HTTP.

    Mesh clients use this instead of a TCP session. There is no local serial/
    TCP receive path, so :meth:`_pump` / :meth:`drain_unsolicited` are empty
    no-ops — Hubitat callbacks and unsolicited input watching stay on the proxy.
    """

    def __init__(self, proxy_url: str, *, input_count: int, endpoint: str) -> None:
        self.proxy_url = proxy_url.rstrip("/")
        self.input_count = input_count
        self._endpoint = endpoint
        self.simulated = False
        # CallbackHub / peeker treat this as a remote facade (no local transport).
        self.mesh_remote = True

    def close(self) -> None:
        return None

    @property
    def endpoint(self) -> str:
        return self._endpoint

    def _pump(self, timeout: float = 0.2) -> list:
        """No local transport — unsolicited frames are watched on the proxy."""
        return []

    def _get(self, path: str) -> dict[str, Any]:
        return self._request(path)

    def _post(self, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        return self._request(path, method="POST", body=body or {})

    def _request(
        self,
        path: str,
        *,
        method: str = "GET",
        body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        from .via_client import request_json

        # request_json raises SystemExit for CLI use; mesh must not abort the
        # listener process (or a failover rebind) when the proxy is briefly down.
        try:
            return request_json(
                self.proxy_url, path, method=method, body=body, timeout=10.0
            )
        except SystemExit as exc:
            raise SwitchError(str(exc) or "mesh proxy request failed") from exc
        except Exception as exc:
            raise SwitchError(f"mesh proxy request failed: {exc}") from exc

    def get_active_input(self, retries: int = 2) -> int:
        data = self._get("/input")
        value = data.get("active_input")
        if value is None:
            raise SwitchError("proxy did not return active_input")
        return int(value)

    def set_input(self, number: int, verify: bool = True) -> int | None:
        data = self._get(f"/input/{int(number)}")
        reported = data.get("active_input", number)
        return int(reported) if reported is not None else int(number)

    def rotate(self, only=None, *, direction: int = 1) -> tuple[int, int]:
        if direction < 0:
            data = self._get("/previous")
        else:
            data = self._get("/next")
        previous = data.get("previous")
        active = data.get("active_input")
        if active is None:
            raise SwitchError("proxy rotate failed")
        return (int(previous) if previous is not None else int(active), int(active))

    def set_buzzer(self, enabled: bool) -> None:
        self._post("/api/buzzer", {"on": bool(enabled)})

    def set_led_timeout(self, timeout) -> None:
        described = getattr(timeout, "describe", None)
        value = described() if callable(described) else str(timeout)
        self._post("/api/led", {"timeout": value})

    def set_auto_detect(self, enabled: bool) -> None:
        self._post("/api/autodetect", {"on": bool(enabled)})

    def get_network_config(self):
        from .switch import NetworkConfig

        data = self._get("/api/network")
        net = data.get("network") or {}
        return NetworkConfig(
            ip=net.get("ip"),
            port=net.get("port"),
            gateway=net.get("gateway"),
            mask=net.get("mask"),
        )

    def write_network_config(self, **values: str):
        from .switch import NetworkWriteResult

        body = dict(values)
        body["confirm"] = True
        body["accept_risk"] = True
        data = self._post("/api/network", body)
        stored = data.get("stored") or {}
        requested = {k: values[k] for k in ("ip", "port", "gateway", "mask") if k in values}
        acknowledged = {key: True for key in requested}
        verified = {
            key: str(stored.get(key) or "") == str(values[key]) for key in requested
        }
        return NetworkWriteResult(
            requested=requested,
            acknowledged=acknowledged,
            stored={
                "ip": stored.get("ip"),
                "port": stored.get("port"),
                "gateway": stored.get("gateway"),
                "mask": stored.get("mask"),
            },
            verified=verified,
        )

    def read_status(self, include_network: bool = True):
        from .switch import NetworkConfig, SwitchStatus

        path = "/status" if include_network else "/status?network=0"
        try:
            data = self._get(path)
        except Exception:
            active = self.get_active_input()
            return SwitchStatus(
                endpoint=self._endpoint,
                active_input=active,
                input_count=self.input_count,
            )
        active = data.get("active_input")
        if active is None:
            raise SwitchError("proxy status missing active_input")
        network = None
        raw_net = data.get("network")
        if isinstance(raw_net, dict):
            network = NetworkConfig(
                ip=raw_net.get("ip"),
                port=raw_net.get("port"),
                gateway=raw_net.get("gateway"),
                mask=raw_net.get("mask"),
            )
        return SwitchStatus(
            endpoint=str(data.get("endpoint") or self._endpoint),
            active_input=int(active),
            input_count=int(data.get("input_count") or self.input_count),
            network=network,
        )

    def drain_unsolicited(self) -> list[int]:
        return []
