"""Unit and integration tests for ISIS Data Copier."""

from __future__ import annotations

import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from isis_data_copier.cli import main as cli_main
from isis_data_copier.config import BYTES_PER_GB, ConfigError, load_config
from isis_data_copier.copier import (
    HDF5_MAGIC_BYTES,
    CopyVerificationError,
    SourceFileNotReadyError,
    check_file_ready,
    copy_and_verify,
    is_valid_hdf5_file,
    sha256_file,
    wait_for_data_file,
)
from isis_data_copier.lastrun import candidate_filenames, parse_lastrun_content
from isis_data_copier.quota import enforce_quota
from isis_data_copier.service import ISISDataCopierService


class TestConfig(unittest.TestCase):
    def test_load_default_repo_config(self) -> None:
        repo_cfg = Path(__file__).resolve().parent.parent / "config" / "config.toml"
        cfg = load_config(repo_cfg)
        self.assertEqual(cfg.poll_interval_seconds, 30.0)
        self.assertEqual(cfg.default_max_size_gb, 500.0)
        self.assertEqual(cfg.file_check_attempts, 5)
        self.assertEqual(cfg.file_check_interval_seconds, 5.0)
        self.assertEqual(cfg.file_stability_seconds, 2.0)
        names = [i.name for i in cfg.instruments]
        self.assertEqual(names, ["LARMOR", "SANS2D", "ZOOM"])
        self.assertEqual([i.name for i in cfg.enabled_instruments], ["LARMOR"])
        larmor = cfg.instruments[0]
        self.assertEqual(larmor.lastrun_file, Path("/ISISData/LARMOR/Instrument/logs/lastrun.txt"))
        self.assertEqual(larmor.archive_dir, Path("/ISISData/LARMOR/Instrument/data/cycle_26_4"))
        self.assertEqual(larmor.local_dir, Path("/LocalData/LARMOR"))
        self.assertEqual(larmor.max_size_bytes, 500 * BYTES_PER_GB)

    def test_duplicate_instrument_names_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "bad.toml"
            cfg_path.write_text(
                """
                [[instruments]]
                name = "LARMOR"
                lastrun_file = "/a"
                archive_dir = "/b"
                local_dir = "/c"

                [[instruments]]
                name = "larmor"
                lastrun_file = "/d"
                archive_dir = "/e"
                local_dir = "/f"
                """,
                encoding="utf-8",
            )
            with self.assertRaises(ConfigError):
                load_config(cfg_path)

    def test_invalid_poll_interval_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "bad.toml"
            cfg_path.write_text(
                """
                [service]
                poll_interval_seconds = 0

                [[instruments]]
                name = "LARMOR"
                lastrun_file = "/a"
                archive_dir = "/b"
                local_dir = "/c"
                """,
                encoding="utf-8",
            )
            with self.assertRaises(ConfigError):
                load_config(cfg_path)

    def test_invalid_file_check_attempts_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "bad.toml"
            cfg_path.write_text(
                """
                [service]
                file_check_attempts = 0

                [[instruments]]
                name = "LARMOR"
                lastrun_file = "/a"
                archive_dir = "/b"
                local_dir = "/c"
                """,
                encoding="utf-8",
            )
            with self.assertRaises(ConfigError):
                load_config(cfg_path)

    def test_overlapping_local_and_archive_dirs_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / "bad.toml"
            # Identical paths
            cfg_path.write_text(
                f"""
                [[instruments]]
                name = "LARMOR"
                lastrun_file = "{(root / 'lastrun.txt').as_posix()}"
                archive_dir = "{(root / 'data').as_posix()}"
                local_dir = "{(root / 'data').as_posix()}"
                """,
                encoding="utf-8",
            )
            with self.assertRaises(ConfigError):
                load_config(cfg_path)

            # Subdirectory path
            cfg_path.write_text(
                f"""
                [[instruments]]
                name = "LARMOR"
                lastrun_file = "{(root / 'lastrun.txt').as_posix()}"
                archive_dir = "{(root / 'data').as_posix()}"
                local_dir = "{(root / 'data' / 'sub').as_posix()}"
                """,
                encoding="utf-8",
            )
            with self.assertRaises(ConfigError):
                load_config(cfg_path)


class TestLastRunParsing(unittest.TestCase):
    def test_plain_zero_padded_number(self) -> None:
        info = parse_lastrun_content("00087654\n")
        self.assertIsNotNone(info)
        assert info is not None
        self.assertEqual(info.run_number, "00087654")

    def test_plain_unpadded_number(self) -> None:
        info = parse_lastrun_content("  87654  ")
        self.assertIsNotNone(info)
        assert info is not None
        self.assertEqual(info.run_number, "87654")

    def test_ibex_multicolumn_format(self) -> None:
        info = parse_lastrun_content("LARMOR 00087654 0\n")
        self.assertIsNotNone(info)
        assert info is not None
        self.assertEqual(info.run_number, "00087654")

    def test_prefixed_token(self) -> None:
        info = parse_lastrun_content("LARMOR00087654")
        self.assertIsNotNone(info)
        assert info is not None
        self.assertEqual(info.run_number, "00087654")

    def test_empty_returns_none(self) -> None:
        self.assertIsNone(parse_lastrun_content("   \n  "))

    def test_candidate_filenames(self) -> None:
        self.assertEqual(
            candidate_filenames("LARMOR", "87654", digits=8, extension=".nxs"),
            [
                "LARMOR00087654.nxs",
                "LARMOR87654.nxs",
                "larmor00087654.nxs",
                "larmor87654.nxs",
            ],
        )
        self.assertEqual(
            candidate_filenames("SANS2D", "00087654", digits=8, extension=".nxs"),
            [
                "SANS2D00087654.nxs",
                "SANS2D87654.nxs",
                "sans2d00087654.nxs",
                "sans2d87654.nxs",
            ],
        )


class TestCopier(unittest.TestCase):
    def test_copy_and_verify_success_and_skip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "archive" / "LARMOR00012345.nxs"
            src.parent.mkdir(parents=True)
            payload = b"NeXus-test-payload-" * 5000
            src.write_bytes(payload)
            os.utime(src, (1_700_000_000, 1_700_000_000))

            dest_dir = root / "local"
            result = copy_and_verify(src, dest_dir, chunk_size=1024)
            self.assertFalse(result.skipped)
            self.assertEqual(result.destination, dest_dir / "LARMOR00012345.nxs")
            self.assertEqual(result.size_bytes, len(payload))
            self.assertEqual(result.destination.read_bytes(), payload)
            self.assertEqual(int(result.destination.stat().st_mtime), 1_700_000_000)

            # Second call should recognize identical file and skip copy.
            second = copy_and_verify(src, dest_dir, chunk_size=1024)
            self.assertTrue(second.skipped)
            self.assertEqual(second.sha256, result.sha256)

    def test_verification_failure_cleans_up_temp_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "LARMOR00012345.nxs"
            src.write_bytes(b"hello world")
            dest_dir = root / "local"

            with patch(
                "isis_data_copier.copier.sha256_file",
                return_value=("0" * 64, 11),
            ):
                with self.assertRaises(CopyVerificationError):
                    copy_and_verify(src, dest_dir)

            # Ensure no leftover .part files or partial destination file exist.
            self.assertEqual(list(dest_dir.iterdir()), [])

    def test_rejects_empty_source_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "LARMOR00012345.nxs"
            src.write_bytes(b"")
            dest_dir = root / "local"

            with self.assertRaises(SourceFileNotReadyError):
                check_file_ready(src, stability_seconds=0.01)

            with self.assertRaises(SourceFileNotReadyError):
                copy_and_verify(src, dest_dir)

            self.assertFalse((dest_dir / src.name).exists())

    def test_check_file_ready_detects_file_still_being_written(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "LARMOR00012345.nxs"
            src.write_bytes(b"partial-data")

            class WritingEvent(threading.Event):
                def wait(self, timeout: float | None = None) -> bool:
                    # Simulate another process appending while stability check waits
                    with src.open("ab") as fh:
                        fh.write(b"-more-bytes")
                    return False

            with self.assertRaises(SourceFileNotReadyError):
                check_file_ready(src, stability_seconds=0.05, stop_event=WritingEvent())

    def test_check_file_ready_succeeds_for_stable_non_empty_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "LARMOR00012345.nxs"
            src.write_bytes(b"complete-nexus-data")
            self.assertTrue(check_file_ready(src, stability_seconds=0.02))

    def test_is_valid_hdf5_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bad_file = Path(tmp) / "bad.nxs"
            bad_file.write_bytes(b"not-an-hdf5-file")
            self.assertFalse(is_valid_hdf5_file(bad_file))

            # Test real HDF5 file creation
            good_file = Path(tmp) / "good.nxs"
            try:
                import h5py
                with h5py.File(good_file, "w") as f:
                    entry = f.create_group("entry")
                    entry.attrs["NX_class"] = "NXentry"
                self.assertTrue(is_valid_hdf5_file(good_file))
            except ImportError:
                good_file.write_bytes(HDF5_MAGIC_BYTES + b"\x00" * 100)
                self.assertTrue(is_valid_hdf5_file(good_file))

    def test_copy_and_verify_with_nexus_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bad_src = root / "LARMOR00012345.nxs"
            bad_src.write_bytes(b"corrupt-data-not-hdf5")
            dest_dir = root / "dest"

            # Fails when verify_nexus=True
            with self.assertRaises(CopyVerificationError):
                copy_and_verify(bad_src, dest_dir, verify_nexus=True)

            # Succeeds when verify_nexus=False (default behavior)
            result = copy_and_verify(bad_src, dest_dir, verify_nexus=False)
            self.assertTrue(result.destination.is_file())

    def test_wait_for_data_file_rechecks_5_times_every_5s(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            archive_dir = Path(tmp)
            waits: list[float | None] = []
            missing_calls: list[tuple[int, int]] = []

            class RecordingEvent(threading.Event):
                def wait(self, timeout: float | None = None) -> bool:
                    waits.append(timeout)
                    return False

            found = wait_for_data_file(
                archive_dir=archive_dir,
                filenames=["LARMOR00012345.nxs"],
                max_attempts=5,
                interval_seconds=5.0,
                stop_event=RecordingEvent(),
                on_missing=lambda attempt, total: missing_calls.append((attempt, total)),
            )

            self.assertIsNone(found)
            self.assertEqual(missing_calls, [(1, 5), (2, 5), (3, 5), (4, 5), (5, 5)])
            self.assertEqual(waits, [5.0, 5.0, 5.0, 5.0])

    def test_wait_for_data_file_succeeds_when_file_appears_on_retry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            archive_dir = Path(tmp)
            target = archive_dir / "LARMOR00012345.nxs"
            waits: list[float | None] = []

            class DelayedCreateEvent(threading.Event):
                def wait(self, timeout: float | None = None) -> bool:
                    waits.append(timeout)
                    if len(waits) == 2:
                        target.write_bytes(b"arrived-on-attempt-3")
                    return False

            found = wait_for_data_file(
                archive_dir=archive_dir,
                filenames=["LARMOR00012345.nxs"],
                max_attempts=5,
                interval_seconds=5.0,
                stop_event=DelayedCreateEvent(),
            )

            self.assertEqual(found, target)
            self.assertEqual(waits, [5.0, 5.0])


class TestQuota(unittest.TestCase):
    def test_deletes_oldest_files_first(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            local_dir = Path(tmp) / "LARMOR"
            local_dir.mkdir()

            f1 = local_dir / "LARMOR00000001.nxs"
            f2 = local_dir / "LARMOR00000002.nxs"
            f3 = local_dir / "LARMOR00000003.nxs"

            for f, mtime in ((f1, 1000), (f2, 2000), (f3, 3000)):
                f.write_bytes(b"x" * 1000)
                os.utime(f, (mtime, mtime))

            result = enforce_quota(local_dir, max_bytes=2000)
            self.assertEqual(result.initial_bytes, 3000)
            self.assertEqual(result.final_bytes, 2000)
            self.assertEqual(result.deleted_files, (f1,))
            self.assertFalse(f1.exists())
            self.assertTrue(f2.exists())
            self.assertTrue(f3.exists())

    def test_protects_newly_copied_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            local_dir = Path(tmp) / "ZOOM"
            local_dir.mkdir()

            f_old = local_dir / "ZOOM00000001.nxs"
            f_new = local_dir / "ZOOM00000002.nxs"
            f_old.write_bytes(b"a" * 500)
            f_new.write_bytes(b"b" * 1500)
            os.utime(f_old, (1000, 1000))
            os.utime(f_new, (2000, 2000))

            result = enforce_quota(local_dir, max_bytes=1000, protected_files={f_new})
            self.assertEqual(result.deleted_files, (f_old,))
            self.assertFalse(f_old.exists())
            self.assertTrue(f_new.exists())

    def test_quota_preserves_non_dataset_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            local_dir = Path(tmp) / "LARMOR"
            local_dir.mkdir()

            nxs_old = local_dir / "LARMOR00000001.nxs"
            nxs_new = local_dir / "LARMOR00000002.nxs"
            script_file = local_dir / "run_reduction.py"
            notes_file = local_dir / "README.txt"

            nxs_old.write_bytes(b"x" * 1500)
            nxs_new.write_bytes(b"y" * 1500)
            script_file.write_bytes(b"# python reduction script\n" * 50)
            notes_file.write_bytes(b"important beamline notes\n" * 50)

            os.utime(nxs_old, (1000, 1000))
            os.utime(script_file, (1000, 1000))  # Oldest file, but non-dataset!
            os.utime(nxs_new, (2000, 2000))

            # Limit is 2000 bytes. With allowed_extensions=(".nxs",), script_file is preserved!
            result = enforce_quota(
                local_dir,
                max_bytes=2000,
                allowed_extensions=(".nxs",),
            )

            self.assertIn(nxs_old, result.deleted_files)
            self.assertNotIn(script_file, result.deleted_files)
            self.assertTrue(script_file.exists())
            self.assertTrue(notes_file.exists())

    def test_quota_cleans_stale_orphaned_part_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            local_dir = Path(tmp) / "LARMOR"
            local_dir.mkdir()

            stale_part = local_dir / ".LARMOR00000001.nxs.part.9999.12345"
            active_part = local_dir / ".LARMOR00000002.nxs.part.9999.67890"

            stale_part.write_bytes(b"half-copied-abandoned")
            active_part.write_bytes(b"half-copied-in-progress")

            old_time = time.time() - 7200  # 2 hours old
            os.utime(stale_part, (old_time, old_time))

            enforce_quota(
                local_dir,
                max_bytes=1000000,
                stale_part_max_age_seconds=3600.0,
            )

            self.assertFalse(stale_part.exists())
            self.assertTrue(active_part.exists())

    def test_quota_cleans_empty_subdirectories(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            local_dir = Path(tmp) / "LARMOR"
            subdir = local_dir / "cycle_26_4"
            subdir.mkdir(parents=True)

            f = subdir / "LARMOR00000001.nxs"
            f.write_bytes(b"x" * 2000)
            os.utime(f, (1000, 1000))

            enforce_quota(local_dir, max_bytes=500)
            self.assertFalse(f.exists())
            self.assertFalse(subdir.exists())

    def test_quota_respects_min_retention_seconds(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            local_dir = Path(tmp) / "LARMOR"
            local_dir.mkdir()

            f_ancient = local_dir / "LARMOR00000001.nxs"
            f_recent = local_dir / "LARMOR00000002.nxs"

            f_ancient.write_bytes(b"a" * 1500)
            f_recent.write_bytes(b"b" * 1500)

            now = time.time()
            os.utime(f_ancient, (now - 10000, now - 10000))  # 10,000s old
            os.utime(f_recent, (now - 100, now - 100))        # 100s old

            # Limit is 1000 bytes. With min_retention_seconds=3600 (1 hour),
            # f_recent is protected even though total bytes (3000) > max_bytes (1000)
            result = enforce_quota(
                local_dir,
                max_bytes=1000,
                min_retention_seconds=3600.0,
            )

            self.assertEqual(result.deleted_files, (f_ancient,))
            self.assertFalse(f_ancient.exists())
            self.assertTrue(f_recent.exists())


class TestServiceEndToEnd(unittest.TestCase):
    def test_multi_instrument_watch_copy_and_quota(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_file = root / "state.json"

            # Set up LARMOR and SANS2D directories
            instruments = {}
            for name in ("LARMOR", "SANS2D", "ZOOM"):
                lastrun = root / "ISISData" / name / "Instrument" / "logs" / "lastrun.txt"
                archive = root / "ISISData" / name / "Instrument" / "data" / "cycle_26_4"
                local = root / "LocalData" / name
                lastrun.parent.mkdir(parents=True)
                archive.mkdir(parents=True)
                local.mkdir(parents=True)
                lastrun.write_text("00000100\n", encoding="utf-8")
                instruments[name] = (lastrun, archive, local)

            # Tiny max_size_gb (~2000 bytes) to trigger quota cleanup during test
            tiny_gb = 2000 / BYTES_PER_GB
            cfg_path = root / "config.toml"
            cfg_path.write_text(
                f"""
                [service]
                poll_interval_seconds = 1
                cleanup_interval_seconds = 1
                state_file = "{state_file.as_posix()}"
                copy_on_startup = false
                file_check_attempts = 5
                file_check_interval_seconds = 5
                file_stability_seconds = 0.05
                copy_retries = 0

                [[instruments]]
                name = "LARMOR"
                enabled = true
                lastrun_file = "{instruments['LARMOR'][0].as_posix()}"
                archive_dir = "{instruments['LARMOR'][1].as_posix()}"
                local_dir = "{instruments['LARMOR'][2].as_posix()}"
                max_size_gb = {tiny_gb}

                [[instruments]]
                name = "SANS2D"
                enabled = true
                lastrun_file = "{instruments['SANS2D'][0].as_posix()}"
                archive_dir = "{instruments['SANS2D'][1].as_posix()}"
                local_dir = "{instruments['SANS2D'][2].as_posix()}"
                max_size_gb = {tiny_gb}

                [[instruments]]
                name = "ZOOM"
                enabled = true
                lastrun_file = "{instruments['ZOOM'][0].as_posix()}"
                archive_dir = "{instruments['ZOOM'][1].as_posix()}"
                local_dir = "{instruments['ZOOM'][2].as_posix()}"
                max_size_gb = {tiny_gb}
                """,
                encoding="utf-8",
            )

            # Pre-seed an old file in LARMOR local_dir
            old_larmor = instruments["LARMOR"][2] / "LARMOR00000099.nxs"
            old_larmor.write_bytes(b"o" * 1500)
            os.utime(old_larmor, (1000, 1000))

            cfg = load_config(cfg_path)
            svc = ISISDataCopierService(cfg, config_path=cfg_path)

            # First poll establishes baseline without copying
            svc.run_once(check_quotas=True)
            self.assertTrue(old_larmor.exists())

            # Now simulate new completed runs on LARMOR (101) and SANS2D (102)
            larmor_nxs = instruments["LARMOR"][1] / "LARMOR00000101.nxs"
            larmor_nxs.write_bytes(b"n" * 1200)
            os.utime(larmor_nxs, (2000, 2000))
            instruments["LARMOR"][0].write_text("00000101\n", encoding="utf-8")

            sans2d_nxs = instruments["SANS2D"][1] / "SANS2D00000101.nxs"
            sans2d_nxs.write_bytes(b"s" * 900)
            instruments["SANS2D"][0].write_text("SANS2D 101 0\n", encoding="utf-8")

            svc.run_once(check_quotas=True)

            copied_larmor = instruments["LARMOR"][2] / "LARMOR00000101.nxs"
            copied_sans2d = instruments["SANS2D"][2] / "SANS2D00000101.nxs"

            self.assertTrue(copied_larmor.is_file())
            self.assertEqual(sha256_file(copied_larmor), sha256_file(larmor_nxs))
            # Quota (2000 bytes) should have deleted the older 1500-byte LARMOR file
            self.assertFalse(old_larmor.exists())

            self.assertTrue(copied_sans2d.is_file())
            self.assertEqual(sha256_file(copied_sans2d), sha256_file(sans2d_nxs))

            # Validate CLI --validate-config works
            exit_code = cli_main(["--config", str(cfg_path), "--validate-config"])
            self.assertEqual(exit_code, 0)

    def test_service_rechecks_missing_file_and_waits_for_non_empty_stable_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            lastrun = root / "lastrun.txt"
            archive = root / "archive"
            local = root / "local"
            state_file = root / "state.json"
            archive.mkdir()
            local.mkdir()
            lastrun.write_text("00000100\n", encoding="utf-8")

            cfg_path = root / "config.toml"
            cfg_path.write_text(
                f"""
                [service]
                state_file = "{state_file.as_posix()}"
                copy_on_startup = false
                file_check_attempts = 5
                file_check_interval_seconds = 5
                file_stability_seconds = 2
                copy_retries = 3
                copy_retry_delay_seconds = 5

                [[instruments]]
                name = "LARMOR"
                enabled = true
                lastrun_file = "{lastrun.as_posix()}"
                archive_dir = "{archive.as_posix()}"
                local_dir = "{local.as_posix()}"
                """,
                encoding="utf-8",
            )

            cfg = load_config(cfg_path)
            target_nxs = archive / "LARMOR00000101.nxs"
            waits: list[float | None] = []

            class SimulatedEvent(threading.Event):
                def wait(self, timeout: float | None = None) -> bool:
                    waits.append(timeout)
                    # Wait 1 & 2: file still missing -> create empty file before attempt 3
                    if len(waits) == 2:
                        target_nxs.write_bytes(b"")
                    # Wait 3: retry delay after empty file detected -> start writing data
                    elif len(waits) == 3:
                        target_nxs.write_bytes(b"initial-chunk")
                    # Wait 4: stability window while still being written -> append more data
                    elif len(waits) == 4:
                        with target_nxs.open("ab") as fh:
                            fh.write(b"-final-chunk")
                    # Wait 5: retry delay after active write detected -> no more writes
                    # Wait 6: stability window -> file is now stable and ready!
                    return False

            svc = ISISDataCopierService(cfg, config_path=cfg_path, stop_event=SimulatedEvent())
            # Baseline poll
            svc.run_once(check_quotas=False)

            # Trigger new run before the file exists
            lastrun.write_text("00000101\n", encoding="utf-8")
            result = svc.poll_instrument(cfg.enabled_instruments[0])

            self.assertIsNotNone(result)
            assert result is not None
            self.assertEqual(result.destination, local / "LARMOR00000101.nxs")
            self.assertEqual(result.destination.read_bytes(), b"initial-chunk-final-chunk")
            # 2 missing-file waits (5s, 5s), empty-file retry wait (5s),
            # stability wait (2s), active-write retry wait (5s), final stability wait (2s)
            self.assertEqual(waits, [5.0, 5.0, 5.0, 2.0, 5.0, 2.0])

    def test_catchup_missed_runs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            lastrun = root / "lastrun.txt"
            archive = root / "archive"
            local = root / "local"
            state_file = root / "state.json"
            archive.mkdir()
            local.mkdir()
            lastrun.write_text("00000100\n", encoding="utf-8")

            cfg_path = root / "config.toml"
            cfg_path.write_text(
                f"""
                [service]
                state_file = "{state_file.as_posix()}"
                copy_on_startup = false
                file_stability_seconds = 0.01
                copy_retries = 0

                [[instruments]]
                name = "LARMOR"
                enabled = true
                lastrun_file = "{lastrun.as_posix()}"
                archive_dir = "{archive.as_posix()}"
                local_dir = "{local.as_posix()}"
                max_catchup_runs = 50
                """,
                encoding="utf-8",
            )

            cfg = load_config(cfg_path)
            svc = ISISDataCopierService(cfg, config_path=cfg_path)
            svc.run_once(check_quotas=False)

            # Pre-seed archive files for runs 101, 102, 103
            for r in (101, 102, 103):
                f = archive / f"LARMOR00000{r}.nxs"
                f.write_bytes(f"run-{r}-data".encode())

            # Advance lastrun directly to 103 (skipping past 101 and 102)
            lastrun.write_text("00000103\n", encoding="utf-8")
            svc.run_once(check_quotas=False)

            # Assert all three files were caught up and copied
            for r in (101, 102, 103):
                dest = local / f"LARMOR00000{r}.nxs"
                self.assertTrue(dest.is_file(), f"Run {r} was not caught up")
                self.assertEqual(dest.read_bytes(), f"run-{r}-data".encode())

            saved = svc.state.get("LARMOR")
            self.assertIsNotNone(saved)
            assert saved is not None
            self.assertEqual(saved.last_run_number, "00000103")

    def test_catchup_respects_max_catchup_runs_limit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            lastrun = root / "lastrun.txt"
            archive = root / "archive"
            local = root / "local"
            state_file = root / "state.json"
            archive.mkdir()
            local.mkdir()
            lastrun.write_text("00000100\n", encoding="utf-8")

            cfg_path = root / "config.toml"
            cfg_path.write_text(
                f"""
                [service]
                state_file = "{state_file.as_posix()}"
                copy_on_startup = false
                file_stability_seconds = 0.01
                copy_retries = 0

                [[instruments]]
                name = "LARMOR"
                enabled = true
                lastrun_file = "{lastrun.as_posix()}"
                archive_dir = "{archive.as_posix()}"
                local_dir = "{local.as_posix()}"
                max_catchup_runs = 2
                """,
                encoding="utf-8",
            )

            cfg = load_config(cfg_path)
            svc = ISISDataCopierService(cfg, config_path=cfg_path)
            svc.run_once(check_quotas=False)

            # Pre-seed archive files for runs 101, 102, 103, 104, 105
            for r in range(101, 106):
                f = archive / f"LARMOR00000{r}.nxs"
                f.write_bytes(f"run-{r}-data".encode())

            # Advance lastrun to 105 (gap of 5, max_catchup_runs is 2 -> copies 104, 105)
            lastrun.write_text("00000105\n", encoding="utf-8")
            svc.run_once(check_quotas=False)

            self.assertFalse((local / "LARMOR00000101.nxs").exists())
            self.assertFalse((local / "LARMOR00000102.nxs").exists())
            self.assertFalse((local / "LARMOR00000103.nxs").exists())
            self.assertTrue((local / "LARMOR00000104.nxs").exists())
            self.assertTrue((local / "LARMOR00000105.nxs").exists())

    def test_catchup_with_start_run_number_on_startup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            lastrun = root / "lastrun.txt"
            archive = root / "archive"
            local = root / "local"
            state_file = root / "state.json"
            archive.mkdir()
            local.mkdir()
            lastrun.write_text("00000103\n", encoding="utf-8")

            cfg_path = root / "config.toml"
            cfg_path.write_text(
                f"""
                [service]
                state_file = "{state_file.as_posix()}"
                copy_on_startup = false
                file_stability_seconds = 0.01
                copy_retries = 0

                [[instruments]]
                name = "LARMOR"
                enabled = true
                lastrun_file = "{lastrun.as_posix()}"
                archive_dir = "{archive.as_posix()}"
                local_dir = "{local.as_posix()}"
                start_run_number = 101
                """,
                encoding="utf-8",
            )

            for r in (101, 102, 103):
                f = archive / f"LARMOR00000{r}.nxs"
                f.write_bytes(f"run-{r}-data".encode())

            cfg = load_config(cfg_path)
            svc = ISISDataCopierService(cfg, config_path=cfg_path)
            svc.run_once(check_quotas=False)

            self.assertTrue((local / "LARMOR00000101.nxs").exists())
            self.assertTrue((local / "LARMOR00000102.nxs").exists())
            self.assertTrue((local / "LARMOR00000103.nxs").exists())

    def test_concurrent_polling_multiple_instruments(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            l_lastrun = root / "l_lastrun.txt"
            l_archive = root / "l_archive"
            l_local = root / "l_local"
            s_lastrun = root / "s_lastrun.txt"
            s_archive = root / "s_archive"
            s_local = root / "s_local"
            state_file = root / "state.json"

            l_archive.mkdir()
            l_local.mkdir()
            s_archive.mkdir()
            s_local.mkdir()

            l_lastrun.write_text("00000101\n", encoding="utf-8")
            s_lastrun.write_text("00000201\n", encoding="utf-8")

            (l_archive / "LARMOR00000101.nxs").write_bytes(b"larmor-data")
            (s_archive / "SANS2D00000201.nxs").write_bytes(b"sans2d-data")

            cfg_path = root / "config.toml"
            cfg_path.write_text(
                f"""
                [service]
                state_file = "{state_file.as_posix()}"
                copy_on_startup = true
                file_stability_seconds = 0.01
                copy_retries = 0

                [[instruments]]
                name = "LARMOR"
                enabled = true
                lastrun_file = "{l_lastrun.as_posix()}"
                archive_dir = "{l_archive.as_posix()}"
                local_dir = "{l_local.as_posix()}"

                [[instruments]]
                name = "SANS2D"
                enabled = true
                lastrun_file = "{s_lastrun.as_posix()}"
                archive_dir = "{s_archive.as_posix()}"
                local_dir = "{s_local.as_posix()}"
                """,
                encoding="utf-8",
            )

            cfg = load_config(cfg_path)
            svc = ISISDataCopierService(cfg, config_path=cfg_path)
            svc.run_once(check_quotas=False)

            self.assertTrue((l_local / "LARMOR00000101.nxs").is_file())
            self.assertTrue((s_local / "SANS2D00000201.nxs").is_file())

    def test_request_reload_wakes_sleep_immediately(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / "config.toml"
            cfg_path.write_text(
                f"""
                [service]
                poll_interval_seconds = 60
                state_file = "{(root / 'state.json').as_posix()}"
                log_level = "INFO"

                [[instruments]]
                name = "LARMOR"
                enabled = true
                lastrun_file = "{(root / 'lastrun.txt').as_posix()}"
                archive_dir = "{(root / 'archive').as_posix()}"
                local_dir = "{(root / 'local').as_posix()}"
                """,
                encoding="utf-8",
            )
            cfg = load_config(cfg_path)
            svc = ISISDataCopierService(cfg, config_path=cfg_path)

            self.assertFalse(svc._wake_event.is_set())
            svc.request_reload()
            self.assertTrue(svc._wake_event.is_set())
            self.assertTrue(svc._reload_requested.is_set())

            # Now update config and verify reload executes
            cfg_path.write_text(
                f"""
                [service]
                poll_interval_seconds = 10
                state_file = "{(root / 'state.json').as_posix()}"
                log_level = "DEBUG"

                [[instruments]]
                name = "LARMOR"
                enabled = true
                lastrun_file = "{(root / 'lastrun.txt').as_posix()}"
                archive_dir = "{(root / 'archive').as_posix()}"
                local_dir = "{(root / 'local').as_posix()}"
                """,
                encoding="utf-8",
            )
            svc._maybe_reload_config()
            self.assertEqual(svc.config.poll_interval_seconds, 10.0)
            self.assertEqual(svc.config.log_level, "DEBUG")
            self.assertFalse(svc._reload_requested.is_set())


if __name__ == "__main__":
    unittest.main()
