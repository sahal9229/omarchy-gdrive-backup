#!/usr/bin/env bash
set -euo pipefail

# Clean uninstaller for Omarchy Google Drive Backup.
# Removes only this application's files, units, and panel plugin.
# Never deletes user local folders, Google Drive data, or rclone credentials.

XDG_CONFIG_HOME="${XDG_CONFIG_HOME:-$HOME/.config}"
XDG_DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
XDG_STATE_HOME="${XDG_STATE_HOME:-$HOME/.local/state}"

APP_DIR="${XDG_DATA_HOME}/gdrive-backup"
BIN_PATH="${HOME}/.local/bin/gdrive-backup"
CFG_DIR="${XDG_CONFIG_HOME}/gdrive-backup"
STATE_DIR="${XDG_STATE_HOME}/gdrive-backup"
SYSTEMD_USER_DIR="${XDG_CONFIG_HOME}/systemd/user"
PLUGIN_ID="sahal9229.gdrive-backup"
OMARCHY_PLUGIN_DIR="${XDG_CONFIG_HOME}/omarchy/plugins/${PLUGIN_ID}"

PURGE_CONFIG=0
if [[ "${1:-}" == "--purge-config" ]]; then
  PURGE_CONFIG=1
fi

info() { printf "\033[1;34m[uninstall]\033[0m %s\n" "$*"; }
ok()   { printf "\033[1;32m[ok]\033[0m %s\n" "$*"; }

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
for pdir in "${OMARCHY_PLUGIN_DIR}" "${XDG_CONFIG_HOME}/omarchy/plugins/local.gdrive-backup"; do
  if [[ -e "${pdir}" && ! -L "${pdir}" ]]; then
    rm -rf "${pdir}"
  fi
done
if command -v omarchy-shell >/dev/null 2>&1; then
  omarchy-shell shell rescanPlugins >/dev/null 2>&1 || true
fi
ok "Removed Omarchy panel plugin."

info "Removing application binaries and state..."
rm -f "${BIN_PATH}"
rm -rf "${APP_DIR}" "${STATE_DIR}"
ok "Removed ${BIN_PATH}, ${APP_DIR}, and ${STATE_DIR}."

if [[ "$PURGE_CONFIG" -eq 1 ]]; then
  rm -rf "${CFG_DIR}"
  ok "Removed configuration directory ${CFG_DIR}."
else
  info "Preserved user configuration at ${CFG_DIR} (pass --purge-config to remove it)."
fi

ok "Uninstall complete. Local data, Google Drive files, and rclone credentials were untouched."
