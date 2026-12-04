#!/usr/bin/env python3
"""CLI entry point for the Omarchy Google Drive Backup utility."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

# Ensure package root is importable regardless of current working directory
APP_ROOT = Path(__file__).resolve().parent
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

from core.backup import BackupRunner
from core.battery import BatteryMonitor, read_battery_status
from core.config import ConfigError, load_config
from core.drive import reconnect_remote_interactive, validate_remote
from core.logging_setup import configure_logging
from core.network import check_connectivity
from core.scheduler import get_schedule_status, sync_timer_unit
from core.state import StateStore
from integration.panel_button import (
    get_panel_snapshot,
    open_auth_in_terminal,
    open_logs_in_terminal,
    test_drive_connection,
    trigger_manual_upload,
    update_settings_from_json,
)
from integration.waybar import build_waybar_payload


def _cmd_run(args: argparse.Namespace) -> int:
    configure_logging(console=not args.quiet)
    cfg = load_config()
    runner = BackupRunner(config=cfg)
    result = runner.run(trigger=args.trigger, dry_run=args.dry_run)
    if args.json:
        print(json.dumps({
            "success": result.success,
            "status": result.status,
            "message": result.message,
            "skipped_low_battery": result.skipped_low_battery,
            "already_running": result.already_running,
            "auth_failed": result.auth_failed,
            "summary": result.summary,
        }))
    elif not args.quiet:
        print(f"[{result.status}] {result.message}")
    return result.exit_code


def _cmd_monitor_battery(_args: argparse.Namespace) -> int:
    configure_logging(console=True)
    cfg = load_config()
    store = StateStore()

    def _has_pending() -> bool:
        return store.load().pending_scheduled_backup

    def _trigger_retry(_bat_status) -> bool:
        # Reload config in case user updated threshold/folder while waiting
        latest_cfg = load_config()
        runner = BackupRunner(config=latest_cfg, state_store=store)
        res = runner.run(trigger="battery_retry", install_signals=False)
        return res.success and not res.skipped_low_battery

    monitor = BatteryMonitor(
        threshold=cfg.battery.threshold,
        allow_on_ac=cfg.battery.allow_on_ac,
        has_pending_fn=_has_pending,
        trigger_backup_fn=_trigger_retry,
    )
    return monitor.run()


def _cmd_status(args: argparse.Namespace) -> int:
    if args.waybar:
        print(json.dumps(build_waybar_payload()))
        return 0
    snapshot = get_panel_snapshot()
    if args.json:
        print(json.dumps(snapshot, indent=2))
        return 0

    st = snapshot["state"]
    bat = snapshot["battery"]
    sched = snapshot["schedule"]
    cfg = snapshot["config"]
    print(f"Status:        {st['status']} ({st['status_message']})")
    print(f"Local Folder:  {cfg['resolved_local_folder']}")
    print(f"Destination:   {cfg['destination']}")
    print(f"Last Backup:   {st['last_backup_time'] or 'Never'}")
    print(f"Next Run:      {sched['next_elapse']} ({'enabled' if sched['enabled'] else 'disabled'})")
    if bat["present"]:
        ac_txt = "AC connected" if bat["ac_connected"] else "On battery"
        print(f"Battery:       {bat['percentage']}% ({ac_txt}, threshold {bat['threshold']}%)")
    else:
        print("Battery:       No battery (AC)")
    print(f"Pending Retry: {'Yes' if st['pending_scheduled_backup'] else 'No'}")
    print(f"Google Drive:  {st['drive_status_message']}")
    print(f"Log File:      {snapshot['log_path']}")
    return 0


def _cmd_test(args: argparse.Namespace) -> int:
    configure_logging(console=not args.json)
    cfg = load_config()
    net = check_connectivity()
    if not net.online:
        res = {"ok": False, "online": False, "auth_failed": False, "message": net.message}
    else:
        drive_res = validate_remote(cfg.backup.remote_name, timeout=cfg.backup.connect_timeout_seconds)
        res = {"ok": drive_res.ok, "online": True, **drive_res.to_dict()}

    if args.json:
        print(json.dumps(res))
    else:
        print(f"Connection test: {'OK' if res['ok'] else 'FAILED'} - {res['message']}")
    return 0 if res["ok"] else 1


def _cmd_auth(args: argparse.Namespace) -> int:
    cfg = load_config()
    remote = args.remote or cfg.backup.remote_name
    return reconnect_remote_interactive(remote)


def _cmd_panel(args: argparse.Namespace) -> int:
    action = args.action
    if action == "snapshot":
        print(json.dumps(get_panel_snapshot()))
        return 0
    if action == "upload":
        print(json.dumps(trigger_manual_upload(dry_run=args.dry_run)))
        return 0
    if action == "test-drive":
        print(json.dumps(test_drive_connection()))
        return 0
    if action == "open-logs":
        print(json.dumps(open_logs_in_terminal()))
        return 0
    if action == "reconnect":
        print(json.dumps(open_auth_in_terminal()))
        return 0
    if action == "set-settings":
        print(json.dumps(update_settings_from_json(args.payload)))
        return 0
    if action == "waybar":
        print(json.dumps(build_waybar_payload()))
        return 0
    return 1


def _cmd_schedule(args: argparse.Namespace) -> int:
    cfg = load_config()
    if args.subaction == "status":
        print(json.dumps(get_schedule_status(cfg.schedule).to_dict(), indent=2))
        return 0
    try:
        from core.config import save_config
        cfg.schedule.enabled = args.subaction == "enable"
        save_config(cfg)
        ok = sync_timer_unit(cfg.schedule)
        print(f"Schedule {'enabled' if cfg.schedule.enabled else 'disabled'} ({'synced' if ok else 'timer unit not installed yet'}).")
        return 0
    except ConfigError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="gdrive-backup",
        description="Lightweight Google Drive backup manager for Omarchy Linux.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    run_p = sub.add_parser("run", help="Run a backup")
    run_p.add_argument("--trigger", choices=("manual", "scheduled", "battery_retry"), default="manual")
    run_p.add_argument("--dry-run", action="store_true", help="Perform rclone dry-run without uploading")
    run_p.add_argument("--json", action="store_true", help="Emit JSON output")
    run_p.add_argument("--quiet", action="store_true", help="Suppress console log output")
    run_p.set_defaults(func=_cmd_run)

    mon_p = sub.add_parser("monitor-battery", help="Event-driven UPower monitor for pending backups")
    mon_p.set_defaults(func=_cmd_monitor_battery)

    st_p = sub.add_parser("status", help="Show current backup, battery, and schedule status")
    st_p.add_argument("--json", action="store_true", help="Output full JSON snapshot")
    st_p.add_argument("--waybar", action="store_true", help="Output Waybar custom module JSON")
    st_p.set_defaults(func=_cmd_status)

    test_p = sub.add_parser("test", help="Test network and Google Drive remote connectivity")
    test_p.add_argument("--json", action="store_true")
    test_p.set_defaults(func=_cmd_test)

    auth_p = sub.add_parser("auth", help="Configure or reconnect Google Drive remote via rclone OAuth")
    auth_p.add_argument("--remote", default="", help="rclone remote name (default from settings.toml)")
    auth_p.set_defaults(func=_cmd_auth)

    sched_p = sub.add_parser("schedule", help="Manage weekday backup schedule")
    sched_p.add_argument("subaction", choices=("status", "enable", "disable"))
    sched_p.set_defaults(func=_cmd_schedule)

    panel_p = sub.add_parser("panel", help="JSON bridge actions for the Omarchy panel widget")
    panel_p.add_argument(
        "action",
        choices=("snapshot", "upload", "test-drive", "open-logs", "reconnect", "set-settings", "waybar"),
    )
    panel_p.add_argument("--payload", default="{}", help="JSON payload for set-settings")
    panel_p.add_argument("--dry-run", action="store_true")
    panel_p.set_defaults(func=_cmd_panel)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
