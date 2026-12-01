"""File discovery, atomic copying, and SHA-256 verification."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import time


class CopyVerificationError(RuntimeError):
    """Raised when a copied file fails size or checksum verification."""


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


def copy_and_verify(
    source: Path,
    dest_dir: Path,
    chunk_size: int = 4 * 1024 * 1024,
) -> CopyResult:
    """Copy ``source`` into ``dest_dir`` atomically and verify with SHA-256.

    1. If the destination file already exists with identical size and SHA-256,
       skip copying and return ``skipped=True``.
    2. Otherwise stream ``source`` into a temporary ``.part`` file in ``dest_dir``
       while hashing the source bytes, fsync the temporary file, then re-read
       the temporary file from disk to verify size and SHA-256.
    3. Preserve source modification time and atomically rename into place.
    """
    if not source.is_file():
        raise FileNotFoundError(f"Source file does not exist: {source}")

    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_path = dest_dir / source.name

    src_stat_before = source.stat()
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
        if src_stat_after.st_size != bytes_copied:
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
