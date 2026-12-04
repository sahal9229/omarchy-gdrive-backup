#!/usr/bin/env bash
set -euo pipefail

BIN_PATH="${HOME}/.local/bin/gdrive-backup"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_MAIN="${SCRIPT_DIR}/../main.py"

if [[ -x "$BIN_PATH" ]]; then
  CLI=("$BIN_PATH")
else
  CLI=(python3 "$REPO_MAIN")
fi

echo "=== Google Drive Backup Status ==="
"${CLI[@]}" status

echo ""
echo "=== systemd Timer ==="
systemctl --user status gdrive-backup.timer --no-pager 2>/dev/null || echo "Timer not loaded."

echo ""
echo "=== Battery Monitor Service ==="
systemctl --user status gdrive-battery-monitor.service --no-pager 2>/dev/null || echo "Battery monitor inactive."

LOG_FILE="${XDG_STATE_HOME:-$HOME/.local/state}/gdrive-backup/backup.log"
if [[ -f "$LOG_FILE" ]]; then
  echo ""
  echo "=== Recent Log Entries ==="
  tail -n 15 "$LOG_FILE"
fi
