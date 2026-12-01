"""Command-line interface for ISIS Data Copier."""

from __future__ import annotations

import argparse
import logging
from pathlib import Path
import sys

from . import __version__
from .config import ConfigError, DEFAULT_CONFIG_PATH, load_config
from .service import ISISDataCopierService


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="isis-data-copier",
        description=(
            "Watch ISIS SANS lastrun.txt files for completed runs, copy and verify "
            "NeXus data locally, and enforce per-instrument storage limits."
        ),
    )
    parser.add_argument(
        "-c",
        "--config",
        type=Path,
        default=DEFAULT_CONFIG_PATH,
        help=f"Path to TOML configuration file (default: {DEFAULT_CONFIG_PATH})",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Run a single poll and quota check cycle, then exit.",
    )
    parser.add_argument(
        "--validate-config",
        action="store_true",
        help="Validate the configuration file and exit.",
    )
    parser.add_argument(
        "--log-level",
        choices=["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"],
        default=None,
        help="Override log level from configuration file.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    return parser


def configure_logging(level_name: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level_name.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S%z",
        stream=sys.stdout,
        force=True,
    )


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        config = load_config(args.config)
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2

    level = args.log_level or config.log_level
    configure_logging(level)

    if args.validate_config:
        enabled_names = [inst.name for inst in config.enabled_instruments]
        print(
            f"Configuration valid: {args.config} "
            f"(poll={config.poll_interval_seconds}s, "
            f"cleanup={config.cleanup_interval_seconds}s, "
            f"default_max_size_gb={config.default_max_size_gb}, "
            f"enabled_instruments={enabled_names})"
        )
        return 0

    service = ISISDataCopierService(config=config, config_path=args.config)
    service.install_signal_handlers()

    if args.once:
        service.run_once(check_quotas=True)
        return 0

    service.run_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
