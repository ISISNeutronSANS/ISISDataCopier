# Technical Debt & Defect Audit: ISIS SANS Data Copier

This document catalogs evidence-based technical debt, architectural risks, functional defects, and verification omissions in `isis-data-copier`, following the audit principles in `REHABILITATION.md`.

Each finding is categorized with:
- **Epistemic Status:** `FACT` (directly proven by repository evidence), `INFERENCE` (logical deduction from architecture/conventions), `HYPOTHESIS` (plausible risk requiring production telemetry), or `UNKNOWN`.
- **Severity:** `CRITICAL`, `HIGH`, `MEDIUM`, or `LOW`.
- **Confidence:** `HIGH`, `MEDIUM`, or `LOW`.

---

## Summary of Findings

| ID | Category | Severity | Confidence | Epistemic | Finding Title |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **DEBT-01** | Functional / Data Loss | `CRITICAL` | `HIGH` | `FACT` | Missed Runs: Inability to Catch Up Across Run Jumps |
| **DEBT-02** | Verification / Portability | `CRITICAL` | `HIGH` | `FACT` | Test Suite Broken on Windows Due to TOML Path Escapes |
| **DEBT-03** | Operations / Fragility | `HIGH` | `HIGH` | `FACT` | Static Cycle Directory Coupling Breaks Across Facility Cycles |
| **DEBT-04** | Data Safety | `HIGH` | `HIGH` | `FACT` | Indiscriminate Quota Deletion Removes Non-Data Files |
| **DEBT-05** | Safety / Data Loss | `HIGH` | `HIGH` | `FACT` | Missing Archive Deletion Guard (Self-Destruction Vulnerability) |
| **DEBT-06** | Performance / Concurrency | `HIGH` | `HIGH` | `FACT` | Synchronous Blocking Polling Causes Inter-Instrument Starvation |
| **DEBT-07** | Storage Leak | `MEDIUM` | `HIGH` | `FACT` | Orphaned Temporary `.part` Files Leak Disk Space Indefinitely |
| **DEBT-08** | Responsiveness | `MEDIUM` | `HIGH` | `FACT` | Config Reload (`SIGHUP`) Blocked by Sleep Interval |
| **DEBT-09** | Security | `MEDIUM` | `HIGH` | `FACT` | Service Runs as Root by Default |
| **DEBT-10** | Packaging / Architecture | `MEDIUM` | `HIGH` | `FACT` | Installer Bypasses `pyproject.toml` Build Standard |
| **DEBT-11** | Engineering Standards | `MEDIUM` | `HIGH` | `FACT` | Zero Continuous Integration (CI), Linting, or Static Typing |
| **DEBT-12** | Concurrency / Data Integrity| `MEDIUM` | `HIGH` | `INFERENCE`| Race Condition: Deleting Datasets Currently Read by Reduction Pipelines |
| **DEBT-13** | Portability / Discovery | `LOW` | `HIGH` | `FACT` | Candidate Filename Generator Ignores Lowercase Filenames |
| **DEBT-14** | Documentation / Consistency| `LOW` | `HIGH` | `FACT` | Ambiguity Between Decimal GB and Binary GiB Units |

---

## Detailed Findings

### DEBT-01: Missed Runs — Inability to Catch Up Across Run Jumps
- **Classification:** `FACT` | **Severity:** `CRITICAL` | **Confidence:** `HIGH`
- **Affected Files:** `src/isis_data_copier/service.py:101-155`
- **Evidence:**
  In `service.py`:
  ```python
  info = read_lastrun_file(inst.lastrun_file)
  ...
  prev = self.state.get(inst.name)
  ...
  candidates = candidate_filenames(
      prefix=inst.effective_prefix,
      run_number=info.run_number,  # Only queries current run
      digits=inst.run_number_digits,
      extension=inst.file_extension,
  )
  ```
  If `prev.last_run_number` was `00087650` and `info.run_number` is `00087655` (due to service downtime, network maintenance, or rapid beamline shutter runs), the service only copies `00087655`.
- **Consequence:** Runs `87651`, `87652`, `87653`, and `87654` are permanently skipped and never copied to `/LocalData`, resulting in silent data loss in the high-speed analysis cache.
- **Recommended Action:** Refactor `service.py` to compare previous and current run numbers. When `run_current > run_previous + 1`, generate and process the range $[R_{\text{prev}}+1 \dots R_{\text{curr}}]$ in sequential order.
- **Required Verification:** Add unit and integration tests simulating a run jump from `100` to `105`, verifying all five runs are copied and verified.

---

### DEBT-02: Test Suite Broken on Windows Due to TOML Path Escapes
- **Classification:** `FACT` | **Severity:** `CRITICAL` | **Confidence:** `HIGH`
- **Affected Files:** `tests/test_isis_data_copier.py:333-366, 420-438`
- **Evidence:**
  Executing `python -m unittest discover -s tests -v` on Windows causes 2 test failures out of 21 tests:
  ```
  tomllib.TOMLDecodeError: Invalid hex value (at line 5, column 35)
  isis_data_copier.config.ConfigError: Invalid TOML in C:\Users\...: Invalid hex value
  ```
  In `test_isis_data_copier.py`:
  ```python
  cfg_path.write_text(f"""
      [service]
      state_file = "{state_file}"
  """)
  ```
  Windows path separators `C:\Users\...` contain `\U`, which TOML interprets as an 8-character unicode escape sequence (`\Uxxxxxxxx`), causing parser failure.
- **Consequence:** Developer test suite fails on non-POSIX platforms, preventing cross-platform development and reliable local verification.
- **Recommended Action:** In test fixtures, either format paths using `.as_posix()` (e.g. `Path(...).as_posix()`) or use single-quoted literal strings in TOML (`state_file = '{state_file}'`) or escape backslashes (`str(p).replace('\\', '\\\\')`).
- **Required Verification:** Run full test suite on Windows and Linux and verify 100% pass rate.

---

### DEBT-03: Static Cycle Directory Coupling
- **Classification:** `FACT` | **Severity:** `HIGH` | **Confidence:** `HIGH`
- **Affected Files:** `config/config.toml:53, 63, 73`, `src/isis_data_copier/config.py:166-172`
- **Evidence:**
  In `config.toml`:
  ```toml
  archive_dir = "/ISISData/LARMOR/Instrument/data/cycle_26_4"
  ```
  ISIS facility operations run in cycles (e.g. `cycle_26_1`, `cycle_26_2`, `cycle_26_3`, `cycle_26_4`, `cycle_27_1`).
- **Consequence:** When ISIS transitions to a new cycle, the data copier silently fails to find any new data files because it continues searching inside the obsolete cycle folder. The service requires manual human intervention to update the path and reload.
- **Recommended Action:** Support dynamic cycle resolution, e.g., allowing `archive_dir` to point to `/ISISData/LARMOR/Instrument/data` with pattern matching (`cycle_*`), or reading an active cycle symlink/pointer file.
- **Required Verification:** Characterization tests verifying discovery of data across multiple cycle folders or when a cycle folder rolls over.

---

### DEBT-04: Indiscriminate Quota Deletion Removes Non-Data Files
- **Classification:** `FACT` | **Severity:** `HIGH` | **Confidence:** `HIGH`
- **Affected Files:** `src/isis_data_copier/quota.py:53-73`
- **Evidence:**
  In `quota.py`:
  ```python
  for root, _dirs, files in os.walk(local_dir):
      root_path = Path(root)
      for name in files:
          if _is_temp_part_file(name):
              continue
          file_path = root_path / name
          ...
          total_bytes += st.st_size
          entries.append((st.st_mtime, str(file_path), file_path, st.st_size))
  ```
- **Consequence:** `enforce_quota` inspects and deletes *every* file in `local_dir` (except `.part` files). If a scientist, pipeline, or administrator places analysis scripts, Jupyter notebooks, calibration files, notes, or log directories in `/LocalData/<INST>/`, the quota cleaner will delete them as soon as disk usage exceeds `max_size_gb`. Furthermore, empty subdirectories left behind are never cleaned.
- **Recommended Action:** Constrain quota file deletion to matching datasets only: files ending with `file_extension` (`.nxs`) and beginning with `effective_prefix` (or configurable dataset pattern). Add optional cleanup for empty directories.
- **Required Verification:** Test that non-dataset files (e.g. `notes.txt`, `script.py`) in `local_dir` are never counted or deleted during quota enforcement.

---

### DEBT-05: Missing Archive Deletion Guard
- **Classification:** `FACT` | **Severity:** `HIGH` | **Confidence:** `HIGH`
- **Affected Files:** `src/isis_data_copier/config.py:145-200`, `src/isis_data_copier/quota.py:38-95`
- **Evidence:**
  Neither `config.py` nor `quota.py` validates that `local_dir` does not resolve to the same path or a parent/child directory of `archive_dir` or `/`.
- **Consequence:** If an operator accidentally misconfigures `config.toml` (e.g., setting `local_dir = "/ISISData/LARMOR/Instrument/data/cycle_26_4"` or `local_dir = "/"`), `enforce_quota` will execute `unlink()` on master raw experimental data or root filesystem files.
- **Recommended Action:** Add strict validation in `config.py` and runtime assertion in `quota.py` verifying:
  1. `local_dir.resolve() != archive_dir.resolve()`.
  2. `local_dir.resolve()` is not an ancestor or descendant of `archive_dir.resolve()`.
  3. `local_dir.resolve()` is not a system root path (`/`, `/etc`, `/var`, `/home`).
- **Required Verification:** Test config validation fails with `ConfigError` if `local_dir == archive_dir`.

---

### DEBT-06: Synchronous Blocking Polling Causes Inter-Instrument Starvation
- **Classification:** `FACT` | **Severity:** `HIGH` | **Confidence:** `HIGH`
- **Affected Files:** `src/isis_data_copier/service.py:270-277`
- **Evidence:**
  In `service.py`:
  ```python
  def run_once(self, check_quotas: bool = True) -> None:
      self._maybe_reload_config()
      for inst in self.config.enabled_instruments:
          if self.stop_event.is_set():
              break
          self.poll_instrument(inst)
  ```
  `poll_instrument` performs network I/O, waits for missing files (up to $5 \times 5\,\text{s} = 25\,\text{s}$), checks stability ($2\,\text{s}$), streams gigabytes of data, and recalculates SHA-256.
- **Consequence:** If `LARMOR` has a missing file or slow transfer, `SANS2D` and `ZOOM` are completely blocked. Polling latency degrades, and a slow instrument stalls ingestion for all other beamlines.
- **Recommended Action:** Decouple instrument polling loops using individual worker threads or an asynchronous executor, or process instruments concurrently with independent timeouts.
- **Required Verification:** Integration test showing instrument B continues polling and copying even when instrument A is stalled in a missing-file retry wait.

---

### DEBT-07: Orphaned Temporary `.part` Files Leak Disk Space Indefinitely
- **Classification:** `FACT` | **Severity:** `MEDIUM` | **Confidence:** `HIGH`
- **Affected Files:** `src/isis_data_copier/copier.py:164-165`, `src/isis_data_copier/quota.py:24-25, 60-63`
- **Evidence:**
  In `quota.py`:
  ```python
  def _is_temp_part_file(filename: str) -> bool:
      return filename.startswith(".") and ".part." in filename
  ```
  `enforce_quota` explicitly skips `.part` files. If the process is terminated abruptly (`SIGKILL`, host crash, or OOM) during a copy of a 10 GB dataset, `.<name>.part.<pid>.<timestamp>` remains on disk forever. Because quota cleaner skips it and the copier only deletes temporary files in its own `try/except` block, dead `.part` files permanently accumulate.
- **Consequence:** Silent disk space exhaustion on local scratch storage.
- **Recommended Action:** Implement a startup or periodic sweep that inspects `.part` files and deletes any whose PID is no longer running or whose `st_mtime` is older than a threshold (e.g. 1 hour).
- **Required Verification:** Test that stale `.part` files older than threshold are cleaned up during quota passes.

---

### DEBT-08: Config Reload (`SIGHUP`) Blocked by Sleep Interval
- **Classification:** `FACT` | **Severity:** `MEDIUM` | **Confidence:** `HIGH`
- **Affected Files:** `src/isis_data_copier/service.py:42-43, 309-314`
- **Evidence:**
  In `service.py`:
  ```python
  def request_reload(self) -> None:
      self._reload_requested.set()
  ...
  while not self.stop_event.is_set():
      ...
      sleep_for = max(0.0, self.config.poll_interval_seconds - elapsed)
      if sleep_for > 0:
          self.stop_event.wait(sleep_for)
  ```
  `request_reload()` sets `_reload_requested`, but does not interrupt `self.stop_event.wait()`.
- **Consequence:** When an admin executes `sudo systemctl reload isis-data-copier.service`, the reload will not occur until the remaining sleep time (up to 30 seconds) expires.
- **Recommended Action:** Use a dedicated reload event or wake up the wait loop immediately when `request_reload()` is invoked.
- **Required Verification:** Test that signaling `SIGHUP` immediately triggers config reload without waiting for `poll_interval_seconds`.

---

### DEBT-09: Service Runs as Root by Default
- **Classification:** `FACT` | **Severity:** `MEDIUM` | **Confidence:** `HIGH`
- **Affected Files:** `scripts/install.sh:22`, `systemd/isis-data-copier.service:14-16`
- **Evidence:**
  In `isis-data-copier.service`:
  ```ini
  # Uncomment to run under a dedicated non-root user with read access to /ISISData
  # and write access to /LocalData and /var/lib/isis-data-copier:
  # User=isis-copier
  # Group=isis-copier
  ```
  The installer runs as root (`EUID -ne 0` check) and installs a service that executes as `root`.
- **Consequence:** Violates the principle of least privilege. Any bug or path traversal in `quota.py` could delete system files.
- **Recommended Action:** Create a dedicated service user/group (`isis-copier`) during installation with constrained permissions.
- **Required Verification:** Service unit test verifying execution as unprivileged user.

---

### DEBT-10: Installer Bypasses `pyproject.toml` Build Standard
- **Classification:** `FACT` | **Severity:** `MEDIUM` | **Confidence:** `HIGH`
- **Affected Files:** `scripts/install.sh:41-55`, `pyproject.toml:1-14`
- **Evidence:**
  `pyproject.toml` defines a standard package build with `setuptools`, but `install.sh` uses `mkdir -p` and `cp -r` to copy files into `/opt/isis-data-copier/src/` and generates an ad-hoc shell launcher setting `PYTHONPATH`.
- **Consequence:** Bypasses standard Python package managers (`pip`, `wheel`), making updates, uninstallation, dependency verification, and version tracking non-standard.
- **Recommended Action:** Update `install.sh` to install via `pip install --no-deps --target /opt/isis-data-copier .` or install wheels properly.
- **Required Verification:** Verify launcher and CLI work identically via standard install.

---

### DEBT-11: Complete Absence of CI, Linting, and Static Typing
- **Classification:** `FACT` | **Severity:** `MEDIUM` | **Confidence:** `HIGH`
- **Affected Files:** Repository Root
- **Evidence:**
  No `.github/workflows`, `.gitlab-ci.yml`, `tox.ini`, `ruff.toml`, or `mypy.ini` exist in the repository.
- **Consequence:** Regressions, syntax errors, and platform-specific defects (like DEBT-02) go completely undetected until manually discovered.
- **Recommended Action:** Add GitHub Actions CI workflow running tests on Python 3.11, 3.12, and 3.13 on Linux and Windows, and configure `ruff` and `mypy` in `pyproject.toml`.
- **Required Verification:** CI passes on all targets.

---

### DEBT-12: Race Condition — Deleting Datasets Currently Read by Reduction Pipelines
- **Classification:** `INFERENCE` | **Severity:** `MEDIUM` | **Confidence:** `HIGH`
- **Affected Files:** `src/isis_data_copier/quota.py:80-92`
- **Evidence:**
  When `enforce_quota` identifies oldest files, it immediately invokes `file_path.unlink()`.
  On POSIX filesystems, unlinking an open file deletes directory links, but processes holding open file descriptors continue reading until closed. However:
  1. Disk space is not freed until the process closes the file descriptor, causing repeated futile delete attempts.
  2. If the reduction pipeline attempts to reopen the file or open auxiliary companion files, it fails with `FileNotFoundError`.
- **Consequence:** Downstream reduction workflows (e.g. Mantid jobs) may crash unexpectedly during quota eviction.
- **Recommended Action:** Establish reader safety: check for open file descriptors (via `psutil` or `/proc`), implement advisory locks (`fcntl.flock`), or enforce a minimum retention age (e.g., do not evict files younger than 24 hours).
- **Required Verification:** Concurrency test verifying open files are skipped by quota cleaner until closed.

---

### DEBT-13: Candidate Filename Generator Ignores Lowercase Filenames
- **Classification:** `FACT` | **Severity:** `LOW` | **Confidence:** `HIGH`
- **Affected Files:** `src/isis_data_copier/lastrun.py:66-88`
- **Evidence:**
  `candidate_filenames()` generates `<PREFIX><RUN:08d>.nxs`. On Linux, filesystems are case-sensitive. If an instrument produces lowercase filenames (`larmor00087654.nxs`), `find_data_file` fails.
- **Consequence:** Inability to find data if acquisition software outputs lowercase filenames.
- **Recommended Action:** Include lowercase prefix candidate (e.g. `prefix.lower()`) in candidate list.
- **Required Verification:** Unit test for lowercase candidate discovery.

---

### DEBT-14: Ambiguity Between Decimal GB and Binary GiB Units
- **Classification:** `FACT` | **Severity:** `LOW` | **Confidence:** `HIGH`
- **Affected Files:** `config/config.toml:14`, `src/isis_data_copier/config.py:10`
- **Evidence:**
  Code sets `BYTES_PER_GB = 1024 ** 3` (Gibibytes, GiB), but parameter names and documentation use `max_size_gb` and "GB".
- **Consequence:** Minor discrepancy between user expectations ($500\,\text{GB} = 500 \times 10^9 = 500,000,000,000\,\text{bytes}$) and actual allocation ($500\,\text{GiB} = 500 \times 1024^3 = 536,870,912,000\,\text{bytes}$, a 7.3% difference).
- **Recommended Action:** Clarify documentation and log output to specify GiB ($1024^3$).
- **Required Verification:** Verify documentation accuracy.
