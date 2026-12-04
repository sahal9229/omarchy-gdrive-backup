"""Waybar custom module JSON status emitter (compatibility & standalone bar support)."""

from __future__ import annotations

import json

from core.battery import read_battery_status
from core.config import load_config
from core.scheduler import get_schedule_status
from core.state import StateStore

_CLASS_MAP = {
    "Idle": "idle",
    "Checking": "checking",
    "Uploading": "uploading",
    "Completed": "completed",
    "Failed": "failed",
    "Skipped: Low battery": "low-battery",
}

_ICON_MAP = {
    "Idle": "󰊭",
    "Checking": "󰑐",
    "Uploading": "󰕒",
    "Completed": "󰄬",
    "Failed": "󰅙",
    "Skipped: Low battery": "󰂃",
}


def build_waybar_payload() -> dict[str, object]:
    """Build Waybar custom-module JSON dict from current state, battery, and schedule."""
    cfg = load_config()
    store = StateStore()
    state = store.load()
    battery = read_battery_status()
    schedule = get_schedule_status(cfg.schedule)

    status = state.status
    icon = _ICON_MAP.get(status, "󰊭")
    css_class = _CLASS_MAP.get(status, "idle")
    pct = int(state.progress.get("percent", 0) or 0)

    if status == "Uploading":
        text = f"{icon} {pct}%"
    else:
        text = icon

    bat_line = (
        f"{battery.percentage:.0f}% ({'AC' if battery.ac_connected else 'Battery'})"
        if battery.present and battery.percentage is not None
        else "AC / Desktop"
    )
    tooltip_lines = [
        "Google Drive Backup",
        f"Status: {status}",
        f"Detail: {state.status_message}",
        f"Folder: {cfg.backup.local_folder}",
        f"Destination: {cfg.backup.destination}",
        f"Last Backup: {state.last_backup_time or 'Never'}",
        f"Next Scheduled: {schedule.next_elapse}",
        f"Battery: {bat_line}",
        f"Drive: {state.drive_status_message}",
    ]
    if state.pending_scheduled_backup:
        tooltip_lines.append("Pending Retry: Waiting for battery >= 30% or AC")

    return {
        "text": text,
        "alt": css_class,
        "class": css_class,
        "tooltip": "\n".join(tooltip_lines),
        "percentage": pct if status == "Uploading" else int(round(battery.percentage or 0)),
    }


def main() -> int:
    print(json.dumps(build_waybar_payload()), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
