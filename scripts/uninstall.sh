#!/usr/bin/env bash
set -euo pipefail

# Clean uninstaller for Omarchy Google Drive Backup.
# Removes only this application's files, units, and installer-owned plugin files.
# Never deletes user local folders, Google Drive data, rclone credentials, or Marketplace git checkouts.

XDG_CONFIG_HOME="${XDG_CONFIG_HOME:-$HOME/.config}"
XDG_DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
XDG_STATE_HOME="${XDG_STATE_HOME:-$HOME/.local/state}"

APP_DIR="${XDG_DATA_HOME}/gdrive-backup"
BIN_PATH="${HOME}/.local/bin/gdrive-backup"
CFG_DIR="${XDG_CONFIG_HOME}/gdrive-backup"
STATE_DIR="${XDG_STATE_HOME}/gdrive-backup"
SYSTEMD_USER_DIR="${XDG_CONFIG_HOME}/systemd/user"
PLUGIN_ID="sahal9229.gdrive-backup"
OMARCHY_DIR="${XDG_CONFIG_HOME}/omarchy"
PLUGINS_BASE="${OMARCHY_DIR}/plugins"
OMARCHY_PLUGIN_DIR="${PLUGINS_BASE}/${PLUGIN_ID}"

PURGE_CONFIG=0
if [[ "${1:-}" == "--purge-config" ]]; then
  PURGE_CONFIG=1
fi

info() { printf "\033[1;34m[uninstall]\033[0m %s\n" "$*"; }
warn() { printf "\033[1;33m[warn]\033[0m %s\n" "$*"; }
ok()   { printf "\033[1;32m[ok]\033[0m %s\n" "$*"; }

is_owned_plugin_manifest() {
  local manifest_path="$1"
  [[ -f "${manifest_path}" && ! -L "${manifest_path}" ]] || return 1
  if command -v jq >/dev/null 2>&1; then
    jq -e '.id == "sahal9229.gdrive-backup" or .id == "local.gdrive-backup"' "${manifest_path}" >/dev/null 2>&1
  else
    grep -Eq '"id"[[:space:]]*:[[:space:]]*"(sahal9229|local)\.gdrive-backup"' "${manifest_path}"
  fi
}

remove_verified_dir() {
  local base_dir="$1"
  local target_name="$2"
  local target_dir="${base_dir}/${target_name}"
  if [[ -L "${base_dir}" ]] || [[ -L "${target_dir}" ]]; then
    warn "Skipping symlinked path: ${target_dir}"
    return 0
  fi
  if [[ -d "${target_dir}" ]]; then
    local base_real target_real
    base_real="$(realpath -m "${base_dir}")"
    target_real="$(realpath -m "${target_dir}")"
    if [[ "${target_real}" == "${base_real}/${target_name}" ]]; then
      rm -rf "${target_dir}"
    else
      warn "Skipping directory escaping ${base_real}: ${target_real}"
    fi
  fi
}

info "Stopping and disabling systemd user units..."
if command -v systemctl >/dev/null 2>&1; then
  systemctl --user disable --now gdrive-backup.timer >/dev/null 2>&1 || true
  systemctl --user stop gdrive-backup.service >/dev/null 2>&1 || true
  systemctl --user disable --now gdrive-battery-monitor.service >/dev/null 2>&1 || true
fi

rm -f \
  "${SYSTEMD_USER_DIR}/gdrive-backup.timer" \
  "${SYSTEMD_USER_DIR}/gdrive-backup.service" \
  "${SYSTEMD_USER_DIR}/gdrive-battery-monitor.service"

if command -v systemctl >/dev/null 2>&1; then
  systemctl --user daemon-reload >/dev/null 2>&1 || true
fi
ok "Removed systemd user units."

info "Removing Omarchy panel plugin..."
if command -v omarchy >/dev/null 2>&1; then
  omarchy plugin disable "${PLUGIN_ID}" >/dev/null 2>&1 || true
  omarchy plugin disable local.gdrive-backup >/dev/null 2>&1 || true
fi

if [[ -L "${OMARCHY_DIR}" ]] || [[ -L "${PLUGINS_BASE}" ]]; then
  warn "Skipping plugin removal because parent path is a symlink: ${PLUGINS_BASE}"
elif [[ -d "${PLUGINS_BASE}" ]]; then
  PLUGINS_BASE_REAL="$(realpath -m "${PLUGINS_BASE}")"
  for plugin_name in "${PLUGIN_ID}" "local.gdrive-backup"; do
    pdir="${PLUGINS_BASE}/${plugin_name}"
    if [[ -L "${pdir}" ]]; then
      warn "Skipping symlinked plugin directory: ${pdir}"
      continue
    fi
    [[ -d "${pdir}" ]] || continue
    pdir_real="$(realpath -m "${pdir}")"
    if [[ "${pdir_real}" != "${PLUGINS_BASE_REAL}/${plugin_name}" ]]; then
      warn "Skipping plugin directory escaping ${PLUGINS_BASE_REAL}: ${pdir_real}"
      continue
    fi
    if [[ -d "${pdir}/.git" ]]; then
      info "Preserving Marketplace-managed plugin checkout at ${pdir} (remove via 'omarchy plugin remove ${plugin_name}')."
      continue
    fi
    if ! is_owned_plugin_manifest "${pdir}/manifest.json"; then
      warn "Skipping unowned plugin directory without matching manifest: ${pdir}"
      continue
    fi
    for owned_file in manifest.json LICENSE Panel.qml GDriveIcon.qml Model.js; do
      if [[ -e "${pdir}/${owned_file}" && ! -L "${pdir}/${owned_file}" ]]; then
        rm -f "${pdir}/${owned_file}"
      fi
    done
    rmdir "${pdir}" 2>/dev/null || true
  done
fi

if command -v omarchy-shell >/dev/null 2>&1; then
  omarchy-shell shell rescanPlugins >/dev/null 2>&1 || true
fi
ok "Completed Omarchy panel plugin cleanup."

info "Removing application binaries and state..."
if [[ ! -L "${BIN_PATH}" ]]; then
  rm -f "${BIN_PATH}"
fi
remove_verified_dir "${XDG_DATA_HOME}" "gdrive-backup"
remove_verified_dir "${XDG_STATE_HOME}" "gdrive-backup"
ok "Removed ${BIN_PATH}, ${APP_DIR}, and ${STATE_DIR}."

if [[ "$PURGE_CONFIG" -eq 1 ]]; then
  remove_verified_dir "${XDG_CONFIG_HOME}" "gdrive-backup"
  ok "Removed configuration directory ${CFG_DIR}."
else
  info "Preserved user configuration at ${CFG_DIR} (pass --purge-config to remove it)."
fi

ok "Uninstall complete. Local data, Google Drive files, and rclone credentials were untouched."
