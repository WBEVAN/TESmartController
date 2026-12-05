#!/usr/bin/env bash
# Remove the tesmartctl LaunchDaemon on macOS.
# Unloads system/com.wbevan.tesmartctl and deletes /Library/LaunchDaemons/com.wbevan.tesmartctl.plist.
#
#   sudo ./packaging/launchd/uninstall-service.sh
#
# Same as: sudo ./packaging/launchd/install-service.sh --uninstall
# Docs: Docs/service-macos.md

set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec "${SCRIPT_DIR}/install-service.sh" --uninstall "$@"
