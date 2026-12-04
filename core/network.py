"""Lightweight network connectivity check for Google Drive endpoints."""

from __future__ import annotations

import logging
import socket
from dataclasses import dataclass

logger = logging.getLogger("gdrive_backup.network")

DEFAULT_HOST = "www.googleapis.com"
DEFAULT_PORT = 443


@dataclass
class NetworkStatus:
    online: bool
    message: str


def check_connectivity(
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    timeout: float = 4.0,
) -> NetworkStatus:
    """Verify DNS resolution and TCP reachability to Google APIs."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return NetworkStatus(online=True, message=f"Connected ({host}:{port})")
    except OSError as exc:
        logger.debug("Network connectivity check failed (%s:%d): %s", host, port, exc)
        return NetworkStatus(online=False, message=f"Network unavailable: {exc}")
