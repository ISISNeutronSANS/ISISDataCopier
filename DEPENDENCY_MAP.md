# Dependency Map: ISIS SANS Data Copier

## 1. Internal Module Dependency Graph

The internal modules within `src/isis_data_copier` maintain a strictly acyclic dependency graph with low inter-module coupling:

```
                  +--------------------+
                  |    __main__.py     |
                  +--------------------+
                            │
                            ▼
                  +--------------------+
                  |       cli.py       |
                  +--------------------+
                       │          │
         ┌─────────────┘          └──────────────┐
         ▼                                       ▼
+--------------------+                 +--------------------+
|     config.py      |                 |     service.py     |
+--------------------+                 +--------------------+
         ▲                               │   │   │   │   │
         │                ┌──────────────┘   │   │   │   └──────────────┐
         │                ▼                  │   │   ▼                  ▼
         │      +--------------------+       │   │ +----------------+ +------------+
         └──────|     lastrun.py     |       │   │ |    quota.py    | |  state.py  |
                +--------------------+       │   │ +----------------+ +------------+
                          ▲                  │   │
                          └──────────┐       │   │
                                     ▼       ▼   ▼
                               +--------------------+
                               |     copier.py      |
                               +--------------------+
```

### Module Coupling Matrix

| Source Module | Dependent Internal Modules | Coupling Type | Coupling Rationale |
| :--- | :--- | :--- | :--- |
| `__main__` | `cli` | Function call | Entry-point delegation to `cli.main()` |
| `cli` | `config`, `service`, `__init__` | Dataclasses & Service lifecycle | CLI arg parsing, configuration load, service dispatch |
| `config` | *None* | Root model | Self-contained schema definitions and TOML parser |
| `lastrun` | *None* | Utility functions | Pure string parsing and filename formatting |
| `copier` | *None* | Utility functions | Pure filesystem and cryptographic streaming |
| `quota` | *None* | Utility functions | Filesystem traversal and quota enforcement |
| `state` | *None* | Dataclasses & Storage | JSON state file read/write |
| `service` | `config`, `copier`, `lastrun`, `quota`, `state` | Orchestrator | Core service loop coordinating all domain modules |

---

## 2. Python Runtime & Standard Library Dependencies

The project intentionally operates with **zero external Python package dependencies**, relying exclusively on Python 3.11+ standard library features:

| Module / Package | Python Version | Purpose & Usage in Repository |
| :--- | :--- | :--- |
| `tomllib` | Python 3.11+ | Native TOML parsing in `config.py` (eliminates need for `tomli` / `toml`). |
| `hashlib` | Python 3.0+ | SHA-256 streaming hashing (`hashlib.sha256()`) in `copier.py`. |
| `pathlib` | Python 3.4+ | Object-oriented filesystem path manipulation across all modules. |
| `dataclasses` | Python 3.7+ | Structured, type-annotated immutable domain entities (`AppConfig`, `InstrumentConfig`, `CopyResult`, `QuotaResult`). |
| `argparse` | Python 3.2+ | Command-line argument parsing in `cli.py`. |
| `logging` | Python 2.3+ | Structured log streaming to stdout and systemd journal. |
| `json` | Python 2.6+ | Serialization and deserialization of `state.json` in `state.py`. |
| `re` | Python 1.5+ | Regular expressions for run number identification in `lastrun.py`. |
| `threading` | Python 1.5+ | Synchronization primitives (`Event`) for graceful stop and reload in `service.py`. |
| `signal` | Python 1.4+ | POSIX signal handling (`SIGTERM`, `SIGINT`, `SIGHUP`) in `service.py`. |
| `os` | Python 1.4+ | Atomic operations (`os.replace`), disk sync (`os.fsync`), timestamp updates (`os.utime`), and directory walks (`os.walk`). |
| `time` | Python 1.4+ | Timing, monotonicity (`monotonic_ns`), and polling delays. |
| `datetime` | Python 2.3+ | ISO-8601 UTC timestamp generation in `state.py`. |

---

## 3. Build & Packaging Dependencies

- **Declared in `pyproject.toml`:**
  - Build system: `setuptools >= 61.0` (PEP 517 / PEP 621 compliant).
  - Package entry point: `isis-data-copier = isis_data_copier.cli:main`.
- **Reality in Deployment (`scripts/install.sh`):**
  - `setuptools` is completely bypassed.
  - `install.sh` manually copies `src/isis_data_copier` to `/opt/isis-data-copier/src/` and writes a bash wrapper script setting `PYTHONPATH`.
  - Disconnect between standard Python packaging specifications and installation reality creates maintainability debt.

---

## 4. System & Infrastructure Dependencies

### 4.1 Operating System & Runtime Environment
- **Target OS:** Linux (specifically Ubuntu/RHEL on DGX Spark compute appliances).
- **Python Runtime:** Python 3.11 or newer (`python3 -c "assert sys.version_info >= (3, 11)"` enforced in `install.sh`).
- **Init System:** `systemd` (unit file `systemd/isis-data-copier.service` installed at `/etc/systemd/system/`).
- **Service Management:** `systemctl` (`systemctl reload`, `systemctl restart`, `systemctl status`), `journalctl`.

### 4.2 Storage & Filesystem Architecture
- **Source Network Shares (`/ISISData/<INST>/...`):**
  - Network-mounted file shares (typically NFS or SMB/CIFS) hosted on ISIS beamline control systems.
  - Inherent latencies, potential network disconnects, and eventual file visibility delays.
- **Target Local Storage (`/LocalData/<INST>/...`):**
  - High-speed local NVMe or SSD RAID on the DGX Spark node.
  - Requires POSIX atomic rename semantics (`os.replace`) within the same filesystem. (Note: `.part` files are created directly inside `dest_dir` to ensure the rename does not cross filesystem boundaries).
- **State Storage (`/var/lib/isis-data-copier/state.json`):**
  - Persistent state on local root filesystem.
- **Configuration Storage (`/etc/isis-data-copier/config.toml`):**
  - Standard system configuration directory.

### 4.3 OS-Specific Primitives & Platform Portability Risks
- **`signal.SIGHUP`:** POSIX-only. Windows does not support `SIGHUP` (handled via `hasattr(signal, "SIGHUP")` guard in `service.py`).
- **Line Endings & Path Separators:**
  - TOML string escaping: Windows backslashes in dynamically generated TOML files during test execution trigger `tomllib.TOMLDecodeError` due to unicode escape sequences (`\U`).
  - Shell scripts (`install.sh`, `uninstall.sh`): Require Bash and Linux-specific commands (`systemctl`, `mkdir`, `cp`, `chmod`).

---

## 5. Potential Future Dependencies & Recommendations

| Dependency | Category | Rationale | Trade-offs |
| :--- | :--- | :--- | :--- |
| `h5py` | Scientific Data Validation | Validate NeXus/HDF5 superblock and group integrity before marking run as copied. | Introduces C/binary dependency; requires HDF5 libraries. |
| `psutil` | Reader Safety | Check whether a dataset scheduled for quota deletion is currently opened by another process (e.g., Mantid). | Lightweight C-extension; requires compile toolchain or wheel. |
| `pytest` | Test Framework | Modern test discovery, fixtures, parameterized testing, and coverage reporting. | Development-only dependency; zero production footprint. |
| `ruff` | Static Analysis | Blazing-fast linting, formatting, and security static checks. | Development-only tool. |
| `mypy` | Type Checker | Verify strict type safety across dataclasses and path operations. | Development-only tool. |
