# Release Notes: Repository Rehabilitation

- Added automatic missed-run catch-up supporting configurable lookback limits (`max_catchup_runs`) and custom initial run numbers (`start_run_number`) so fast or interrupted runs are never missed.
- Added path collision safeguards preventing local scratch directories from overlapping with or deleting master archive storage.
- Added selective storage quota cleanup that preserves non-dataset user files (e.g., Python scripts, notebooks, READMEs) and purges abandoned temporary `.part` files.
- Added concurrent multi-instrument polling using thread pools so delayed network files on one beamline no longer block others.
- Added optional NeXus/HDF5 container integrity validation using `h5py` and HDF5 magic header checks.
- Added configurable minimum file retention age (`min_retention_hours`) to protect recently collected datasets from premature eviction while reduction is underway.
- Added immediate configuration reloading on `systemctl reload` (`SIGHUP`) without waiting for poll sleep intervals.
- Enabled unprivileged execution under a dedicated `isis-copier` system user for improved security.
- Added cross-platform continuous integration testing across Linux and Windows for Python 3.11, 3.12, and 3.13.
