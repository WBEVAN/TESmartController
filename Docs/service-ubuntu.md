# Run tesmartctl at boot on Ubuntu (systemd)

This is a **separate step** after a normal server setup. It does not change `tesmartctl install`. On Ubuntu you can use the install script to fill the unit template and enable the service so `tesmartctl quickstart` starts at boot.

| File | Role |
| --- | --- |
| [`packaging/systemd/install-service.sh`](../packaging/systemd/install-service.sh) | Checks Ubuntu/systemd and permissions, fills the template, enables the unit |
| [`packaging/systemd/uninstall-service.sh`](../packaging/systemd/uninstall-service.sh) | Stops, disables, and removes the unit |
| [`packaging/systemd/tesmartctl.service`](../packaging/systemd/tesmartctl.service) | Unit template (`REPLACE_*` placeholders) |

## Prerequisites

1. Install the package (`pip install tesmartctl`, plus `tesmartctl[mdns]` if you advertise).
2. Run `tesmartctl install` on this computer as the user who will own the listener. That writes `~/.config/tesmartctl/env`.
3. In a terminal, confirm `tesmartctl quickstart` starts and answers HTTP, then stop it with Ctrl-C. Do not leave a manual quickstart running when you enable the service, or the listen port will conflict.

## Install with the script (recommended)

From a clone of this repo, as your normal login (so `SUDO_USER` is set — not a root shell):

```bash
sudo ./packaging/systemd/install-service.sh
sudo ./packaging/systemd/install-service.sh --dry-run    # print the unit only
sudo ./packaging/systemd/install-service.sh --mesh       # ExecStart … quickstart --mesh
sudo ./packaging/systemd/uninstall-service.sh            # stop, disable, remove unit
```

The script:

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

## Manual install

If you prefer to edit by hand:

```bash
command -v tesmartctl
sudo cp packaging/systemd/tesmartctl.service /etc/systemd/system/tesmartctl.service
sudoedit /etc/systemd/system/tesmartctl.service   # REPLACE_USER, REPLACE_GROUP, HOME=, ExecStart=
sudo systemctl daemon-reload
sudo systemctl enable --now tesmartctl.service
sudo systemctl status tesmartctl.service
```

| Field | Example |
| --- | --- |
| `User=` / `Group=` | Your login name (same account that ran `install`) |
| `Environment=HOME=` | That user’s home (from `getent passwd "$USER" \| cut -d: -f6`) |
| `ExecStart=` | `/home/youruser/.local/bin/tesmartctl quickstart` |

## Logs and checks

```bash
journalctl -u tesmartctl -e
journalctl -u tesmartctl -f
curl -sS http://127.0.0.1:8080/version
# or the host/port saved by install
```

## Stop, disable, upgrade

```bash
sudo ./packaging/systemd/uninstall-service.sh
# same as: sudo ./packaging/systemd/install-service.sh --uninstall
# or by hand:
sudo systemctl stop tesmartctl.service
sudo systemctl disable tesmartctl.service
sudo rm /etc/systemd/system/tesmartctl.service
sudo systemctl daemon-reload
```

After `pip install --upgrade tesmartctl`, re-run the install script (or confirm `command -v tesmartctl` still matches `ExecStart`), then:

```bash
sudo systemctl daemon-reload
sudo systemctl restart tesmartctl.service
```

## Notes

- The unit is a **system** service (`WantedBy=multi-user.target`), so it starts at boot without a graphical login.
- Run as the installing user, not as root, so the saved env file and permissions stay simple.
- Change listener settings with `tesmartctl install` (or by editing the env file), then `sudo systemctl restart tesmartctl.service`.
- For macOS, see [`Docs/service-macos.md`](service-macos.md).
