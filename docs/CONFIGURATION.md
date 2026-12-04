# Configuration Documentation

User configuration is stored at `~/.config/gdrive-backup/settings.toml` with `0600` permissions (directory `0700`).

## Example `settings.toml`

```toml
[backup]
local_folder = "~/Documents/ML-Projects"
destination = "gdrive:Omarchy-Backups/ML-Projects"
checksum = true
transfers = 2
checkers = 4
timeout_seconds = 60
connect_timeout_seconds = 15
run_timeout_seconds = 3600
max_retries = 3
retry_base_delay_seconds = 5
bwlimit = ""
exclude_patterns = [
  "*.tmp",
  "*.temp",
  "*.part",
  "*.partial",
  "*.crdownload",
  "*.download",
  "*.swp",
  "*.swo",
  "*~",
  ".~lock.*",
  ".goutputstream-*",
]

[battery]
threshold = 30
allow_on_ac = true

[schedule]
enabled = false
days = "Mon..Fri"
time = "07:00:00"
timezone = "Asia/Kolkata"
persistent = true

[notifications]
enabled = true
notify_on_start = true
notify_on_success = true
notify_on_skip = true
notify_on_failure = true
```

## Field Reference

### `[backup]`
- `local_folder`: Local directory to back up. `~` is expanded safely; shell variables (`$VAR`) and command substitutions are rejected.
- `destination`: `rclone` target in `<remote>:<folder>` format (must include a subfolder path, never Drive root).
- `checksum`: Enables `--checksum` comparison on `rclone copy` (MD5 on Google Drive).
- `transfers` / `checkers`: Conservative concurrency bounds (`1..8` transfers, `1..16` checkers).
- `bwlimit`: Optional bandwidth cap (e.g. `"5M"`, `"500K"`).
- `exclude_patterns`: Glob patterns skipped by `rclone` to avoid temporary or partially written files.

### `[battery]`
- `threshold`: Minimum battery percentage (`1..100`) required for scheduled backups when AC is unplugged.
- `allow_on_ac`: When `true`, allows scheduled backups at any battery level if AC power is connected.

### `[schedule]`
- `enabled`: Controls whether `gdrive-backup.timer` is enabled.
- `days`, `time`, `timezone`, `persistent`: Rendered into `~/.config/systemd/user/gdrive-backup.timer` as `OnCalendar=<days> *-*-* <time> <timezone>` and `Persistent=<true|false>`.

### `[notifications]`
- `enabled` and per-category flags (`notify_on_start`, `notify_on_success`, `notify_on_skip`, `notify_on_failure`).

## Google Drive Authentication

OAuth tokens are managed exclusively by `rclone` in `~/.config/rclone/rclone.conf` and never stored in `settings.toml`.

To configure or refresh OAuth credentials:

```bash
gdrive-backup auth --remote gdrive
gdrive-backup test
```

## Optional Waybar Configuration

Omarchy's default top bar is Quickshell (`local.gdrive-backup` plugin). If you use Waybar instead, add a custom module:

```jsonc
"custom/gdrive-backup": {
  "exec": "gdrive-backup status --waybar",
  "return-type": "json",
  "interval": 15,
  "on-click": "gdrive-backup run --trigger manual",
  "on-click-right": "gdrive-backup test"
}
```
