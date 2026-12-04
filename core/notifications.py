"""Native Linux desktop notifications via notify-send."""

from __future__ import annotations

import logging
import shutil
import subprocess
from dataclasses import dataclass

from .config import NotificationConfig

logger = logging.getLogger("gdrive_backup.notifications")

APP_NAME = "Google Drive Backup"


@dataclass
class Notifier:
    config: NotificationConfig

    def send(
        self,
        title: str,
        body: str = "",
        urgency: str = "normal",
        category: str = "general",
        icon: str = "drive-harddisk",
        replace_tag: str | None = "gdrive-backup",
    ) -> bool:
        """Send a desktop notification safely without shell execution."""
        if not self.config.enabled:
            return False

        if category == "start" and not self.config.notify_on_start:
            return False
        if category == "success" and not self.config.notify_on_success:
            return False
        if category == "skip" and not self.config.notify_on_skip:
            return False
        if category == "failure" and not self.config.notify_on_failure:
            return False

        binary = shutil.which("notify-send")
        if not binary:
            logger.debug("notify-send not found; skipping notification: %s", title)
            return False

        cmd = [
            binary,
            "--app-name",
            APP_NAME,
            "--urgency",
            urgency,
            "--icon",
            icon,
        ]
        if replace_tag:
            cmd.extend(["-h", f"string:x-canonical-private-synchronous:{replace_tag}"])
        cmd.append(title)
        if body:
            cmd.append(body)

        try:
            subprocess.run(
                cmd,
                check=False,
                capture_output=True,
                text=True,
                timeout=3,
            )
            return True
        except (OSError, subprocess.TimeoutExpired) as exc:
            logger.debug("Failed to send notification: %s", exc)
            return False
