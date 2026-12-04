"""Backend bridge for the Omarchy panel widget and Waybar button actions."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from core.battery import read_battery_status, should_allow_scheduled_backup
from core.config import ConfigError, load_config, save_config, validate_local_folder_exists
from core.drive import reconnect_remote_interactive, validate_remote
from core.logging_setup import get_log_path
from core.network import check_connectivity
from core.scheduler import get_schedule_status, sync_timer_unit
from core.state import StateStore


def _cli_entry_command() -> list[str]:
    """Return argv prefix to invoke gdrive-backup reliably."""
    local_bin = Path.home() / ".local" / "bin" / "gdrive-backup"
    if local_bin.exists() and os.access(local_bin, os.X_OK):
        return [str(local_bin)]
    main_py = Path(__file__).resolve().parent.parent / "main.py"
    return [sys.executable, str(main_py)]


def get_panel_snapshot() -> dict[str, Any]:
    """Return full status, battery, schedule, and config snapshot as JSON-safe dict."""
    cfg = load_config()
    store = StateStore()
    state = store.load()
    battery = read_battery_status()
    allowed, bat_reason = should_allow_scheduled_backup(
        battery,
        threshold=cfg.battery.threshold,
        allow_on_ac=cfg.battery.allow_on_ac,
    )
    schedule = get_schedule_status(cfg.schedule)
    running = store.is_backup_locked() or bool(state.progress.get("active", False))

    try:
        resolved_folder = str(cfg.backup.resolved_local_folder)
    except ConfigError:
        resolved_folder = cfg.backup.local_folder

    return {
        "ok": True,
        "running": running,
        "state": state.to_dict(),
        "battery": {
            **battery.to_dict(),
            "threshold": cfg.battery.threshold,
            "allow_on_ac": cfg.battery.allow_on_ac,
            "low_battery_warning": bool(
                battery.present and not battery.ac_connected and (battery.percentage or 0) < cfg.battery.threshold
            ),
            "scheduled_allowed": allowed,
            "scheduled_reason": bat_reason,
        },
        "schedule": schedule.to_dict(),
        "config": {
            "local_folder": cfg.backup.local_folder,
            "resolved_local_folder": resolved_folder,
            "destination": cfg.backup.destination,
            "remote_name": cfg.backup.remote_name,
            "checksum": cfg.backup.checksum,
            "transfers": cfg.backup.transfers,
            "battery_threshold": cfg.battery.threshold,
            "allow_on_ac": cfg.battery.allow_on_ac,
            "schedule_enabled": cfg.schedule.enabled,
            "schedule_days": cfg.schedule.days,
            "schedule_time": cfg.schedule.time,
            "schedule_timezone": cfg.schedule.timezone,
            "notifications_enabled": cfg.notifications.enabled,
        },
        "log_path": str(get_log_path()),
    }


def trigger_manual_upload(dry_run: bool = False) -> dict[str, Any]:
    """Start a manual backup in a detached background process if not already running."""
    store = StateStore()
    if store.is_backup_locked():
        return {
            "ok": False,
            "already_running": True,
            "message": "Another backup process is already running.",
        }

    cfg = load_config()
    try:
        validate_local_folder_exists(cfg.backup.local_folder)
    except ConfigError as exc:
        return {"ok": False, "already_running": False, "message": str(exc)}

    cmd = [*_cli_entry_command(), "run", "--trigger", "manual"]
    if dry_run:
        cmd.append("--dry-run")

    subprocess.Popen(
        cmd,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL,
        start_new_session=True,
    )
    return {"ok": True, "started": True, "message": "Google Drive backup started."}


def test_drive_connection() -> dict[str, Any]:
    """Check network and Google Drive remote availability, updating state.json."""
    cfg = load_config()
    store = StateStore()

    net = check_connectivity()
    if not net.online:
        state = store.load()
        state.drive_connected = False
        state.drive_status_message = net.message
        store.save(state)
        return {
            "ok": False,
            "online": False,
            "auth_failed": False,
            "message": net.message,
        }

    res = validate_remote(cfg.backup.remote_name, timeout=cfg.backup.connect_timeout_seconds)
    state = store.load()
    state.drive_connected = res.ok
    state.drive_status_message = res.message
    if res.quota:
        state.drive_quota = res.quota
    store.save(state)

    return {
        "ok": res.ok,
        "online": True,
        "auth_failed": res.auth_failed,
        "message": res.message,
        "quota": res.quota,
    }


def update_settings_from_json(payload_json: str) -> dict[str, Any]:
    """Validate and save updated settings from JSON payload, syncing systemd timer."""
    try:
        updates = json.loads(payload_json)
    except json.JSONDecodeError as exc:
        return {"ok": False, "error": f"Invalid settings JSON: {exc}"}

    if not isinstance(updates, dict):
        return {"ok": False, "error": "Settings payload must be a JSON object."}

    cfg = load_config()

    try:
        if "local_folder" in updates:
            cfg.backup.local_folder = str(updates["local_folder"])
            # Also confirm directory exists before saving user settings
            validate_local_folder_exists(cfg.backup.local_folder)
        if "destination" in updates:
            cfg.backup.destination = str(updates["destination"])
        if "checksum" in updates:
            cfg.backup.checksum = bool(updates["checksum"])
        if "battery_threshold" in updates:
            cfg.battery.threshold = int(updates["battery_threshold"])
        if "allow_on_ac" in updates:
            cfg.battery.allow_on_ac = bool(updates["allow_on_ac"])
        if "schedule_enabled" in updates:
            cfg.schedule.enabled = bool(updates["schedule_enabled"])
        if "schedule_days" in updates:
            cfg.schedule.days = str(updates["schedule_days"])
        if "schedule_time" in updates:
            cfg.schedule.time = str(updates["schedule_time"])
        if "schedule_timezone" in updates:
            cfg.schedule.timezone = str(updates["schedule_timezone"])
        if "notifications_enabled" in updates:
            cfg.notifications.enabled = bool(updates["notifications_enabled"])

        save_config(cfg)
        sync_timer_unit(cfg.schedule)
    except (ConfigError, ValueError, TypeError) as exc:
        return {"ok": False, "error": str(exc)}

    return {"ok": True, "snapshot": get_panel_snapshot()}


def open_logs_in_terminal() -> dict[str, Any]:
    """Open the backup log file in an Omarchy terminal window."""
    log_path = get_log_path()
    log_path.touch(mode=0o600, exist_ok=True)

    tui = shutil.which("omarchy-launch-tui")
    term = shutil.which("xdg-terminal-exec")
    if tui:
        cmd = [tui, "--app-id=org.omarchy.gdrive-backup-logs", "less", "+F", str(log_path)]
    elif term:
        cmd = [term, "-e", "less", "+F", str(log_path)]
    else:
        return {"ok": False, "message": f"No terminal launcher found. Log path: {log_path}"}

    subprocess.Popen(
        cmd,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL,
        start_new_session=True,
    )
    return {"ok": True, "log_path": str(log_path)}


def open_auth_in_terminal() -> dict[str, Any]:
    """Launch rclone OAuth reconnect/setup in an Omarchy terminal."""
    cfg = load_config()
    cli = _cli_entry_command()
    pres = shutil.which("omarchy-launch-floating-terminal-with-presentation")
    tui = shutil.which("omarchy-launch-tui")

    if pres:
        # Build safe quoted args for bash -c inside presentation wrapper
        import shlex
        quoted = " ".join(shlex.quote(p) for p in [*cli, "auth", "--remote", cfg.backup.remote_name])
        cmd = [pres, quoted]
    elif tui:
        cmd = [tui, "--app-id=org.omarchy.gdrive-backup-auth", *cli, "auth", "--remote", cfg.backup.remote_name]
    elif sys.stdin.isatty():
        rc = reconnect_remote_interactive(cfg.backup.remote_name)
        return {"ok": rc == 0}
    else:
        return {"ok": False, "message": "No terminal launcher available for OAuth setup."}

    subprocess.Popen(
        cmd,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL,
        start_new_session=True,
    )
    return {"ok": True}
