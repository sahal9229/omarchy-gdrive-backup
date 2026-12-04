"""Systemd user timer & service management and next-run inspection."""

from __future__ import annotations

import logging
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .config import ScheduleConfig

logger = logging.getLogger("gdrive_backup.scheduler")

TIMER_UNIT = "gdrive-backup.timer"
SERVICE_UNIT = "gdrive-backup.service"
MONITOR_UNIT = "gdrive-battery-monitor.service"


@dataclass
class ScheduleStatus:
    installed: bool
    enabled: bool
    active: bool
    next_elapse: str
    last_trigger: str
    calendar_spec: str

    def to_dict(self) -> dict[str, object]:
        return {
            "installed": self.installed,
            "enabled": self.enabled,
            "active": self.active,
            "next_elapse": self.next_elapse,
            "last_trigger": self.last_trigger,
            "calendar_spec": self.calendar_spec,
        }


def get_systemd_user_dir() -> Path:
    xdg_config = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg_config) if xdg_config else Path.home() / ".config"
    return base / "systemd" / "user"


def _run_systemctl(*args: str, timeout: int = 5) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["systemctl", "--user", *args],
        check=False,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def render_timer_unit(schedule: ScheduleConfig) -> str:
    """Render gdrive-backup.timer unit content from ScheduleConfig."""
    persistent = "true" if schedule.persistent else "false"
    return (
        "[Unit]\n"
        "Description=Scheduled Google Drive Backup (Weekdays)\n"
        "\n"
        "[Timer]\n"
        f"OnCalendar={schedule.on_calendar}\n"
        f"Persistent={persistent}\n"
        f"Unit={SERVICE_UNIT}\n"
        "\n"
        "[Install]\n"
        "WantedBy=timers.target\n"
    )


def sync_timer_unit(schedule: ScheduleConfig) -> bool:
    """Update the user timer unit if installed and reload systemd daemon."""
    timer_path = get_systemd_user_dir() / TIMER_UNIT
    if not timer_path.parent.exists():
        return False
    timer_path.write_text(render_timer_unit(schedule), encoding="utf-8")
    reload_res = _run_systemctl("daemon-reload")
    if reload_res.returncode != 0:
        logger.warning("systemctl --user daemon-reload failed: %s", reload_res.stderr.strip())
        return False

    if schedule.enabled:
        return enable_timer()
    return disable_timer()


def enable_timer() -> bool:
    res = _run_systemctl("enable", "--now", TIMER_UNIT)
    return res.returncode == 0


def disable_timer() -> bool:
    res = _run_systemctl("disable", "--now", TIMER_UNIT)
    return res.returncode == 0


def _compute_calendar_next_elapse(calendar_spec: str) -> str:
    try:
        proc = subprocess.run(
            ["systemd-analyze", "calendar", calendar_spec],
            check=False,
            capture_output=True,
            text=True,
            timeout=3,
        )
        if proc.returncode == 0:
            for line in proc.stdout.splitlines():
                stripped = line.strip()
                if stripped.startswith("Next elapse:"):
                    return stripped.partition(":")[2].strip()
    except (OSError, subprocess.TimeoutExpired):
        pass
    return "Unknown"


def get_schedule_status(schedule: ScheduleConfig) -> ScheduleStatus:
    """Inspect systemd user timer status and next scheduled run."""
    timer_path = get_systemd_user_dir() / TIMER_UNIT
    installed = timer_path.exists()
    calendar_spec = schedule.on_calendar

    if not installed:
        return ScheduleStatus(
            installed=False,
            enabled=False,
            active=False,
            next_elapse=_compute_calendar_next_elapse(calendar_spec) if schedule.enabled else "Not installed",
            last_trigger="Never",
            calendar_spec=calendar_spec,
        )

    enabled_res = _run_systemctl("is-enabled", TIMER_UNIT)
    enabled = enabled_res.stdout.strip() == "enabled"

    active_res = _run_systemctl("is-active", TIMER_UNIT)
    active = active_res.stdout.strip() == "active"

    next_elapse = "Disabled"
    last_trigger = "Never"

    if enabled or active:
        # list-timers shows human-readable local time reliably
        lt = _run_systemctl("list-timers", TIMER_UNIT, "--no-pager", "--no-legend")
        line = lt.stdout.strip()
        if line:
            # Columns: NEXT ... LEFT ... LAST ... PASSED ... UNIT ACTIVATES
            # Or fallback to systemd-analyze calendar
            show_next = _run_systemctl("show", TIMER_UNIT, "-p", "NextElapseUSecRealtime", "--value")
            val = show_next.stdout.strip()
            if val and val != "n/a":
                next_elapse = val
            else:
                next_elapse = _compute_calendar_next_elapse(calendar_spec)
        else:
            next_elapse = _compute_calendar_next_elapse(calendar_spec)

        show_last = _run_systemctl("show", TIMER_UNIT, "-p", "LastTriggerUSec", "--value")
        last_val = show_last.stdout.strip()
        if last_val and last_val != "n/a":
            last_trigger = last_val
    else:
        next_elapse = "Disabled"

    return ScheduleStatus(
        installed=True,
        enabled=enabled,
        active=active,
        next_elapse=next_elapse,
        last_trigger=last_trigger,
        calendar_spec=calendar_spec,
    )
