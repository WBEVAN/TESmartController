"""Install tesmartctl as a boot service (systemd / launchd) from a pip install.

Templates ship inside the wheel under ``tesmart/data/``. Prefer:

    sudo tesmartctl service install --mesh

over cloning the repo for ``packaging/*/install-service.sh``.
"""

from __future__ import annotations

import os
import pwd
import shutil
import subprocess
import sys
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path
from typing import Callable, TextIO
from xml.sax.saxutils import escape as xml_escape

UNIT_NAME = "tesmartctl.service"
UNIT_PATH = Path("/etc/systemd/system") / UNIT_NAME
LAUNCHD_LABEL = "com.wbevan.tesmartctl"
LAUNCHD_PLIST_PATH = Path("/Library/LaunchDaemons") / f"{LAUNCHD_LABEL}.plist"
LAUNCHD_DOMAIN = f"system/{LAUNCHD_LABEL}"


class ServiceError(Exception):
    """User-facing service install / uninstall failure."""


@dataclass(frozen=True)
class ServiceOptions:
    mesh: bool = False
    mesh_instance_name: str | None = None
    mesh_group_name: str | None = None
    env_file: str | None = None
    dry_run: bool = False
    no_start: bool = False
    force: bool = False


@dataclass(frozen=True)
class ServiceIdentity:
    user: str
    group: str
    home: Path
    tesmartctl: Path
    env_file: Path
    path_env: str | None = None


def _template_text(*parts: str) -> str:
    root = files("tesmart")
    node = root.joinpath("data", *parts)
    return node.read_text(encoding="utf-8")


def detect_backend() -> str:
    """Return ``systemd``, ``launchd``, or raise."""
    system = sys.platform
    if system == "darwin":
        return "launchd"
    if system.startswith("linux"):
        return "systemd"
    raise ServiceError(
        f"service install is not supported on this OS ({system}); "
        "use Ubuntu systemd or macOS launchd"
    )


def _euid() -> int:
    return os.geteuid()


def require_root(*, action: str = "install") -> None:
    if _euid() != 0:
        raise ServiceError(
            f"run with sudo from your normal login account, e.g. "
            f"sudo tesmartctl service {action}"
        )


def resolve_service_user(
    *,
    getenv: Callable[[str], str | None] = os.getenv,
) -> tuple[str, str, Path]:
    """Return ``(user, group, home)`` for the account that owns the env file."""
    sudo_user = (getenv("SUDO_USER") or "").strip()
    override = (getenv("TESMART_SERVICE_USER") or "").strip()
    user = ""
    if sudo_user and sudo_user != "root":
        user = sudo_user
    elif override and override != "root":
        user = override
    else:
        raise ServiceError(
            "refusing to install as root. Run: sudo tesmartctl service install "
            "from a non-root login (so SUDO_USER is set), or set "
            "TESMART_SERVICE_USER=youruser"
        )
    try:
        info = pwd.getpwnam(user)
    except KeyError as exc:
        raise ServiceError(f"user {user} does not exist") from exc
    home = Path(info.pw_dir)
    if not home.is_dir():
        raise ServiceError(f"could not resolve home directory for {user}")
    group = _group_name(info.pw_gid) or user
    return user, group, home


def _group_name(gid: int) -> str | None:
    try:
        import grp

        return grp.getgrgid(gid).gr_name
    except (KeyError, ImportError, OSError):
        return None


def resolve_tesmartctl_for_user(user: str) -> Path:
    """Absolute ``tesmartctl`` for the service ``ExecStart``.

    Prefers the absolute path used to invoke this process (so
    ``sudo /path/to/venv/bin/tesmartctl service install`` keeps that binary),
    then falls back to that user's login-shell ``PATH``.
    """
    argv0 = Path(sys.argv[0]).expanduser()
    if argv0.is_file() and argv0.is_absolute() and os.access(argv0, os.X_OK):
        return argv0.resolve()
    try:
        completed = subprocess.run(
            ["sudo", "-u", user, "-H", "bash", "-lc", "command -v tesmartctl"],
            check=False,
            capture_output=True,
            text=True,
        )
    except OSError as exc:
        raise ServiceError(f"could not resolve tesmartctl for {user}: {exc}") from exc
    found = (completed.stdout or "").strip().splitlines()
    path_text = found[-1].strip() if found else ""
    if not path_text:
        raise ServiceError(
            f"tesmartctl not found on PATH for {user}. "
            "Install it for that user first (pip install tesmartctl), then re-run"
        )
    path = Path(path_text)
    if not path.is_absolute():
        raise ServiceError(f"tesmartctl path is not absolute: {path_text}")
    if not os.access(path, os.X_OK):
        raise ServiceError(f"tesmartctl is not executable: {path}")
    return path


def resolve_tesmartctl_self() -> Path:
    """Absolute tesmartctl for the current process (show / dry-run as non-root)."""
    argv0 = Path(sys.argv[0]).expanduser()
    if argv0.is_file() and os.access(argv0, os.X_OK) and argv0.is_absolute():
        return argv0
    which = shutil.which("tesmartctl")
    if which:
        path = Path(which)
        if path.is_absolute():
            return path
    raise ServiceError(
        "tesmartctl not found on PATH. Install it first (pip install tesmartctl)"
    )


def check_env_file(home: Path, user: str, env_file: str | None) -> Path:
    path = Path(env_file) if env_file else home / ".config" / "tesmartctl" / "env"
    if not path.is_absolute():
        raise ServiceError(f"--env-file must be an absolute path (got {path})")
    if not path.is_file():
        print(
            f"warning: env file not found at {path}. "
            f"Run 'tesmartctl install' as {user} before starting the service",
            file=sys.stderr,
        )
    elif not os.access(path, os.R_OK):
        # When running as root, also check readability as the service user.
        if _euid() == 0:
            probe = subprocess.run(
                ["sudo", "-u", user, "test", "-r", str(path)],
                check=False,
            )
            if probe.returncode != 0:
                raise ServiceError(
                    f"env file exists but is not readable by {user}: {path}"
                )
        else:
            raise ServiceError(f"env file exists but is not readable: {path}")
    return path


def build_exec_args(
    tesmartctl: Path,
    *,
    mesh: bool = False,
    mesh_instance_name: str | None = None,
    mesh_group_name: str | None = None,
    env_file: str | None = None,
) -> list[str]:
    args = [str(tesmartctl)]
    if env_file:
        args.extend(["--env-file", env_file])
    args.append("quickstart")
    if mesh or mesh_instance_name or mesh_group_name:
        args.append("--mesh")
        if mesh_instance_name:
            args.extend(["--mesh-instance-name", mesh_instance_name])
        if mesh_group_name:
            args.extend(["--mesh-group-name", mesh_group_name])
    return args


def render_systemd_unit(
    identity: ServiceIdentity,
    options: ServiceOptions,
    *,
    template: str | None = None,
) -> str:
    text = template if template is not None else _template_text("systemd", "tesmartctl.service")
    exec_start = " ".join(
        build_exec_args(
            identity.tesmartctl,
            mesh=options.mesh,
            mesh_instance_name=options.mesh_instance_name,
            mesh_group_name=options.mesh_group_name,
            env_file=options.env_file,
        )
    )
    rendered = (
        text.replace("User=REPLACE_USER", f"User={identity.user}", 1)
        .replace("Group=REPLACE_GROUP", f"Group={identity.group}", 1)
        .replace(
            "Environment=HOME=/home/REPLACE_USER",
            f"Environment=HOME={identity.home}",
            1,
        )
        .replace(
            "ExecStart=/REPLACE/PATH/TO/tesmartctl quickstart",
            f"ExecStart={exec_start}",
            1,
        )
    )
    _assert_no_placeholders(rendered)
    return rendered if rendered.endswith("\n") else rendered + "\n"


def render_launchd_plist(
    identity: ServiceIdentity,
    options: ServiceOptions,
    *,
    template: str | None = None,
) -> str:
    text = template if template is not None else _template_text(
        "launchd", "com.wbevan.tesmartctl.plist"
    )
    args = build_exec_args(
        identity.tesmartctl,
        mesh=options.mesh,
        mesh_instance_name=options.mesh_instance_name,
        mesh_group_name=options.mesh_group_name,
        env_file=options.env_file,
    )
    args_xml = "".join(f"\t\t<string>{xml_escape(item)}</string>\n" for item in args)
    log_dir = identity.home / "Library" / "Logs" / "tesmartctl"
    log_out = log_dir / "stdout.log"
    log_err = log_dir / "stderr.log"
    path_env = identity.path_env or (
        f"{identity.tesmartctl.parent}:/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin"
    )
    rendered = text
    if "REPLACE_PROGRAM_ARGUMENTS" not in rendered:
        raise ServiceError("launchd template missing REPLACE_PROGRAM_ARGUMENTS marker")
    rendered = rendered.replace("REPLACE_PROGRAM_ARGUMENTS", args_xml.rstrip("\n"))
    rendered = (
        rendered.replace("REPLACE_USER", xml_escape(identity.user))
        .replace("REPLACE_HOME", xml_escape(str(identity.home)))
        .replace("REPLACE_PATH", xml_escape(path_env))
        .replace("REPLACE_LOG_OUT", xml_escape(str(log_out)))
        .replace("REPLACE_LOG_ERR", xml_escape(str(log_err)))
    )
    _assert_no_placeholders(rendered)
    return rendered if rendered.endswith("\n") else rendered + "\n"


_PLACEHOLDER_TOKENS = (
    "REPLACE_USER",
    "REPLACE_GROUP",
    "REPLACE_HOME",
    "REPLACE_PATH",
    "REPLACE_LOG_OUT",
    "REPLACE_LOG_ERR",
    "REPLACE_PROGRAM_ARGUMENTS",
    "/REPLACE/PATH/TO/tesmartctl",
)


def _assert_no_placeholders(rendered: str) -> None:
    leftover = [token for token in _PLACEHOLDER_TOKENS if token in rendered]
    if leftover:
        raise ServiceError(
            "template still contains placeholders after rendering: "
            + ", ".join(leftover)
        )


def _require_systemd(*, force: bool) -> None:
    if not sys.platform.startswith("linux"):
        raise ServiceError(f"systemd backend requires Linux (found {sys.platform})")
    if shutil.which("systemctl") is None:
        raise ServiceError("systemctl not found; systemd is required")
    if not Path("/run/systemd/system").is_dir():
        raise ServiceError(
            "systemd does not appear to be the active init (/run/systemd/system missing)"
        )
    os_release = Path("/etc/os-release")
    if not os_release.is_file():
        raise ServiceError("/etc/os-release missing; cannot confirm this is Ubuntu")
    data = os_release.read_text(encoding="utf-8", errors="replace")
    os_id = ""
    for line in data.splitlines():
        if line.startswith("ID="):
            os_id = line.split("=", 1)[1].strip().strip('"').strip("'")
            break
    if os_id != "ubuntu" and not force:
        raise ServiceError(
            f"this installer targets Ubuntu (os-release ID={os_id or 'unknown'}). "
            "Re-run with --force on another systemd distro"
        )
    if os_id != "ubuntu" and force:
        print(
            f"warning: ID={os_id or 'unknown'} is not ubuntu; continuing because --force was set",
            file=sys.stderr,
        )


def _require_launchd() -> None:
    if sys.platform != "darwin":
        raise ServiceError(f"launchd backend requires macOS (found {sys.platform})")
    if shutil.which("launchctl") is None:
        raise ServiceError("launchctl not found")


def _identity_for_install(options: ServiceOptions) -> ServiceIdentity:
    user, group, home = resolve_service_user()
    binary = resolve_tesmartctl_for_user(user)
    env_path = check_env_file(home, user, options.env_file)
    path_env = f"{binary.parent}:/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin"
    return ServiceIdentity(
        user=user,
        group=group,
        home=home,
        tesmartctl=binary,
        env_file=env_path,
        path_env=path_env,
    )


def _identity_for_show(options: ServiceOptions) -> ServiceIdentity:
    """Render without requiring root: current user + local tesmartctl."""
    if _euid() == 0:
        return _identity_for_install(options)
    info = pwd.getpwuid(os.getuid())
    user = info.pw_name
    home = Path(info.pw_dir)
    group = _group_name(info.pw_gid) or user
    binary = resolve_tesmartctl_self()
    env_path = check_env_file(home, user, options.env_file)
    path_env = f"{binary.parent}:/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin"
    return ServiceIdentity(
        user=user,
        group=group,
        home=home,
        tesmartctl=binary,
        env_file=env_path,
        path_env=path_env,
    )


def render_unit_text(
    options: ServiceOptions,
    *,
    backend: str | None = None,
    identity: ServiceIdentity | None = None,
) -> tuple[str, str]:
    """Return ``(filename, rendered_text)`` for the active backend."""
    kind = backend or detect_backend()
    ident = identity or _identity_for_show(options)
    if kind == "systemd":
        return UNIT_NAME, render_systemd_unit(ident, options)
    if kind == "launchd":
        return f"{LAUNCHD_LABEL}.plist", render_launchd_plist(ident, options)
    raise ServiceError(f"unknown backend: {kind}")


def _print_summary(
    identity: ServiceIdentity,
    *,
    target: str,
    file: TextIO = sys.stdout,
) -> None:
    print(f"Service user : {identity.user} ({identity.group})", file=file)
    print(f"Home         : {identity.home}", file=file)
    print(f"tesmartctl   : {identity.tesmartctl}", file=file)
    print(f"Env file     : {identity.env_file}", file=file)
    print(f"Unit/plist   : {target}", file=file)
    print(file=file)


def install_service(options: ServiceOptions) -> int:
    require_root(action="install")
    backend = detect_backend()
    if backend == "systemd":
        return _install_systemd(options)
    return _install_launchd(options)


def uninstall_service(*, force: bool = False) -> int:
    require_root(action="uninstall")
    backend = detect_backend()
    if backend == "systemd":
        _require_systemd(force=force)
        if not UNIT_PATH.is_file():
            subprocess.run(["systemctl", "stop", UNIT_NAME], check=False, capture_output=True)
            subprocess.run(
                ["systemctl", "disable", UNIT_NAME], check=False, capture_output=True
            )
            print(f"No unit at {UNIT_PATH}; nothing to uninstall.")
            return 0
        subprocess.run(["systemctl", "stop", UNIT_NAME], check=False, capture_output=True)
        subprocess.run(
            ["systemctl", "disable", UNIT_NAME], check=False, capture_output=True
        )
        UNIT_PATH.unlink(missing_ok=True)
        subprocess.run(["systemctl", "daemon-reload"], check=False)
        print(f"Stopped and disabled {UNIT_NAME}.")
        print(f"Removed {UNIT_PATH} and reloaded systemd.")
        print(
            "tesmartctl will not start at boot. Env file under the user home is left in place."
        )
        return 0

    _require_launchd()
    was_loaded = (
        subprocess.run(
            ["launchctl", "print", LAUNCHD_DOMAIN],
            check=False,
            capture_output=True,
        ).returncode
        == 0
    )
    if was_loaded:
        subprocess.run(
            ["launchctl", "bootout", LAUNCHD_DOMAIN],
            check=False,
            capture_output=True,
        )
    had_plist = LAUNCHD_PLIST_PATH.is_file()
    if had_plist:
        LAUNCHD_PLIST_PATH.unlink()
    if not had_plist and not was_loaded:
        print(f"No LaunchDaemon at {LAUNCHD_PLIST_PATH}; nothing to uninstall.")
        return 0
    if was_loaded:
        print(f"Unloaded {LAUNCHD_DOMAIN}.")
    if had_plist:
        print(f"Removed {LAUNCHD_PLIST_PATH}.")
    else:
        print(f"No plist file remained at {LAUNCHD_PLIST_PATH}.")
    print(
        "tesmartctl will not start at boot. Env file and logs under the user home are left in place."
    )
    return 0


def _install_systemd(options: ServiceOptions) -> int:
    _require_systemd(force=options.force)
    identity = _identity_for_install(options)
    name, rendered = render_unit_text(options, backend="systemd", identity=identity)
    _print_summary(identity, target=str(UNIT_PATH))
    if options.dry_run:
        print(f"----- rendered {name} (dry-run) -----")
        print(rendered, end="" if rendered.endswith("\n") else "\n")
        print("----- end -----")
        return 0
    UNIT_PATH.write_text(rendered, encoding="utf-8")
    os.chown(UNIT_PATH, 0, 0)
    os.chmod(UNIT_PATH, 0o644)
    _systemctl(["daemon-reload"])
    _systemctl(["enable", UNIT_NAME])
    if options.no_start:
        print(f"Installed and enabled {UNIT_NAME} (not started; --no-start).")
        print(f"Start with: sudo systemctl start {UNIT_NAME}")
        return 0
    _systemctl(["restart", UNIT_NAME])
    subprocess.run(
        ["systemctl", "--no-pager", "--full", "status", UNIT_NAME], check=False
    )
    print()
    print("Installed. Logs: journalctl -u tesmartctl -e")
    return 0


def _systemctl(args: list[str]) -> None:
    """Run ``systemctl …``; map common failures to :class:`ServiceError`."""
    try:
        subprocess.run(["systemctl", *args], check=True, capture_output=True, text=True)
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or exc.stdout or "").strip() or str(exc)
        if "not enough space" in detail.lower() or "/run/systemd" in detail:
            raise ServiceError(
                f"systemctl {' '.join(args)} failed: {detail}\n"
                "  /run is too small for systemd on this board. Free space or enlarge it, e.g.\n"
                "    df -h /run\n"
                "    sudo mount -o remount,size=64M /run\n"
                "    sudo journalctl --vacuum-size=8M\n"
                "  Then finish with:\n"
                "    sudo systemctl daemon-reload\n"
                "    sudo systemctl enable --now tesmartctl.service"
            ) from exc
        raise ServiceError(f"systemctl {' '.join(args)} failed: {detail}") from exc


def _install_launchd(options: ServiceOptions) -> int:
    _require_launchd()
    identity = _identity_for_install(options)
    name, rendered = render_unit_text(options, backend="launchd", identity=identity)
    log_dir = identity.home / "Library" / "Logs" / "tesmartctl"
    log_out = log_dir / "stdout.log"
    log_err = log_dir / "stderr.log"
    _print_summary(identity, target=str(LAUNCHD_PLIST_PATH))
    print(f"Logs         : {log_out}")
    print(f"               {log_err}")
    print()
    if options.dry_run:
        print(f"----- rendered {name} (dry-run) -----")
        print(rendered, end="" if rendered.endswith("\n") else "\n")
        print("----- end -----")
        return 0

    log_dir.mkdir(parents=True, exist_ok=True)
    try:
        info = pwd.getpwnam(identity.user)
        os.chown(log_dir, info.pw_uid, info.pw_gid)
    except (KeyError, OSError, PermissionError):
        pass
    os.chmod(log_dir, 0o755)
    for log_path in (log_out, log_err):
        log_path.touch(exist_ok=True)
        try:
            info = pwd.getpwnam(identity.user)
            os.chown(log_path, info.pw_uid, info.pw_gid)
        except (KeyError, OSError, PermissionError):
            pass
        os.chmod(log_path, 0o644)

    LAUNCHD_PLIST_PATH.write_text(rendered, encoding="utf-8")
    try:
        os.chown(LAUNCHD_PLIST_PATH, 0, 0)
    except OSError:
        pass
    os.chmod(LAUNCHD_PLIST_PATH, 0o644)

    loaded = (
        subprocess.run(
            ["launchctl", "print", LAUNCHD_DOMAIN],
            check=False,
            capture_output=True,
        ).returncode
        == 0
    )
    if loaded:
        subprocess.run(
            ["launchctl", "bootout", LAUNCHD_DOMAIN],
            check=False,
            capture_output=True,
        )
    subprocess.run(
        ["launchctl", "bootstrap", "system", str(LAUNCHD_PLIST_PATH)], check=True
    )
    if options.no_start:
        print(f"Installed {LAUNCHD_PLIST_PATH} (bootstrapped; not kickstarted; --no-start).")
        print(f"Start with: sudo launchctl kickstart -k {LAUNCHD_DOMAIN}")
        return 0
    subprocess.run(
        ["launchctl", "kickstart", "-k", LAUNCHD_DOMAIN], check=True
    )
    print(f"Installed and started {LAUNCHD_LABEL}.")
    print(f"Status: sudo launchctl print {LAUNCHD_DOMAIN}")
    print(f"Logs:   tail -f {log_out} {log_err}")
    return 0


def show_service(options: ServiceOptions) -> int:
    name, rendered = render_unit_text(options)
    print(f"----- {name} -----")
    print(rendered, end="" if rendered.endswith("\n") else "\n")
    print("----- end -----")
    return 0


def status_service(*, force: bool = False) -> int:
    backend = detect_backend()
    if backend == "systemd":
        _require_systemd(force=force)
        if not UNIT_PATH.is_file():
            print(f"No unit at {UNIT_PATH}.")
            print("Install with: sudo tesmartctl service install")
            return 1
        completed = subprocess.run(
            ["systemctl", "--no-pager", "--full", "status", UNIT_NAME],
            check=False,
        )
        return 0 if completed.returncode in {0, 3} else completed.returncode

    _require_launchd()
    if not LAUNCHD_PLIST_PATH.is_file():
        print(f"No LaunchDaemon at {LAUNCHD_PLIST_PATH}.")
        print("Install with: sudo tesmartctl service install")
        return 1
    completed = subprocess.run(
        ["launchctl", "print", LAUNCHD_DOMAIN],
        check=False,
    )
    return 0 if completed.returncode == 0 else completed.returncode


def run_service_command(args: object) -> int:
    """CLI entry for ``tesmartctl service …``."""
    action = str(getattr(args, "service_command", "") or "")
    mesh = bool(getattr(args, "mesh", False))
    # Either name implies --mesh. The old --mesh-mdns-name still works, with a
    # warning that points at --mesh-group-name.
    from .mesh import MeshError, resolve_mesh_names

    try:
        names = resolve_mesh_names(
            mesh_on=True,
            instance_name=getattr(args, "mesh_instance_name", None),
            group_name=getattr(args, "mesh_group_name", None),
            legacy_group_name=getattr(args, "mesh_mdns_name", None),
        )
    except MeshError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    for message in names.warnings:
        print(f"warning: {message}", file=sys.stderr)
    if names.instance_name or names.group_name:
        mesh = True
    raw_env = getattr(args, "env_file", None)
    env_file = str(raw_env).strip() if raw_env else None
    options = ServiceOptions(
        mesh=mesh,
        mesh_instance_name=names.instance_name,
        mesh_group_name=names.group_name,
        env_file=env_file,
        dry_run=bool(getattr(args, "dry_run", False)),
        no_start=bool(getattr(args, "no_start", False)),
        force=bool(getattr(args, "force", False)),
    )
    try:
        if action == "install":
            return install_service(options)
        if action == "uninstall":
            return uninstall_service(force=options.force)
        if action == "show":
            return show_service(options)
        if action == "status":
            return status_service(force=options.force)
    except ServiceError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(f"error: unknown service command {action!r}", file=sys.stderr)
    return 2
