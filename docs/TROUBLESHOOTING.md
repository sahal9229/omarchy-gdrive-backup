# Troubleshooting Guide

## 1. Google Drive Authentication Failed / Token Expired

Symptoms: Status shows `Failed` with `invalid_grant` or `Google Drive connection failed.`

Fix:
```bash
gdrive-backup auth
gdrive-backup test
```
Or click **Reconnect Google Drive (OAuth)** inside the Omarchy panel widget.

## 2. Panel Icon Missing from Omarchy Top Bar

1. Validate the installed plugin:
   ```bash
   omarchy plugin validate ~/.config/omarchy/plugins/sahal9229.gdrive-backup
   ```
2. Rescan and enable:
   ```bash
   omarchy-shell shell rescanPlugins
   omarchy plugin enable sahal9229.gdrive-backup
   ```
3. Inspect logs if QML failed to load:
   ```bash
   journalctl --user -u omarchy-shell -n 50 --no-pager
   ```

## 3. Scheduled Backup Did Not Run at 07:00 AM

Check timer status and next elapse:
```bash
systemctl --user status gdrive-backup.timer
systemctl --user list-timers gdrive-backup.timer
journalctl --user -u gdrive-backup.service -n 50 --no-pager
```
Ensure `schedule.enabled = true` in `~/.config/gdrive-backup/settings.toml` or run:
```bash
gdrive-backup schedule enable
```

## 4. Pending Retry Did Not Start After Charging to 30%

Check whether the pending flag exists and inspect the monitor service:
```bash
ls -la ~/.local/state/gdrive-backup/pending-backup
systemctl --user status gdrive-battery-monitor.service
journalctl --user -u gdrive-battery-monitor.service -n 50 --no-pager
```
If the service was not enabled yet:
```bash
systemctl --user enable --now gdrive-battery-monitor.service
```

## 5. Logs and State Inspection

- Application log: `~/.local/state/gdrive-backup/backup.log`
- Persistent state: `~/.local/state/gdrive-backup/state.json`
- Quick diagnostic summary: `./scripts/status.sh`
