"""Configuration loading and validation for ISIS Data Copier."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import tomllib
from typing import Any

BYTES_PER_GB = 1024 ** 3
DEFAULT_CONFIG_PATH = Path("/etc/isis-data-copier/config.toml")
DEFAULT_STATE_PATH = Path("/var/lib/isis-data-copier/state.json")


class ConfigError(ValueError):
    """Raised when the configuration file is missing or invalid."""


@dataclass(frozen=True)
class InstrumentConfig:
    """Configuration for a single ISIS instrument watcher."""

    name: str
    lastrun_file: Path
    archive_dir: Path
    local_dir: Path
    enabled: bool = True
    max_size_gb: float = 500.0
    run_number_digits: int = 8
    file_extension: str = ".nxs"
    filename_prefix: str | None = None
    max_catchup_runs: int = 50
    start_run_number: int | None = None
    verify_nexus_integrity: bool = False
    min_retention_hours: float = 0.0

    @property
    def effective_prefix(self) -> str:
        return self.filename_prefix if self.filename_prefix else self.name

    @property
    def max_size_bytes(self) -> int:
        return int(self.max_size_gb * BYTES_PER_GB)

    @property
    def min_retention_seconds(self) -> float:
        return self.min_retention_hours * 3600.0


@dataclass(frozen=True)
class AppConfig:
    """Top-level service configuration."""

    poll_interval_seconds: float = 30.0
    cleanup_interval_seconds: float = 300.0
    default_max_size_gb: float = 500.0
    default_max_catchup_runs: int = 50
    default_verify_nexus_integrity: bool = False
    default_min_retention_hours: float = 0.0
    state_file: Path = DEFAULT_STATE_PATH
    log_level: str = "INFO"
    copy_on_startup: bool = False
    file_check_attempts: int = 5
    file_check_interval_seconds: float = 5.0
    file_stability_seconds: float = 2.0
    copy_retries: int = 3
    copy_retry_delay_seconds: float = 5.0
    chunk_size_bytes: int = 4 * 1024 * 1024
    instruments: tuple[InstrumentConfig, ...] = field(default_factory=tuple)

    @property
    def enabled_instruments(self) -> tuple[InstrumentConfig, ...]:
        return tuple(inst for inst in self.instruments if inst.enabled)


def _require_positive_number(value: Any, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        raise ConfigError(f"'{field_name}' must be a positive number, got {value!r}")
    return float(value)


def _require_non_negative_number(value: Any, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        raise ConfigError(f"'{field_name}' must be a non-negative number, got {value!r}")
    return float(value)


def _require_non_negative_int(value: Any, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ConfigError(f"'{field_name}' must be a non-negative integer, got {value!r}")
    return value


def _require_positive_int(value: Any, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ConfigError(f"'{field_name}' must be a positive integer, got {value!r}")
    return value


def _require_non_empty_str(value: Any, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"'{field_name}' must be a non-empty string, got {value!r}")
    return value.strip()


def load_config(config_path: Path | str) -> AppConfig:
    """Load and validate an AppConfig from a TOML file."""
    path = Path(config_path)
    if not path.is_file():
        raise ConfigError(f"Configuration file not found: {path}")

    try:
        with path.open("rb") as fh:
            raw = tomllib.load(fh)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"Invalid TOML in {path}: {exc}") from exc
    except OSError as exc:
        raise ConfigError(f"Could not read configuration file {path}: {exc}") from exc

    service_raw = raw.get("service", {})
    if not isinstance(service_raw, dict):
        raise ConfigError("[service] section must be a table")

    poll_interval = _require_positive_number(
        service_raw.get("poll_interval_seconds", 30.0),
        "service.poll_interval_seconds",
    )
    cleanup_interval = _require_positive_number(
        service_raw.get("cleanup_interval_seconds", 300.0),
        "service.cleanup_interval_seconds",
    )
    default_max_size_gb = _require_positive_number(
        service_raw.get("default_max_size_gb", 500.0),
        "service.default_max_size_gb",
    )
    default_max_catchup_runs = _require_positive_int(
        service_raw.get("max_catchup_runs", 50),
        "service.max_catchup_runs",
    )
    default_verify_nexus = service_raw.get("verify_nexus_integrity", False)
    if not isinstance(default_verify_nexus, bool):
        raise ConfigError("service.verify_nexus_integrity must be a boolean")
    default_min_retention_hours = _require_non_negative_number(
        service_raw.get("min_retention_hours", 0.0),
        "service.min_retention_hours",
    )
    state_file = Path(
        _require_non_empty_str(
            service_raw.get("state_file", str(DEFAULT_STATE_PATH)),
            "service.state_file",
        )
    )
    log_level = _require_non_empty_str(
        service_raw.get("log_level", "INFO"),
        "service.log_level",
    ).upper()
    if log_level not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
        raise ConfigError(f"Invalid service.log_level: {log_level!r}")

    copy_on_startup = service_raw.get("copy_on_startup", False)
    if not isinstance(copy_on_startup, bool):
        raise ConfigError("service.copy_on_startup must be a boolean")

    file_check_attempts = _require_positive_int(
        service_raw.get("file_check_attempts", 5),
        "service.file_check_attempts",
    )
    file_check_interval = _require_positive_number(
        service_raw.get("file_check_interval_seconds", 5.0),
        "service.file_check_interval_seconds",
    )
    file_stability_seconds = _require_positive_number(
        service_raw.get("file_stability_seconds", 2.0),
        "service.file_stability_seconds",
    )

    copy_retries = _require_non_negative_int(
        service_raw.get("copy_retries", 3),
        "service.copy_retries",
    )
    copy_retry_delay = _require_positive_number(
        service_raw.get("copy_retry_delay_seconds", 5.0),
        "service.copy_retry_delay_seconds",
    )
    chunk_size_bytes = _require_positive_int(
        service_raw.get("chunk_size_bytes", 4 * 1024 * 1024),
        "service.chunk_size_bytes",
    )

    instruments_raw = raw.get("instruments")
    if not isinstance(instruments_raw, list) or not instruments_raw:
        raise ConfigError("At least one [[instruments]] entry must be configured")

    instruments: list[InstrumentConfig] = []
    seen_names: set[str] = set()

    for idx, entry in enumerate(instruments_raw):
        prefix = f"instruments[{idx}]"
        if not isinstance(entry, dict):
            raise ConfigError(f"{prefix} must be a table")

        name = _require_non_empty_str(entry.get("name"), f"{prefix}.name")
        lower_name = name.lower()
        if lower_name in seen_names:
            raise ConfigError(f"Duplicate instrument name: {name!r}")
        seen_names.add(lower_name)

        enabled = entry.get("enabled", True)
        if not isinstance(enabled, bool):
            raise ConfigError(f"{prefix}.enabled must be a boolean")

        lastrun_file = Path(
            _require_non_empty_str(entry.get("lastrun_file"), f"{prefix}.lastrun_file")
        )
        archive_dir = Path(
            _require_non_empty_str(entry.get("archive_dir"), f"{prefix}.archive_dir")
        )
        local_dir = Path(
            _require_non_empty_str(entry.get("local_dir"), f"{prefix}.local_dir")
        )

        resolved_local = local_dir.resolve()
        resolved_archive = archive_dir.resolve()
        if resolved_local == resolved_archive or resolved_local.is_relative_to(resolved_archive):
            raise ConfigError(
                f"{prefix}.local_dir ({local_dir}) cannot be identical to or inside archive_dir ({archive_dir})"
            )
        if resolved_archive.is_relative_to(resolved_local):
            raise ConfigError(
                f"{prefix}.archive_dir ({archive_dir}) cannot be inside local_dir ({local_dir})"
            )

        system_roots = {Path("/").resolve()}
        for root_name in ("etc", "var", "home", "root", "usr", "bin"):
            p = Path(f"/{root_name}")
            if p.exists():
                system_roots.add(p.resolve())
        if resolved_local in system_roots:
            raise ConfigError(
                f"{prefix}.local_dir ({local_dir}) cannot be a critical system root directory"
            )

        max_size_gb = _require_positive_number(
            entry.get("max_size_gb", default_max_size_gb),
            f"{prefix}.max_size_gb",
        )
        run_number_digits = _require_positive_int(
            entry.get("run_number_digits", 8),
            f"{prefix}.run_number_digits",
        )
        file_extension = _require_non_empty_str(
            entry.get("file_extension", ".nxs"),
            f"{prefix}.file_extension",
        )
        if not file_extension.startswith("."):
            file_extension = f".{file_extension}"

        filename_prefix_raw = entry.get("filename_prefix")
        filename_prefix = (
            _require_non_empty_str(filename_prefix_raw, f"{prefix}.filename_prefix")
            if filename_prefix_raw is not None
            else None
        )

        max_catchup_runs = _require_positive_int(
            entry.get("max_catchup_runs", default_max_catchup_runs),
            f"{prefix}.max_catchup_runs",
        )
        start_run_number_raw = entry.get("start_run_number")
        start_run_number = (
            _require_positive_int(start_run_number_raw, f"{prefix}.start_run_number")
            if start_run_number_raw is not None
            else None
        )

        verify_nexus = entry.get("verify_nexus_integrity", default_verify_nexus)
        if not isinstance(verify_nexus, bool):
            raise ConfigError(f"{prefix}.verify_nexus_integrity must be a boolean")

        min_retention_hours = _require_non_negative_number(
            entry.get("min_retention_hours", default_min_retention_hours),
            f"{prefix}.min_retention_hours",
        )

        instruments.append(
            InstrumentConfig(
                name=name,
                enabled=enabled,
                lastrun_file=lastrun_file,
                archive_dir=archive_dir,
                local_dir=local_dir,
                max_size_gb=max_size_gb,
                run_number_digits=run_number_digits,
                file_extension=file_extension,
                filename_prefix=filename_prefix,
                max_catchup_runs=max_catchup_runs,
                start_run_number=start_run_number,
                verify_nexus_integrity=verify_nexus,
                min_retention_hours=min_retention_hours,
            )
        )

    return AppConfig(
        poll_interval_seconds=poll_interval,
        cleanup_interval_seconds=cleanup_interval,
        default_max_size_gb=default_max_size_gb,
        default_max_catchup_runs=default_max_catchup_runs,
        default_verify_nexus_integrity=default_verify_nexus,
        default_min_retention_hours=default_min_retention_hours,
        state_file=state_file,
        log_level=log_level,
        copy_on_startup=copy_on_startup,
        file_check_attempts=file_check_attempts,
        file_check_interval_seconds=file_check_interval,
        file_stability_seconds=file_stability_seconds,
        copy_retries=copy_retries,
        copy_retry_delay_seconds=copy_retry_delay,
        chunk_size_bytes=chunk_size_bytes,
        instruments=tuple(instruments),
    )
