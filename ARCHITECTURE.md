# Architecture: ISIS SANS Data Copier

## 1. System Overview

The ISIS SANS Data Copier (`isis-data-copier`) is an automated, zero-external-dependency background data acquisition and ingestion service written for Python 3.11+. It is designed to run as a `systemd` service on high-performance compute nodes (specifically the DGX Spark system) at the ISIS Neutron and Muon Source (STFC Rutherford Appleton Laboratory).

Its primary mission is to continuously monitor raw experimental data output from ISIS Small-Angle Neutron Scattering (SANS) beamlines (`LARMOR`, `SANS2D`, and `ZOOM`), copy completed NeXus data files (`.nxs`) from network-mounted instrument archives (`/ISISData/<INST>/...`) to local high-speed storage (`/LocalData/<INST>`), cryptographically verify data integrity via SHA-256 digests, and enforce per-instrument disk quotas using an oldest-first deletion strategy.

```
+-----------------------------------------------------------------------------------+
| ISIS SANS Beamlines (LARMOR / SANS2D / ZOOM)                                      |
| Instrument Control Systems (IBEX / DAE / SECoP)                                   |
+-----------------------------------------------------------------------------------+
                                       |
                   Writes lastrun.txt  | Writes NeXus (.nxs) files
                                       v
+-----------------------------------------------------------------------------------+
| Network Archive Storage (/ISISData/<INST>/Instrument/...)                         |
|   logs/lastrun.txt                   data/cycle_XX_Y/<INST><RUN>.nxs              |
+-----------------------------------------------------------------------------------+
                                       |
                                       | Polled & Streamed (NFS/CIFS mount)
                                       v
+-----------------------------------------------------------------------------------+
| DGX Spark: ISIS Data Copier Service (isis-data-copier)                            |
|                                                                                   |
|  +--------------------+     +---------------------+     +----------------------+  |
|  | Config & CLI       |     | Polling Coordinator |     | State Store          |  |
|  | (config.py/cli.py) |---->| (service.py)        |<--->| (state.py)           |  |
|  +--------------------+     +---------------------+     | /var/lib/.../state.json |
|                                |              |         +----------------------+  |
|               Polls & Verifies |              | Post-copy cleanup                 |
|                                v              v                                   |
|                     +----------------+  +-------------------+                     |
|                     | Atomic Copier  |  | Quota Enforcer    |                     |
|                     | (copier.py)    |  | (quota.py)        |                     |
|                     +----------------+  +-------------------+                     |
+-----------------------------------------------------------------------------------+
                                |                          |
               Atomic stream &  |                          | Oldest-first
               SHA-256 verify   |                          | deletion
                                v                          v
+-----------------------------------------------------------------------------------+
| DGX Spark Local NVMe / Fast Storage (/LocalData/<INST>/)                          |
|   .<INST><RUN>.nxs.part.<PID>.<TS>  ==>  <INST><RUN>.nxs (Verified NeXus)         |
+-----------------------------------------------------------------------------------+
                                |
                                v
+-----------------------------------------------------------------------------------+
| Downstream Scientific Analysis (Mantid / SasView / GPU Data Reduction Pipelines)  |
+-----------------------------------------------------------------------------------+
```

---

## 2. Component Deconstruction & Responsibilities

The codebase is structured under `src/isis_data_copier/` into seven distinct modules:

```
src/isis_data_copier/
├── __init__.py       # Package metadata and version definition (__version__ = "1.0.0")
├── __main__.py       # Direct execution hook (`python3 -m isis_data_copier`)
├── cli.py            # Argument parsing, logging configuration, execution dispatch
├── config.py         # TOML parsing, schema definition, type conversion, validation
├── copier.py         # File search, readiness/stability checks, streaming, SHA-256 hashing
├── lastrun.py        # Run number parsing from lastrun.txt, filename generation
├── quota.py          # Local folder traversal, mtime ordering, quota enforcement
├── service.py        # Main execution loop, instrument polling orchestration, signals
└── state.py          # JSON-backed persistent run tracking with atomic write
```

### 2.1 CLI & Execution Dispatcher (`cli.py`, `__main__.py`)
- **Location:** `src/isis_data_copier/cli.py`, `src/isis_data_copier/__main__.py`
- **Responsibilities:**
  - Defines the CLI interface via `argparse.ArgumentParser`.
  - Supports flags:
    - `-c / --config <path>`: TOML configuration path (default: `/etc/isis-data-copier/config.toml`).
    - `--once`: Performs a single poll and quota cycle, then exits (exit code 0).
    - `--validate-config`: Parses and validates configuration, prints summary, exits (exit code 0).
    - `--log-level <LEVEL>`: Overrides log level from config (`DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL`).
    - `--version`: Displays version string.
  - Configures unified stdout logging with ISO-8601 timestamps (`%Y-%m-%dT%H:%M:%S%z`).
  - Instantiates `ISISDataCopierService` and manages runtime termination signals.

### 2.2 Configuration Management (`config.py`)
- **Location:** `src/isis_data_copier/config.py`
- **Responsibilities:**
  - Parses TOML configuration using Python 3.11's built-in `tomllib`.
  - Defines immutable dataclasses:
    - `InstrumentConfig`: Holds configuration for a single instrument (`name`, `enabled`, `lastrun_file`, `archive_dir`, `local_dir`, `max_size_gb`, `run_number_digits`, `file_extension`, `filename_prefix`).
    - `AppConfig`: Holds global service settings and a tuple of `InstrumentConfig` instances.
  - Performs validation:
    - Requires positive numeric values for intervals (`poll_interval_seconds`, `cleanup_interval_seconds`, `default_max_size_gb`).
    - Enforces non-negative/positive integers for retry counts and buffer sizes.
    - Validates log level against permitted set.
    - Detects duplicate instrument names (case-insensitive).
    - Normalizes file extensions with leading periods.
  - Computes byte conversion properties (`BYTES_PER_GB = 1024 ** 3`).

### 2.3 Lastrun Parser & Candidate Generator (`lastrun.py`)
- **Location:** `src/isis_data_copier/lastrun.py`
- **Responsibilities:**
  - Extracts run numbers from ISIS `lastrun.txt` files across multiple historical formats:
    - Format 1: Leading digits (e.g., `00087654` or `87654 0`).
    - Format 2: ISIS/IBEX multi-column format (e.g., `LARMOR 00087654 0`).
    - Format 3: Prefixed tokens (e.g., `LARMOR00087654`).
    - Fallback: Any purely numeric whitespace-separated token on the first non-empty line.
  - Generates candidate filenames via `candidate_filenames()`:
    1. Zero-padded to `digits` (default 8): `<PREFIX><RUN_INT:08d><EXT>`.
    2. Exact raw format: `<PREFIX><RUN_RAW><EXT>`.
    3. Unpadded integer: `<PREFIX><RUN_INT><EXT>`.
    De-duplicates candidates while preserving search priority.

### 2.4 File Acquisition, Stability & Verification (`copier.py`)
- **Location:** `src/isis_data_copier/copier.py`
- **Responsibilities:**
  - Discovers candidate files in `archive_dir` via `find_data_file()`.
  - Re-checks for delayed file creation via `wait_for_data_file()` with configurable retry attempts and sleep delays.
  - Performs two-point stability verification via `check_file_ready()`:
    - Verifies file exists and `st_size > 0`.
    - Sleeps `stability_seconds` (default 2.0s).
    - Verifies `st_size` has not changed, `st_mtime_ns` has not changed, and `st_ino` has not changed.
  - Executes atomic streaming copy and verification via `copy_and_verify()`:
    - Fast path: If destination file exists with identical size and SHA-256 digest, skips copying (`skipped=True`).
    - Write path: Streams source chunks (default 4 MiB) into a hidden temporary file `.<NAME>.part.<PID>.<MONOTONIC_NS>`, computing SHA-256 during copy.
    - Flushes buffer and executes `os.fsync(dst_fh.fileno())`.
    - Verifies source did not change during copy (`st_size`, `st_mtime_ns`, `st_ino`).
    - Re-reads temporary file from disk to calculate independent destination SHA-256 and size.
    - Verifies matching digests and byte counts.
    - Preserves source file timestamps via `os.utime()`.
    - Atomically renames temporary file to destination path via `os.replace()`.
    - Cleans up temporary file if any exception occurs during copy or verification.

### 2.5 Storage Quota Enforcement (`quota.py`)
- **Location:** `src/isis_data_copier/quota.py`
- **Responsibilities:**
  - Recursively scans `local_dir` via `os.walk` to sum total byte size.
  - Excludes active temporary files (`.part.`) and symlinks.
  - Sorts non-protected files in ascending order of modification time (`st_mtime`), breaking ties deterministically by file path.
  - Deletes files starting from the oldest until total folder size falls below `max_bytes`.
  - Protects newly copied files passed in `protected_files` from deletion during the immediate post-copy quota run.
  - Returns `QuotaResult` summarizing initial size, final size, and deleted file paths.

### 2.6 State Persistence (`state.py`)
- **Location:** `src/isis_data_copier/state.py`
- **Responsibilities:**
  - Manages JSON-backed persistent state tracking in `state.json`.
  - Maps instrument names to `InstrumentState` (`last_raw_content`, `last_run_number`, `last_copied_file`, `updated_at`).
  - Implements atomic writes via temporary file and `os.replace()`.
  - Tolerates missing or corrupt state files by falling back to a clean state.

### 2.7 Service Loop & Lifecycle (`service.py`)
- **Location:** `src/isis_data_copier/service.py`
- **Responsibilities:**
  - Orchestrates polling across all enabled instruments sequentially.
  - Establishes initial baseline on startup if `copy_on_startup = false`.
  - Retries failed copies up to `copy_retries + 1` times with `copy_retry_delay_seconds`.
  - Triggers quota cleanup immediately after each successful copy and periodically every `cleanup_interval_seconds`.
  - Installs signal handlers for `SIGTERM`, `SIGINT`, and `SIGHUP`.
  - Implements dynamic configuration reloading on `SIGHUP`.
  - Manages sleep intervals between cycles using `stop_event.wait(sleep_for)`.

---

## 3. Interfaces & Contracts

### 3.1 Configuration Interface (`config.toml`)
- Located at `/etc/isis-data-copier/config.toml` (repo template at `config/config.toml`).
- Schema consists of:
  - `[service]` table: Service-wide parameters (polling frequencies, retry counts, buffer sizes, log levels).
  - `[[instruments]]` array of tables: Per-instrument definitions (`name`, `enabled`, `lastrun_file`, `archive_dir`, `local_dir`, `max_size_gb`, `run_number_digits`, `file_extension`, `filename_prefix`).

### 3.2 Lastrun File Interface (`lastrun.txt`)
- Located on instrument share: `/ISISData/<INST>/Instrument/logs/lastrun.txt`.
- Plain text file written by beamline control systems upon run completion.
- Must contain at least one whitespace-delimited token containing ASCII digits.

### 3.3 Storage Layout & Filename Conventions
- **Archive directory:** `/ISISData/<INST>/Instrument/data/<CYCLE>/`.
- **Local directory:** `/LocalData/<INST>/`.
- **Primary naming convention:** `<INST><RUN_NUMBER_8_DIGITS>.nxs` (e.g. `LARMOR00087654.nxs`).
- **Temporary naming convention:** `.<NAME>.part.<PID>.<MONOTONIC_NS>`.

### 3.4 Persistent State Schema (`state.json`)
Located at `/var/lib/isis-data-copier/state.json`:
```json
{
  "LARMOR": {
    "last_copied_file": "/LocalData/LARMOR/LARMOR00087654.nxs",
    "last_raw_content": "LARMOR 00087654 0\n",
    "last_run_number": "00087654",
    "updated_at": "2026-12-01T12:00:00.000000+00:00"
  }
}
```

---

## 4. End-to-End Data & Execution Flows

### 4.1 Ingestion & Verification Sequence
```
lastrun.txt updated
        │
        ▼
[service] Read & parse lastrun.txt
        │
        ├─ First run & copy_on_startup=false? ──> Store baseline, exit poll
        │
        ├─ Same raw content & run number? ───────> Debug log, exit poll
        │
        ▼
[service] Generate candidate filenames
        │
        ▼
[copier] wait_for_data_file() (attempts 1..5)
        │
        ├─ File missing after max attempts ──────> Error log, skip cycle
        │
        ▼
[copier] check_file_ready()
        │
        ├─ Size == 0 or modified during 2.0s? ───> Retry loop (attempts 1..4)
        │
        ▼
[copier] copy_and_verify()
        │
        ├─ Already exists with matching SHA-256? ─> Skip copy, update state
        │
        ├─ Stream source -> .part file (chunked)
        ├─ Compute running SHA-256 on source bytes
        ├─ os.fsync(dst_fileno)
        ├─ Verify source unchanged during transfer
        ├─ Re-read .part file from disk, compute destination SHA-256
        ├─ SHA-256 and size match?
        │     ├─ No: unlink .part, raise CopyVerificationError
        │     └─ Yes: os.utime(.part), os.replace(.part -> dest)
        │
        ▼
[state] Atomically update state.json
        │
        ▼
[quota] enforce_instrument_quota(protected_files={dest})
```

### 4.2 Configuration Reload Flow (`SIGHUP`)
1. User or admin executes `systemctl reload isis-data-copier.service` (`ExecReload=/bin/kill -HUP $MAINPID`).
2. SIGHUP handler sets `_reload_requested` event.
3. At the beginning of the next poll cycle, `_maybe_reload_config()`:
   - Re-reads and re-validates TOML configuration file.
   - Adjusts root logger level.
   - Re-initializes state store if `state_file` path changed.
   - Replaces `self.config` reference.

---

## 5. Architectural Quality Assessment

### 5.1 Strengths
1. **Zero External Dependencies:** Built entirely on Python 3.11+ standard library (`tomllib`, `hashlib`, `pathlib`, `dataclasses`, `os`, `signal`). No virtualenv or package manager runtime required.
2. **Defensive Write Architecture:** Atomic staging via `.part` files and `os.replace` guarantees that downstream processes never encounter half-written files.
3. **Double Verification:** Independent re-reading of the written destination file from disk ensures that filesystem cache inconsistencies or controller write faults are detected.
4. **Metadata Preservation:** Preserves experimental timestamps (`st_mtime`, `st_atime`) matching the acquisition source.

### 5.2 Architectural Deficiencies & Vulnerabilities
1. **Single-Run Polling Defect:** The polling logic only queries the single run number extracted from `lastrun.txt`. If multiple runs complete between polls or during service downtime, intermediate runs are permanently skipped.
2. **Synchronous Blocking Execution:** Instruments are polled sequentially in a single thread. Network delays, retries, or slow transfers on one instrument block all subsequent instruments.
3. **Static Cycle Directory Coupling:** `archive_dir` is hardcoded to a specific cycle path (e.g. `cycle_26_4`). Roll-overs to new cycles require manual configuration updates.
4. **Lack of NeXus/HDF5 Scientific Validation:** The service relies exclusively on byte counts and SHA-256 matches. It does not verify that the resulting file is a structurally intact HDF5/NeXus container.
5. **Indiscriminate Quota Deletion:** `enforce_quota` deletes any non-hidden file in `local_dir`, risking the removal of logs, scripts, or non-data artifacts placed in the directory.
6. **No Shared Reader Locking:** Files in `local_dir` can be deleted while active reduction pipelines or scientists are reading them.
