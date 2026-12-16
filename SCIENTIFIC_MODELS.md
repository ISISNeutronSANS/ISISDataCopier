# Scientific Models & Data Integrity: ISIS SANS Data Copier

## 1. Scientific Domain & Mission Context

The ISIS Neutron and Muon Source (STFC Rutherford Appleton Laboratory) produces pulsed neutron beams for condensed matter and materials research. Within the ISIS instrument suite, Small-Angle Neutron Scattering (SANS) beamlines—specifically **LARMOR**, **SANS2D**, and **ZOOM**—probe structural features on length scales from $1\,\text{nm}$ to over $100\,\text{nm}$ (biological macromolecules, polymers, colloidal suspensions, magnetic nanostructures).

```
[ ISIS Pulsed Spallation Target ]
                │
                ▼
[ SANS Beamline (LARMOR / SANS2D / ZOOM) ]
  - Sample Environment & Choppers
  - Position-Sensitive Detectors (Time-of-Flight Events)
  - Data Acquisition Electronics (DAE / IBEX)
                │
                ▼ Writes .nxs & lastrun.txt
[ Raw Archive: /ISISData/<INST>/... ]
                │
                ▼ Polled, Streamed & SHA-256 Verified
[ ISIS Data Copier Service (DGX Spark) ]
                │
                ▼ Cached in /LocalData/<INST>/...
[ Fast NVMe Scratch Storage ]
                │
                ▼ Ingested by
[ Scientific Reduction & Analysis Pipeline ]
  - Event filtering & normalization (Proton charge, Monitor counts)
  - Detector calibration, efficiency & dark run subtraction
  - Radial averaging $I(Q)$ vs $Q$ where $Q = \frac{4\pi}{\lambda}\sin(\theta)$
  - Analysis via Mantid Framework / SasView / GPU modeling
```

The `isis-data-copier` service sits at the critical boundary between experimental data acquisition and downstream automated scientific data reduction. Although it does not compute physical cross sections or mathematical transforms directly, its operation directly governs the **completeness**, **provenance**, **timing**, and **integrity** of experimental raw datasets.

---

## 2. Experimental Data Standards: The NeXus Format

Experimental data at ISIS SANS instruments is stored in the **NeXus format** (HDF5 container), adhering to international neutron, X-ray, and muon data standards:
- **File extension:** `.nxs`
- **Internal structure:** Hierarchical Data Format (HDF5), organized into NeXus classes:
  - `NXentry`: Represents a single experimental run.
  - `NXinstrument`: Contains source, chopper, aperture, and detector banks.
  - `NXdata`: Contains measured multi-dimensional neutron event arrays or histogrammed counts (time-of-flight channels $\times$ detector pixels).
  - `NXsample`: Sample parameters, orientation, and environmental sensor logs (temperature, pressure, magnetic field).
  - `NXmonitor`: Incident proton beam charge and beam monitor counts used for absolute flux normalization.

### Data Invariant: Bit-Level Preservation
In neutron scattering, every collected neutron event carries statistical Poisson weight ($N \pm \sqrt{N}$). Any bit corruption, byte truncation, or altered header metadata will corrupt TOF binning or sample environment coordinates, rendering data reduction invalid.
- **Implemented Guard:** The copier enforces bit-level preservation by calculating the cryptographic SHA-256 digest of the source stream during transfer, syncing to disk via `os.fsync`, and re-reading the entire file from disk to calculate and verify the destination digest.
- **Preservation of Timestamps:** Preserving `st_mtime` via `os.utime` ensures the scientific dataset maintains its exact chronological relationship to the beamline run completion timestamp.

---

## 3. Scientific Assumptions, Hypotheses & Invariants

### 3.1 Run Sequencing & Monotonicity
- **Assumption:** Beamline runs are numbered monotonically with positive integers ($R_1 < R_2 < R_3 \dots$).
- **Convention:** The standard naming pattern zero-pads run numbers to 8 digits (e.g. `LARMOR00087654.nxs`).
- **Flaw in Implemented Model:** The copier assumes that observing `lastrun.txt` at discrete intervals ($T_{\text{poll}} = 30\,\text{s}$) is sufficient to catch every run. If an instrument executes fast runs (e.g., short 10-second calibration checks or shutter tests), `lastrun.txt` advances from $R$ to $R+2$. The service copies only $R+2$, permanently skipping $R+1$.

### 3.2 Acquisition Completion vs. File Visibility
- **Assumption:** Updating `lastrun.txt` indicates that the corresponding NeXus dataset is finished and ready for analysis.
- **Scientific Reality:** In distributed beamline architectures (IBEX / DAE), writing the completion entry into `lastrun.txt` often precedes the complete flushing of multi-gigabyte HDF5 buffers across network shares.
- **Implemented Model:**
  - `wait_for_data_file()` retries up to 5 times (interval 5.0s) for the file to appear.
  - `check_file_ready()` verifies that the file is non-empty (`st_size > 0`) and stable over a 2.0-second window (`st_size`, `st_mtime_ns`, `st_ino` unchanged).
- **Residual Risk:** If network latency causes an HDF5 flush pause exceeding 2.0s, or if an HDF5 file header is written but event data datasets are still open, the two-point stat check may falsely report stability.

### 3.3 Ephemeral Cache vs. Immutable Master Truth
- **Scientific Principle:** Master raw experimental data must be strictly immutable and never altered or deleted by ingestion scripts.
- **Implemented Model:** `/ISISData/<INST>/...` is the read-only archive; `/LocalData/<INST>/...` is an ephemeral cache on high-performance storage.
- **Risk:** `quota.py` performs recursive deletion (`file_path.unlink()`). If configuration errors map `local_dir` to `/ISISData/...` or a master repository, the service would permanently destroy master scientific data. An architectural safeguard verifying that `local_dir` is not on the archive mount is required.

---

## 4. Dimensionality, Units, & Conversions

| Parameter | Unit Convention in Code | Standard Physical / Computing Definition | Code Reference |
| :--- | :--- | :--- | :--- |
| Run Number | Integer string (8 digits) | Non-negative integer (e.g. `00087654`) | `lastrun.py:66-88` |
| Quota Size | `default_max_size_gb = 500.0` | Gibibytes ($1\,\text{GiB} = 1024^3 = 1,073,741,824\,\text{bytes}$) | `config.py:10, 39` |
| Time Intervals | Seconds (`float`) | SI Seconds (polling, stability, sleep) | `config.py:44-57` |
| Transfer Chunk | Bytes (`int`, $4\,\text{MiB}$) | $4 \times 1024 \times 1024 = 4,194,304\,\text{bytes}$ | `config.py:56` |
| Checksum | Hexadecimal string (64 chars) | Cryptographic SHA-256 Digest | `copier.py:131-143` |
| Timestamp | ISO-8601 UTC / UNIX epoch | Seconds since 1970-01-01T00:00:00Z | `state.py:66`, `copier.py:205` |

---

## 5. Independent Scientific Validation Strategy

To guarantee that data ingestion preserves scientific validity without corrupting downstream reduction:

1. **NeXus / HDF5 Structural Integrity Verification:**
   - Rather than relying solely on OS file sizes, downstream reduction requires that the NeXus container be structurally valid.
   - Recommended check: Verify the HDF5 8-byte magic header signature (`\x89HDF\r\n\x1a\n`) and valid superblock, or utilize optional lightweight `h5py` / `h5check` validation to verify root `NXentry` readability before setting `last_copied_file`.
2. **Bitwise Bit-for-Bit Identity:**
   - Acceptance criteria: For all transferred files, `SHA256(source) == SHA256(destination)`.
   - Automated tests must verify that zero corrupted bits pass the copy stage.
3. **Data Provenance & Traceability:**
   - The persistent state file (`state.json`) records the exact run number, raw lastrun string, destination path, and ISO-8601 timestamp.
   - Downstream reduction workflows (e.g., Mantid algorithms `LoadEventNexus` / `SANSReductionCore`) must be able to verify that the local file matches the archive file timestamp.
4. **Active Reader Protection:**
   - Files undergoing scientific reduction by Mantid or SasView must not be deleted mid-computation.
   - Validation must establish a minimum retention age or reader lock (`psutil` / `lsof` / advisory file lock) before eviction by `enforce_quota`.
