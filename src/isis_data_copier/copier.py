"""File discovery, atomic copying, and SHA-256 verification."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import threading
import time


class CopyVerificationError(RuntimeError):
    """Raised when a copied file fails size or checksum verification."""


class SourceFileNotReadyError(RuntimeError):
    """Raised when a source file is empty or still being written to."""


@dataclass(frozen=True)
class CopyResult:
    """Details of a completed copy operation."""

    source: Path
    destination: Path
    size_bytes: int
    sha256: str
    skipped: bool = False


def find_data_file(archive_dir: Path, filenames: list[str]) -> Path | None:
    """Return the first existing regular file matching ``filenames`` in ``archive_dir``."""
    for name in filenames:
        candidate = archive_dir / name
        if candidate.is_file():
            return candidate
    return None


def wait_for_data_file(
    archive_dir: Path,
    filenames: list[str],
    max_attempts: int = 5,
    interval_seconds: float = 5.0,
    stop_event: threading.Event | None = None,
    on_missing: Callable[[int, int], None] | None = None,
) -> Path | None:
    """Recheck for a matching data file up to ``max_attempts`` times.

    Waits ``interval_seconds`` between attempts when the file does not yet exist.
    Returns the matching ``Path`` as soon as it is found, or ``None`` if not found
    after ``max_attempts`` (or if ``stop_event`` is triggered while waiting).
    """
    for attempt in range(1, max_attempts + 1):
        source_file = find_data_file(archive_dir, filenames)
        if source_file is not None:
            return source_file

        if on_missing is not None:
            on_missing(attempt, max_attempts)

        if attempt < max_attempts:
            if stop_event is not None:
                if stop_event.wait(interval_seconds):
                    return None
            else:
                time.sleep(interval_seconds)

    return None


def check_file_ready(
    source: Path,
    stability_seconds: float = 2.0,
    stop_event: threading.Event | None = None,
) -> bool:
    """Verify ``source`` exists, is non-empty, and is not still being written to.

    Samples file size, modification timestamp, and inode before and after
    ``stability_seconds``. Raises ``FileNotFoundError`` if the file does not
    exist, or ``SourceFileNotReadyError`` if the file is empty or changed during
    the stability window. Returns ``False`` if interrupted by ``stop_event``,
    otherwise ``True``.
    """
    if not source.is_file():
        raise FileNotFoundError(f"Source file does not exist: {source}")

    stat_before = source.stat()
    if stat_before.st_size == 0:
        raise SourceFileNotReadyError(f"Source file is empty (0 bytes): {source}")

    if stability_seconds > 0:
        if stop_event is not None:
            if stop_event.wait(stability_seconds):
                return False
        else:
            time.sleep(stability_seconds)

        if not source.is_file():
            raise FileNotFoundError(f"Source file no longer exists: {source}")

        stat_after = source.stat()
        if stat_after.st_size == 0:
            raise SourceFileNotReadyError(f"Source file is empty (0 bytes): {source}")

        if (
            stat_after.st_size != stat_before.st_size
            or stat_after.st_mtime_ns != stat_before.st_mtime_ns
            or stat_after.st_ino != stat_before.st_ino
        ):
            raise SourceFileNotReadyError(
                f"Source file {source} is still being written to "
                f"(size {stat_before.st_size} -> {stat_after.st_size} bytes, "
                f"mtime_ns {stat_before.st_mtime_ns} -> {stat_after.st_mtime_ns})"
            )

    return True


def sha256_file(path: Path, chunk_size: int = 4 * 1024 * 1024) -> tuple[str, int]:
    """Compute SHA-256 hex digest and total byte size of a file."""
    digest = hashlib.sha256()
    total_bytes = 0
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(chunk_size)
            if not chunk:
                break
            digest.update(chunk)
            total_bytes += len(chunk)
    return digest.hexdigest(), total_bytes


HDF5_MAGIC_BYTES = b"\x89HDF\r\n\x1a\n"


def is_valid_hdf5_file(path: Path) -> bool:
    """Verify that path has a valid HDF5 magic header, and if h5py is available, can be opened."""
    try:
        with path.open("rb") as fh:
            magic = fh.read(8)
            if magic != HDF5_MAGIC_BYTES:
                return False
    except OSError:
        return False

    try:
        import h5py
        with h5py.File(path, "r") as h5_file:
            _ = list(h5_file.keys())
        return True
    except ImportError:
        # h5py is not installed; magic header check passed
        return True
    except Exception:
        # File is corrupt or incomplete according to h5py
        return False


def copy_and_verify(
    source: Path,
    dest_dir: Path,
    chunk_size: int = 4 * 1024 * 1024,
    verify_nexus: bool = False,
) -> CopyResult:
    """Copy ``source`` into ``dest_dir`` atomically and verify with SHA-256.

    1. If the destination file already exists with identical size and SHA-256,
       skip copying and return ``skipped=True``.
    2. Otherwise stream ``source`` into a temporary ``.part`` file in ``dest_dir``
       while hashing the source bytes, fsync the temporary file, then re-read
       the temporary file from disk to verify size and SHA-256.
    3. If ``verify_nexus`` is True and file is a NeXus dataset, verify HDF5 validity.
    4. Preserve source modification time and atomically rename into place.
    """
    if not source.is_file():
        raise FileNotFoundError(f"Source file does not exist: {source}")

    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_path = dest_dir / source.name

    src_stat_before = source.stat()
    if src_stat_before.st_size == 0:
        raise SourceFileNotReadyError(f"Source file is empty (0 bytes): {source}")

    if dest_path.is_file() and dest_path.stat().st_size == src_stat_before.st_size:
        src_hash, src_size = sha256_file(source, chunk_size=chunk_size)
        dest_hash, dest_size = sha256_file(dest_path, chunk_size=chunk_size)
        if src_size == dest_size and src_hash == dest_hash:
            return CopyResult(
                source=source,
                destination=dest_path,
                size_bytes=dest_size,
                sha256=dest_hash,
                skipped=True,
            )

    tmp_name = f".{source.name}.part.{os.getpid()}.{time.monotonic_ns()}"
    tmp_path = dest_dir / tmp_name

    try:
        src_hasher = hashlib.sha256()
        bytes_copied = 0

        with source.open("rb") as src_fh, tmp_path.open("wb") as dst_fh:
            while True:
                chunk = src_fh.read(chunk_size)
                if not chunk:
                    break
                dst_fh.write(chunk)
                src_hasher.update(chunk)
                bytes_copied += len(chunk)
            dst_fh.flush()
            os.fsync(dst_fh.fileno())

        src_stat_after = source.stat()
        if bytes_copied == 0:
            raise SourceFileNotReadyError(f"Source file is empty (0 bytes): {source}")
        if (
            src_stat_after.st_size != bytes_copied
            or src_stat_after.st_mtime_ns != src_stat_before.st_mtime_ns
            or src_stat_after.st_ino != src_stat_before.st_ino
        ):
            raise CopyVerificationError(
                f"Source file {source} changed during copy "
                f"(read {bytes_copied} bytes, current size {src_stat_after.st_size} bytes)"
            )

        src_digest = src_hasher.hexdigest()
        dest_digest, dest_size = sha256_file(tmp_path, chunk_size=chunk_size)

        if dest_size != bytes_copied or dest_digest != src_digest:
            raise CopyVerificationError(
                f"Verification failed for {dest_path}: "
                f"expected size={bytes_copied} sha256={src_digest}, "
                f"got size={dest_size} sha256={dest_digest}"
            )

        if verify_nexus and (source.suffix.lower() in {".nxs", ".h5", ".hdf5"}):
            if not is_valid_hdf5_file(tmp_path):
                raise CopyVerificationError(
                    f"NeXus/HDF5 container validation failed for {dest_path}"
                )

        os.utime(tmp_path, (src_stat_after.st_atime, src_stat_after.st_mtime))
        os.replace(tmp_path, dest_path)

        return CopyResult(
            source=source,
            destination=dest_path,
            size_bytes=dest_size,
            sha256=dest_digest,
            skipped=False,
        )
    except Exception:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise
