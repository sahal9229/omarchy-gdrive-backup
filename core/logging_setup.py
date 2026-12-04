"""Logging setup with rotation and automatic OAuth/token redaction."""

from __future__ import annotations

import logging
import os
import re
from logging.handlers import RotatingFileHandler
from pathlib import Path

_SECRET_PATTERNS = [
    re.compile(r'("(?:access_token|refresh_token|client_secret|id_token|token)"\s*:\s*)"[^"]*"', re.IGNORECASE),
    re.compile(r'((?:access_token|refresh_token|client_secret)\s*=\s*)[^\s,;"\']+', re.IGNORECASE),
    re.compile(r'(Bearer\s+)[A-Za-z0-9._\-]+', re.IGNORECASE),
]


def redact_secrets(text: str) -> str:
    """Mask any OAuth token, Bearer token, or client secret in log messages."""
    if not text:
        return text
    result = text
    for pattern in _SECRET_PATTERNS:
        if '"' in pattern.pattern:
            result = pattern.sub(r'\1"[REDACTED]"', result)
        else:
            result = pattern.sub(r'\1[REDACTED]', result)
    return result


class TokenRedactionFilter(logging.Filter):
    """Logging filter that redacts sensitive OAuth/secret values before emission."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = redact_secrets(record.msg)
        if record.args:
            if isinstance(record.args, dict):
                record.args = {
                    k: redact_secrets(v) if isinstance(v, str) else v
                    for k, v in record.args.items()
                }
            elif isinstance(record.args, tuple):
                record.args = tuple(
                    redact_secrets(a) if isinstance(a, str) else a
                    for a in record.args
                )
        return True


def get_log_path(state_dir: Path | None = None) -> Path:
    """Return the path to the rotating backup log file."""
    if state_dir is None:
        xdg_state = os.environ.get("XDG_STATE_HOME")
        base = Path(xdg_state) if xdg_state else Path.home() / ".local" / "state"
        state_dir = base / "gdrive-backup"
    state_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(state_dir, 0o700)
    except OSError:
        pass
    return state_dir / "backup.log"


def configure_logging(
    state_dir: Path | None = None,
    level: int = logging.INFO,
    console: bool = True,
) -> logging.Logger:
    """Configure rotating file + optional stream logging with secret redaction."""
    logger = logging.getLogger("gdrive_backup")
    logger.setLevel(level)
    logger.propagate = False

    if logger.handlers:
        return logger

    redactor = TokenRedactionFilter()
    formatter = logging.Formatter(
        fmt="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    log_path = get_log_path(state_dir)
    if not log_path.exists():
        log_path.touch(mode=0o600, exist_ok=True)
    else:
        try:
            os.chmod(log_path, 0o600)
        except OSError:
            pass

    file_handler = RotatingFileHandler(
        log_path,
        maxBytes=2 * 1024 * 1024,
        backupCount=3,
        encoding="utf-8",
    )
    file_handler.setLevel(level)
    file_handler.setFormatter(formatter)
    file_handler.addFilter(redactor)
    logger.addHandler(file_handler)

    if console:
        stream_handler = logging.StreamHandler()
        stream_handler.setLevel(level)
        stream_handler.setFormatter(formatter)
        stream_handler.addFilter(redactor)
        logger.addHandler(stream_handler)

    return logger
