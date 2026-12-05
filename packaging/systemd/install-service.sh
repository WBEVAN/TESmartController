#!/usr/bin/env bash
# Thin wrapper: prefer the pip-installed CLI.
#   sudo tesmartctl service install [--mesh …]
#
# Docs: Docs/service-ubuntu.md

set -euo pipefail

if ! command -v tesmartctl >/dev/null 2>&1; then
  echo "error: tesmartctl not on PATH. Install with: pip install tesmartctl" >&2
  exit 1
fi

UNINSTALL=0
ARGS=()
while [[ $# -gt 0 ]]; do
  case "$1" in
    --uninstall) UNINSTALL=1; shift ;;
    *) ARGS+=("$1"); shift ;;
  esac
done

if [[ "${UNINSTALL}" -eq 1 ]]; then
  exec tesmartctl service uninstall "${ARGS[@]+"${ARGS[@]}"}"
fi
exec tesmartctl service install "${ARGS[@]+"${ARGS[@]}"}"
