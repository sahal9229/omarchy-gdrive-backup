# Omarchy Google Drive Backup

**A lightweight work-file cloner and safety net for Omarchy Linux** (Arch Linux, Hyprland, Wayland, Quickshell) built with **Python 3**, **`rclone`**, **`systemd` user timers**, **UPower D-Bus**, and **`notify-send`**.

Work on your projects every day with peace of mind: every new or updated file in your chosen work folder is automatically cloned to Google Drive on schedule (or with one click from your top bar), and **files are never deleted from Google Drive**—so if you accidentally delete something locally or something happens to your computer, your data stays safe in the cloud.

Built as a fast, low-overhead utility with zero Electron, zero Node.js, and zero background polling when idle.

---

## Screenshots

### Top-Panel Bar Integration
Native Quickshell bar widget (`sahal9229.gdrive-backup`) integrated into the Omarchy top bar with live status color/progress feedback:

![Omarchy Top Bar Icon](assets/bar-icon.png)

### Interactive Backup Panel
Click the bar icon to inspect backup status, last upload summary, next scheduled run, battery/AC state, and Google Drive quota, or trigger manual uploads, test connectivity, open logs, and edit settings:

![Google Drive Backup Panel](assets/panel-overview.png)

---

## What This System Can Do

### 1. Safe, Incremental Google Drive Backups
- Uses **`rclone copy`** (never `rclone sync`, `delete`, or `purge`), so deleting a file locally **never deletes** its copy on Google Drive.
- Compares checksums (`--checksum`) where supported and skips identical files without re-uploading.
- Preserves directory hierarchy recursively and handles spaces and special characters safely via subprocess argument lists.
- Excludes temporary and partially written files (`*.tmp`, `*.part`, `*.partial`, `*.crdownload`, `*.swp`, `*~`, `.~lock.*`, `.goutputstream-*`).
- Conservative transfer concurrency (`transfers = 2`, `checkers = 4`, `--tpslimit 8`, `--low-level-retries 10`) to stay light on CPU, memory, and Google Drive API quotas.

### 2. Native Omarchy Top-Panel Widget (+ Waybar Fallback)
- **Manual Upload (`Upload Now`)**: Prompts with a confirmation dialog before starting; if battery is below threshold and AC is unplugged, displays a clear low-battery warning while still allowing manual confirmation.
- **Live States & Progress**: Tracks `Idle`, `Checking`, `Uploading` (with percentage, speed, bytes, ETA, and current file), `Completed`, `Failed`, and `Skipped: Low battery`.
- **Event-Driven UI Updates**: Uses Quickshell `FileView` (`watchChanges: true`) on `state.json`—zero background polling when idle and closed.
- **Built-In Actions**: `Test` (network + Drive check), `Logs` (opens rotating log in an Omarchy terminal), `Settings` (inline editor), and `Reconnect OAuth` (`rclone config reconnect`).
- **Waybar Compatibility**: Includes `gdrive-backup status --waybar` (`integration/waybar.py`) for Waybar custom modules.

### 3. Weekday Systemd Scheduling (`Asia/Kolkata`)
- Runs via `systemd --user` (`gdrive-backup.timer` → `gdrive-backup.service`), not a custom Python sleep loop:
  - `OnCalendar=Mon..Fri *-*-* 07:00:00 Asia/Kolkata`
  - `Persistent=true` — automatically recovers missed weekday backups after reboot, login, or waking from suspend.
- Enforces single-instance execution with `fcntl.flock` (`backup.lock`) so manual clicks or overlapping timer triggers never spawn duplicate backups.

### 4. Intelligent, Event-Driven Battery Management
- Before every scheduled backup, checks UPower over D-Bus (with `/sys/class/power_supply/` fallback):
  - **Battery ≥ 30%** → runs normally.
  - **AC connected** (even if battery < 30%) → runs normally.
  - **Battery < 30% and AC disconnected** → skips the backup, notifies the user, persists a `pending-backup` state across reboots, and starts `gdrive-battery-monitor.service`.
- **`gdrive-battery-monitor.service`** uses `ConditionPathExists=%h/.local/state/gdrive-backup/pending-backup` so it stays completely inactive unless a backup is pending.
- Listens reactively to **UPower `PropertiesChanged`**, **`systemd-logind` `PrepareForSleep`** (wake from suspend), and **NetworkManager `StateChanged`** via GLib/Gio D-Bus, automatically resuming the backup when battery reaches 30% or AC is plugged in, then clears the pending flag and exits.

### 5. Network Reliability, Security & Notifications
- Verifies network reachability (`www.googleapis.com:443`) and `rclone` remote availability before starting transfers.
- Retries transient errors with exponential backoff (`5s`, `10s`, `20s`), while stopping immediately on OAuth authentication failures instead of retrying infinitely.
- Uses your existing `~/.config/rclone/rclone.conf` (never stores credentials in app config) and automatically redacts OAuth/Bearer tokens in rotating logs (`backup.log`, 2 MB × 3 backups).
- Enforces `0600` permissions on `settings.toml` and `state.json`, `0700` on config/state directories, and rejects shell metacharacters or unsafe paths like `/`.
- Sends concise desktop notifications via `notify-send` for start, completion, low-battery skip, battery-recovery resume, connection failure, and errors.

---

## Project Architecture

```text
gdrive-backup/
├── main.py                         # CLI entry point (`gdrive-backup`)
├── config/
│   └── settings.toml               # Default TOML configuration template
├── core/
│   ├── backup.py                   # rclone copy runner, progress parser, backoff retries
│   ├── battery.py                  # UPower/sysfs reader & event-driven D-Bus monitor
│   ├── config.py                   # TOML config loader, validator, atomic saver
│   ├── drive.py                    # rclone remote check, error classifier, OAuth helper
│   ├── logging_setup.py            # Rotating logs with token redaction
│   ├── network.py                  # Lightweight connectivity check
│   ├── notifications.py            # notify-send wrapper
│   ├── scheduler.py                # systemd --user timer management
│   └── state.py                    # Atomic state.json, pending-backup flag, flock guard
├── integration/
│   ├── panel_button.py             # JSON bridge for panel actions & settings
│   └── waybar.py                   # Waybar custom module JSON emitter
├── manifest.json                   # Omarchy shell plugin manifest (sahal9229.gdrive-backup)
├── LICENSE                         # MIT License
├── Panel.qml                       # Native Omarchy Quickshell bar widget & popup panel
├── GDriveIcon.qml                  # Vector cloud-upload bar & hero icon
├── Model.js                        # QML formatting & JSON helpers
├── systemd/
│   ├── gdrive-backup.service
│   ├── gdrive-backup.timer
│   └── gdrive-battery-monitor.service
├── scripts/
│   ├── install.sh                  # Interactive Arch/Omarchy installer
│   ├── uninstall.sh                # Clean uninstaller (never touches user data/rclone)
│   └── status.sh                   # Quick status, timer, and log viewer
├── tests/
│   └── test_gdrive_backup.py       # 17 automated scenario & security tests
└── docs/
    ├── CONFIGURATION.md
    ├── TESTING.md
    └── TROUBLESHOOTING.md
```

---

## Requirements

- **OS:** Omarchy Linux / Arch Linux
- **Packages:** `rclone`, `python`, `python-gobject`, `upower`, `libnotify`, `jq` (checked/installed automatically by `scripts/install.sh`)
- **rclone remote:** A configured Google Drive remote (default: `gdrive`)

---

## Installation

### Option A: Omarchy Plugin CLI
```bash
omarchy plugin add https://github.com/sahal9229/omarchy-gdrive-backup.git --enable
```
Then optionally run `./scripts/install.sh` inside `~/.config/omarchy/plugins/sahal9229.gdrive-backup` to enable the weekday `systemd` timer and battery monitor.

### Option B: Full Installer (Panel + CLI + Systemd Timer)
```bash
git clone https://github.com/sahal9229/omarchy-gdrive-backup.git
cd omarchy-gdrive-backup
./scripts/install.sh
```

The full installer:
1. Checks and installs missing Arch packages (`rclone`, `python`, `libnotify`, `upower`, `jq`, `python-gobject`).
2. Installs the CLI to `~/.local/bin/gdrive-backup` and application files to `~/.local/share/gdrive-backup`.
3. Creates `~/.config/gdrive-backup/settings.toml` (`0600`) and asks for your local folder and Google Drive destination.
4. Installs `systemd --user` units into `~/.config/systemd/user/`.
5. Installs and validates the `sahal9229.gdrive-backup` widget in `~/.config/omarchy/plugins/`.
6. Validates your local folder and `gdrive:` remote (launching `rclone` OAuth setup if needed).
7. Enables the weekday timer **only after explicit confirmation**.

Non-interactive example:
```bash
./scripts/install.sh \
  --local-folder "~/Documents/ML-Projects" \
  --destination "gdrive:Omarchy-Backups/ML-Projects" \
  --enable-schedule \
  --yes
```

---

## CLI Usage

```bash
gdrive-backup status                  # Human-readable status, battery, and schedule
gdrive-backup status --json           # Full JSON snapshot
gdrive-backup status --waybar         # Waybar custom module JSON
gdrive-backup test                    # Verify network + Google Drive remote
gdrive-backup auth                    # Configure or reconnect OAuth via rclone
gdrive-backup run --trigger manual    # Run an immediate backup
gdrive-backup run --dry-run           # Simulate upload without transferring files
gdrive-backup schedule status         # Check systemd timer state
gdrive-backup schedule enable         # Enable Mon-Fri 07:00 AM IST timer
gdrive-backup schedule disable        # Disable scheduled timer
./scripts/status.sh                   # Full status + systemd units + recent logs
```

---

## Configuration & Docs

User settings live at `~/.config/gdrive-backup/settings.toml`. See the detailed guides:
- [Configuration Reference](docs/CONFIGURATION.md) — all `settings.toml` options, OAuth setup, and Waybar snippet
- [Testing Guide](docs/TESTING.md) — running the 17 automated scenario tests and plugin validation
- [Troubleshooting Guide](docs/TROUBLESHOOTING.md) — resolving expired OAuth tokens, panel issues, or timer checks

---

## Testing & Validation

```bash
# Run all 17 isolated scenario tests (uses temporary local rclone remotes & sysfs mocks)
python3 -m unittest discover -s tests -v

# Validate the Omarchy shell plugin manifest & QML
omarchy plugin validate .
qmllint -I "$OMARCHY_PATH/shell" *.qml
```

---

## Uninstall

Removes only this application's files, `systemd --user` units, and panel widget. Never touches your local folders, Google Drive files, or `~/.config/rclone/rclone.conf`:

```bash
./scripts/uninstall.sh
# Or also remove ~/.config/gdrive-backup/settings.toml:
./scripts/uninstall.sh --purge-config
```
