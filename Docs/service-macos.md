# Run tesmartctl at boot on macOS (launchd)

This is a **separate step** after a normal server setup. It does not change `tesmartctl install`. After pip install, use the built-in CLI so you do **not** need a git clone:

```bash
sudo tesmartctl service install
sudo tesmartctl service install --mesh
```

| Command | Role |
| --- | --- |
| `sudo tesmartctl service install` | Write `/Library/LaunchDaemons/com.wbevan.tesmartctl.plist`, bootstrap, start |
| `tesmartctl service show` | Print the rendered plist (no root) |
| `tesmartctl service status` | `launchctl print` for the daemon |
| `sudo tesmartctl service uninstall` | Unload and remove the LaunchDaemon |

Templates ship inside the wheel (`tesmart/data/launchd/`). Repo copies under `packaging/launchd/` are for reference; `packaging/launchd/install-service.sh` is a thin wrapper around the CLI.

## Prerequisites

1. Install the package (`pip install tesmartctl`, plus `tesmartctl[mdns]` if you advertise).
2. Run `tesmartctl install` on this computer as the user who will own the listener. That writes `~/.config/tesmartctl/env`.
3. In a terminal, confirm `tesmartctl quickstart` starts and answers HTTP, then stop it with Ctrl-C. Do not leave a manual quickstart running when you enable the daemon, or the listen port will conflict.

## Install

From your normal login (so `SUDO_USER` is set — not a root shell):

```bash
sudo tesmartctl service install
sudo tesmartctl service install --dry-run    # print the plist only (still needs sudo to resolve the service user)
tesmartctl service show --mesh               # render as the current user; no write
sudo tesmartctl service install --mesh       # … quickstart --mesh
sudo tesmartctl service uninstall
```

The installer:

- Requires **macOS** (`uname` Darwin) and `launchctl`
- Must run under **sudo** from a non-root account (`UserName` is `SUDO_USER`, not root)
- Resolves `tesmartctl` on that user’s login-shell `PATH` and their home via `dscl` / `pwd`
- Warns if `~/.config/tesmartctl/env` is missing; refuses if an explicit `--env-file` path is not absolute or not readable by that user
- Writes `/Library/LaunchDaemons/com.wbevan.tesmartctl.plist` as `root:wheel` mode `644`
- Creates `~/Library/Logs/tesmartctl/` for stdout/stderr
- `launchctl bootstrap system …` and `kickstart` (unless `--dry-run` / `--no-start`)
- Sets `KeepAlive` so launchd restarts the process if it exits

Useful flags:

| Flag | Meaning |
| --- | --- |
| `--env-file PATH` | Absolute path; adds `--env-file` / `PATH` before `quickstart` |
| `--mesh-instance-name NAME` | Implies `--mesh` and adds `--mesh-instance-name NAME` (this listener's own name in the mesh) |
| `--mesh-group-name NAME` | Implies `--mesh` and adds `--mesh-group-name NAME` (the mesh group to join or create; omit for `{instance}-mesh`) |
| `--mesh-mdns-name NAME` | Deprecated. Prints a warning and is treated as `--mesh-group-name NAME` |
| `--no-start` | Install and bootstrap only; do not kickstart yet |

Or set `TESMART_SERVICE_USER=youruser` when you must invoke sudo in a way that does not set `SUDO_USER`.

## Logs and checks

```bash
tail -f ~/Library/Logs/tesmartctl/stdout.log ~/Library/Logs/tesmartctl/stderr.log
tesmartctl service status
curl -sS http://127.0.0.1:8080/version
# or the host/port saved by install
```

## Stop, disable, upgrade

```bash
sudo tesmartctl service uninstall
```

After `pip install --upgrade tesmartctl`, re-run `sudo tesmartctl service install` (or confirm the plist still points at the same `tesmartctl` binary), then:

```bash
sudo launchctl kickstart -k system/com.wbevan.tesmartctl
```

## Notes

- This is a **system** LaunchDaemon, so it starts at boot without a graphical login.
- Run as the installing user, not as root, so the saved env file and permissions stay simple.
- Change listener settings with `tesmartctl install` (or by editing the env file), then kickstart or re-install the service.
- For Ubuntu, see [`Docs/service-ubuntu.md`](service-ubuntu.md).
