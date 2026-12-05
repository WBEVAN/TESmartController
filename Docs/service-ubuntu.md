# Run tesmartctl at boot on Ubuntu (systemd)

This is a **separate step** after a normal server setup. It does not change `tesmartctl install`. After pip install, use the built-in CLI so you do **not** need a git clone:

```bash
sudo tesmartctl service install
sudo tesmartctl service install --mesh
```

| Command | Role |
| --- | --- |
| `sudo tesmartctl service install` | Write `/etc/systemd/system/tesmartctl.service`, enable, start |
| `tesmartctl service show` | Print the rendered unit (no root) |
| `tesmartctl service status` | `systemctl status` for the unit |
| `sudo tesmartctl service uninstall` | Stop, disable, remove the unit |

Templates ship inside the wheel (`tesmart/data/systemd/`). Repo copies under `packaging/systemd/` are for reference; `packaging/systemd/install-service.sh` is a thin wrapper around the CLI.

## Prerequisites

1. Install the package (`pip install tesmartctl`, plus `tesmartctl[mdns]` if you advertise).
2. Run `tesmartctl install` on this computer as the user who will own the listener. That writes `~/.config/tesmartctl/env`.
3. In a terminal, confirm `tesmartctl quickstart` starts and answers HTTP, then stop it with Ctrl-C. Do not leave a manual quickstart running when you enable the service, or the listen port will conflict.

## Install

From your normal login (so `SUDO_USER` is set — not a root shell):

```bash
sudo tesmartctl service install
sudo tesmartctl service install --dry-run    # print the unit only (still needs sudo to resolve the service user)
tesmartctl service show --mesh               # render as the current user; no write
sudo tesmartctl service install --mesh       # ExecStart … quickstart --mesh
sudo tesmartctl service uninstall
```

The installer:

- Requires **Linux + systemd** and **Ubuntu** (`/etc/os-release` `ID=ubuntu`; use `--force` on another systemd distro)
- Must run under **sudo** from a non-root account (service `User=` is `SUDO_USER`, not root)
- Resolves `tesmartctl` on that user’s `PATH` and their home from `getent`
- Warns if `~/.config/tesmartctl/env` is missing; refuses if an explicit `--env-file` path is not absolute or not readable by that user
- Writes `/etc/systemd/system/tesmartctl.service` as `root:root` mode `644`, then `daemon-reload`, `enable`, and `restart` (unless `--dry-run` / `--no-start`)

Useful flags:

| Flag | Meaning |
| --- | --- |
| `--env-file PATH` | Absolute path; adds `--env-file PATH` before `quickstart` |
| `--mesh-mdns-name NAME` | Implies `--mesh` and adds `--mesh-mdns-name NAME` |
| `--no-start` | Install and enable only; do not start yet |
| `--force` | Allow non-Ubuntu hosts that still use systemd |

Or set `TESMART_SERVICE_USER=youruser` when you must invoke sudo in a way that does not set `SUDO_USER`.

## Logs and checks

```bash
journalctl -u tesmartctl -e
journalctl -u tesmartctl -f
tesmartctl service status
curl -sS http://127.0.0.1:8080/version
# or the host/port saved by install
```

## Stop, disable, upgrade

```bash
sudo tesmartctl service uninstall
```

After `pip install --upgrade tesmartctl`, confirm `command -v tesmartctl` still matches the unit’s `ExecStart`, then:

```bash
sudo systemctl daemon-reload
sudo systemctl restart tesmartctl.service
# or re-run: sudo tesmartctl service install
```

## Notes

- The unit is a **system** service (`WantedBy=multi-user.target`), so it starts at boot without a graphical login.
- Run as the installing user, not as root, so the saved env file and permissions stay simple.
- Change listener settings with `tesmartctl install` (or by editing the env file), then `sudo systemctl restart tesmartctl.service`.
- For macOS, see [`Docs/service-macos.md`](service-macos.md).
