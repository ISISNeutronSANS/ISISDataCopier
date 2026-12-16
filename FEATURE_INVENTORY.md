# Feature Inventory: ISIS SANS Data Copier

This document inventories all functional capabilities identified in the codebase, classified according to the criteria defined in `REHABILITATION.md`:
- **IMPLEMENTED**: Implementation evidence exists in the codebase.
- **PARTIAL**: Functionality is partially implemented or incomplete.
- **UNVERIFIED**: Correctness has not been demonstrated with automated tests.
- **DEFECTIVE**: A specific bug, limitation, or failure is supported by repository evidence.
- **UNCLEAR**: Intended behaviour or requirements cannot be conclusively established.

---

## 1. Feature Classification Matrix

| Feature ID | Feature Name | Classification | Primary Code Evidence | Test Evidence |
| :--- | :--- | :--- | :--- | :--- |
| **FEAT-01** | Multi-Instrument Polling Loop | `IMPLEMENTED`, `DEFECTIVE` | `service.py:270-316` | `test_isis_data_copier.py:317-414` |
| **FEAT-02** | Configuration Loading & Validation | `IMPLEMENTED` | `config.py:79-225` | `test_isis_data_copier.py:26-78` |
| **FEAT-03** | `lastrun.txt` Parsing | `IMPLEMENTED` | `lastrun.py:22-63` | `test_isis_data_copier.py:81-118` |
| **FEAT-04** | Candidate Filename Generation | `IMPLEMENTED`, `PARTIAL` | `lastrun.py:66-88` | `test_isis_data_copier.py:120-130` |
| **FEAT-05** | Delayed File Discovery & Polling | `IMPLEMENTED` | `copier.py:46-77` | `test_isis_data_copier.py:207-248` |
| **FEAT-06** | Active Write & Stability Detection | `IMPLEMENTED`, `PARTIAL` | `copier.py:80-128` | `test_isis_data_copier.py:182-205` |
| **FEAT-07** | Atomic Transfer via `.part` Files | `IMPLEMENTED` | `copier.py:164-213` | `test_isis_data_copier.py:133-179` |
| **FEAT-08** | SHA-256 Checksum Verification | `IMPLEMENTED` | `copier.py:131-143, 196-203` | `test_isis_data_copier.py:133-162` |
| **FEAT-09** | Skip Identical Files (Fast Path) | `IMPLEMENTED` | `copier.py:152-162` | `test_isis_data_copier.py:148-152` |
| **FEAT-10** | Timestamp Preservation (`os.utime`) | `IMPLEMENTED` | `copier.py:205` | `test_isis_data_copier.py:146` |
| **FEAT-11** | Storage Quota (Oldest-First Deletion) | `IMPLEMENTED`, `DEFECTIVE` | `quota.py:38-95` | `test_isis_data_copier.py:251-285` |
| **FEAT-12** | Protected File Exclusion from Quota | `IMPLEMENTED` | `quota.py:43, 81-82` | `test_isis_data_copier.py:270-285` |
| **FEAT-13** | Persistent State Tracking (`state.json`) | `IMPLEMENTED` | `state.py:24-87` | `test_isis_data_copier.py:317-414` |
| **FEAT-14** | CLI Options & Validation Subcommands | `IMPLEMENTED` | `cli.py:17-91` | `test_isis_data_copier.py:409-412` |
| **FEAT-15** | Hot Configuration Reload (`SIGHUP`) | `IMPLEMENTED`, `PARTIAL` | `service.py:42-65, 290-297` | **UNVERIFIED** (no tests) |
| **FEAT-16** | Graceful Shutdown (`SIGTERM`/`SIGINT`)| `IMPLEMENTED` | `service.py:39-40, 286-289` | **UNVERIFIED** (no tests) |
| **FEAT-17** | Systemd Daemon Integration & Scripts | `IMPLEMENTED`, `DEFECTIVE` | `systemd/...`, `scripts/...` | **UNVERIFIED** (no tests) |
| **FEAT-18** | Missed Runs Catch-Up | `DEFECTIVE`, `UNCLEAR` | *Missing from `service.py`* | None |
| **FEAT-19** | Dynamic Cycle Directory Resolution | `PARTIAL`, `UNCLEAR` | *Hardcoded in `config.py`* | None |
| **FEAT-20** | NeXus/HDF5 Scientific Integrity Check | `PARTIAL`, `UNVERIFIED` | *Absent from `copier.py`* | None |

---

## 2. Detailed Feature Analysis

### FEAT-01: Multi-Instrument Polling Loop
- **Status:** `IMPLEMENTED`, `DEFECTIVE`
- **Description:** Iterates through all instruments marked `enabled = true` in `config.toml`, reading `lastrun.txt` and triggering copy when run numbers increment.
- **Evidence:** `src/isis_data_copier/service.py:270-277, 305-316`.
- **Defects & Limitations:**
  - **Sequential blocking:** All enabled instruments are checked synchronously in a single thread. If instrument 1 encounters a missing file and retries for 25 seconds, instruments 2 and 3 are stalled.
  - **Single run tracking:** Only tracks and copies the single run number currently in `lastrun.txt`.

### FEAT-02: Configuration Loading & Validation
- **Status:** `IMPLEMENTED`
- **Description:** Loads TOML config using `tomllib`. Validates positive intervals, positive retry limits, log level choices, non-empty paths, and enforces uniqueness across instrument names.
- **Evidence:** `src/isis_data_copier/config.py:79-225`.
- **Test Coverage:** Covered by `test_load_default_repo_config`, `test_duplicate_instrument_names_rejected`, `test_invalid_poll_interval_rejected`, `test_invalid_file_check_attempts_rejected`.
- **Gaps:** Path validation does not reject paths containing illegal characters, nor does it verify that `local_dir` is outside `archive_dir`.

### FEAT-03: `lastrun.txt` Parsing
- **Status:** `IMPLEMENTED`
- **Description:** Robust parser extracting run numbers from empty lines, plain integers, ISIS/IBEX whitespace-delimited columns (`LARMOR 00087654 0`), and prefixed tokens (`LARMOR00087654`).
- **Evidence:** `src/isis_data_copier/lastrun.py:22-63`.
- **Test Coverage:** Thoroughly tested in `TestLastRunParsing` with multiple variants.
- **Gaps:** Assumes run number can be coerced to an integer by `candidate_filenames()`. If a non-numeric token slips through, `int()` raises `ValueError`.

### FEAT-04: Candidate Filename Generation
- **Status:** `IMPLEMENTED`, `PARTIAL`
- **Description:** Formats run numbers into filenames: 8-digit zero padded (e.g. `LARMOR00087654.nxs`), raw string unpadded, and integer unpadded. De-duplicates candidates.
- **Evidence:** `src/isis_data_copier/lastrun.py:66-88`.
- **Defects & Limitations:** Does not generate lower-case variants (e.g., `larmor00087654.nxs`). On case-sensitive Linux filesystems (ext4/xfs), if instrument software outputs lowercase filenames, discovery fails.

### FEAT-05: Delayed File Discovery & Polling
- **Status:** `IMPLEMENTED`
- **Description:** When `lastrun.txt` updates before the `.nxs` file appears on the archive disk, polls up to `file_check_attempts` times (default 5) with `file_check_interval_seconds` (default 5.0s).
- **Evidence:** `src/isis_data_copier/copier.py:46-77`.
- **Test Coverage:** Covered by `test_wait_for_data_file_rechecks_5_times_every_5s` and `test_wait_for_data_file_succeeds_when_file_appears_on_retry`.

### FEAT-06: Active Write & Stability Detection
- **Status:** `IMPLEMENTED`, `PARTIAL`
- **Description:** Two-point stat sampling over `file_stability_seconds` (default 2.0s). Checks `st_size > 0`, equality of `st_size`, `st_mtime_ns`, and `st_ino`.
- **Evidence:** `src/isis_data_copier/copier.py:80-128`.
- **Defects & Limitations:**
  - 2.0s stability window may be too short if network buffering or DAE flush latency exceeds 2.0s.
  - Zero-size check is in `check_file_ready()`, but `wait_for_data_file()` returns as soon as an empty file is created. The copy retry loop must then handle the empty file rather than the initial wait loop.

### FEAT-07: Atomic Transfer via Temporary `.part` Files
- **Status:** `IMPLEMENTED`
- **Description:** Streams data into `.<name>.part.<pid>.<monotonic_ns>`, invokes `os.fsync`, and atomically moves into place with `os.replace`.
- **Evidence:** `src/isis_data_copier/copier.py:164-213`.
- **Test Coverage:** Covered by `test_copy_and_verify_success_and_skip`.
- **Gaps:** Orphaned `.part` files resulting from `SIGKILL` or unhandled power failure are never garbage-collected.

### FEAT-08: SHA-256 Checksum Verification
- **Status:** `IMPLEMENTED`
- **Description:** Computes source SHA-256 during copy, then opens the written temporary destination file and independently hashes all bytes from disk. Verifies exact digest equality.
- **Evidence:** `src/isis_data_copier/copier.py:131-143, 196-203`.
- **Test Coverage:** Covered by `test_verification_failure_cleans_up_temp_file`.

### FEAT-09: Fast Path Skip of Existing Files
- **Status:** `IMPLEMENTED`
- **Description:** If destination file already exists and matches source file size, calculates SHA-256 on both. If identical, skips re-copying and returns `skipped=True`.
- **Evidence:** `src/isis_data_copier/copier.py:152-162`.
- **Test Coverage:** Covered by `test_copy_and_verify_success_and_skip`.

### FEAT-10: Timestamp Preservation
- **Status:** `IMPLEMENTED`
- **Description:** Calls `os.utime(tmp_path, (src_stat_after.st_atime, src_stat_after.st_mtime))` before rename, preserving exact source modification and access timestamps.
- **Evidence:** `src/isis_data_copier/copier.py:205`.

### FEAT-11: Storage Quota (Oldest-First Deletion)
- **Status:** `IMPLEMENTED`, `DEFECTIVE`
- **Description:** Recursively walks `local_dir`, sums total byte size, and deletes oldest files by `st_mtime` ascending until total size <= `max_bytes`.
- **Evidence:** `src/isis_data_copier/quota.py:38-95`.
- **Test Coverage:** Covered by `test_deletes_oldest_files_first`.
- **Defects & Limitations:**
  - Deletes **any** regular file in `local_dir` (e.g. user scripts, analysis outputs, README files) regardless of file extension.
  - Leaves empty subdirectories intact.
  - Deletes files even if they are currently open by active readers (e.g., Mantid reduction jobs).
  - Does not prevent deletion if `local_dir` is accidentally set to the archive directory or root.

### FEAT-12: Protected File Exclusion from Quota
- **Status:** `IMPLEMENTED`
- **Description:** Allows passing `protected_files` set (resolving absolute paths) to ensure the file that was just copied is never immediately deleted by its own post-copy quota enforcement pass.
- **Evidence:** `src/isis_data_copier/quota.py:43, 81-82`.
- **Test Coverage:** Covered by `test_protects_newly_copied_file`.

### FEAT-13: Persistent State Tracking (`state.json`)
- **Status:** `IMPLEMENTED`
- **Description:** Records `last_raw_content`, `last_run_number`, `last_copied_file`, and ISO UTC `updated_at` per instrument. Persisted via atomic temporary file rename.
- **Evidence:** `src/isis_data_copier/state.py:24-87`.
- **Test Coverage:** Covered in integration test `test_multi_instrument_watch_copy_and_quota`.

### FEAT-14: CLI Options & Subcommands
- **Status:** `IMPLEMENTED`
- **Description:** Supports `--config`, `--once`, `--validate-config`, `--log-level`, and `--version`.
- **Evidence:** `src/isis_data_copier/cli.py:17-91`.
- **Test Coverage:** `--validate-config` tested in `test_multi_instrument_watch_copy_and_quota`. `--once` and `--log-level` are unverified in test suite.

### FEAT-15: Hot Configuration Reload (`SIGHUP`)
- **Status:** `IMPLEMENTED`, `PARTIAL`
- **Description:** Signal handler schedules reload; `_maybe_reload_config()` re-reads TOML and updates config and state store.
- **Evidence:** `src/isis_data_copier/service.py:42-65, 290-297`.
- **Defects & Limitations:**
  - `request_reload()` does not interrupt `stop_event.wait(sleep_for)`. If the service is midway through a 30-second poll sleep, the reload will not execute until the sleep finishes.
  - No automated tests verify reload behaviour.

### FEAT-16: Graceful Shutdown (`SIGTERM`/`SIGINT`)
- **Status:** `IMPLEMENTED`
- **Description:** Signals set `stop_event`, breaking out of wait loops and terminating `run_forever()`.
- **Evidence:** `src/isis_data_copier/service.py:39-40, 286-289`.
- **Gaps:** No tests verify clean termination during in-progress file copying.

### FEAT-17: Systemd Daemon Integration & Scripts
- **Status:** `IMPLEMENTED`, `DEFECTIVE`
- **Description:** Provides unit file `isis-data-copier.service` and helper scripts `install.sh` and `uninstall.sh`.
- **Evidence:** `systemd/isis-data-copier.service`, `scripts/install.sh`, `scripts/uninstall.sh`.
- **Defects & Limitations:**
  - Runs as `root` by default; non-root user is commented out.
  - `install.sh` does not use standard Python build/wheel tooling (`pip`), manually copying files to `/opt/isis-data-copier/src`.
  - Untested in continuous integration.

### FEAT-18: Missed Runs Catch-Up
- **Status:** `DEFECTIVE`, `UNCLEAR`
- **Description:** If the service is stopped or if multiple runs complete within a single poll cycle, `lastrun.txt` advances by $N > 1$ runs. The service currently copies only run $R_{current}$ and ignores $R_{previous} + 1 \dots R_{current} - 1$.
- **Evidence:** `src/isis_data_copier/service.py:101-155`.
- **Impact:** Critical scientific data loss in the local cache.

### FEAT-19: Dynamic Cycle Directory Resolution
- **Status:** `PARTIAL`, `UNCLEAR`
- **Description:** Archive paths are hardcoded to a specific cycle (e.g. `cycle_26_4`). When the ISIS operational cycle rolls over, data stops copying.
- **Evidence:** `src/isis_data_copier/config.py:166-172`, `config/config.toml:53`.

### FEAT-20: NeXus/HDF5 Scientific Integrity Check
- **Status:** `PARTIAL`, `UNVERIFIED`
- **Description:** No HDF5 superblock, group structure, or NeXus format validation is performed. If an incomplete or corrupted HDF5 file is written to the archive and has a stable size, it will be copied and accepted as valid.
- **Evidence:** Entire `copier.py` module.
