"""Main polling and quota-enforcement service loop."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import logging
from pathlib import Path
import signal
import threading
import time

from .config import AppConfig, InstrumentConfig, load_config
from .copier import (
    CopyResult,
    CopyVerificationError,
    SourceFileNotReadyError,
    check_file_ready,
    copy_and_verify,
    wait_for_data_file,
)
from .lastrun import candidate_filenames, read_lastrun_file
from .quota import QuotaResult, enforce_quota
from .state import StateStore

logger = logging.getLogger(__name__)


class ISISDataCopierService:
    """Watches configured ISIS instruments, copies & verifies new runs, and enforces quotas."""

    def __init__(
        self,
        config: AppConfig,
        config_path: Path | None = None,
        stop_event: threading.Event | None = None,
    ) -> None:
        self.config = config
        self.config_path = config_path
        self.stop_event = stop_event or threading.Event()
        self._reload_requested = threading.Event()
        self._wake_event = threading.Event()
        self.state = StateStore(config.state_file)
        self.state.load()
        self._last_cleanup_time = 0.0

    def request_stop(self) -> None:
        self.stop_event.set()
        self._wake_event.set()

    def request_reload(self) -> None:
        self._reload_requested.set()
        self._wake_event.set()

    def _maybe_reload_config(self) -> None:
        if not self._reload_requested.is_set():
            return
        self._reload_requested.clear()
        if self.config_path is None:
            logger.warning("Reload requested but no config_path was provided")
            return
        try:
            new_config = load_config(self.config_path)
            logging.getLogger().setLevel(getattr(logging, new_config.log_level, logging.INFO))
            if new_config.state_file != self.config.state_file:
                self.state = StateStore(new_config.state_file)
                self.state.load()
            self.config = new_config
            logger.info(
                "Reloaded configuration from %s (%d enabled instruments, poll=%ss)",
                self.config_path,
                len(self.config.enabled_instruments),
                self.config.poll_interval_seconds,
            )
        except Exception as exc:
            logger.error("Failed to reload configuration from %s: %s", self.config_path, exc)

    def _copy_single_run(
        self,
        inst: InstrumentConfig,
        run_number_str: str,
        raw_content: str,
    ) -> CopyResult | None:
        """Find, verify, copy, and persist state for a single run."""
        candidates = candidate_filenames(
            prefix=inst.effective_prefix,
            run_number=run_number_str,
            digits=inst.run_number_digits,
            extension=inst.file_extension,
        )

        def _log_missing(attempt: int, max_attempts: int) -> None:
            if attempt < max_attempts:
                logger.warning(
                    "[%s] File check %d/%d: data file for run %s not found in %s (tried: %s); rechecking in %.1fs",
                    inst.name,
                    attempt,
                    max_attempts,
                    run_number_str,
                    inst.archive_dir,
                    ", ".join(candidates),
                    self.config.file_check_interval_seconds,
                )
            else:
                logger.error(
                    "[%s] File check %d/%d: data file for run %s not found in %s (tried: %s); giving up for this poll",
                    inst.name,
                    attempt,
                    max_attempts,
                    run_number_str,
                    inst.archive_dir,
                    ", ".join(candidates),
                )

        source_file = wait_for_data_file(
            archive_dir=inst.archive_dir,
            filenames=candidates,
            max_attempts=self.config.file_check_attempts,
            interval_seconds=self.config.file_check_interval_seconds,
            stop_event=self.stop_event,
            on_missing=_log_missing,
        )
        if source_file is None:
            return None

        attempts = self.config.copy_retries + 1
        last_error: Exception | None = None

        for attempt in range(1, attempts + 1):
            try:
                ready = check_file_ready(
                    source=source_file,
                    stability_seconds=self.config.file_stability_seconds,
                    stop_event=self.stop_event,
                )
                if not ready:
                    return None

                result = copy_and_verify(
                    source=source_file,
                    dest_dir=inst.local_dir,
                    chunk_size=self.config.chunk_size_bytes,
                    verify_nexus=inst.verify_nexus_integrity,
                )
                if result.skipped:
                    logger.info(
                        "[%s] %s already present and verified in %s (%d bytes, sha256=%s)",
                        inst.name,
                        source_file.name,
                        inst.local_dir,
                        result.size_bytes,
                        result.sha256[:12],
                    )
                else:
                    logger.info(
                        "[%s] Copied and verified %s -> %s (%d bytes, sha256=%s)",
                        inst.name,
                        result.source,
                        result.destination,
                        result.size_bytes,
                        result.sha256[:12],
                    )

                self.state.update(
                    inst.name,
                    raw_content,
                    run_number_str,
                    copied_file=result.destination,
                )
                self.enforce_instrument_quota(inst, protected_files={result.destination})
                return result
            except (SourceFileNotReadyError, CopyVerificationError, OSError) as exc:
                last_error = exc
                logger.warning(
                    "[%s] Attempt %d/%d failed for %s: %s",
                    inst.name,
                    attempt,
                    attempts,
                    source_file,
                    exc,
                )

            if attempt < attempts:
                if self.stop_event.wait(self.config.copy_retry_delay_seconds):
                    return None

        if last_error is not None:
            logger.error(
                "[%s] Failed to copy/verify run %s after %d attempts: %s",
                inst.name,
                run_number_str,
                attempts,
                last_error,
            )
        return None

    def poll_instrument(self, inst: InstrumentConfig) -> CopyResult | None:
        """Check a single instrument's lastrun.txt and copy/verify data if changed."""
        try:
            info = read_lastrun_file(inst.lastrun_file)
        except FileNotFoundError:
            logger.warning("[%s] lastrun file not found: %s", inst.name, inst.lastrun_file)
            return None
        except OSError as exc:
            logger.warning("[%s] Could not read lastrun file %s: %s", inst.name, inst.lastrun_file, exc)
            return None

        if info is None:
            logger.warning("[%s] lastrun file %s is empty or unparseable", inst.name, inst.lastrun_file)
            return None

        prev = self.state.get(inst.name)

        def _try_int(s: str) -> int | None:
            try:
                return int(s)
            except (ValueError, TypeError):
                return None

        curr_int = _try_int(info.run_number)

        # Startup handling when no saved state exists
        if prev is None:
            if inst.start_run_number is not None and curr_int is not None:
                start_num = max(inst.start_run_number, curr_int - inst.max_catchup_runs + 1)
                runs_to_copy = [
                    f"{r:0{inst.run_number_digits}d}"
                    for r in range(start_num, curr_int + 1)
                ]
                logger.info(
                    "[%s] Initializing with start_run_number=%d; catching up %d run(s) from %d to %d",
                    inst.name,
                    inst.start_run_number,
                    len(runs_to_copy),
                    start_num,
                    curr_int,
                )
            elif not self.config.copy_on_startup:
                self.state.update(inst.name, info.raw_content, info.run_number)
                logger.info(
                    "[%s] Recorded initial baseline lastrun=%s (waiting for next change)",
                    inst.name,
                    info.run_number,
                )
                return None
            else:
                runs_to_copy = [info.run_number]
        else:
            if (
                prev.last_raw_content == info.raw_content
                and prev.last_run_number == info.run_number
            ):
                logger.debug("[%s] No change in lastrun (%s)", inst.name, info.run_number)
                return None

            prev_int = _try_int(prev.last_run_number)
            if prev_int is not None and curr_int is not None:
                if curr_int > prev_int:
                    gap = curr_int - prev_int
                    start_num = max(prev_int + 1, curr_int - inst.max_catchup_runs + 1)
                    if start_num > prev_int + 1:
                        logger.warning(
                            "[%s] Run jump of %d run(s) exceeds max_catchup_runs (%d); catching up from %d to %d",
                            inst.name,
                            gap,
                            inst.max_catchup_runs,
                            start_num,
                            curr_int,
                        )
                    elif gap > 1:
                        logger.info(
                            "[%s] Catching up %d missed run(s) from %d to %d",
                            inst.name,
                            gap,
                            start_num,
                            curr_int,
                        )
                    else:
                        logger.info(
                            "[%s] Detected lastrun change: %s -> %s",
                            inst.name,
                            prev.last_run_number,
                            info.run_number,
                        )
                    runs_to_copy = [
                        f"{r:0{inst.run_number_digits}d}"
                        for r in range(start_num, curr_int + 1)
                    ]
                elif curr_int < prev_int:
                    logger.warning(
                        "[%s] Run number decreased: %s -> %s; processing latest run",
                        inst.name,
                        prev.last_run_number,
                        info.run_number,
                    )
                    runs_to_copy = [info.run_number]
                else:
                    runs_to_copy = [info.run_number]
            else:
                logger.info(
                    "[%s] Detected lastrun change: %s -> %s",
                    inst.name,
                    prev.last_run_number,
                    info.run_number,
                )
                runs_to_copy = [info.run_number]

        last_result: CopyResult | None = None
        for run_str in runs_to_copy:
            if self.stop_event.is_set():
                break
            raw = info.raw_content if run_str == info.run_number else run_str
            res = self._copy_single_run(inst, run_str, raw)
            if res is not None:
                last_result = res

        return last_result

    def enforce_instrument_quota(
        self,
        inst: InstrumentConfig,
        protected_files: set[Path] | None = None,
    ) -> QuotaResult:
        """Enforce the configured local storage limit for a single instrument."""
        result = enforce_quota(
            local_dir=inst.local_dir,
            max_bytes=inst.max_size_bytes,
            protected_files=protected_files,
            allowed_extensions=(inst.file_extension,),
            min_retention_seconds=inst.min_retention_seconds,
        )
        if result.deleted_files:
            freed_bytes = result.initial_bytes - result.final_bytes
            logger.info(
                "[%s] Quota cleanup in %s: deleted %d oldest file(s), freed %.2f MiB "
                "(%.2f GiB -> %.2f GiB, limit %.2f GiB)",
                inst.name,
                inst.local_dir,
                len(result.deleted_files),
                freed_bytes / (1024 ** 2),
                result.initial_bytes / (1024 ** 3),
                result.final_bytes / (1024 ** 3),
                inst.max_size_gb,
            )
            for deleted in result.deleted_files:
                logger.info("[%s] Deleted oldest dataset: %s", inst.name, deleted)
        else:
            logger.debug(
                "[%s] Quota check OK in %s (%.2f GiB / %.2f GiB)",
                inst.name,
                inst.local_dir,
                result.final_bytes / (1024 ** 3),
                inst.max_size_gb,
            )
        return result

    def enforce_all_quotas(self) -> list[QuotaResult]:
        """Run quota enforcement for every enabled instrument."""
        results: list[QuotaResult] = []
        for inst in self.config.enabled_instruments:
            results.append(self.enforce_instrument_quota(inst))
        self._last_cleanup_time = time.monotonic()
        return results

    def run_once(self, check_quotas: bool = True) -> None:
        """Execute a single poll cycle across all enabled instruments."""
        self._maybe_reload_config()
        enabled = self.config.enabled_instruments
        if not enabled or self.stop_event.is_set():
            return

        if len(enabled) == 1:
            self.poll_instrument(enabled[0])
        else:
            with ThreadPoolExecutor(max_workers=len(enabled)) as executor:
                futures = {
                    executor.submit(self.poll_instrument, inst): inst
                    for inst in enabled
                }
                for future in as_completed(futures):
                    try:
                        future.result()
                    except Exception as exc:
                        inst = futures[future]
                        logger.error("[%s] Unexpected error during polling: %s", inst.name, exc)

        if check_quotas and not self.stop_event.is_set():
            now = time.monotonic()
            if (
                self._last_cleanup_time == 0.0
                or (now - self._last_cleanup_time) >= self.config.cleanup_interval_seconds
            ):
                self.enforce_all_quotas()

    def install_signal_handlers(self) -> None:
        """Register SIGTERM, SIGINT, and SIGHUP handlers on the main thread."""
        def _handle_stop(signum: int, _frame: object) -> None:
            logger.info("Received signal %d; shutting down gracefully...", signum)
            self.request_stop()

        def _handle_reload(signum: int, _frame: object) -> None:
            logger.info("Received signal %d; scheduling configuration reload...", signum)
            self.request_reload()

        signal.signal(signal.SIGTERM, _handle_stop)
        signal.signal(signal.SIGINT, _handle_stop)
        if hasattr(signal, "SIGHUP"):
            signal.signal(signal.SIGHUP, _handle_reload)

    def run_forever(self) -> None:
        """Run the polling and quota-enforcement loop until stopped."""
        enabled = self.config.enabled_instruments
        logger.info(
            "Starting ISIS Data Copier service (poll=%ss, cleanup=%ss, instruments=%s)",
            self.config.poll_interval_seconds,
            self.config.cleanup_interval_seconds,
            ", ".join(inst.name for inst in enabled) or "<none>",
        )

        while not self.stop_event.is_set():
            cycle_start = time.monotonic()
            self.run_once(check_quotas=True)
            elapsed = time.monotonic() - cycle_start
            sleep_for = max(0.0, self.config.poll_interval_seconds - elapsed)
            if sleep_for > 0 and not self.stop_event.is_set():
                self._wake_event.wait(sleep_for)
                self._wake_event.clear()

        logger.info("ISIS Data Copier service stopped.")
