# Run tesmartctl at boot on macOS (launchd)

This is a **separate step** after a normal server setup. It does not change `tesmartctl install`. On macOS you can use the install script to fill a LaunchDaemon plist and load it so `tesmartctl quickstart` starts at boot.

| File | Role |
| --- | --- |
| [`packaging/launchd/install-service.sh`](../packaging/launchd/install-service.sh) | Checks macOS and permissions, fills the template, bootstraps the daemon |
| [`packaging/launchd/uninstall-service.sh`](../packaging/launchd/uninstall-service.sh) | Unloads and removes the LaunchDaemon |
| [`packaging/launchd/com.wbevan.tesmartctl.plist`](../packaging/launchd/com.wbevan.tesmartctl.plist) | LaunchDaemon template (`REPLACE_*` placeholders) |

## Prerequisites

1. Install the package (`pip install tesmartctl`, plus `tesmartctl[mdns]` if you advertise).
2. Run `tesmartctl install` on this computer as the user who will own the listener. That writes `~/.config/tesmartctl/env`.
3. In a terminal, confirm `tesmartctl quickstart` starts and answers HTTP, then stop it with Ctrl-C. Do not leave a manual quickstart running when you enable the daemon, or the listen port will conflict.

## Install with the script (recommended)

From a clone of this repo, as your normal login (so `SUDO_USER` is set — not a root shell):

```bash
sudo ./packaging/launchd/install-service.sh
sudo ./packaging/launchd/install-service.sh --dry-run    # print the plist only
sudo ./packaging/launchd/install-service.sh --mesh       # … quickstart --mesh
sudo ./packaging/launchd/uninstall-service.sh            # unload and remove plist
```

The script:

- Requires **macOS** (`uname` Darwin) and `launchctl`
- Must run under **sudo** from a non-root account (`UserName` is `SUDO_USER`, not root)
- Resolves `tesmartctl` on that user’s login-shell `PATH` and their home via `dscl`
- Warns if `~/.config/tesmartctl/env` is missing; refuses if an explicit `--env-file` path is not absolute or not readable by that user
- Writes `/Library/LaunchDaemons/com.wbevan.tesmartctl.plist` as `root:wheel` mode `644`
- Creates `~/Library/Logs/tesmartctl/` for stdout/stderr
- `launchctl bootstrap system …` and `kickstart` (unless `--dry-run` / `--no-start`)
- Sets `KeepAlive` so launchd restarts the process if it exits

Useful flags:

| Flag | Meaning |
| --- | --- |
| `--env-file PATH` | Absolute path; adds `--env-file` / `PATH` before `quickstart` |
| `--mesh-mdns-name NAME` | Implies `--mesh` and adds `--mesh-mdns-name` / `NAME` |
| `--no-start` | Bootstrap only; do not `kickstart` yet |

Or set `TESMART_SERVICE_USER=youruser` when sudo does not set `SUDO_USER`.

## Manual install

```bash
command -v tesmartctl
# Copy and edit packaging/launchd/com.wbevan.tesmartctl.plist → /Library/LaunchDaemons/
sudo cp packaging/launchd/com.wbevan.tesmartctl.plist /Library/LaunchDaemons/com.wbevan.tesmartctl.plist
sudo nano /Library/LaunchDaemons/com.wbevan.tesmartctl.plist
sudo chown root:wheel /Library/LaunchDaemons/com.wbevan.tesmartctl.plist
sudo chmod 644 /Library/LaunchDaemons/com.wbevan.tesmartctl.plist
sudo launchctl bootstrap system /Library/LaunchDaemons/com.wbevan.tesmartctl.plist
sudo launchctl kickstart -k system/com.wbevan.tesmartctl
```

## Logs and checks

```bash
sudo launchctl print system/com.wbevan.tesmartctl
tail -f ~/Library/Logs/tesmartctl/stdout.log ~/Library/Logs/tesmartctl/stderr.log
curl -sS http://127.0.0.1:8080/version
# or the host/port saved by install
```

## Stop, disable, upgrade

```bash
sudo ./packaging/launchd/uninstall-service.sh
# same as: sudo ./packaging/launchd/install-service.sh --uninstall
# or by hand:
sudo launchctl bootout system/com.wbevan.tesmartctl
sudo rm /Library/LaunchDaemons/com.wbevan.tesmartctl.plist
```

After `pip install --upgrade tesmartctl`, re-run the install script (paths under pyenv or Homebrew can move), then confirm with `launchctl print` and the log files.

## Notes

- This is a **LaunchDaemon** under `/Library/LaunchDaemons`, so it starts at boot without requiring a GUI login session.
- It still runs as your user (`UserName`), so the env file under that home stays in play.
- Change listener settings with `tesmartctl install`, then `sudo launchctl kickstart -k system/com.wbevan.tesmartctl`.
- For Ubuntu, see [`Docs/service-ubuntu.md`](service-ubuntu.md).
