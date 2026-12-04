"""Configuration loading, validation, and atomic persistence."""

from __future__ import annotations

import os
import re
import tempfile
import tomllib
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DEFAULT_EXCLUDES = [
    "*.tmp",
    "*.temp",
    "*.part",
    "*.partial",
    "*.crdownload",
    "*.download",
    "*.swp",
    "*.swo",
    "*~",
    ".~lock.*",
    ".goutputstream-*",
]

_REMOTE_DEST_RE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9_.-]*):(.*)$")
_TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d):([0-5]\d)$")
_DAYS_RE = re.compile(r"^[A-Za-z,.*\-]+$")
_BWLIMIT_RE = re.compile(r"^(\d+(?:\.\d+)?[BkMGTP]?)?$")


class ConfigError(ValueError):
    """Raised when configuration values fail validation."""


@dataclass
class BackupConfig:
    local_folder: str = "~/Documents/ML-Projects"
    destination: str = "gdrive:Omarchy-Backups/ML-Projects"
    checksum: bool = True
    transfers: int = 2
    checkers: int = 4
    timeout_seconds: int = 60
    connect_timeout_seconds: int = 15
    run_timeout_seconds: int = 3600
    max_retries: int = 3
    retry_base_delay_seconds: int = 5
    bwlimit: str = ""
    exclude_patterns: list[str] = field(default_factory=lambda: list(DEFAULT_EXCLUDES))

    @property
    def resolved_local_folder(self) -> Path:
        return validate_local_folder_syntax(self.local_folder)

    @property
    def remote_name(self) -> str:
        remote, _ = parse_destination(self.destination)
        return remote

    @property
    def remote_path(self) -> str:
        _, path = parse_destination(self.destination)
        return path


@dataclass
class BatteryConfig:
    threshold: int = 30
    allow_on_ac: bool = True


@dataclass
class ScheduleConfig:
    enabled: bool = False
    days: str = "Mon..Fri"
    time: str = "07:00:00"
    timezone: str = "Asia/Kolkata"
    persistent: bool = True

    @property
    def on_calendar(self) -> str:
        return f"{self.days} *-*-* {self.time} {self.timezone}"


@dataclass
class NotificationConfig:
    enabled: bool = True
    notify_on_start: bool = True
    notify_on_success: bool = True
    notify_on_skip: bool = True
    notify_on_failure: bool = True


@dataclass
class AppConfig:
    backup: BackupConfig = field(default_factory=BackupConfig)
    battery: BatteryConfig = field(default_factory=BatteryConfig)
    schedule: ScheduleConfig = field(default_factory=ScheduleConfig)
    notifications: NotificationConfig = field(default_factory=NotificationConfig)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def get_config_dir() -> Path:
    xdg_config = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg_config) if xdg_config else Path.home() / ".config"
    return base / "gdrive-backup"


def get_config_path(config_path: Path | None = None) -> Path:
    if config_path is not None:
        return Path(config_path)
    env_path = os.environ.get("GDRIVE_BACKUP_CONFIG")
    if env_path:
        return Path(env_path)
    return get_config_dir() / "settings.toml"


def get_default_template_path() -> Path:
    return Path(__file__).resolve().parent.parent / "config" / "settings.toml"


def validate_local_folder_syntax(raw_path: str) -> Path:
    """Validate local folder syntax safely without executing shell expansions."""
    if not isinstance(raw_path, str):
        raise ConfigError("Local folder must be a string.")
    cleaned = raw_path.strip()
    if not cleaned:
        raise ConfigError("Local folder path cannot be empty.")
    if "\x00" in cleaned or "\n" in cleaned or "\r" in cleaned:
        raise ConfigError("Local folder path contains invalid control characters.")
    if cleaned.startswith("-"):
        raise ConfigError("Local folder path cannot start with '-'.")
    if "$" in cleaned or "`" in cleaned:
        raise ConfigError("Shell variable or command substitution is not allowed in local_folder.")
    expanded = Path(os.path.expanduser(cleaned)).resolve(strict=False)
    if not expanded.is_absolute():
        raise ConfigError(f"Local folder must resolve to an absolute path: {cleaned}")
    if expanded == Path("/"):
        raise ConfigError("Refusing to use filesystem root '/' as backup folder.")
    return expanded


def validate_local_folder_exists(raw_path: str) -> Path:
    """Validate local folder syntax and verify it exists as a readable directory."""
    resolved = validate_local_folder_syntax(raw_path)
    if not resolved.exists():
        raise ConfigError(f"Local backup folder does not exist: {resolved}")
    if not resolved.is_dir():
        raise ConfigError(f"Local backup path is not a directory: {resolved}")
    if not os.access(resolved, os.R_OK | os.X_OK):
        raise ConfigError(f"Local backup folder is not readable: {resolved}")
    return resolved


def parse_destination(destination: str) -> tuple[str, str]:
    """Validate and split '<remote>:<path>' Google Drive destination."""
    if not isinstance(destination, str):
        raise ConfigError("Google Drive destination must be a string.")
    cleaned = destination.strip()
    if not cleaned:
        raise ConfigError("Google Drive destination cannot be empty.")
    if "\x00" in cleaned or "\n" in cleaned or "\r" in cleaned:
        raise ConfigError("Destination contains invalid control characters.")
    if cleaned.startswith("-"):
        raise ConfigError("Destination cannot start with '-'.")
    match = _REMOTE_DEST_RE.match(cleaned)
    if not match:
        raise ConfigError(
            "Destination must use '<remote>:<folder>' format, e.g. 'gdrive:Omarchy-Backups/ML-Projects'."
        )
    remote, remote_path = match.group(1), match.group(2).strip("/")
    if not remote_path:
        raise ConfigError("Destination folder on Google Drive cannot be empty (avoid writing to Drive root).")
    if ".." in Path(remote_path).parts:
        raise ConfigError("Destination path cannot contain '..' traversal segments.")
    return remote, remote_path


def validate_config(cfg: AppConfig) -> AppConfig:
    """Validate all configuration fields and normalize values."""
    validate_local_folder_syntax(cfg.backup.local_folder)
    remote, remote_path = parse_destination(cfg.backup.destination)
    cfg.backup.destination = f"{remote}:{remote_path}"

    if not isinstance(cfg.backup.checksum, bool):
        raise ConfigError("backup.checksum must be a boolean.")
    if not (1 <= int(cfg.backup.transfers) <= 8):
        raise ConfigError("backup.transfers must be between 1 and 8 for conservative resource usage.")
    if not (1 <= int(cfg.backup.checkers) <= 16):
        raise ConfigError("backup.checkers must be between 1 and 16.")
    if not (5 <= int(cfg.backup.timeout_seconds) <= 600):
        raise ConfigError("backup.timeout_seconds must be between 5 and 600.")
    if not (5 <= int(cfg.backup.connect_timeout_seconds) <= 120):
        raise ConfigError("backup.connect_timeout_seconds must be between 5 and 120.")
    if not (10 <= int(cfg.backup.run_timeout_seconds) <= 86400):
        raise ConfigError("backup.run_timeout_seconds must be between 10 and 86400.")
    if not (0 <= int(cfg.backup.max_retries) <= 10):
        raise ConfigError("backup.max_retries must be between 0 and 10.")
    if not (1 <= int(cfg.backup.retry_base_delay_seconds) <= 300):
        raise ConfigError("backup.retry_base_delay_seconds must be between 1 and 300.")
    if not _BWLIMIT_RE.match(cfg.backup.bwlimit.strip()):
        raise ConfigError("backup.bwlimit must be empty or a valid rclone rate like '5M' or '500K'.")
    cfg.backup.bwlimit = cfg.backup.bwlimit.strip()

    cleaned_excludes: list[str] = []
    for pat in cfg.backup.exclude_patterns:
        if not isinstance(pat, str) or not pat.strip():
            continue
        if "\n" in pat or "\r" in pat or "\x00" in pat:
            raise ConfigError("Exclude pattern contains invalid control characters.")
        cleaned_excludes.append(pat.strip())
    cfg.backup.exclude_patterns = cleaned_excludes

    if not (1 <= int(cfg.battery.threshold) <= 100):
        raise ConfigError("battery.threshold must be between 1 and 100.")
    cfg.battery.threshold = int(cfg.battery.threshold)

    days = cfg.schedule.days.strip()
    if not days or not _DAYS_RE.match(days):
        raise ConfigError("schedule.days must be a valid systemd weekday spec such as 'Mon..Fri'.")
    cfg.schedule.days = days

    time_str = cfg.schedule.time.strip()
    if len(time_str) == 5 and re.match(r"^\d{2}:\d{2}$", time_str):
        time_str = f"{time_str}:00"
    if not _TIME_RE.match(time_str):
        raise ConfigError("schedule.time must be in HH:MM or HH:MM:SS 24-hour format.")
    cfg.schedule.time = time_str

    tz_name = cfg.schedule.timezone.strip()
    try:
        ZoneInfo(tz_name)
    except ZoneInfoNotFoundError as exc:
        raise ConfigError(f"Invalid timezone: {tz_name}") from exc
    cfg.schedule.timezone = tz_name

    return cfg


def load_config(config_path: Path | None = None) -> AppConfig:
    """Load configuration from TOML, falling back to template defaults if missing."""
    path = get_config_path(config_path)
    if not path.exists():
        template = get_default_template_path()
        if template.exists():
            path = template
        else:
            return validate_config(AppConfig())

    with path.open("rb") as handle:
        raw = tomllib.load(handle)

    b = raw.get("backup", {})
    bat = raw.get("battery", {})
    sched = raw.get("schedule", {})
    notif = raw.get("notifications", {})

    cfg = AppConfig(
        backup=BackupConfig(
            local_folder=str(b.get("local_folder", BackupConfig.local_folder)),
            destination=str(b.get("destination", BackupConfig.destination)),
            checksum=bool(b.get("checksum", BackupConfig.checksum)),
            transfers=int(b.get("transfers", BackupConfig.transfers)),
            checkers=int(b.get("checkers", BackupConfig.checkers)),
            timeout_seconds=int(b.get("timeout_seconds", BackupConfig.timeout_seconds)),
            connect_timeout_seconds=int(b.get("connect_timeout_seconds", BackupConfig.connect_timeout_seconds)),
            run_timeout_seconds=int(b.get("run_timeout_seconds", BackupConfig.run_timeout_seconds)),
            max_retries=int(b.get("max_retries", BackupConfig.max_retries)),
            retry_base_delay_seconds=int(b.get("retry_base_delay_seconds", BackupConfig.retry_base_delay_seconds)),
            bwlimit=str(b.get("bwlimit", BackupConfig.bwlimit)),
            exclude_patterns=list(b.get("exclude_patterns", DEFAULT_EXCLUDES)),
        ),
        battery=BatteryConfig(
            threshold=int(bat.get("threshold", BatteryConfig.threshold)),
            allow_on_ac=bool(bat.get("allow_on_ac", BatteryConfig.allow_on_ac)),
        ),
        schedule=ScheduleConfig(
            enabled=bool(sched.get("enabled", ScheduleConfig.enabled)),
            days=str(sched.get("days", ScheduleConfig.days)),
            time=str(sched.get("time", ScheduleConfig.time)),
            timezone=str(sched.get("timezone", ScheduleConfig.timezone)),
            persistent=bool(sched.get("persistent", ScheduleConfig.persistent)),
        ),
        notifications=NotificationConfig(
            enabled=bool(notif.get("enabled", NotificationConfig.enabled)),
            notify_on_start=bool(notif.get("notify_on_start", NotificationConfig.notify_on_start)),
            notify_on_success=bool(notif.get("notify_on_success", NotificationConfig.notify_on_success)),
            notify_on_skip=bool(notif.get("notify_on_skip", NotificationConfig.notify_on_skip)),
            notify_on_failure=bool(notif.get("notify_on_failure", NotificationConfig.notify_on_failure)),
        ),
    )
    return validate_config(cfg)


def _toml_str(value: str) -> str:
    escaped = (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
        .replace("\r", "\\r")
        .replace("\t", "\\t")
    )
    return f'"{escaped}"'


def _toml_bool(value: bool) -> str:
    return "true" if value else "false"


def serialize_toml(cfg: AppConfig) -> str:
    """Serialize validated AppConfig cleanly into TOML without extra dependencies."""
    excludes = ",\n".join(f"  {_toml_str(p)}" for p in cfg.backup.exclude_patterns)
    lines = [
        "# Google Drive Backup configuration for Omarchy Linux",
        "",
        "[backup]",
        f"local_folder = {_toml_str(cfg.backup.local_folder)}",
        f"destination = {_toml_str(cfg.backup.destination)}",
        f"checksum = {_toml_bool(cfg.backup.checksum)}",
        f"transfers = {cfg.backup.transfers}",
        f"checkers = {cfg.backup.checkers}",
        f"timeout_seconds = {cfg.backup.timeout_seconds}",
        f"connect_timeout_seconds = {cfg.backup.connect_timeout_seconds}",
        f"run_timeout_seconds = {cfg.backup.run_timeout_seconds}",
        f"max_retries = {cfg.backup.max_retries}",
        f"retry_base_delay_seconds = {cfg.backup.retry_base_delay_seconds}",
        f"bwlimit = {_toml_str(cfg.backup.bwlimit)}",
        "exclude_patterns = [",
        excludes,
        "]",
        "",
        "[battery]",
        f"threshold = {cfg.battery.threshold}",
        f"allow_on_ac = {_toml_bool(cfg.battery.allow_on_ac)}",
        "",
        "[schedule]",
        f"enabled = {_toml_bool(cfg.schedule.enabled)}",
        f"days = {_toml_str(cfg.schedule.days)}",
        f"time = {_toml_str(cfg.schedule.time)}",
        f"timezone = {_toml_str(cfg.schedule.timezone)}",
        f"persistent = {_toml_bool(cfg.schedule.persistent)}",
        "",
        "[notifications]",
        f"enabled = {_toml_bool(cfg.notifications.enabled)}",
        f"notify_on_start = {_toml_bool(cfg.notifications.notify_on_start)}",
        f"notify_on_success = {_toml_bool(cfg.notifications.notify_on_success)}",
        f"notify_on_skip = {_toml_bool(cfg.notifications.notify_on_skip)}",
        f"notify_on_failure = {_toml_bool(cfg.notifications.notify_on_failure)}",
        "",
    ]
    return "\n".join(lines)


def save_config(cfg: AppConfig, config_path: Path | None = None) -> Path:
    """Validate and atomically save configuration with 0600 permissions."""
    validate_config(cfg)
    path = get_config_path(config_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass

    content = serialize_toml(cfg)
    fd, tmp_name = tempfile.mkstemp(prefix=".settings-", suffix=".tmp", dir=str(path.parent))
    try:
        os.chmod(tmp_name, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return path
