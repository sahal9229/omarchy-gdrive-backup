"""Persistent backup state, pending-retry flags, and flock concurrency guard."""

from __future__ import annotations

import fcntl
import json
import os
import tempfile
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

VALID_STATUSES = {
    "Idle",
    "Checking",
    "Uploading",
    "Completed",
    "Failed",
    "Skipped: Low battery",
}


def now_iso() -> str:
    """Return current local timezone-aware ISO-8601 timestamp."""
    return datetime.now().astimezone().isoformat(timespec="seconds")


def get_state_dir(state_dir: Path | None = None) -> Path:
    if state_dir is not None:
        base = Path(state_dir)
    else:
        env_dir = os.environ.get("GDRIVE_BACKUP_STATE_DIR")
        if env_dir:
            base = Path(env_dir)
        else:
            xdg_state = os.environ.get("XDG_STATE_HOME")
            root = Path(xdg_state) if xdg_state else Path.home() / ".local" / "state"
            base = root / "gdrive-backup"
    base.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(base, 0o700)
    except OSError:
        pass
    return base


@dataclass
class BackupState:
    status: str = "Idle"
    status_message: str = "Ready"
    last_backup_time: str | None = None
    last_backup_duration_sec: float | None = None
    last_backup_trigger: str | None = None
    last_error: str = ""
    last_summary: dict[str, Any] = field(default_factory=dict)
    progress: dict[str, Any] = field(
        default_factory=lambda: {
            "active": False,
            "percent": 0,
            "speed": "",
            "eta": "",
            "bytes_done": "",
            "bytes_total": "",
            "current_file": "",
            "pid": None,
        }
    )
    pending_scheduled_backup: bool = False
    pending_reason: str = ""
    pending_since: str | None = None
    last_retry_attempt: str | None = None
    drive_connected: bool | None = None
    drive_status_message: str = "Not checked"
    drive_quota: dict[str, Any] = field(default_factory=dict)
    updated_at: str = field(default_factory=now_iso)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class StateStore:
    """Atomic, restrictive-permission state store backed by state.json."""

    def __init__(self, state_dir: Path | None = None) -> None:
        self.state_dir = get_state_dir(state_dir)
        self.state_file = self.state_dir / "state.json"
        self.pending_flag_file = self.state_dir / "pending-backup"
        self.lock_file = self.state_dir / "backup.lock"

    def load(self) -> BackupState:
        if not self.state_file.exists():
            state = BackupState()
            # Reconcile orphaned pending flag if state.json was removed
            if self.pending_flag_file.exists():
                state.pending_scheduled_backup = True
                state.pending_reason = "low_battery"
                state.status = "Skipped: Low battery"
            return state

        try:
            with self.state_file.open("r", encoding="utf-8") as handle:
                raw = json.load(handle)
        except (OSError, json.JSONDecodeError):
            return BackupState()

        defaults = BackupState()
        progress = dict(defaults.progress)
        if isinstance(raw.get("progress"), dict):
            progress.update(raw["progress"])

        # Clear stale active progress if the recording process died unexpectedly
        if progress.get("active") and not self.is_backup_locked():
            progress["active"] = False
            progress["pid"] = None
            if raw.get("status") in ("Checking", "Uploading"):
                raw["status"] = "Failed"
                raw["status_message"] = "Previous backup interrupted"

        pending = bool(raw.get("pending_scheduled_backup", False)) or self.pending_flag_file.exists()

        return BackupState(
            status=str(raw.get("status", defaults.status)),
            status_message=str(raw.get("status_message", defaults.status_message)),
            last_backup_time=raw.get("last_backup_time"),
            last_backup_duration_sec=raw.get("last_backup_duration_sec"),
            last_backup_trigger=raw.get("last_backup_trigger"),
            last_error=str(raw.get("last_error", "")),
            last_summary=dict(raw.get("last_summary") or {}),
            progress=progress,
            pending_scheduled_backup=pending,
            pending_reason=str(raw.get("pending_reason", "")),
            pending_since=raw.get("pending_since"),
            last_retry_attempt=raw.get("last_retry_attempt"),
            drive_connected=raw.get("drive_connected"),
            drive_status_message=str(raw.get("drive_status_message", defaults.drive_status_message)),
            drive_quota=dict(raw.get("drive_quota") or {}),
            updated_at=str(raw.get("updated_at", now_iso())),
        )

    def save(self, state: BackupState) -> None:
        if state.status not in VALID_STATUSES:
            raise ValueError(f"Invalid backup status: {state.status}")
        state.updated_at = now_iso()

        fd, tmp_name = tempfile.mkstemp(prefix=".state-", suffix=".tmp", dir=str(self.state_dir))
        try:
            os.chmod(tmp_name, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(state.to_dict(), handle, indent=2)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_name, self.state_file)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise

        self._sync_pending_flag(state.pending_scheduled_backup, state.pending_reason, state.pending_since)

    def _sync_pending_flag(self, pending: bool, reason: str, since: str | None) -> None:
        """Keep the systemd ConditionPathExists flag file in sync with state.json."""
        if pending:
            payload = f"reason={reason or 'low_battery'}\nsince={since or now_iso()}\n"
            fd, tmp_name = tempfile.mkstemp(prefix=".pending-", suffix=".tmp", dir=str(self.state_dir))
            try:
                os.chmod(tmp_name, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    handle.write(payload)
                    handle.flush()
                os.replace(tmp_name, self.pending_flag_file)
            except Exception:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
                raise
        else:
            try:
                self.pending_flag_file.unlink(missing_ok=True)
            except OSError:
                pass

    def mark_pending(self, reason: str = "low_battery") -> BackupState:
        state = self.load()
        if not state.pending_scheduled_backup:
            state.pending_since = now_iso()
        state.pending_scheduled_backup = True
        state.pending_reason = reason
        if reason == "low_battery":
            state.status = "Skipped: Low battery"
            state.status_message = "Scheduled backup queued until battery threshold or AC"
        self.save(state)
        return state

    def clear_pending(self) -> BackupState:
        state = self.load()
        state.pending_scheduled_backup = False
        state.pending_reason = ""
        state.pending_since = None
        self.save(state)
        return state

    def is_backup_locked(self) -> bool:
        """Non-destructive check for whether another backup process currently holds backup.lock."""
        fd = None
        try:
            fd = os.open(self.lock_file, os.O_CREAT | os.O_RDWR, 0o600)
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(fd, fcntl.LOCK_UN)
            return False
        except BlockingIOError:
            return True
        except OSError:
            return False
        finally:
            if fd is not None:
                os.close(fd)

    def acquire_lock(self) -> "BackupLock":
        return BackupLock(self.lock_file)


class BackupLock:
    """Non-blocking exclusive flock guard to prevent concurrent backups."""

    def __init__(self, lock_path: Path) -> None:
        self.lock_path = lock_path
        self._fd: int | None = None
        self.acquired = False

    def acquire(self) -> bool:
        fd = os.open(self.lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            os.ftruncate(fd, 0)
            os.write(fd, f"{os.getpid()}\n".encode("ascii"))
            self._fd = fd
            self.acquired = True
            return True
        except BlockingIOError:
            os.close(fd)
            self.acquired = False
            return False
        except Exception:
            os.close(fd)
            raise

    def release(self) -> None:
        if self._fd is not None:
            try:
                fcntl.flock(self._fd, fcntl.LOCK_UN)
            finally:
                os.close(self._fd)
                self._fd = None
                self.acquired = False

    def __enter__(self) -> "BackupLock":
        self.acquire()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.release()
