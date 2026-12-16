# ISIS SANS Data Copier

A lightweight, zero-dependency Python 3.11+ `systemd` service for DGX Spark that watches ISIS SANS `lastrun.txt` files, copies and SHA-256 verifies completed `.nxs` datasets to local storage, and enforces per-instrument storage limits by deleting the oldest files first.

## Features

- **Configurable polling**: Checks each enabled instrument's `lastrun.txt` every `30s` by default (`poll_interval_seconds`).
- **Concurrent multi-instrument polling**: Polls enabled instruments in parallel using thread pools so delayed network files on one instrument never block other beamlines.
- **Multi-instrument SANS support**: Pre-configured for all 3 existing ISIS SANS instruments (`LARMOR`, `SANS2D`, `ZOOM`); enable any combination via `enabled = true`.
- **Missed-run catch-up**: Detects when `lastrun.txt` advances across multiple runs and sequentially copies all intermediate datasets up to configurable `max_catchup_runs` (or starting from `start_run_number`).
- **Flexible `lastrun.txt` parsing**: Handles plain run numbers (`00087654` or `87654`) as well as ISIS/IBEX multi-column formats (`LARMOR 00087654 0`) and maps them to `<INSTRUMENT>XXXXXXXX.nxs` (including lowercase support).
- **File existence & readiness checks**: Rechecks for missing `.nxs` files every `5s` for up to `5` attempts (`file_check_interval_seconds`, `file_check_attempts`), and verifies each file is non-empty and stable (no longer being written to) over `file_stability_seconds` before copying.
- **Atomic copy & SHA-256 verification**: Streams each file to a temporary `.part` file, fsyncs to disk, verifies file size and SHA-256 checksum against the source, preserves modification time, and atomically renames into place.
- **Optional NeXus / HDF5 integrity checks**: Validates HDF5 container structure and magic headers via `h5py` prior to marking datasets as complete (`verify_nexus_integrity = true`).
- **Safe storage quota enforcement**: Enforces per-instrument storage limits by deleting the oldest datasets first (`st_mtime`), while preserving non-dataset files (e.g. analysis scripts), respecting retention windows (`min_retention_hours`), and pruning orphaned `.part` files.
- **Archive collision protection**: Enforces validation preventing `local_dir` from overlapping with or residing inside `archive_dir` or system root directories.
- **`systemd` integration with dedicated service user**: Installed with unprivileged user `isis-copier`, unit installed at `/etc/systemd/system/isis-data-copier.service`, auto-starts at boot, auto-restarts on crash, and supports instant live config reload via `systemctl reload`.

## Installation on DGX Spark

```bash
sudo ./scripts/install.sh
```

The installer:
1. Installs the Python package to `/opt/isis-data-copier` and launcher to `/usr/local/bin/isis-data-copier`.
2. Copies the default configuration to `/etc/isis-data-copier/config.toml` (preserving any existing file unless `--force-config` is passed).
3. Installs `/etc/systemd/system/isis-data-copier.service`, enables it at boot, and starts it immediately.

## Configuration

Edit `/etc/isis-data-copier/config.toml`:

```toml
[service]
poll_interval_seconds = 30
cleanup_interval_seconds = 300
default_max_size_gb = 500
state_file = "/var/lib/isis-data-copier/state.json"
log_level = "INFO"

[[instruments]]
name = "LARMOR"
enabled = true
lastrun_file = "/ISISData/LARMOR/Instrument/logs/lastrun.txt"
archive_dir = "/ISISData/LARMOR/Instrument/data/cycle_26_4"
local_dir = "/LocalData/LARMOR"
max_size_gb = 500
```

To watch all 3 SANS instruments, set `enabled = true` on `LARMOR`, `SANS2D`, and `ZOOM` in `/etc/isis-data-copier/config.toml`, then validate and reload:

```bash
isis-data-copier --config /etc/isis-data-copier/config.toml --validate-config
sudo systemctl reload isis-data-copier.service
```

## Service Management

```bash
# Check status
systemctl status isis-data-copier.service

# Follow live logs
journalctl -u isis-data-copier.service -f

# Reload config without restarting
sudo systemctl reload isis-data-copier.service

# Restart service
sudo systemctl restart isis-data-copier.service

# Run a single manual poll cycle
isis-data-copier --config /etc/isis-data-copier/config.toml --once

# Uninstall (add --purge to also remove /etc/isis-data-copier and state)
sudo ./scripts/uninstall.sh
```

## Running Tests

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```
