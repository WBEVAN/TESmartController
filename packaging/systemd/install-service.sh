#!/usr/bin/env bash
# Install (or remove) the tesmartctl systemd unit on Ubuntu.
# Fills packaging/systemd/tesmartctl.service placeholders from this host.
#
# Usage (from a normal login, not a root shell):
#   sudo ./packaging/systemd/install-service.sh
#   sudo ./packaging/systemd/install-service.sh --mesh
#   sudo ./packaging/systemd/install-service.sh --dry-run
#   sudo ./packaging/systemd/install-service.sh --uninstall
#
# Docs: Docs/service-ubuntu.md

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TEMPLATE="${SCRIPT_DIR}/tesmartctl.service"
UNIT_NAME="tesmartctl.service"
UNIT_PATH="/etc/systemd/system/${UNIT_NAME}"

MESH=0
MESH_MDNS_NAME=""
ENV_FILE=""
DRY_RUN=0
NO_START=0
FORCE=0
UNINSTALL=0

usage() {
  cat <<'EOF'
Install tesmartctl as a systemd service at boot (Ubuntu).

  sudo ./packaging/systemd/install-service.sh [options]

Options:
  --mesh                 Append --mesh to ExecStart
  --mesh-mdns-name NAME  Append --mesh-mdns-name NAME (implies --mesh)
  --env-file PATH        Absolute path; append --env-file PATH to ExecStart
  --dry-run              Print the rendered unit; do not write or enable
  --no-start             Install and enable, but do not start now
  --force                Allow non-Ubuntu systemd hosts
  --uninstall            Stop, disable, and remove the unit
  -h, --help             Show this help
EOF
}

die() {
  echo "error: $*" >&2
  exit 1
}

warn() {
  echo "warning: $*" >&2
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --mesh) MESH=1; shift ;;
    --mesh-mdns-name)
      [[ $# -ge 2 ]] || die "--mesh-mdns-name needs a value"
      MESH=1
      MESH_MDNS_NAME="$2"
      shift 2
      ;;
    --env-file)
      [[ $# -ge 2 ]] || die "--env-file needs a path"
      ENV_FILE="$2"
      shift 2
      ;;
    --dry-run) DRY_RUN=1; shift ;;
    --no-start) NO_START=1; shift ;;
    --force) FORCE=1; shift ;;
    --uninstall) UNINSTALL=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) die "unknown option: $1 (try --help)" ;;
  esac
done

require_root() {
  if [[ "${EUID}" -ne 0 ]]; then
    die "run with sudo from your normal login account, e.g. sudo $0"
  fi
}

require_systemd_ubuntu() {
  [[ "$(uname -s)" == "Linux" ]] || die "this installer is for Linux only (found $(uname -s))"
  command -v systemctl >/dev/null 2>&1 || die "systemctl not found; systemd is required"
  [[ -d /run/systemd/system ]] || die "systemd does not appear to be the active init (/run/systemd/system missing)"

  if [[ -r /etc/os-release ]]; then
    # shellcheck disable=SC1091
    . /etc/os-release
  else
    die "/etc/os-release missing; cannot confirm this is Ubuntu"
  fi

  if [[ "${ID:-}" != "ubuntu" ]]; then
    if [[ "${FORCE}" -eq 1 ]]; then
      warn "ID=${ID:-unknown} is not ubuntu; continuing because --force was set"
    else
      die "this installer targets Ubuntu (os-release ID=${ID:-unknown}). Re-run with --force on another systemd distro"
    fi
  fi
}

resolve_service_user() {
  local user=""
  if [[ -n "${SUDO_USER:-}" && "${SUDO_USER}" != "root" ]]; then
    user="${SUDO_USER}"
  elif [[ -n "${TESMART_SERVICE_USER:-}" && "${TESMART_SERVICE_USER}" != "root" ]]; then
    user="${TESMART_SERVICE_USER}"
  else
    die "refusing to install as root. Run: sudo -u YOURUSER sudo $0   or: sudo $0 from a non-root login (so SUDO_USER is set). Or set TESMART_SERVICE_USER=youruser"
  fi
  if ! id -u "${user}" >/dev/null 2>&1; then
    die "user ${user} does not exist"
  fi
  SERVICE_USER="${user}"
  SERVICE_GROUP="$(id -gn "${SERVICE_USER}")"
  SERVICE_HOME="$(getent passwd "${SERVICE_USER}" | cut -d: -f6)"
  [[ -n "${SERVICE_HOME}" && -d "${SERVICE_HOME}" ]] || die "could not resolve home directory for ${SERVICE_USER}"
}

resolve_tesmartctl() {
  local found=""
  found="$(sudo -u "${SERVICE_USER}" -H bash -lc 'command -v tesmartctl' 2>/dev/null || true)"
  if [[ -z "${found}" ]]; then
    die "tesmartctl not found on PATH for ${SERVICE_USER}. Install it for that user first (pip install tesmartctl), then re-run"
  fi
  if [[ "${found}" != /* ]]; then
    die "tesmartctl path is not absolute: ${found}"
  fi
  if [[ ! -x "${found}" ]]; then
    die "tesmartctl is not executable: ${found}"
  fi
  TESMARTCTL_BIN="${found}"
}

check_env_file() {
  local path="${ENV_FILE}"
  if [[ -z "${path}" ]]; then
    path="${SERVICE_HOME}/.config/tesmartctl/env"
  fi
  if [[ "${path}" != /* ]]; then
    die "--env-file must be an absolute path (got ${path})"
  fi
  if [[ ! -f "${path}" ]]; then
    warn "env file not found at ${path}. Run 'tesmartctl install' as ${SERVICE_USER} before starting the service"
  else
    # Readable by the service user (owner or world/group as applicable).
    if ! sudo -u "${SERVICE_USER}" test -r "${path}"; then
      die "env file exists but is not readable by ${SERVICE_USER}: ${path}"
    fi
  fi
  RESOLVED_ENV_FILE="${path}"
}

render_unit() {
  [[ -f "${TEMPLATE}" ]] || die "template missing: ${TEMPLATE}"

  local exec_start="${TESMARTCTL_BIN}"
  if [[ -n "${ENV_FILE}" ]]; then
    exec_start+=" --env-file ${ENV_FILE}"
  fi
  exec_start+=" quickstart"
  if [[ "${MESH}" -eq 1 ]]; then
    exec_start+=" --mesh"
    if [[ -n "${MESH_MDNS_NAME}" ]]; then
      exec_start+=" --mesh-mdns-name ${MESH_MDNS_NAME}"
    fi
  fi

  # Replace placeholders; HOME uses the real home (not always /home/USER).
  local rendered
  rendered="$(
    sed \
      -e "s|^User=REPLACE_USER$|User=${SERVICE_USER}|" \
      -e "s|^Group=REPLACE_GROUP$|Group=${SERVICE_GROUP}|" \
      -e "s|^Environment=HOME=/home/REPLACE_USER$|Environment=HOME=${SERVICE_HOME}|" \
      -e "s|^ExecStart=/REPLACE/PATH/TO/tesmartctl quickstart$|ExecStart=${exec_start}|" \
      "${TEMPLATE}"
  )"

  if grep -q 'REPLACE_' <<<"${rendered}"; then
    die "template still contains REPLACE_ placeholders after rendering; update install-service.sh or the template"
  fi
  RENDERED_UNIT="${rendered}"
}

uninstall_unit() {
  require_root
  require_systemd_ubuntu
  if [[ ! -f "${UNIT_PATH}" ]]; then
    systemctl stop "${UNIT_NAME}" 2>/dev/null || true
    systemctl disable "${UNIT_NAME}" 2>/dev/null || true
    echo "No unit at ${UNIT_PATH}; nothing to uninstall."
    exit 0
  fi
  systemctl stop "${UNIT_NAME}" 2>/dev/null || true
  systemctl disable "${UNIT_NAME}" 2>/dev/null || true
  rm -f "${UNIT_PATH}"
  systemctl daemon-reload
  echo "Stopped and disabled ${UNIT_NAME}."
  echo "Removed ${UNIT_PATH} and reloaded systemd."
  echo "tesmartctl will not start at boot. Env file under the user home is left in place."
}

install_unit() {
  require_root
  require_systemd_ubuntu
  resolve_service_user
  resolve_tesmartctl
  check_env_file
  render_unit

  echo "Service user : ${SERVICE_USER} (${SERVICE_GROUP})"
  echo "Home         : ${SERVICE_HOME}"
  echo "tesmartctl   : ${TESMARTCTL_BIN}"
  echo "Env file     : ${RESOLVED_ENV_FILE}"
  echo "Unit path    : ${UNIT_PATH}"
  echo

  if [[ "${DRY_RUN}" -eq 1 ]]; then
    echo "----- rendered ${UNIT_NAME} (dry-run) -----"
    printf '%s\n' "${RENDERED_UNIT}"
    echo "----- end -----"
    return 0
  fi

  umask 022
  printf '%s\n' "${RENDERED_UNIT}" >"${UNIT_PATH}"
  chown root:root "${UNIT_PATH}"
  chmod 644 "${UNIT_PATH}"

  systemctl daemon-reload
  systemctl enable "${UNIT_NAME}"

  if [[ "${NO_START}" -eq 1 ]]; then
    echo "Installed and enabled ${UNIT_NAME} (not started; --no-start)."
    echo "Start with: sudo systemctl start ${UNIT_NAME}"
  else
    systemctl restart "${UNIT_NAME}"
    systemctl --no-pager --full status "${UNIT_NAME}" || true
    echo
    echo "Installed. Logs: journalctl -u tesmartctl -e"
  fi
}

if [[ "${UNINSTALL}" -eq 1 ]]; then
  uninstall_unit
else
  install_unit
fi
