#!/usr/bin/env bash
set -euo pipefail

# Installer for Omarchy Google Drive Backup
# Safe, idempotent, and never enables scheduled backups without explicit user confirmation.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

XDG_CONFIG_HOME="${XDG_CONFIG_HOME:-$HOME/.config}"
XDG_DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
XDG_STATE_HOME="${XDG_STATE_HOME:-$HOME/.local/state}"

APP_DIR="${XDG_DATA_HOME}/gdrive-backup"
BIN_DIR="${HOME}/.local/bin"
BIN_PATH="${BIN_DIR}/gdrive-backup"
CFG_DIR="${XDG_CONFIG_HOME}/gdrive-backup"
CFG_FILE="${CFG_DIR}/settings.toml"
STATE_DIR="${XDG_STATE_HOME}/gdrive-backup"
SYSTEMD_USER_DIR="${XDG_CONFIG_HOME}/systemd/user"
PLUGIN_ID="sahal9229.gdrive-backup"
OMARCHY_PLUGIN_DIR="${XDG_CONFIG_HOME}/omarchy/plugins/${PLUGIN_ID}"

NON_INTERACTIVE=0
ENABLE_SCHEDULE=0
SKIP_PKG_INSTALL=0
SKIP_SYSTEMD=0
SKIP_PANEL=0
LOCAL_FOLDER_ARG=""
DEST_ARG=""

usage() {
  cat <<EOF
Usage: $(basename "$0") [options]

Options:
  --local-folder PATH   Local folder to back up (e.g. ~/Documents/ML-Projects)
  --destination DEST    Google Drive destination (e.g. gdrive:Omarchy-Backups/ML-Projects)
  --enable-schedule     Explicitly enable the weekday timer after validation passes
  --skip-pkgs           Skip checking/installing Arch Linux packages
  --skip-systemd        Skip systemd user unit installation (useful in sandboxes)
  --skip-panel          Skip Omarchy panel plugin installation
  --yes                 Non-interactive mode (does NOT enable timer unless --enable-schedule)
  -h, --help            Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --local-folder) LOCAL_FOLDER_ARG="$2"; shift 2 ;;
    --destination) DEST_ARG="$2"; shift 2 ;;
    --enable-schedule) ENABLE_SCHEDULE=1; shift ;;
    --skip-pkgs) SKIP_PKG_INSTALL=1; shift ;;
    --skip-systemd) SKIP_SYSTEMD=1; shift ;;
    --skip-panel) SKIP_PANEL=1; shift ;;
    --yes) NON_INTERACTIVE=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $1" >&2; usage; exit 1 ;;
  esac
done

info()  { printf "\033[1;34m[install]\033[0m %s\n" "$*"; }
warn()  { printf "\033[1;33m[warn]\033[0m %s\n" "$*"; }
ok()    { printf "\033[1;32m[ok]\033[0m %s\n" "$*"; }
err()   { printf "\033[1;31m[error]\033[0m %s\n" "$*" >&2; }

# 1. Check and install Arch Linux dependencies
if [[ "$SKIP_PKG_INSTALL" -eq 0 ]]; then
  info "Checking required Arch Linux dependencies..."
  MISSING_PKGS=()
  command -v rclone >/dev/null 2>&1      || MISSING_PKGS+=("rclone")
  command -v python3 >/dev/null 2>&1     || MISSING_PKGS+=("python")
  command -v notify-send >/dev/null 2>&1 || MISSING_PKGS+=("libnotify")
  command -v upower >/dev/null 2>&1      || MISSING_PKGS+=("upower")
  command -v jq >/dev/null 2>&1          || MISSING_PKGS+=("jq")
  python3 -c "import gi" >/dev/null 2>&1 || MISSING_PKGS+=("python-gobject")

  if [[ ${#MISSING_PKGS[@]} -gt 0 ]]; then
    warn "Missing packages: ${MISSING_PKGS[*]}"
    if command -v pacman >/dev/null 2>&1; then
      if [[ "$NON_INTERACTIVE" -eq 1 ]]; then
        sudo pacman -S --needed --noconfirm "${MISSING_PKGS[@]}"
      else
        read -r -p "Install missing packages with pacman now? [Y/n] " ans
        if [[ -z "$ans" || "$ans" =~ ^[Yy]$ ]]; then
          sudo pacman -S --needed "${MISSING_PKGS[@]}"
        else
          err "Cannot continue without required packages: ${MISSING_PKGS[*]}"
          exit 1
        fi
      fi
    else
      err "pacman not found. Install manually: ${MISSING_PKGS[*]}"
      exit 1
    fi
  fi
  ok "All required dependencies are installed."
fi

# 2. Create application, config, state, and bin directories
info "Installing application files to ${APP_DIR}..."
if [[ -L "${APP_DIR}" ]]; then
  err "Refusing to install into symlinked application directory: ${APP_DIR}"
  exit 1
fi
DATA_HOME_REAL="$(realpath -m "${XDG_DATA_HOME}")"
APP_DIR_REAL="$(realpath -m "${APP_DIR}")"
REPO_ROOT_REAL="$(realpath -m "${REPO_ROOT}")"
if [[ "${APP_DIR_REAL}" != "${DATA_HOME_REAL}/gdrive-backup" ]]; then
  err "Resolved application directory escapes data home: ${APP_DIR_REAL}"
  exit 1
fi

mkdir -p "${APP_DIR}" "${BIN_DIR}" "${CFG_DIR}" "${STATE_DIR}"
chmod 700 "${CFG_DIR}" "${STATE_DIR}"

if [[ "${REPO_ROOT_REAL}" != "${APP_DIR_REAL}" ]]; then
  rm -rf "${APP_DIR}/core" "${APP_DIR}/integration" "${APP_DIR}/config" "${APP_DIR}/systemd" "${APP_DIR}/scripts"
  cp -a "${REPO_ROOT}/core" "${APP_DIR}/"
  cp -a "${REPO_ROOT}/integration" "${APP_DIR}/"
  cp -a "${REPO_ROOT}/config" "${APP_DIR}/"
  cp -a "${REPO_ROOT}/systemd" "${APP_DIR}/"
  cp -a "${REPO_ROOT}/scripts" "${APP_DIR}/"
  cp -a "${REPO_ROOT}/main.py" "${APP_DIR}/main.py"
  chmod 755 "${APP_DIR}/main.py"
fi

cat > "${BIN_PATH}" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
exec python3 "${DATA_HOME}/gdrive-backup/main.py" "$@"
EOF
chmod 755 "${BIN_PATH}"
ok "Installed CLI wrapper at ${BIN_PATH}"

# 3. Install or preserve configuration
if [[ ! -f "${CFG_FILE}" ]]; then
  cp "${REPO_ROOT}/config/settings.toml" "${CFG_FILE}"
  chmod 600 "${CFG_FILE}"
  ok "Created default configuration at ${CFG_FILE} (mode 0600)"
else
  chmod 600 "${CFG_FILE}"
  ok "Preserved existing configuration at ${CFG_FILE}"
fi

if [[ -n "$LOCAL_FOLDER_ARG" || -n "$DEST_ARG" ]]; then
  PYTHONPATH="${APP_DIR}" python3 - "$CFG_FILE" "$LOCAL_FOLDER_ARG" "$DEST_ARG" <<'PY'
import sys
from pathlib import Path
from core.config import load_config, save_config

cfg_path = Path(sys.argv[1])
local_folder = sys.argv[2]
dest = sys.argv[3]
cfg = load_config(cfg_path)
if local_folder:
    cfg.backup.local_folder = local_folder
if dest:
    cfg.backup.destination = dest
save_config(cfg, cfg_path)
PY
  ok "Updated folder/destination in ${CFG_FILE}"
elif [[ "$NON_INTERACTIVE" -eq 0 ]]; then
  current_folder=$(PYTHONPATH="${APP_DIR}" python3 -c 'import sys; from pathlib import Path; from core.config import load_config; print(load_config(Path(sys.argv[1])).backup.local_folder)' "${CFG_FILE}")
  current_dest=$(PYTHONPATH="${APP_DIR}" python3 -c 'import sys; from pathlib import Path; from core.config import load_config; print(load_config(Path(sys.argv[1])).backup.destination)' "${CFG_FILE}")
  read -r -p "Local backup folder [${current_folder}]: " input_folder
  read -r -p "Google Drive destination [${current_dest}]: " input_dest
  if [[ -n "$input_folder" || -n "$input_dest" ]]; then
    PYTHONPATH="${APP_DIR}" python3 - "$CFG_FILE" "${input_folder:-$current_folder}" "${input_dest:-$current_dest}" <<'PY'
import sys
from pathlib import Path
from core.config import load_config, save_config

cfg_path = Path(sys.argv[1])
cfg = load_config(cfg_path)
cfg.backup.local_folder = sys.argv[2]
cfg.backup.destination = sys.argv[3]
save_config(cfg, cfg_path)
PY
    ok "Configuration updated."
  fi
fi

# 4. Install systemd user units (disabled until explicitly confirmed)
if [[ "$SKIP_SYSTEMD" -eq 0 ]]; then
  info "Installing systemd user service and timer units..."
  mkdir -p "${SYSTEMD_USER_DIR}"
  cp "${REPO_ROOT}/systemd/gdrive-backup.service" "${SYSTEMD_USER_DIR}/gdrive-backup.service"
  cp "${REPO_ROOT}/systemd/gdrive-battery-monitor.service" "${SYSTEMD_USER_DIR}/gdrive-battery-monitor.service"
  # Render timer from current settings.toml
  PYTHONPATH="${APP_DIR}" python3 - "$CFG_FILE" "${SYSTEMD_USER_DIR}/gdrive-backup.timer" <<'PY'
import sys
from pathlib import Path
from core.config import load_config
from core.scheduler import render_timer_unit

cfg = load_config(Path(sys.argv[1]))
Path(sys.argv[2]).write_text(render_timer_unit(cfg.schedule), encoding="utf-8")
PY
  if systemctl --user daemon-reload >/dev/null 2>&1; then
    # Battery monitor only activates when pending-backup flag exists
    systemctl --user enable gdrive-battery-monitor.service >/dev/null 2>&1 || true
    ok "Systemd user units installed and reloaded."
  else
    warn "systemd --user is not reachable in this environment; units copied to ${SYSTEMD_USER_DIR}."
  fi
fi

# 5. Install Omarchy top-panel plugin (validate destination, preserve Marketplace checkouts, replace only owned files)
if [[ "$SKIP_PANEL" -eq 0 ]]; then
  if [[ -d "${XDG_CONFIG_HOME}/omarchy" ]] || command -v omarchy >/dev/null 2>&1; then
    PLUGINS_BASE="${XDG_CONFIG_HOME}/omarchy/plugins"
    mkdir -p "${PLUGINS_BASE}"
    if [[ -L "${PLUGINS_BASE}" ]] || [[ -L "${OMARCHY_PLUGIN_DIR}" ]]; then
      err "Refusing to modify symlinked Omarchy plugin path: ${OMARCHY_PLUGIN_DIR}"
      exit 1
    fi
    PLUGINS_BASE_REAL="$(realpath -m "${PLUGINS_BASE}")"
    PLUGIN_DIR_REAL="$(realpath -m "${OMARCHY_PLUGIN_DIR}")"
    if [[ "${PLUGIN_DIR_REAL}" != "${PLUGINS_BASE_REAL}/${PLUGIN_ID}" ]]; then
      err "Resolved plugin directory escapes ${PLUGINS_BASE_REAL}: ${PLUGIN_DIR_REAL}"
      exit 1
    fi

    # Clean up legacy non-symlink local.gdrive-backup folder if migrating
    LEGACY_PLUGIN_DIR="${PLUGINS_BASE}/local.gdrive-backup"
    if [[ -d "${LEGACY_PLUGIN_DIR}" && ! -L "${LEGACY_PLUGIN_DIR}" ]]; then
      LEGACY_REAL="$(realpath -m "${LEGACY_PLUGIN_DIR}")"
      if [[ "${LEGACY_REAL}" == "${PLUGINS_BASE_REAL}/local.gdrive-backup" ]]; then
        if command -v omarchy >/dev/null 2>&1; then
          omarchy plugin disable local.gdrive-backup >/dev/null 2>&1 || true
        fi
        rm -rf "${LEGACY_PLUGIN_DIR}"
      fi
    fi

    if [[ "${REPO_ROOT_REAL}" == "${PLUGIN_DIR_REAL}" ]] || [[ -d "${OMARCHY_PLUGIN_DIR}/.git" ]]; then
      info "Preserving Marketplace-managed plugin checkout at ${OMARCHY_PLUGIN_DIR}..."
    else
      info "Installing Omarchy bar plugin (${PLUGIN_ID}) to ${OMARCHY_PLUGIN_DIR}..."
      mkdir -p "${OMARCHY_PLUGIN_DIR}"
      for owned_file in manifest.json LICENSE Panel.qml GDriveIcon.qml Model.js; do
        install -m 0644 "${REPO_ROOT}/${owned_file}" "${OMARCHY_PLUGIN_DIR}/${owned_file}"
      done
    fi

    if command -v omarchy >/dev/null 2>&1; then
      omarchy plugin validate "${OMARCHY_PLUGIN_DIR}"
      omarchy-shell shell rescanPlugins >/dev/null 2>&1 || true
      sleep 1
      if ! jq -e --arg id "${PLUGIN_ID}" '.bar.layout | .. | objects | select(.id? == $id)' "${XDG_CONFIG_HOME}/omarchy/shell.json" >/dev/null 2>&1; then
        omarchy plugin enable "${PLUGIN_ID}" --section right >/dev/null 2>&1 || true
      fi
    fi
    ok "Omarchy panel integration installed."
  else
    warn "Omarchy shell config not detected; skipping Omarchy plugin install. Use '${BIN_PATH} status --waybar' for Waybar."
  fi
fi

# 6. Validate Google Drive remote & local folder before allowing schedule enablement
info "Validating configuration and Google Drive remote..."
CONFIG_READY=1

if ! PYTHONPATH="${APP_DIR}" python3 - "$CFG_FILE" <<'PY'
import sys
from pathlib import Path
from core.config import ConfigError, load_config, validate_local_folder_exists

cfg = load_config(Path(sys.argv[1]))
try:
    resolved = validate_local_folder_exists(cfg.backup.local_folder)
    print(f"Local folder OK: {resolved}")
except ConfigError as exc:
    print(f"Local folder check failed: {exc}", file=sys.stderr)
    sys.exit(1)
PY
then
  CONFIG_READY=0
  warn "Create or update your local backup folder in ${CFG_FILE} before enabling scheduled backups."
fi

if ! "${BIN_PATH}" test; then
  if [[ "$NON_INTERACTIVE" -eq 0 ]]; then
    read -r -p "Google Drive remote check failed. Run 'rclone config' OAuth setup now? [Y/n] " auth_ans
    if [[ -z "$auth_ans" || "$auth_ans" =~ ^[Yy]$ ]]; then
      "${BIN_PATH}" auth || true
      if ! "${BIN_PATH}" test; then
        CONFIG_READY=0
      fi
    else
      CONFIG_READY=0
    fi
  else
    CONFIG_READY=0
  fi
fi

# 7. Enable scheduled timer ONLY after validation succeeds AND user explicitly confirms
if [[ "$SKIP_SYSTEMD" -eq 0 ]]; then
  if [[ "$CONFIG_READY" -eq 1 ]]; then
    SHOULD_ENABLE=0
    if [[ "$ENABLE_SCHEDULE" -eq 1 ]]; then
      SHOULD_ENABLE=1
    elif [[ "$NON_INTERACTIVE" -eq 0 ]]; then
      read -r -p "Configuration & Drive verified. Enable weekday 07:00 AM IST scheduled backup now? [y/N] " sched_ans
      if [[ "$sched_ans" =~ ^[Yy]$ ]]; then
        SHOULD_ENABLE=1
      fi
    fi

    if [[ "$SHOULD_ENABLE" -eq 1 ]]; then
      "${BIN_PATH}" schedule enable
      ok "Scheduled weekday backup enabled."
    else
      info "Scheduled backup left disabled. Enable later with: gdrive-backup schedule enable"
    fi
  else
    warn "Setup validation incomplete; scheduled backup NOT enabled."
    warn "Once fixed, run: gdrive-backup test && gdrive-backup schedule enable"
  fi
fi

ok "Installation finished."
