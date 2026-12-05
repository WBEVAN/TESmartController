#!/usr/bin/env bash
# Install (or remove) the tesmartctl LaunchDaemon on macOS.
# Fills packaging/launchd/com.wbevan.tesmartctl.plist placeholders from this host.
#
# Usage (from a normal login, not a root shell):
#   sudo ./packaging/launchd/install-service.sh
#   sudo ./packaging/launchd/install-service.sh --mesh
#   sudo ./packaging/launchd/install-service.sh --dry-run
#   sudo ./packaging/launchd/install-service.sh --uninstall
#
# Docs: Docs/service-macos.md

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TEMPLATE="${SCRIPT_DIR}/com.wbevan.tesmartctl.plist"
LABEL="com.wbevan.tesmartctl"
PLIST_NAME="${LABEL}.plist"
PLIST_PATH="/Library/LaunchDaemons/${PLIST_NAME}"
DOMAIN_TARGET="system/${LABEL}"

MESH=0
MESH_MDNS_NAME=""
ENV_FILE=""
DRY_RUN=0
NO_START=0
UNINSTALL=0

usage() {
  cat <<'EOF'
Install tesmartctl as a LaunchDaemon at boot (macOS).

  sudo ./packaging/launchd/install-service.sh [options]

Options:
  --mesh                 Append --mesh to ProgramArguments
  --mesh-mdns-name NAME  Append --mesh-mdns-name NAME (implies --mesh)
  --env-file PATH        Absolute path; append --env-file PATH before quickstart
  --dry-run              Print the rendered plist; do not write or load
  --no-start             Install and bootstrap, but do not kickstart now
  --uninstall            Unload and remove the LaunchDaemon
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

xml_escape() {
  local s="$1"
  s="${s//&/&amp;}"
  s="${s//</&lt;}"
  s="${s//>/&gt;}"
  s="${s//\"/&quot;}"
  printf '%s' "$s"
}

plist_string() {
  printf '\t\t<string>%s</string>\n' "$(xml_escape "$1")"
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

require_macos() {
  [[ "$(uname -s)" == "Darwin" ]] || die "this installer is for macOS only (found $(uname -s))"
  command -v launchctl >/dev/null 2>&1 || die "launchctl not found"
}

resolve_service_user() {
  local user=""
  if [[ -n "${SUDO_USER:-}" && "${SUDO_USER}" != "root" ]]; then
    user="${SUDO_USER}"
  elif [[ -n "${TESMART_SERVICE_USER:-}" && "${TESMART_SERVICE_USER}" != "root" ]]; then
    user="${TESMART_SERVICE_USER}"
  else
    die "refusing to install as root. Run sudo $0 from a non-root login (so SUDO_USER is set), or set TESMART_SERVICE_USER=youruser"
  fi
  if ! id -u "${user}" >/dev/null 2>&1; then
    die "user ${user} does not exist"
  fi
  SERVICE_USER="${user}"
  SERVICE_HOME="$(dscl . -read "/Users/${SERVICE_USER}" NFSHomeDirectory 2>/dev/null | awk '{print $2}')"
  if [[ -z "${SERVICE_HOME}" ]]; then
    SERVICE_HOME="$(eval echo "~${SERVICE_USER}")"
  fi
  [[ -n "${SERVICE_HOME}" && -d "${SERVICE_HOME}" ]] || die "could not resolve home directory for ${SERVICE_USER}"
}

resolve_tesmartctl() {
  local found=""
  # Login shell PATH so pyenv / Homebrew shims match an interactive Terminal.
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
  # Directory of the binary first so the same install wins under launchd's PATH.
  SERVICE_PATH="$(dirname "${TESMARTCTL_BIN}"):/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin"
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
    if ! sudo -u "${SERVICE_USER}" test -r "${path}"; then
      die "env file exists but is not readable by ${SERVICE_USER}: ${path}"
    fi
  fi
  RESOLVED_ENV_FILE="${path}"
}

build_program_arguments() {
  local block=""
  block+="$(plist_string "${TESMARTCTL_BIN}")"
  if [[ -n "${ENV_FILE}" ]]; then
    block+="$(plist_string "--env-file")"
    block+="$(plist_string "${ENV_FILE}")"
  fi
  block+="$(plist_string "quickstart")"
  if [[ "${MESH}" -eq 1 ]]; then
    block+="$(plist_string "--mesh")"
    if [[ -n "${MESH_MDNS_NAME}" ]]; then
      block+="$(plist_string "--mesh-mdns-name")"
      block+="$(plist_string "${MESH_MDNS_NAME}")"
    fi
  fi
  PROGRAM_ARGUMENTS_BLOCK="${block}"
}

render_plist() {
  [[ -f "${TEMPLATE}" ]] || die "template missing: ${TEMPLATE}"
  build_program_arguments

  local log_dir="${SERVICE_HOME}/Library/Logs/tesmartctl"
  LOG_OUT="${log_dir}/stdout.log"
  LOG_ERR="${log_dir}/stderr.log"

  local rendered
  # Insert the multi-line ProgramArguments block without letting sed eat newlines oddly:
  # write args to a temp file and use that as the replacement for the marker line.
  local args_file
  args_file="$(mktemp)"
  printf '%s' "${PROGRAM_ARGUMENTS_BLOCK}" >"${args_file}"

  rendered="$(
    awk -v user="$(xml_escape "${SERVICE_USER}")" \
        -v home="$(xml_escape "${SERVICE_HOME}")" \
        -v path_env="$(xml_escape "${SERVICE_PATH}")" \
        -v log_out="$(xml_escape "${LOG_OUT}")" \
        -v log_err="$(xml_escape "${LOG_ERR}")" \
        -v args_file="${args_file}" '
      /REPLACE_PROGRAM_ARGUMENTS/ {
        while ((getline line < args_file) > 0) print line
        close(args_file)
        next
      }
      {
        gsub(/REPLACE_USER/, user)
        gsub(/REPLACE_HOME/, home)
        gsub(/REPLACE_PATH/, path_env)
        gsub(/REPLACE_LOG_OUT/, log_out)
        gsub(/REPLACE_LOG_ERR/, log_err)
        print
      }
    ' "${TEMPLATE}"
  )"
  rm -f "${args_file}"

  if grep -q 'REPLACE_' <<<"${rendered}"; then
    die "template still contains REPLACE_ placeholders after rendering; update install-service.sh or the template"
  fi
  RENDERED_PLIST="${rendered}"
}

daemon_loaded() {
  launchctl print "${DOMAIN_TARGET}" >/dev/null 2>&1
}

bootout_if_loaded() {
  if daemon_loaded; then
    launchctl bootout "${DOMAIN_TARGET}" 2>/dev/null || true
  fi
}

uninstall_daemon() {
  require_root
  require_macos
  local had_plist=0
  local was_loaded=0
  if daemon_loaded; then
    was_loaded=1
  fi
  bootout_if_loaded
  if [[ -f "${PLIST_PATH}" ]]; then
    had_plist=1
    rm -f "${PLIST_PATH}"
  fi
  if [[ "${had_plist}" -eq 0 && "${was_loaded}" -eq 0 ]]; then
    echo "No LaunchDaemon at ${PLIST_PATH}; nothing to uninstall."
    exit 0
  fi
  if [[ "${was_loaded}" -eq 1 ]]; then
    echo "Unloaded ${DOMAIN_TARGET}."
  fi
  if [[ "${had_plist}" -eq 1 ]]; then
    echo "Removed ${PLIST_PATH}."
  else
    echo "No plist file remained at ${PLIST_PATH}."
  fi
  echo "tesmartctl will not start at boot. Env file and logs under the user home are left in place."
}

install_daemon() {
  require_root
  require_macos
  resolve_service_user
  resolve_tesmartctl
  check_env_file
  render_plist

  local log_dir
  log_dir="$(dirname "${LOG_OUT}")"

  echo "Service user : ${SERVICE_USER}"
  echo "Home         : ${SERVICE_HOME}"
  echo "tesmartctl   : ${TESMARTCTL_BIN}"
  echo "Env file     : ${RESOLVED_ENV_FILE}"
  echo "Plist path   : ${PLIST_PATH}"
  echo "Logs         : ${LOG_OUT}"
  echo "               ${LOG_ERR}"
  echo

  if [[ "${DRY_RUN}" -eq 1 ]]; then
    echo "----- rendered ${PLIST_NAME} (dry-run) -----"
    printf '%s\n' "${RENDERED_PLIST}"
    echo "----- end -----"
    return 0
  fi

  mkdir -p "${log_dir}"
  chown "${SERVICE_USER}:staff" "${log_dir}" 2>/dev/null || chown "${SERVICE_USER}" "${log_dir}"
  chmod 755 "${log_dir}"
  # Ensure log files exist and are writable by the service user before kickstart.
  touch "${LOG_OUT}" "${LOG_ERR}"
  chown "${SERVICE_USER}:staff" "${LOG_OUT}" "${LOG_ERR}" 2>/dev/null || chown "${SERVICE_USER}" "${LOG_OUT}" "${LOG_ERR}"
  chmod 644 "${LOG_OUT}" "${LOG_ERR}"

  umask 022
  printf '%s\n' "${RENDERED_PLIST}" >"${PLIST_PATH}"
  chown root:wheel "${PLIST_PATH}"
  chmod 644 "${PLIST_PATH}"

  bootout_if_loaded
  launchctl bootstrap system "${PLIST_PATH}"

  if [[ "${NO_START}" -eq 1 ]]; then
    echo "Installed ${PLIST_PATH} (bootstrapped; not kickstarted; --no-start)."
    echo "Start with: sudo launchctl kickstart -k ${DOMAIN_TARGET}"
  else
    launchctl kickstart -k "${DOMAIN_TARGET}"
    echo "Installed and started ${LABEL}."
    echo "Status: sudo launchctl print ${DOMAIN_TARGET}"
    echo "Logs:   tail -f ${LOG_OUT} ${LOG_ERR}"
  fi
}

if [[ "${UNINSTALL}" -eq 1 ]]; then
  uninstall_daemon
else
  install_daemon
fi
