# Rehabilitation Roadmap: ISIS SANS Data Copier

This roadmap outlines a prioritized, phased engineering plan to remediate all technical debt and defects identified during the repository audit, following the requirements of `REHABILITATION.md` and `AGENTS.md`.

---

## 1. Architectural Component Decisions Matrix

Following Phase 4 criteria from `REHABILITATION.md`:
- **RETAIN:** Correct, understandable, and maintainable as-is.
- **REFACTOR:** Functionally sound but requires structural or edge-case improvement.
- **REPLACE:** Implementation is unsuitable for production requirements.
- **REDESIGN:** Fundamental architectural or specification flaws require new design.

| Component | Module | Decision | Rationale |
| :--- | :--- | :--- | :--- |
| **CLI & Entry** | `cli.py`, `__main__.py` | **RETAIN** | Clean `argparse` implementation, good subcommands (`--validate-config`, `--once`). |
| **Lastrun Parser** | `lastrun.py` | **REFACTOR** | Parser is solid, but `candidate_filenames()` needs lowercase support and safer integer coercion. |
| **State Store** | `state.py` | **RETAIN** | Atomic write logic is sound and resilient to corruption. |
| **Copier Engine** | `copier.py` | **REFACTOR** | Core streaming and SHA-256 verification are excellent; needs optional HDF5 signature check and clearer distinction between active writes and verification failures. |
| **Quota Enforcer** | `quota.py` | **REFACTOR** | Algorithm is good, but needs dataset filename filtering (`.nxs`), stale `.part` cleanup, and reader collision avoidance. |
| **Configuration** | `config.py` | **REFACTOR** | Strong type checking; needs archive-vs-local path collision guard and dynamic cycle resolution support. |
| **Service Loop** | `service.py` | **REDESIGN** | Crucial flaw in single-run jump skipping (DEBT-01) and sequential blocking polling (DEBT-06). Needs range catch-up and decoupled polling. |
| **Packaging & CI** | `pyproject.toml`, `scripts/` | **REFACTOR** | Replace ad-hoc file copying in `install.sh` with standard wheel/pip install, configure dedicated service user, and add GitHub Actions CI. |
| **Test Suite** | `tests/` | **REFACTOR** | Fix Windows TOML escape failure (DEBT-02), add characterization tests for missed runs, and add signal tests. |

---

## 2. Phased Rehabilitation Tasks

### Phase 1: Test Baseline Stabilization & Cross-Platform Integrity
*Objective: Ensure the test suite passes reproducibly on all developer environments (Windows, macOS, Linux) before touching production code.*

#### Task 1.1: Fix Windows Path Escaping in Test Config Generator (DEBT-02)
- **Priority:** `P0` (Blocking) | **Complexity:** Low | **Risk Reduction:** High
- **Affected Components:** `tests/test_isis_data_copier.py`
- **Prerequisites:** None.
- **Objective:** Fix `tomllib.TOMLDecodeError` caused by unescaped Windows backslashes (`\U`) in dynamically generated TOML test configuration files.
- **Acceptance Criteria:**
  - `tests/test_isis_data_copier.py` passes 100% on both Windows and POSIX systems.
  - Paths written into test TOML fixtures use POSIX string representations (`Path.as_posix()`) or literal single quotes.
- **Verification Strategy:** Execute test suite on Windows and Linux runners.

---

### Phase 2: Core Data Safety & Defect Remediation
*Objective: Fix high-risk data integrity vulnerabilities, prevent accidental data destruction, and ensure reliable file discovery.*

#### Task 2.1: Implement Missed-Run Catch-Up in Service Loop (DEBT-01)
- **Priority:** `P0` (Critical) | **Complexity:** Medium | **Risk Reduction:** Critical
- **Affected Components:** `src/isis_data_copier/service.py`, `tests/test_isis_data_copier.py`
- **Prerequisites:** Task 1.1.
- **Objective:** Ensure the service copies all intermediate runs when `lastrun.txt` advances by more than 1 run ($R_{\text{prev}} + 1 \dots R_{\text{curr}}$).
- **Acceptance Criteria:**
  - When $R_{\text{curr}} > R_{\text{prev}} + 1$, all runs in range $(R_{\text{prev}}, R_{\text{curr}}]$ are processed sequentially.
  - If an intermediate run file is not found after retries, log a warning and proceed with remaining runs, updating state accurately.
  - Handle run number non-monotonic rollbacks or manual resets gracefully.
- **Verification Strategy:** Unit and integration tests with synthetic run jumps (e.g. from 100 to 105), confirming all 5 files are copied and verified.

#### Task 2.2: Add Archive-vs-Local Path Collision Guard (DEBT-05)
- **Priority:** `P0` (Critical) | **Complexity:** Low | **Risk Reduction:** High
- **Affected Components:** `src/isis_data_copier/config.py`, `src/isis_data_copier/quota.py`
- **Prerequisites:** None.
- **Objective:** Prevent accidental deletion of master archive data by validating that `local_dir` does not resolve to `archive_dir` or any parent/subpath thereof.
- **Acceptance Criteria:**
  - `load_config()` raises `ConfigError` if `local_dir.resolve() == archive_dir.resolve()` or if one contains the other.
  - `enforce_quota()` asserts that `local_dir` is not a root filesystem path or archive path before unlinking files.
- **Verification Strategy:** Automated unit tests asserting `ConfigError` on overlapping paths.

#### Task 2.3: Restrict Quota Deletion to Datasets & Clean Stale `.part` Files (DEBT-04, DEBT-07)
- **Priority:** `P1` (High) | **Complexity:** Medium | **Risk Reduction:** High
- **Affected Components:** `src/isis_data_copier/quota.py`, `tests/test_isis_data_copier.py`
- **Prerequisites:** Task 1.1.
- **Objective:** Ensure `enforce_quota` only deletes valid dataset files matching the configured extension (`.nxs`) and cleans up abandoned temporary `.part` files older than a configurable threshold.
- **Acceptance Criteria:**
  - Non-dataset files (e.g. `.txt`, `.py`, `.sh`, `.ipynb`) residing in `local_dir` are never deleted by quota enforcement.
  - `.part` files older than 1 hour (configurable) are automatically purged during quota sweeps.
  - Empty directories left after dataset deletion are cleaned up.
- **Verification Strategy:** Unit tests placing dummy scripts, old `.part` files, and non-target files in `local_dir` and verifying only expired datasets and dead `.part` files are removed.

#### Task 2.4: Lowercase Candidate Filename Matching (DEBT-13)
- **Priority:** `P2` (Low) | **Complexity:** Low | **Risk Reduction:** Low
- **Affected Components:** `src/isis_data_copier/lastrun.py`
- **Prerequisites:** None.
- **Objective:** Support case-insensitive discovery on case-sensitive Linux filesystems by including lowercase variants in candidate filenames.
- **Acceptance Criteria:**
  - `candidate_filenames()` includes `larmor00087654.nxs` alongside `LARMOR00087654.nxs`.
- **Verification Strategy:** Unit tests verifying candidate list order and composition.

---

### Phase 3: Operational Robustness & Lifecycle
*Objective: Eliminate inter-instrument starvation, improve responsiveness to system signals, and support dynamic cycle directories.*

#### Task 3.1: Decoupled Inter-Instrument Polling (DEBT-06)
- **Priority:** `P1` (High) | **Complexity:** Medium | **Risk Reduction:** High
- **Affected Components:** `src/isis_data_copier/service.py`
- **Prerequisites:** Task 2.1.
- **Objective:** Prevent one stalled beamline from blocking other beamlines.
- **Acceptance Criteria:**
  - Each enabled instrument runs its polling cycle in an independent worker thread or scheduled task.
  - A retry delay on instrument A does not increase the poll latency of instrument B.
- **Verification Strategy:** Integration test simulating a hanging archive on instrument A and immediate copy on instrument B.

#### Task 3.2: Immediate SIGHUP Configuration Reload (DEBT-08)
- **Priority:** `P2` (Medium) | **Complexity:** Low | **Risk Reduction:** Medium
- **Affected Components:** `src/isis_data_copier/service.py`
- **Prerequisites:** None.
- **Objective:** Allow `systemctl reload` to take effect immediately rather than waiting for `poll_interval_seconds` sleep to expire.
- **Acceptance Criteria:**
  - Receiving `SIGHUP` immediately wakes the sleep event and executes `_maybe_reload_config()`.
- **Verification Strategy:** Unit test using a mock reload signal verifying immediate wake-up and config reload.

#### Task 3.3: Dynamic Cycle Directory Resolution (DEBT-03)
- **Priority:** `P1` (High) | **Complexity:** Medium | **Risk Reduction:** High
- **Affected Components:** `src/isis_data_copier/config.py`, `src/isis_data_copier/copier.py`
- **Prerequisites:** None.
- **Objective:** Support automatic discovery of the current operational cycle folder (e.g. `/ISISData/<INST>/Instrument/data/cycle_*`), avoiding manual config edits when ISIS cycles roll over.
- **Acceptance Criteria:**
  - `archive_dir` supports glob patterns (e.g. `cycle_*`) or dynamic resolution of the newest cycle directory by mtime or natural sort order.
- **Verification Strategy:** Test verifying automatic transition from `cycle_26_3` to `cycle_26_4`.

---

### Phase 4: Scientific Validation & Concurrency Protection
*Objective: Guarantee NeXus container integrity and protect active downstream analysis readers.*

#### Task 4.1: NeXus/HDF5 Container Validation (DEBT-12 / Scientific)
- **Priority:** `P2` (Medium) | **Complexity:** Medium | **Risk Reduction:** Medium
- **Affected Components:** `src/isis_data_copier/copier.py`
- **Prerequisites:** None.
- **Objective:** Verify that copied files are valid, non-corrupted HDF5/NeXus files prior to final atomic move.
- **Acceptance Criteria:**
  - Inspect the HDF5 8-byte magic header (`\x89HDF\r\n\x1a\n`) at minimum.
  - If optional `h5py` is available, verify that root `NXentry` can be opened without HDF5 errors.
- **Verification Strategy:** Test with truncated or corrupted pseudo-HDF5 files, verifying they fail validation and are rejected.

#### Task 4.2: Reader Protection During Quota Eviction (DEBT-12)
- **Priority:** `P2` (Medium) | **Complexity:** Medium | **Risk Reduction:** Medium
- **Affected Components:** `src/isis_data_copier/quota.py`
- **Prerequisites:** Task 2.3.
- **Objective:** Prevent `enforce_quota` from deleting files currently open by downstream reduction scripts (e.g. Mantid).
- **Acceptance Criteria:**
  - Check whether a file is currently opened by another process (via `/proc` inspection or advisory `fcntl.flock`).
  - Introduce `min_retention_hours` (default 24h) protecting recent runs from eviction regardless of disk size.
- **Verification Strategy:** Concurrency test verifying open files are skipped during quota cleanup.

---

### Phase 5: Build, Packaging & Engineering Infrastructure
*Objective: Align repository packaging, continuous integration, security, and developer tooling with modern engineering standards.*

#### Task 5.1: Packaging & Dedicated Systemd User (DEBT-09, DEBT-10)
- **Priority:** `P2` (Medium) | **Complexity:** Medium | **Risk Reduction:** Medium
- **Affected Components:** `scripts/install.sh`, `systemd/isis-data-copier.service`, `pyproject.toml`
- **Prerequisites:** None.
- **Objective:** Install the service via standard pip/wheel mechanism and configure a dedicated unprivileged user (`isis-copier`).
- **Acceptance Criteria:**
  - `install.sh` uses `pip install` into `/opt/isis-data-copier`.
  - Service unit defaults to running under `User=isis-copier` with appropriate group permissions for `/LocalData` and `/ISISData`.
- **Verification Strategy:** Dry-run installation test verifying user creation and service file structure.

#### Task 5.2: Continuous Integration, Ruff & Mypy Safeguards (DEBT-11)
- **Priority:** `P1` (High) | **Complexity:** Low | **Risk Reduction:** High
- **Affected Components:** `.github/workflows/ci.yml`, `pyproject.toml`
- **Prerequisites:** Task 1.1.
- **Objective:** Add automated GitHub Actions CI workflow running tests on Linux and Windows, and configure `ruff` and `mypy`.
- **Acceptance Criteria:**
  - CI runs tests on Python 3.11, 3.12, 3.13 across Ubuntu and Windows.
  - `ruff check .` and `ruff format --check .` enforce clean linting.
  - `mypy src` validates strict type safety.
- **Verification Strategy:** Execute workflow locally or via GitHub Actions.

---

## 3. Unresolved Questions Requiring Human Input

Before proceeding into implementation phases, the following policy questions require human domain input:

1. **Cycle Directory Conventions:**
   - Does ISIS maintain a standardized `current_cycle` symlink on the network share (e.g. `/ISISData/<INST>/Instrument/data/current`), or should the copier automatically sort and select the latest `cycle_*` folder matching alphanumeric order?
2. **Missed-Run Upper Bound:**
   - If the service has been offline for a long period (e.g. days), `lastrun.txt` may be hundreds of runs ahead. Should the service copy *all* missed runs up to $R_{\text{curr}}$, or should there be a configurable maximum lookback limit (e.g. `max_catchup_runs = 50`)?
3. **Optional HDF5 Dependency (`h5py`):**
   - The project currently maintains zero external dependencies. Is introducing `h5py` as an optional dependency (falling back to HDF5 magic byte verification if `h5py` is not installed) acceptable for DGX Spark deployment?
4. **Service User & File Ownership:**
   - What specific UID/GID or system group (e.g. `isis-users`, `mantid`) owns write permissions to `/LocalData/<INST>` on DGX Spark?
