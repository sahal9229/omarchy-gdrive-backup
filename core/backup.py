"""Core rclone backup engine with flock guard, progress tracking, and retries."""

from __future__ import annotations

import json
import logging
import os
import selectors
import shutil
import signal
import subprocess
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .battery import (
    BatteryStatus,
    read_battery_status,
    should_allow_scheduled_backup,
    start_battery_monitor_service,
)
from .config import AppConfig, ConfigError, load_config, validate_local_folder_exists
from .drive import DriveCheckResult, classify_rclone_error, validate_remote
from .logging_setup import redact_secrets
from .network import NetworkStatus, check_connectivity
from .notifications import Notifier
from .state import BackupState, StateStore, now_iso

logger = logging.getLogger("gdrive_backup.backup")

MAX_ERROR_BUFFER = 20
MAX_ERROR_LINE_LEN = 512
MAX_PENDING_LINE_BYTES = 65536


def _format_bytes(num_bytes: float) -> str:
    value = float(max(0.0, num_bytes))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024.0 or unit == "TB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024.0
    return f"{value:.1f} TB"


def _format_speed(bytes_per_sec: float) -> str:
    if bytes_per_sec <= 0:
        return "0 B/s"
    return f"{_format_bytes(bytes_per_sec)}/s"


def _format_eta(seconds: float | None) -> str:
    if seconds is None or seconds < 0:
        return ""
    secs = int(seconds)
    if secs < 60:
        return f"{secs}s"
    mins, secs = divmod(secs, 60)
    if mins < 60:
        return f"{mins}m {secs}s"
    hours, mins = divmod(mins, 60)
    return f"{hours}h {mins}m"


@dataclass
class BackupResult:
    success: bool
    status: str
    message: str
    skipped_low_battery: bool = False
    already_running: bool = False
    auth_failed: bool = False
    summary: dict[str, object] = field(default_factory=dict)
    exit_code: int = 0


def build_rclone_copy_command(
    cfg: AppConfig,
    local_folder: Path,
    dry_run: bool = False,
) -> list[str]:
    """Build a safe subprocess argv list for rclone copy (never sync/delete)."""
    rclone_bin = shutil.which("rclone") or "rclone"
    cmd = [
        rclone_bin,
        "copy",
        str(local_folder),
        cfg.backup.destination,
        "--transfers",
        str(cfg.backup.transfers),
        "--checkers",
        str(cfg.backup.checkers),
        "--contimeout",
        f"{cfg.backup.connect_timeout_seconds}s",
        "--timeout",
        f"{cfg.backup.timeout_seconds}s",
        "--retries",
        "1",
        "--low-level-retries",
        "10",
        "--tpslimit",
        "8",
        "--tpslimit-burst",
        "8",
        "--stats",
        "2s",
        "--use-json-log",
        "--log-level",
        "INFO",
    ]
    if cfg.backup.checksum:
        cmd.append("--checksum")
    if cfg.backup.bwlimit:
        cmd.extend(["--bwlimit", cfg.backup.bwlimit])
    for pattern in cfg.backup.exclude_patterns:
        cmd.extend(["--exclude", pattern])
    if dry_run:
        cmd.append("--dry-run")
    return cmd


class BackupRunner:
    """Coordinates validation, battery policy, reliability retries, and rclone copy."""

    def __init__(
        self,
        config: AppConfig | None = None,
        state_store: StateStore | None = None,
        battery_reader: Callable[[], BatteryStatus] = read_battery_status,
        network_checker: Callable[[], NetworkStatus] = check_connectivity,
        drive_validator: Callable[[str, int], DriveCheckResult] | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        monitor_starter: Callable[[], bool] = start_battery_monitor_service,
    ) -> None:
        self.config = config or load_config()
        self.state_store = state_store or StateStore()
        self.notifier = Notifier(self.config.notifications)
        self.battery_reader = battery_reader
        self.network_checker = network_checker
        self.drive_validator = drive_validator or (lambda remote, timeout: validate_remote(remote, timeout=timeout))
        self.sleep_fn = sleep_fn
        self.monitor_starter = monitor_starter
        self._active_proc: subprocess.Popen[str] | None = None
        self._interrupted = False

    def _install_signal_handlers(self) -> tuple[object, object]:
        prev_int = signal.getsignal(signal.SIGINT)
        prev_term = signal.getsignal(signal.SIGTERM)

        def _handle(signum: int, _frame: object) -> None:
            self._interrupted = True
            logger.warning("Received signal %d; stopping active rclone transfer.", signum)
            if self._active_proc is not None and self._active_proc.poll() is None:
                try:
                    self._active_proc.terminate()
                except OSError:
                    pass

        signal.signal(signal.SIGINT, _handle)
        signal.signal(signal.SIGTERM, _handle)
        return prev_int, prev_term

    @staticmethod
    def _restore_signal_handlers(prev_int: object, prev_term: object) -> None:
        signal.signal(signal.SIGINT, prev_int)  # type: ignore[arg-type]
        signal.signal(signal.SIGTERM, prev_term)  # type: ignore[arg-type]

    def _update_state(self, mutator: Callable[[BackupState], None]) -> BackupState:
        state = self.state_store.load()
        mutator(state)
        self.state_store.save(state)
        return state

    def run(
        self,
        trigger: str = "manual",
        dry_run: bool = False,
        install_signals: bool = True,
    ) -> BackupResult:
        """Execute a backup run safely under an exclusive flock guard."""
        if trigger not in ("manual", "scheduled", "battery_retry"):
            raise ValueError(f"Unsupported backup trigger: {trigger}")

        with self.state_store.acquire_lock() as lock:
            if not lock.acquired:
                msg = "Another backup process is already running."
                logger.info(msg)
                if trigger == "manual":
                    self.notifier.send("Backup already running", msg, urgency="low", category="general")
                return BackupResult(
                    success=False,
                    status=self.state_store.load().status,
                    message=msg,
                    already_running=True,
                    exit_code=0,
                )

            prev_signals = self._install_signal_handlers() if install_signals else None
            try:
                return self._run_locked(trigger=trigger, dry_run=dry_run)
            finally:
                if prev_signals is not None:
                    self._restore_signal_handlers(*prev_signals)

    def _run_locked(self, trigger: str, dry_run: bool) -> BackupResult:
        start_monotonic = time.monotonic()

        # 1. Validate local folder exists
        try:
            local_folder = validate_local_folder_exists(self.config.backup.local_folder)
        except ConfigError as exc:
            msg = str(exc)
            logger.error("Configuration validation failed: %s", msg)
            self._update_state(
                lambda s: self._set_failed_state(s, msg, clear_progress=True)
            )
            self.notifier.send("Backup failed. Check logs.", msg, urgency="critical", category="failure")
            return BackupResult(success=False, status="Failed", message=msg, exit_code=1)

        # 2. Battery policy for scheduled/retry runs
        if trigger in ("scheduled", "battery_retry"):
            bat_status = self.battery_reader()
            allowed, bat_reason = should_allow_scheduled_backup(
                bat_status,
                threshold=self.config.battery.threshold,
                allow_on_ac=self.config.battery.allow_on_ac,
            )
            if not allowed:
                logger.info("Skipping scheduled backup due to battery: %s", bat_reason)
                self.state_store.mark_pending("low_battery")
                self.notifier.send(
                    f"Backup skipped: Battery below {self.config.battery.threshold}%.",
                    "Scheduled backup will run automatically when battery reaches "
                    f"{self.config.battery.threshold}% or AC is connected.",
                    urgency="normal",
                    category="skip",
                    icon="battery-low",
                )
                self.monitor_starter()
                return BackupResult(
                    success=True,
                    status="Skipped: Low battery",
                    message=bat_reason,
                    skipped_low_battery=True,
                    exit_code=0,
                )

        # Record retry attempt timestamp if applicable
        if trigger == "battery_retry":
            self._update_state(lambda s: setattr(s, "last_retry_attempt", now_iso()))

        # 3. Checking state & start notification
        def _mark_checking(state: BackupState) -> None:
            state.status = "Checking"
            state.status_message = "Checking network and Google Drive connection..."
            state.last_error = ""
            state.progress = {
                "active": True,
                "percent": 0,
                "speed": "",
                "eta": "",
                "bytes_done": "",
                "bytes_total": "",
                "current_file": "",
                "pid": os.getpid(),
            }

        self._update_state(_mark_checking)

        if trigger == "battery_retry":
            bat_now = self.battery_reader()
            if bat_now.percentage is not None and bat_now.percentage >= self.config.battery.threshold:
                start_title = f"Backup resumed: Battery reached {self.config.battery.threshold}%."
            else:
                start_title = "Backup resumed: AC power connected."
        else:
            start_title = "Google Drive backup started."
        self.notifier.send(
            start_title,
            f"Backing up {local_folder.name} to {self.config.backup.destination}",
            urgency="low",
            category="start",
            icon="network-transmit",
        )

        # 4. Retry loop for network, drive validation, and rclone copy
        overall_deadline = start_monotonic + float(self.config.backup.run_timeout_seconds)
        max_attempts = max(1, 1 + self.config.backup.max_retries)
        last_error = ""
        last_summary: dict[str, object] = {}

        for attempt in range(max_attempts):
            if self._interrupted:
                last_error = "Backup interrupted by signal"
                break
            if time.monotonic() >= overall_deadline:
                last_error = f"Backup exceeded run deadline ({self.config.backup.run_timeout_seconds}s)"
                logger.error(last_error)
                break

            if attempt > 0:
                delay = min(120, self.config.backup.retry_base_delay_seconds * (2 ** (attempt - 1)))
                remaining_budget = overall_deadline - time.monotonic()
                if remaining_budget <= 0:
                    last_error = f"Backup exceeded run deadline ({self.config.backup.run_timeout_seconds}s)"
                    logger.error(last_error)
                    break
                delay = min(delay, remaining_budget)
                logger.info("Retrying backup in %.1fs (attempt %d/%d)...", delay, attempt + 1, max_attempts)
                self._update_state(
                    lambda s, d=int(delay), a=attempt: self._set_retrying_state(s, d, a + 1, max_attempts)
                )
                self.sleep_fn(delay)
                if self._interrupted:
                    last_error = "Backup interrupted during retry wait"
                    break
                if time.monotonic() >= overall_deadline:
                    last_error = f"Backup exceeded run deadline ({self.config.backup.run_timeout_seconds}s)"
                    logger.error(last_error)
                    break

            # Network check
            net = self.network_checker()
            if not net.online:
                last_error = net.message
                logger.warning("Network check failed (attempt %d/%d): %s", attempt + 1, max_attempts, net.message)
                continue

            # Google Drive remote check
            drive_res = self.drive_validator(
                self.config.backup.remote_name,
                self.config.backup.connect_timeout_seconds,
            )
            self._update_drive_status(drive_res)
            if not drive_res.ok:
                last_error = drive_res.message
                if drive_res.auth_failed:
                    logger.error("Google Drive authentication error: %s", drive_res.message)
                    self._update_state(
                        lambda s, msg=last_error: self._set_failed_state(s, msg, clear_progress=True)
                    )
                    self.notifier.send(
                        "Google Drive connection failed.",
                        "Authentication error. Reconnect Google Drive in settings.",
                        urgency="critical",
                        category="failure",
                        icon="dialog-error",
                    )
                    return BackupResult(
                        success=False,
                        status="Failed",
                        message=last_error,
                        auth_failed=True,
                        exit_code=1,
                    )
                logger.warning("Drive validation transient failure: %s", drive_res.message)
                continue

            # Run rclone copy
            cmd = build_rclone_copy_command(self.config, local_folder, dry_run=dry_run)
            logger.info("Starting rclone copy: %s -> %s", local_folder, self.config.backup.destination)
            self._update_state(
                lambda s: self._set_uploading_state(s, "Uploading files to Google Drive...")
            )

            ok, err_msg, auth_err, summary = self._execute_rclone(cmd, deadline=overall_deadline)
            last_summary = summary

            if ok:
                duration = round(time.monotonic() - start_monotonic, 2)
                transferred = int(summary.get("files_transferred", 0))
                bytes_tx = float(summary.get("bytes_transferred", 0))
                done_msg = (
                    f"Uploaded {transferred} file(s) ({_format_bytes(bytes_tx)})"
                    if transferred > 0
                    else "All files already up to date"
                )
                if dry_run:
                    done_msg = f"[Dry Run] {done_msg}"

                def _mark_done(state: BackupState) -> None:
                    state.status = "Completed"
                    state.status_message = done_msg
                    state.last_backup_time = now_iso()
                    state.last_backup_duration_sec = duration
                    state.last_backup_trigger = trigger
                    state.last_error = ""
                    state.last_summary = summary
                    state.pending_scheduled_backup = False
                    state.pending_reason = ""
                    state.pending_since = None
                    state.progress = {
                        "active": False,
                        "percent": 100,
                        "speed": "",
                        "eta": "",
                        "bytes_done": _format_bytes(bytes_tx),
                        "bytes_total": _format_bytes(bytes_tx),
                        "current_file": "",
                        "pid": None,
                    }

                self._update_state(_mark_done)
                logger.info("Backup completed successfully in %.2fs: %s", duration, done_msg)
                self.notifier.send(
                    "Backup completed successfully.",
                    done_msg,
                    urgency="normal",
                    category="success",
                    icon="emblem-ok-symbolic",
                )
                return BackupResult(
                    success=True,
                    status="Completed",
                    message=done_msg,
                    summary=summary,
                    exit_code=0,
                )

            last_error = err_msg
            if auth_err:
                logger.error("Google Drive authentication failed during transfer: %s", err_msg)
                self._update_state(
                    lambda s, msg=last_error: self._set_failed_state(s, msg, clear_progress=True)
                )
                self.notifier.send(
                    "Google Drive connection failed.",
                    "Authentication error during backup. Reconnect Google Drive.",
                    urgency="critical",
                    category="failure",
                    icon="dialog-error",
                )
                return BackupResult(
                    success=False,
                    status="Failed",
                    message=last_error,
                    auth_failed=True,
                    summary=summary,
                    exit_code=1,
                )

            logger.warning("rclone copy attempt %d/%d failed: %s", attempt + 1, max_attempts, err_msg)

        # All attempts exhausted
        final_msg = last_error or "Backup failed after retries"
        self._update_state(
            lambda s, msg=final_msg: self._set_failed_state(s, msg, clear_progress=True)
        )
        self.notifier.send(
            "Backup failed. Check logs.",
            final_msg,
            urgency="critical",
            category="failure",
            icon="dialog-error",
        )
        return BackupResult(
            success=False,
            status="Failed",
            message=final_msg,
            summary=last_summary,
            exit_code=1,
        )

    def _update_drive_status(self, drive_res: DriveCheckResult) -> None:
        def _mutate(state: BackupState) -> None:
            state.drive_connected = drive_res.ok
            state.drive_status_message = drive_res.message
            if drive_res.quota:
                state.drive_quota = drive_res.quota

        self._update_state(_mutate)

    @staticmethod
    def _set_retrying_state(state: BackupState, delay: int, attempt: int, max_attempts: int) -> None:
        state.status = "Checking"
        state.status_message = f"Retrying in {delay}s (attempt {attempt}/{max_attempts})..."

    @staticmethod
    def _set_uploading_state(state: BackupState, msg: str) -> None:
        state.status = "Uploading"
        state.status_message = msg

    @staticmethod
    def _set_failed_state(state: BackupState, msg: str, clear_progress: bool = True) -> None:
        state.status = "Failed"
        state.status_message = msg
        state.last_error = msg
        if clear_progress:
            state.progress["active"] = False
            state.progress["pid"] = None

    @staticmethod
    def _terminate_process(proc: subprocess.Popen[str]) -> int:
        """Terminate a child process gracefully, escalating to SIGKILL if needed."""
        if proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                try:
                    proc.kill()
                except OSError:
                    pass
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    pass
            except OSError:
                pass
        rc = proc.poll()
        return rc if rc is not None else -1

    def _execute_rclone(
        self,
        cmd: list[str],
        deadline: float | None = None,
    ) -> tuple[bool, str, bool, dict[str, object]]:
        """Run rclone subprocess with bounded diagnostics and an overall run deadline."""
        errors: deque[str] = deque(maxlen=MAX_ERROR_BUFFER)
        error_count = 0
        latest_stats: dict[str, object] = {}
        copied_files = 0
        last_progress_write = 0.0
        timed_out = False
        effective_deadline = (
            deadline
            if deadline is not None
            else (time.monotonic() + float(self.config.backup.run_timeout_seconds))
        )

        def _record_error(text: str) -> None:
            nonlocal error_count
            error_count += 1
            errors.append(text[:MAX_ERROR_LINE_LEN])

        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=False,
            )
            self._active_proc = proc  # type: ignore[assignment]
        except OSError as exc:
            return False, f"Failed to start rclone: {exc}", False, {}

        current_file = ""
        selector = selectors.DefaultSelector()
        pending_bytes = bytearray()
        skip_oversized_line = False
        returncode = -1

        def _handle_stderr_line(raw_line: str) -> None:
            nonlocal copied_files, current_file, latest_stats, last_progress_write
            line = raw_line.strip()
            if not line:
                return
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                safe = redact_secrets(line)
                logger.info("rclone: %s", safe)
                if "error" in safe.lower():
                    _record_error(safe)
                return

            level = str(entry.get("level", "")).lower()
            msg = redact_secrets(str(entry.get("msg", "")))
            obj = str(entry.get("object", ""))
            stats = entry.get("stats")

            if obj and msg.startswith("Copied"):
                copied_files += 1
                current_file = obj
                logger.info("rclone: %s: %s", msg, obj)

            if level in ("error", "critical"):
                err_text = f"{obj}: {msg}" if obj else msg
                logger.error("rclone error: %s", err_text)
                _record_error(err_text)

            if isinstance(stats, dict):
                latest_stats = stats
                total_bytes = float(stats.get("totalBytes", 0) or 0)
                done_bytes = float(stats.get("bytes", 0) or 0)
                pct = int(round((done_bytes / total_bytes) * 100)) if total_bytes > 0 else 0
                pct = max(0, min(100, pct))
                speed = float(stats.get("speed", 0) or 0)
                eta = stats.get("eta")

                now = time.monotonic()
                if now - last_progress_write >= 1.0:
                    last_progress_write = now
                    self._update_state(
                        lambda s, p=pct, sp=speed, e=eta, d=done_bytes, t=total_bytes, f=current_file: self._write_progress(
                            s, p, sp, e, d, t, f
                        )
                    )

        try:
            assert proc.stderr is not None
            fd = proc.stderr.fileno()
            os.set_blocking(fd, False)
            selector.register(fd, selectors.EVENT_READ)

            while True:
                if self._interrupted:
                    self._terminate_process(proc)  # type: ignore[arg-type]
                    break

                remaining = effective_deadline - time.monotonic()
                if remaining <= 0:
                    timed_out = True
                    logger.error(
                        "rclone run exceeded overall deadline (%ds); terminating child.",
                        self.config.backup.run_timeout_seconds,
                    )
                    self._terminate_process(proc)  # type: ignore[arg-type]
                    break

                events = selector.select(timeout=min(0.5, remaining))
                if not events:
                    if proc.poll() is not None:
                        break
                    continue

                chunk = os.read(fd, 65536)
                if not chunk:
                    if pending_bytes and not skip_oversized_line:
                        _handle_stderr_line(pending_bytes.decode("utf-8", errors="replace"))
                        pending_bytes.clear()
                    break

                offset = 0
                chunk_len = len(chunk)
                while offset < chunk_len:
                    nl_idx = chunk.find(b"\n", offset)
                    if skip_oversized_line:
                        if nl_idx == -1:
                            offset = chunk_len
                            break
                        skip_oversized_line = False
                        offset = nl_idx + 1
                        continue

                    if nl_idx == -1:
                        tail_len = chunk_len - offset
                        if len(pending_bytes) + tail_len > MAX_PENDING_LINE_BYTES:
                            pending_bytes.clear()
                            skip_oversized_line = True
                            logger.warning(
                                "rclone diagnostic line exceeded %d bytes; discarding.",
                                MAX_PENDING_LINE_BYTES,
                            )
                            _record_error(
                                f"rclone diagnostic line exceeded {MAX_PENDING_LINE_BYTES} bytes; discarded"
                            )
                        else:
                            pending_bytes.extend(chunk[offset:])
                        break

                    seg_len = nl_idx - offset
                    if len(pending_bytes) + seg_len > MAX_PENDING_LINE_BYTES:
                        pending_bytes.clear()
                        logger.warning(
                            "rclone diagnostic line exceeded %d bytes; discarding.",
                            MAX_PENDING_LINE_BYTES,
                        )
                        _record_error(
                            f"rclone diagnostic line exceeded {MAX_PENDING_LINE_BYTES} bytes; discarded"
                        )
                    else:
                        if pending_bytes:
                            pending_bytes.extend(chunk[offset:nl_idx])
                            raw_line = pending_bytes.decode("utf-8", errors="replace")
                            pending_bytes.clear()
                        else:
                            raw_line = chunk[offset:nl_idx].decode("utf-8", errors="replace")
                        _handle_stderr_line(raw_line)
                    offset = nl_idx + 1
        finally:
            try:
                selector.close()
            except Exception:
                pass
            if proc.stderr is not None:
                try:
                    proc.stderr.close()
                except OSError:
                    pass
            if proc.poll() is None:
                returncode = self._terminate_process(proc)  # type: ignore[arg-type]
            else:
                try:
                    returncode = proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    returncode = self._terminate_process(proc)  # type: ignore[arg-type]
            self._active_proc = None

        summary = {
            "files_transferred": int(latest_stats.get("transfers", copied_files) or copied_files),
            "bytes_transferred": int(latest_stats.get("bytes", 0) or 0),
            "checks": int(latest_stats.get("checks", 0) or 0),
            "errors": int(latest_stats.get("errors", error_count) or error_count),
            "elapsed_sec": round(float(latest_stats.get("elapsedTime", 0.0) or 0.0), 2),
        }

        if self._interrupted:
            return False, "Backup interrupted", False, summary

        if timed_out:
            return (
                False,
                f"Backup exceeded run deadline ({self.config.backup.run_timeout_seconds}s)",
                False,
                summary,
            )

        if returncode == 0 and int(summary["errors"]) == 0:
            return True, "", False, summary

        recent_errors = list(errors)
        combined_err = "\n".join(recent_errors[-5:]) if recent_errors else f"rclone exited with code {returncode}"
        is_auth, _ = classify_rclone_error(combined_err)
        last_err_line = recent_errors[-1] if recent_errors else f"rclone exited with code {returncode}"
        return False, last_err_line, is_auth, summary

    @staticmethod
    def _write_progress(
        state: BackupState,
        pct: int,
        speed: float,
        eta: object,
        done_bytes: float,
        total_bytes: float,
        current_file: str,
    ) -> None:
        eta_val = float(eta) if isinstance(eta, (int, float)) else None
        state.status = "Uploading"
        state.status_message = f"Uploading... {pct}% ({_format_speed(speed)})"
        state.progress = {
            "active": True,
            "percent": pct,
            "speed": _format_speed(speed),
            "eta": _format_eta(eta_val),
            "bytes_done": _format_bytes(done_bytes),
            "bytes_total": _format_bytes(total_bytes),
            "current_file": current_file,
            "pid": os.getpid(),
        }
