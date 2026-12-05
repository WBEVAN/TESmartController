#!/usr/bin/env bash
# Remove the tesmartctl systemd unit on Ubuntu.
# Stops the service, disables it at boot, and deletes /etc/systemd/system/tesmartctl.service.
#
#   sudo ./packaging/systemd/uninstall-service.sh
#
# Same as: sudo ./packaging/systemd/install-service.sh --uninstall
# Docs: Docs/service-ubuntu.md

set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec "${SCRIPT_DIR}/install-service.sh" --uninstall "$@"
