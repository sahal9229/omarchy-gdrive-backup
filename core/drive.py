"""rclone Google Drive remote validation, error classification, and OAuth helpers."""

from __future__ import annotations

import logging
import shutil
import subprocess
from dataclasses import dataclass, field
from typing import Any

from .logging_setup import redact_secrets

logger = logging.getLogger("gdrive_backup.drive")

_AUTH_ERROR_MARKERS = (
    "invalid_grant",
    "token has been expired or revoked",
    "couldn't fetch token",
    "oauth2",
    "unauthorized",
    "invalid_client",
    "access_denied",
    "didn't find section in config file",
    "failed to configure",
    "unauthenticated",
    "401 ",
    "http error 401",
)

_TRANSIENT_ERROR_MARKERS = (
    "timeout",
    "timed out",
    "connection reset",
    "connection refused",
    "temporary failure in name resolution",
    "no such host",
    "network is unreachable",
    "eof",
    "tls",
    "ratelimitexceeded",
    "user rate limit exceeded",
    "429 ",
    "500 ",
    "502 ",
    "503 ",
    "504 ",
)


@dataclass
class DriveCheckResult:
    ok: bool
    installed: bool
    remote_configured: bool
    auth_failed: bool
    transient_error: bool
    message: str
    remote_type: str = ""
    quota: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "installed": self.installed,
            "remote_configured": self.remote_configured,
            "auth_failed": self.auth_failed,
            "transient_error": self.transient_error,
            "message": self.message,
            "remote_type": self.remote_type,
            "quota": self.quota,
        }


def is_rclone_installed() -> bool:
    return shutil.which("rclone") is not None


def classify_rclone_error(stderr_text: str) -> tuple[bool, bool]:
    """Return (is_auth_failure, is_transient_error) from rclone stderr."""
    lower = (stderr_text or "").lower()
    is_auth = any(marker in lower for marker in _AUTH_ERROR_MARKERS)
    is_transient = any(marker in lower for marker in _TRANSIENT_ERROR_MARKERS)
    if is_auth:
        return True, False
    return False, is_transient


def list_remotes() -> dict[str, str]:
    """Return mapping of remote_name -> remote_type via rclone listremotes --long."""
    rclone_bin = shutil.which("rclone")
    if not rclone_bin:
        return {}
    try:
        proc = subprocess.run(
            [rclone_bin, "listremotes", "--long"],
            check=False,
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return {}

    if proc.returncode != 0:
        return {}

    remotes: dict[str, str] = {}
    for line in proc.stdout.splitlines():
        line = line.strip()
        if not line or ":" not in line:
            continue
        name, _, rest = line.partition(":")
        remotes[name.strip()] = rest.strip()
    return remotes


def validate_remote(
    remote_name: str,
    timeout: int = 15,
    require_drive_type: bool = True,
) -> DriveCheckResult:
    """Validate rclone installation, remote existence, and OAuth connectivity."""
    rclone_bin = shutil.which("rclone")
    if not rclone_bin:
        return DriveCheckResult(
            ok=False,
            installed=False,
            remote_configured=False,
            auth_failed=False,
            transient_error=False,
            message="rclone is not installed",
        )

    remotes = list_remotes()
    if remote_name not in remotes:
        return DriveCheckResult(
            ok=False,
            installed=True,
            remote_configured=False,
            auth_failed=True,
            transient_error=False,
            message=f"rclone remote '{remote_name}:' is not configured",
        )

    remote_type = remotes[remote_name]
    if require_drive_type and remote_type != "drive":
        return DriveCheckResult(
            ok=False,
            installed=True,
            remote_configured=True,
            auth_failed=True,
            transient_error=False,
            remote_type=remote_type,
            message=f"Remote '{remote_name}:' has type '{remote_type}', expected 'drive'",
        )

    # Probe with lsd first (single lightweight API call; avoids extra rate-limit pressure)
    try:
        lsd_proc = subprocess.run(
            [
                rclone_bin,
                "lsd",
                f"{remote_name}:",
                "--max-depth",
                "1",
                "--contimeout",
                f"{min(timeout, 15)}s",
                "--timeout",
                f"{timeout}s",
                "--retries",
                "1",
                "--low-level-retries",
                "5",
            ],
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout + 15,
        )
    except subprocess.TimeoutExpired:
        return DriveCheckResult(
            ok=False,
            installed=True,
            remote_configured=True,
            auth_failed=False,
            transient_error=True,
            remote_type=remote_type,
            message="Google Drive connection timed out",
        )
    except OSError as exc:
        return DriveCheckResult(
            ok=False,
            installed=True,
            remote_configured=True,
            auth_failed=False,
            transient_error=True,
            remote_type=remote_type,
            message=f"Failed to execute rclone: {exc}",
        )

    if lsd_proc.returncode == 0:
        return DriveCheckResult(
            ok=True,
            installed=True,
            remote_configured=True,
            auth_failed=False,
            transient_error=False,
            remote_type=remote_type,
            message=f"Connected to {remote_name}:",
        )

    safe_err = redact_secrets((lsd_proc.stderr or "").strip())
    is_auth, is_transient = classify_rclone_error(safe_err)
    err_lines = [ln.strip(" ,") for ln in safe_err.splitlines() if ln.strip(" ,") and "NOTICE:" not in ln]
    first_line = err_lines[-1] if err_lines else f"rclone exited with status {lsd_proc.returncode}"
    return DriveCheckResult(
        ok=False,
        installed=True,
        remote_configured=True,
        auth_failed=is_auth,
        transient_error=is_transient or not is_auth,
        remote_type=remote_type,
        message=first_line,
    )


def reconnect_remote_interactive(remote_name: str = "gdrive") -> int:
    """Run interactive OAuth setup or reconnect via rclone in the current TTY."""
    rclone_bin = shutil.which("rclone")
    if not rclone_bin:
        print("Error: rclone is not installed.", flush=True)
        return 1

    remotes = list_remotes()
    if remote_name in remotes:
        cmd = [rclone_bin, "config", "reconnect", f"{remote_name}:"]
    else:
        cmd = [rclone_bin, "config", "create", remote_name, "drive"]

    completed = subprocess.run(cmd, check=False)
    return completed.returncode
