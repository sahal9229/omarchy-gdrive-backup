"""Comprehensive test suite covering all 15 backup, battery, reliability, and UI scenarios."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.backup import BackupRunner
from core.battery import BatteryMonitor, BatteryStatus, read_battery_sysfs
from core.config import (
    AppConfig,
    BackupConfig,
    BatteryConfig,
    ConfigError,
    NotificationConfig,
    ScheduleConfig,
    load_config,
    save_config,
    validate_local_folder_syntax,
)
from core.drive import DriveCheckResult, classify_rclone_error
from core.logging_setup import redact_secrets
from core.network import NetworkStatus
from core.scheduler import render_timer_unit
from core.state import StateStore
from integration import panel_button, waybar


def _ok_drive(_remote: str, _timeout: int) -> DriveCheckResult:
    return DriveCheckResult(
        ok=True,
        installed=True,
        remote_configured=True,
        auth_failed=False,
        transient_error=False,
        message="Connected to localtest:",
        remote_type="local",
        quota={"total": 10_000_000_000, "used": 1_000_000_000},
    )


def _ok_net() -> NetworkStatus:
    return NetworkStatus(online=True, message="Connected")


def _write_sysfs_battery(root: Path, pct: int, ac_online: bool, status: str = "Discharging") -> None:
    bat = root / "BAT0"
    ac = root / "AC"
    bat.mkdir(parents=True, exist_ok=True)
    ac.mkdir(parents=True, exist_ok=True)
    (bat / "type").write_text("Battery\n", encoding="utf-8")
    (bat / "present").write_text("1\n", encoding="utf-8")
    (bat / "capacity").write_text(f"{pct}\n", encoding="utf-8")
    (bat / "status").write_text(f"{status}\n", encoding="utf-8")
    (ac / "type").write_text("Mains\n", encoding="utf-8")
    (ac / "online").write_text("1\n" if ac_online else "0\n", encoding="utf-8")


class GDriveBackupScenariosTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.src = self.base / "ML-Projects"
        self.src.mkdir(parents=True)
        self.remote_root = self.base / "fake_drive"
        self.remote_root.mkdir(parents=True)
        self.state_dir = self.base / "state"
        self.config_dir = self.base / "config"
        self.config_dir.mkdir(parents=True)

        # Isolated rclone config with a 'localtest' remote (never touches user's rclone.conf)
        self.rclone_conf = self.base / "rclone.conf"
        self.rclone_conf.write_text("[localtest]\ntype = local\n", encoding="utf-8")
        self._env_patch = mock.patch.dict(
            os.environ,
            {
                "RCLONE_CONFIG": str(self.rclone_conf),
                "GDRIVE_BACKUP_STATE_DIR": str(self.state_dir),
                "GDRIVE_BACKUP_CONFIG": str(self.config_dir / "settings.toml"),
                "XDG_CONFIG_HOME": str(self.base / "xdg_cfg"),
                "XDG_STATE_HOME": str(self.base / "xdg_state"),
                "XDG_DATA_HOME": str(self.base / "xdg_data"),
            },
        )
        self._env_patch.start()

        self.dest_subpath = "Omarchy-Backups/ML-Projects"
        self.dest_dir = self.remote_root / self.dest_subpath
        self.cfg = AppConfig(
            backup=BackupConfig(
                local_folder=str(self.src),
                destination=f"localtest:{self.remote_root}/{self.dest_subpath}",
                checksum=True,
                transfers=2,
                checkers=2,
                max_retries=2,
                retry_base_delay_seconds=1,
            ),
            battery=BatteryConfig(threshold=30, allow_on_ac=True),
            schedule=ScheduleConfig(
                enabled=True,
                days="Mon..Fri",
                time="07:00:00",
                timezone="Asia/Kolkata",
                persistent=True,
            ),
            notifications=NotificationConfig(enabled=False),
        )
        self.store = StateStore(state_dir=self.state_dir)

    def tearDown(self) -> None:
        self._env_patch.stop()
        self.tmp.cleanup()

    def _runner(
        self,
        battery: BatteryStatus | None = None,
        net_fn=_ok_net,
        drive_fn=_ok_drive,
        monitor_starter=None,
    ) -> BackupRunner:
        bat = battery or BatteryStatus(present=True, percentage=80.0, ac_connected=True, state="charging", source="sysfs")
        return BackupRunner(
            config=self.cfg,
            state_store=self.store,
            battery_reader=lambda: bat,
            network_checker=net_fn,
            drive_validator=drive_fn,
            sleep_fn=lambda _s: None,
            monitor_starter=monitor_starter or (lambda: True),
        )

    # Scenario 1: First-time upload (spaces, special chars, recursive, excludes temp files)
    def test_01_first_time_upload_and_excludes(self) -> None:
        (self.src / "nested dir").mkdir()
        (self.src / "model v1 (final) & notes #1.txt").write_text("alpha", encoding="utf-8")
        (self.src / "nested dir" / "weights.bin").write_bytes(b"\x00\x01\x02\x03")
        (self.src / "partial.part").write_text("ignore me", encoding="utf-8")
        (self.src / "draft.tmp").write_text("ignore tmp", encoding="utf-8")
        (self.src / ".~lock.doc#").write_text("ignore lock", encoding="utf-8")

        res = self._runner().run(trigger="manual", install_signals=False)
        self.assertTrue(res.success)
        self.assertEqual(res.status, "Completed")
        self.assertEqual(res.summary.get("files_transferred"), 2)
        self.assertTrue((self.dest_dir / "model v1 (final) & notes #1.txt").exists())
        self.assertTrue((self.dest_dir / "nested dir" / "weights.bin").exists())
        self.assertFalse((self.dest_dir / "partial.part").exists())
        self.assertFalse((self.dest_dir / "draft.tmp").exists())
        self.assertFalse((self.dest_dir / ".~lock.doc#").exists())

    # Scenario 2: Second upload without any changes
    def test_02_second_upload_no_changes_skips_identical(self) -> None:
        (self.src / "dataset.csv").write_text("a,b\n1,2\n", encoding="utf-8")
        first = self._runner().run(trigger="manual", install_signals=False)
        self.assertTrue(first.success)
        self.assertEqual(first.summary.get("files_transferred"), 1)

        second = self._runner().run(trigger="manual", install_signals=False)
        self.assertTrue(second.success)
        self.assertEqual(second.summary.get("files_transferred"), 0)

    # Scenario 3: Upload after modifying an existing file
    def test_03_upload_modified_file(self) -> None:
        target = self.src / "train.py"
        target.write_text("epochs = 5\n", encoding="utf-8")
        self.assertTrue(self._runner().run(trigger="manual", install_signals=False).success)

        target.write_text("epochs = 25\n", encoding="utf-8")
        res = self._runner().run(trigger="manual", install_signals=False)
        self.assertTrue(res.success)
        self.assertEqual(res.summary.get("files_transferred"), 1)
        self.assertEqual((self.dest_dir / "train.py").read_text(encoding="utf-8"), "epochs = 25\n")

    # Scenario 4: Upload after adding a new file
    def test_04_upload_added_new_file(self) -> None:
        (self.src / "a.txt").write_text("one", encoding="utf-8")
        self.assertTrue(self._runner().run(trigger="manual", install_signals=False).success)

        (self.src / "b.txt").write_text("two", encoding="utf-8")
        res = self._runner().run(trigger="manual", install_signals=False)
        self.assertTrue(res.success)
        self.assertEqual(res.summary.get("files_transferred"), 1)
        self.assertTrue((self.dest_dir / "a.txt").exists())
        self.assertTrue((self.dest_dir / "b.txt").exists())

    # Scenario 5: Local file deletion must NOT delete the Drive copy
    def test_05_local_deletion_preserves_remote_copy(self) -> None:
        f1 = self.src / "keep_on_drive.txt"
        f2 = self.src / "still_local.txt"
        f1.write_text("important", encoding="utf-8")
        f2.write_text("local", encoding="utf-8")
        self.assertTrue(self._runner().run(trigger="manual", install_signals=False).success)

        f1.unlink()
        res = self._runner().run(trigger="manual", install_signals=False)
        self.assertTrue(res.success)
        self.assertTrue((self.dest_dir / "keep_on_drive.txt").exists())
        self.assertEqual((self.dest_dir / "keep_on_drive.txt").read_text(encoding="utf-8"), "important")

    # Scenario 6: Battery at 25%, AC disconnected -> skip & mark pending & start monitor
    def test_06_battery_25_ac_disconnected_skips_and_queues(self) -> None:
        (self.src / "queued.txt").write_text("wait for battery", encoding="utf-8")
        sysfs = self.base / "sysfs"
        _write_sysfs_battery(sysfs, pct=25, ac_online=False, status="Discharging")
        bat = read_battery_sysfs(sysfs)
        monitor_called = {"count": 0}

        res = self._runner(
            battery=bat,
            monitor_starter=lambda: monitor_called.__setitem__("count", monitor_called["count"] + 1) or True,
        ).run(trigger="scheduled", install_signals=False)

        self.assertTrue(res.success)
        self.assertTrue(res.skipped_low_battery)
        self.assertEqual(res.status, "Skipped: Low battery")
        self.assertEqual(monitor_called["count"], 1)
        self.assertTrue(self.store.pending_flag_file.exists())
        self.assertTrue(self.store.load().pending_scheduled_backup)
        self.assertFalse((self.dest_dir / "queued.txt").exists())

    # Scenario 7: Battery at 30%, AC disconnected -> allowed and monitor clears pending
    def test_07_battery_30_ac_disconnected_allows_and_retries(self) -> None:
        (self.src / "resumed.txt").write_text("ready at 30", encoding="utf-8")
        self.store.mark_pending("low_battery")

        sysfs = self.base / "sysfs"
        _write_sysfs_battery(sysfs, pct=30, ac_online=False, status="Discharging")
        bat = read_battery_sysfs(sysfs)

        def _trigger(_bat_status: BatteryStatus) -> bool:
            r = self._runner(battery=bat).run(trigger="battery_retry", install_signals=False)
            return r.success and not r.skipped_low_battery

        monitor = BatteryMonitor(
            threshold=30,
            allow_on_ac=True,
            has_pending_fn=lambda: self.store.load().pending_scheduled_backup,
            trigger_backup_fn=_trigger,
            battery_reader=lambda: bat,
        )
        should_stop = monitor.evaluate_once()
        self.assertTrue(should_stop)
        self.assertFalse(self.store.pending_flag_file.exists())
        self.assertFalse(self.store.load().pending_scheduled_backup)
        self.assertTrue((self.dest_dir / "resumed.txt").exists())

    # Scenario 8: Battery below 30%, AC connected -> scheduled backup allowed
    def test_08_battery_below_30_ac_connected_allows(self) -> None:
        (self.src / "ac_ok.txt").write_text("charging", encoding="utf-8")
        sysfs = self.base / "sysfs"
        _write_sysfs_battery(sysfs, pct=12, ac_online=True, status="Charging")
        bat = read_battery_sysfs(sysfs)

        res = self._runner(battery=bat).run(trigger="scheduled", install_signals=False)
        self.assertTrue(res.success)
        self.assertFalse(res.skipped_low_battery)
        self.assertTrue((self.dest_dir / "ac_ok.txt").exists())

    # Scenario 9: Network unavailable -> retries, fails cleanly, preserves pending state
    def test_09_network_unavailable_preserves_pending(self) -> None:
        (self.src / "offline.txt").write_text("data", encoding="utf-8")
        self.store.mark_pending("low_battery")
        attempts = {"n": 0}

        def _offline() -> NetworkStatus:
            attempts["n"] += 1
            return NetworkStatus(online=False, message="Network unavailable")

        res = self._runner(net_fn=_offline).run(trigger="battery_retry", install_signals=False)
        self.assertFalse(res.success)
        self.assertEqual(res.status, "Failed")
        self.assertEqual(attempts["n"], 1 + self.cfg.backup.max_retries)
        # Pending state MUST remain intact after network failure
        self.assertTrue(self.store.load().pending_scheduled_backup)
        self.assertTrue(self.store.pending_flag_file.exists())

    # Scenario 10: Google Drive authentication failure -> no infinite retries
    def test_10_drive_auth_failure_stops_immediately(self) -> None:
        (self.src / "auth.txt").write_text("data", encoding="utf-8")
        calls = {"drive": 0, "sleep": 0}

        def _bad_auth(_remote: str, _timeout: int) -> DriveCheckResult:
            calls["drive"] += 1
            return DriveCheckResult(
                ok=False,
                installed=True,
                remote_configured=True,
                auth_failed=True,
                transient_error=False,
                message="oauth2: cannot fetch token: invalid_grant",
            )

        runner = BackupRunner(
            config=self.cfg,
            state_store=self.store,
            battery_reader=lambda: BatteryStatus(True, 90.0, True, "charging", "sysfs"),
            network_checker=_ok_net,
            drive_validator=_bad_auth,
            sleep_fn=lambda _s: calls.__setitem__("sleep", calls["sleep"] + 1),
        )
        res = runner.run(trigger="manual", install_signals=False)
        self.assertFalse(res.success)
        self.assertTrue(res.auth_failed)
        self.assertEqual(calls["drive"], 1)
        self.assertEqual(calls["sleep"], 0)
        self.assertEqual(classify_rclone_error("token has been expired or revoked"), (True, False))

    # Scenario 11: Laptop suspended at scheduled time -> Persistent=true & calendar spec verified
    def test_11_suspended_schedule_persistent_timer(self) -> None:
        unit = render_timer_unit(self.cfg.schedule)
        self.assertIn("OnCalendar=Mon..Fri *-*-* 07:00:00 Asia/Kolkata", unit)
        self.assertIn("Persistent=true", unit)
        proc = subprocess.run(
            ["systemd-analyze", "calendar", self.cfg.schedule.on_calendar],
            check=False,
            capture_output=True,
            text=True,
            timeout=5,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("IST", proc.stdout)

    # Scenario 12: Laptop restarted after missing scheduled backup -> persisted pending recovers
    def test_12_reboot_recovers_persisted_pending(self) -> None:
        (self.src / "after_reboot.txt").write_text("recovered", encoding="utf-8")
        self.store.mark_pending("low_battery")

        # Simulate fresh process/reboot by creating a brand new StateStore
        fresh_store = StateStore(state_dir=self.state_dir)
        self.assertTrue(fresh_store.load().pending_scheduled_backup)

        bat = BatteryStatus(present=True, percentage=55.0, ac_connected=False, state="discharging", source="sysfs")
        monitor = BatteryMonitor(
            threshold=30,
            allow_on_ac=True,
            has_pending_fn=lambda: fresh_store.load().pending_scheduled_backup,
            trigger_backup_fn=lambda _b: BackupRunner(
                config=self.cfg,
                state_store=fresh_store,
                battery_reader=lambda: bat,
                network_checker=_ok_net,
                drive_validator=_ok_drive,
                sleep_fn=lambda _s: None,
            ).run(trigger="battery_retry", install_signals=False).success,
            battery_reader=lambda: bat,
        )
        self.assertTrue(monitor.evaluate_once())
        self.assertFalse(fresh_store.load().pending_scheduled_backup)
        self.assertTrue((self.dest_dir / "after_reboot.txt").exists())

    # Scenario 13: Manual upload while scheduled upload is running -> blocked by flock
    def test_13_manual_blocked_while_scheduled_running(self) -> None:
        with self.store.acquire_lock() as lock:
            self.assertTrue(lock.acquired)
            res = self._runner().run(trigger="manual", install_signals=False)
            self.assertFalse(res.success)
            self.assertTrue(res.already_running)

    # Scenario 14: Repeated panel button clicks -> duplicate prevented
    def test_14_repeated_button_clicks_prevent_duplicates(self) -> None:
        with self.store.acquire_lock() as lock:
            self.assertTrue(lock.acquired)
            res = panel_button.trigger_manual_upload()
            self.assertFalse(res["ok"])
            self.assertTrue(res["already_running"])

    # Scenario 15: Interrupted upload and subsequent retry
    def test_15_interrupted_upload_and_retry(self) -> None:
        (self.src / "part1.txt").write_text("file one", encoding="utf-8")
        self.store.mark_pending("low_battery")

        # Simulate interrupted rclone execution via Popen mock returning -15 (SIGTERM)
        runner = self._runner()
        with mock.patch.object(runner, "_execute_rclone", return_value=(False, "Backup interrupted", False, {})):
            failed = runner.run(trigger="battery_retry", install_signals=False)
        self.assertFalse(failed.success)
        self.assertEqual(failed.status, "Failed")
        self.assertFalse(self.store.is_backup_locked())
        self.assertTrue(self.store.load().pending_scheduled_backup)

        # Retry succeeds and clears pending state
        retried = self._runner().run(trigger="battery_retry", install_signals=False)
        self.assertTrue(retried.success)
        self.assertFalse(self.store.load().pending_scheduled_backup)
        self.assertTrue((self.dest_dir / "part1.txt").exists())

    # Additional security, permissions, Waybar, and sandbox install/uninstall tests
    def test_security_config_permissions_and_redaction(self) -> None:
        with self.assertRaises(ConfigError):
            validate_local_folder_syntax("/")
        with self.assertRaises(ConfigError):
            validate_local_folder_syntax("$HOME/Documents")
        with self.assertRaises(ConfigError):
            validate_local_folder_syntax("-rf")

        saved = save_config(self.cfg, self.config_dir / "settings.toml")
        mode = stat.S_IMODE(saved.stat().st_mode)
        self.assertEqual(mode, 0o600)
        reloaded = load_config(saved)
        self.assertEqual(reloaded.backup.destination, self.cfg.backup.destination)

        leaked = '{"access_token":"ya29.secret_abc","refresh_token":"1//0g_xyz"} Authorization: Bearer secret123'
        cleaned = redact_secrets(leaked)
        self.assertNotIn("ya29.secret_abc", cleaned)
        self.assertNotIn("1//0g_xyz", cleaned)
        self.assertNotIn("secret123", cleaned)

        wb = waybar.build_waybar_payload()
        self.assertIn("text", wb)
        self.assertIn("tooltip", wb)
        self.assertIn("class", wb)

    def test_install_and_uninstall_scripts_in_sandbox(self) -> None:
        save_config(self.cfg, self.config_dir / "settings.toml")
        sandbox_home = self.base / "sandbox_home"
        sandbox_home.mkdir()
        env = dict(os.environ)
        env["HOME"] = str(sandbox_home)
        env["XDG_CONFIG_HOME"] = str(sandbox_home / ".config")
        env["XDG_DATA_HOME"] = str(sandbox_home / ".local" / "share")
        env["XDG_STATE_HOME"] = str(sandbox_home / ".local" / "state")
        # Isolate sandbox uninstall from the host user's live systemd/omarchy-shell D-Bus session
        env["DBUS_SESSION_BUS_ADDRESS"] = ""
        env["XDG_RUNTIME_DIR"] = str(sandbox_home / "runtime")

        install_res = subprocess.run(
            [
                str(REPO_ROOT / "scripts" / "install.sh"),
                "--skip-pkgs",
                "--skip-systemd",
                "--skip-panel",
                "--yes",
                "--local-folder",
                str(self.src),
                "--destination",
                f"localtest:{self.remote_root}/{self.dest_subpath}",
            ],
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(install_res.returncode, 0, install_res.stderr + install_res.stdout)
        wrapper = sandbox_home / ".local" / "bin" / "gdrive-backup"
        self.assertTrue(wrapper.exists())
        wrapper_text = wrapper.read_text(encoding="utf-8")
        self.assertNotIn(str(sandbox_home), wrapper_text)
        self.assertIn('DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"', wrapper_text)
        self.assertTrue((sandbox_home / ".config" / "gdrive-backup" / "settings.toml").exists())

        uninstall_res = subprocess.run(
            [str(REPO_ROOT / "scripts" / "uninstall.sh"), "--purge-config"],
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(uninstall_res.returncode, 0, uninstall_res.stderr + uninstall_res.stdout)
        self.assertFalse((sandbox_home / ".local" / "bin" / "gdrive-backup").exists())
        self.assertFalse((sandbox_home / ".local" / "share" / "gdrive-backup").exists())
        self.assertFalse((sandbox_home / ".config" / "gdrive-backup").exists())
        # Ensure user local folder & rclone data were untouched
        self.assertTrue(self.src.exists())

    def test_install_preserves_marketplace_checkout_and_rejects_symlinks(self) -> None:
        sandbox_home = self.base / "mkt_home"
        plugins_dir = sandbox_home / ".config" / "omarchy" / "plugins"
        plugins_dir.mkdir(parents=True)
        (sandbox_home / "bin").mkdir()

        # Restrict PATH so real omarchy-shell is not contacted during sandbox test
        env = dict(os.environ)
        env["HOME"] = str(sandbox_home)
        env["XDG_CONFIG_HOME"] = str(sandbox_home / ".config")
        env["XDG_DATA_HOME"] = str(sandbox_home / ".local" / "share")
        env["XDG_STATE_HOME"] = str(sandbox_home / ".local" / "state")
        env["DBUS_SESSION_BUS_ADDRESS"] = ""
        env["XDG_RUNTIME_DIR"] = str(sandbox_home / "runtime")
        env["PATH"] = f"/usr/bin:/bin"

        # 1. Symlinked plugin destination must be rejected safely
        outside_target = self.base / "outside_dir"
        outside_target.mkdir()
        (outside_target / "keep.txt").write_text("safe", encoding="utf-8")
        plugin_link = plugins_dir / "sahal9229.gdrive-backup"
        plugin_link.symlink_to(outside_target)

        bad_res = subprocess.run(
            [
                str(REPO_ROOT / "scripts" / "install.sh"),
                "--skip-pkgs",
                "--skip-systemd",
                "--yes",
                "--local-folder",
                str(self.src),
                "--destination",
                f"localtest:{self.remote_root}/{self.dest_subpath}",
            ],
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertNotEqual(bad_res.returncode, 0)
        self.assertTrue((outside_target / "keep.txt").exists())
        plugin_link.unlink()

        # 2. Marketplace-managed checkout (.git present) must be preserved untouched
        plugin_link.mkdir()
        (plugin_link / ".git").mkdir()
        (plugin_link / "custom_note.txt").write_text("preserve me", encoding="utf-8")
        (plugin_link / "manifest.json").write_text(
            (REPO_ROOT / "manifest.json").read_text(encoding="utf-8"),
            encoding="utf-8",
        )
        (plugin_link / "Panel.qml").write_text(
            (REPO_ROOT / "Panel.qml").read_text(encoding="utf-8"),
            encoding="utf-8",
        )
        mkt_res = subprocess.run(
            [
                str(REPO_ROOT / "scripts" / "install.sh"),
                "--skip-pkgs",
                "--skip-systemd",
                "--yes",
                "--local-folder",
                str(self.src),
                "--destination",
                f"localtest:{self.remote_root}/{self.dest_subpath}",
            ],
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(mkt_res.returncode, 0, mkt_res.stderr + mkt_res.stdout)
        self.assertTrue((plugin_link / ".git").is_dir())
        self.assertTrue((plugin_link / "custom_note.txt").exists())

    def test_uninstall_rejects_linked_parent_and_preserves_marketplace_checkout(self) -> None:
        sandbox_home = self.base / "uninst_home"
        omarchy_dir = sandbox_home / ".config" / "omarchy"
        omarchy_dir.mkdir(parents=True)
        env = dict(os.environ)
        env["HOME"] = str(sandbox_home)
        env["XDG_CONFIG_HOME"] = str(sandbox_home / ".config")
        env["XDG_DATA_HOME"] = str(sandbox_home / ".local" / "share")
        env["XDG_STATE_HOME"] = str(sandbox_home / ".local" / "state")
        env["DBUS_SESSION_BUS_ADDRESS"] = ""
        env["XDG_RUNTIME_DIR"] = str(sandbox_home / "runtime")
        env["PATH"] = "/usr/bin:/bin"

        # 1. Linked parent (~/.config/omarchy/plugins -> outside_dir) must NOT be followed
        outside_parent = self.base / "outside_plugins"
        (outside_parent / "sahal9229.gdrive-backup").mkdir(parents=True)
        (outside_parent / "sahal9229.gdrive-backup" / "manifest.json").write_text(
            (REPO_ROOT / "manifest.json").read_text(encoding="utf-8"),
            encoding="utf-8",
        )
        (omarchy_dir / "plugins").symlink_to(outside_parent)

        res_link_parent = subprocess.run(
            [str(REPO_ROOT / "scripts" / "uninstall.sh")],
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(res_link_parent.returncode, 0, res_link_parent.stderr)
        self.assertTrue((outside_parent / "sahal9229.gdrive-backup" / "manifest.json").exists())
        (omarchy_dir / "plugins").unlink()

        # 2. Real plugins dir: preserve .git checkout and unowned dirs; remove only owned files
        plugins_dir = omarchy_dir / "plugins"
        plugins_dir.mkdir()
        git_checkout = plugins_dir / "sahal9229.gdrive-backup"
        git_checkout.mkdir()
        (git_checkout / ".git").mkdir()
        (git_checkout / "manifest.json").write_text('{"id":"sahal9229.gdrive-backup"}', encoding="utf-8")
        (git_checkout / "Panel.qml").write_text("// checkout", encoding="utf-8")

        unowned = plugins_dir / "local.gdrive-backup"
        unowned.mkdir()
        (unowned / "manifest.json").write_text('{"id":"someone.else"}', encoding="utf-8")
        (unowned / "Panel.qml").write_text("// unowned", encoding="utf-8")

        res_preserve = subprocess.run(
            [str(REPO_ROOT / "scripts" / "uninstall.sh")],
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(res_preserve.returncode, 0, res_preserve.stderr)
        self.assertTrue((git_checkout / ".git").is_dir())
        self.assertTrue((git_checkout / "Panel.qml").exists())
        self.assertTrue((unowned / "Panel.qml").exists())

        # 3. Owned non-git plugin dir removes only owned files and preserves unrelated files
        (git_checkout / ".git").rmdir()
        (git_checkout / "keep_user_file.txt").write_text("keep", encoding="utf-8")
        res_owned = subprocess.run(
            [str(REPO_ROOT / "scripts" / "uninstall.sh")],
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(res_owned.returncode, 0, res_owned.stderr)
        self.assertFalse((git_checkout / "manifest.json").exists())
        self.assertFalse((git_checkout / "Panel.qml").exists())
        self.assertTrue((git_checkout / "keep_user_file.txt").exists())

    def test_execute_rclone_bounded_errors_and_deadline_termination(self) -> None:
        import time

        runner = self._runner()
        # 1. Bounded diagnostic buffer when child emits 150 errors
        spam_cmd = [
            sys.executable,
            "-c",
            (
                "import json, sys; "
                "[sys.stderr.write(json.dumps({'level':'error','msg':f'err {i}','object':f'f{i}'})+'\\n') "
                "for i in range(150)]; sys.exit(1)"
            ),
        ]
        ok, err_msg, _auth, summary = runner._execute_rclone(spam_cmd)
        self.assertFalse(ok)
        self.assertEqual(summary["errors"], 150)
        self.assertEqual(err_msg, "f149: err 149")

        # 2. Overall deadline terminates hung child and BackupRunner releases lock
        runner.config.backup.run_timeout_seconds = 10
        runner.config.backup.max_retries = 0
        hang_cmd = [sys.executable, "-c", "import time; time.sleep(30)"]
        t0 = time.monotonic()
        ok2, err_msg2, _auth2, _summary2 = runner._execute_rclone(hang_cmd, deadline=t0 + 0.4)
        elapsed = time.monotonic() - t0
        self.assertFalse(ok2)
        self.assertIn("deadline", err_msg2.lower())
        self.assertLess(elapsed, 4.0)

        with mock.patch("core.backup.build_rclone_copy_command", return_value=hang_cmd):
            t1 = time.monotonic()
            # Override overall_deadline via short config run_timeout_seconds=10? Use 1s via patch or custom start
            runner.config.backup.run_timeout_seconds = 1
            with mock.patch.object(
                runner,
                "_execute_rclone",
                wraps=runner._execute_rclone,
            ):
                res = runner.run(trigger="manual", install_signals=False)
            self.assertFalse(res.success)
            self.assertIn("deadline", res.message.lower())
            self.assertFalse(self.store.is_backup_locked())
            self.assertLess(time.monotonic() - t1, 5.0)

        # 3. Oversized partial line (>64 KiB without newline) is discarded cleanly and subsequent lines still parse
        oversized_cmd = [
            sys.executable,
            "-c",
            (
                "import json, sys; "
                "sys.stderr.write('X' * 300000); sys.stderr.flush(); "
                "sys.stderr.write('\\n' + json.dumps({'level':'info','msg':'Copied (new)','object':'ok.txt'}) + '\\n'); "
                "sys.stderr.write(json.dumps({'level':'info','stats':{'transfers':1,'bytes':10,'checks':1,'errors':0,'elapsedTime':0.1}}) + '\\n'); "
                "sys.exit(0)"
            ),
        ]
        ok3, err_msg3, _auth3, summary3 = runner._execute_rclone(oversized_cmd)
        self.assertFalse(ok3)
        self.assertIn("exceeded", err_msg3.lower())
        self.assertEqual(summary3["files_transferred"], 1)
        self.assertEqual(summary3["errors"], 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
