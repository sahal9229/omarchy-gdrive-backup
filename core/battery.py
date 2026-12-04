"""Battery & AC power detection and event-driven UPower/logind monitoring."""

from __future__ import annotations

import logging
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

logger = logging.getLogger("gdrive_backup.battery")

UPOWER_BUS = "org.freedesktop.UPower"
UPOWER_PATH = "/org/freedesktop/UPower"
UPOWER_DISPLAY_PATH = "/org/freedesktop/UPower/devices/DisplayDevice"
UPOWER_DEVICE_IFACE = "org.freedesktop.UPower.Device"
DBUS_PROPS_IFACE = "org.freedesktop.DBus.Properties"
LOGIN1_BUS = "org.freedesktop.login1"
LOGIN1_PATH = "/org/freedesktop/login1"
LOGIN1_IFACE = "org.freedesktop.login1.Manager"
NM_BUS = "org.freedesktop.NetworkManager"
NM_PATH = "/org/freedesktop/NetworkManager"
NM_IFACE = "org.freedesktop.NetworkManager"

_UPOWER_STATE_MAP = {
    0: "unknown",
    1: "charging",
    2: "discharging",
    3: "empty",
    4: "fully-charged",
    5: "pending-charge",
    6: "pending-discharge",
}


@dataclass
class BatteryStatus:
    present: bool
    percentage: float | None
    ac_connected: bool
    state: str
    source: str

    def to_dict(self) -> dict[str, object]:
        return {
            "present": self.present,
            "percentage": round(self.percentage, 1) if self.percentage is not None else None,
            "ac_connected": self.ac_connected,
            "state": self.state,
            "source": self.source,
        }


def read_battery_sysfs(power_supply_dir: Path = Path("/sys/class/power_supply")) -> BatteryStatus:
    """Read battery percentage and AC online state from Linux sysfs."""
    if not power_supply_dir.exists():
        return BatteryStatus(present=False, percentage=None, ac_connected=True, state="none", source="sysfs")

    ac_connected = False
    has_ac_device = False
    batteries: list[tuple[float, str]] = []

    for entry in sorted(power_supply_dir.iterdir()):
        if not entry.is_dir():
            continue
        type_file = entry / "type"
        try:
            ptype = type_file.read_text(encoding="utf-8").strip()
        except OSError:
            continue

        if ptype in ("Mains", "USB"):
            online_file = entry / "online"
            try:
                online = online_file.read_text(encoding="utf-8").strip() == "1"
                has_ac_device = True
                if online:
                    ac_connected = True
            except OSError:
                pass
        elif ptype == "Battery":
            present_file = entry / "present"
            if present_file.exists():
                try:
                    if present_file.read_text(encoding="utf-8").strip() == "0":
                        continue
                except OSError:
                    pass
            cap_file = entry / "capacity"
            status_file = entry / "status"
            try:
                pct = float(cap_file.read_text(encoding="utf-8").strip())
            except (OSError, ValueError):
                continue
            raw_state = "unknown"
            try:
                raw_state = status_file.read_text(encoding="utf-8").strip().lower().replace(" ", "-")
            except OSError:
                pass
            batteries.append((max(0.0, min(100.0, pct)), raw_state))

    if not batteries:
        return BatteryStatus(
            present=False,
            percentage=None,
            ac_connected=ac_connected if has_ac_device else True,
            state="none",
            source="sysfs",
        )

    avg_pct = sum(p for p, _ in batteries) / len(batteries)
    state = batteries[0][1]
    if not has_ac_device and state in ("charging", "full", "not-charging"):
        ac_connected = True

    return BatteryStatus(
        present=True,
        percentage=avg_pct,
        ac_connected=ac_connected,
        state=state,
        source="sysfs",
    )


def read_battery_upower() -> BatteryStatus | None:
    """Read battery & AC state from UPower over D-Bus (returns None if unavailable)."""
    try:
        from gi.repository import Gio, GLib

        bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)

        on_battery_var = bus.call_sync(
            UPOWER_BUS,
            UPOWER_PATH,
            DBUS_PROPS_IFACE,
            "Get",
            GLib.Variant("(ss)", (UPOWER_BUS, "OnBattery")),
            GLib.VariantType("(v)"),
            Gio.DBusCallFlags.NONE,
            2000,
            None,
        )
        on_battery = bool(on_battery_var.unpack()[0])

        props_var = bus.call_sync(
            UPOWER_BUS,
            UPOWER_DISPLAY_PATH,
            DBUS_PROPS_IFACE,
            "GetAll",
            GLib.Variant("(s)", (UPOWER_DEVICE_IFACE,)),
            GLib.VariantType("(a{sv})"),
            Gio.DBusCallFlags.NONE,
            2000,
            None,
        )
        props = props_var.unpack()[0]
        is_present = bool(props.get("IsPresent", False))
        percentage = float(props.get("Percentage", 0.0)) if is_present else None
        state_code = int(props.get("State", 0))
        state_str = _UPOWER_STATE_MAP.get(state_code, "unknown") if is_present else "none"

        return BatteryStatus(
            present=is_present,
            percentage=percentage,
            ac_connected=not on_battery,
            state=state_str,
            source="upower",
        )
    except Exception as exc:
        logger.debug("UPower D-Bus query unavailable (%s); falling back to sysfs.", exc)
        return None


def read_battery_status(power_supply_dir: Path | None = None) -> BatteryStatus:
    """Read battery status from UPower (or sysfs if overridden or UPower fails)."""
    if power_supply_dir is not None:
        return read_battery_sysfs(power_supply_dir)
    upower_status = read_battery_upower()
    if upower_status is not None:
        return upower_status
    return read_battery_sysfs()


def should_allow_scheduled_backup(
    status: BatteryStatus,
    threshold: int = 30,
    allow_on_ac: bool = True,
) -> tuple[bool, str]:
    """Return (allowed, reason) for a scheduled backup given battery & AC status."""
    if not status.present or status.percentage is None:
        return True, "No battery present"

    pct = status.percentage
    if allow_on_ac and status.ac_connected:
        return True, f"AC power connected (battery at {pct:.0f}%)"

    if pct >= threshold:
        return True, f"Battery at {pct:.0f}% (meets {threshold}% threshold)"

    return False, f"Battery at {pct:.0f}% (below {threshold}% threshold) and AC disconnected"


class BatteryMonitor:
    """Event-driven UPower + logind sleep/wake monitor for pending backups."""

    def __init__(
        self,
        threshold: int,
        allow_on_ac: bool,
        has_pending_fn: Callable[[], bool],
        trigger_backup_fn: Callable[[BatteryStatus], bool],
        battery_reader: Callable[[], BatteryStatus] = read_battery_status,
        cooldown_seconds: int = 120,
        fallback_poll_seconds: int = 300,
    ) -> None:
        self.threshold = threshold
        self.allow_on_ac = allow_on_ac
        self.has_pending_fn = has_pending_fn
        self.trigger_backup_fn = trigger_backup_fn
        self.battery_reader = battery_reader
        self.cooldown_seconds = cooldown_seconds
        self.fallback_poll_seconds = fallback_poll_seconds
        self._last_attempt_monotonic: float = 0.0
        self._loop = None
        self._subscriptions: list[tuple[object, int]] = []

    def evaluate_once(self, force_bypass_cooldown: bool = False) -> bool:
        """Check pending flag and battery status; return True if monitor should stop."""
        import time

        if not self.has_pending_fn():
            logger.info("No pending backup found; exiting battery monitor.")
            return True

        status = self.battery_reader()
        allowed, reason = should_allow_scheduled_backup(
            status,
            threshold=self.threshold,
            allow_on_ac=self.allow_on_ac,
        )
        if not allowed:
            logger.debug("Pending backup still waiting: %s", reason)
            return False

        now = time.monotonic()
        if (
            not force_bypass_cooldown
            and self._last_attempt_monotonic > 0
            and (now - self._last_attempt_monotonic) < self.cooldown_seconds
        ):
            logger.debug("Skipping immediate retry during cooldown window.")
            return False

        self._last_attempt_monotonic = now
        logger.info("Battery condition satisfied (%s); triggering pending backup.", reason)
        succeeded = self.trigger_backup_fn(status)
        if succeeded or not self.has_pending_fn():
            logger.info("Pending backup resolved; stopping battery monitor.")
            return True
        return False

    def run(self) -> int:
        """Run GLib MainLoop listening to UPower, logind wake, and NetworkManager."""
        if self.evaluate_once(force_bypass_cooldown=True):
            return 0

        from gi.repository import Gio, GLib

        self._loop = GLib.MainLoop()
        bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)

        def _maybe_stop(force: bool = False) -> None:
            if self.evaluate_once(force_bypass_cooldown=force):
                self.stop()

        def _on_upower_changed(_conn, _sender, _path, _iface, _signal, _params) -> None:
            _maybe_stop(force=False)

        def _on_prepare_for_sleep(_conn, _sender, _path, _iface, _signal, params) -> None:
            going_to_sleep = bool(params.unpack()[0])
            if not going_to_sleep:
                logger.info("System resumed from sleep; checking pending backup and battery.")
                # Brief delay so network interface / UPower settle after wake
                GLib.timeout_add_seconds(5, lambda: (_maybe_stop(force=True), False)[1])

        def _on_nm_state_changed(_conn, _sender, _path, _iface, _signal, params) -> None:
            nm_state = int(params.unpack()[0])
            # NM_STATE_CONNECTED_GLOBAL == 70
            if nm_state == 70:
                logger.info("NetworkManager reports global connectivity; checking pending backup.")
                _maybe_stop(force=True)

        self._subscriptions.append((
            bus,
            bus.signal_subscribe(
                UPOWER_BUS,
                DBUS_PROPS_IFACE,
                "PropertiesChanged",
                None,
                None,
                Gio.DBusSignalFlags.NONE,
                _on_upower_changed,
            ),
        ))
        self._subscriptions.append((
            bus,
            bus.signal_subscribe(
                LOGIN1_BUS,
                LOGIN1_IFACE,
                "PrepareForSleep",
                LOGIN1_PATH,
                None,
                Gio.DBusSignalFlags.NONE,
                _on_prepare_for_sleep,
            ),
        ))
        self._subscriptions.append((
            bus,
            bus.signal_subscribe(
                NM_BUS,
                NM_IFACE,
                "StateChanged",
                NM_PATH,
                None,
                Gio.DBusSignalFlags.NONE,
                _on_nm_state_changed,
            ),
        ))

        def _fallback_tick() -> bool:
            if self.evaluate_once(force_bypass_cooldown=False):
                self.stop()
                return False
            return True

        GLib.timeout_add_seconds(self.fallback_poll_seconds, _fallback_tick)
        logger.info(
            "Event-driven battery monitor active (threshold=%d%%, allow_on_ac=%s).",
            self.threshold,
            self.allow_on_ac,
        )
        try:
            self._loop.run()
        finally:
            for conn, sub_id in self._subscriptions:
                try:
                    conn.signal_unsubscribe(sub_id)
                except Exception:
                    pass
            self._subscriptions.clear()
        return 0

    def stop(self) -> None:
        if self._loop is not None and self._loop.is_running():
            self._loop.quit()


def start_battery_monitor_service() -> bool:
    """Ask systemd --user to start gdrive-battery-monitor.service."""
    try:
        completed = subprocess.run(
            ["systemctl", "--user", "start", "gdrive-battery-monitor.service"],
            check=False,
            capture_output=True,
            text=True,
            timeout=5,
        )
        return completed.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False
