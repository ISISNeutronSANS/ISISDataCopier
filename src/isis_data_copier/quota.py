"""Local storage quota enforcement (oldest-first deletion)."""

from __future__ import annotations

from dataclasses import dataclass
import logging
import os
from pathlib import Path
import time

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class QuotaResult:
    """Summary of a quota enforcement pass for an instrument directory."""

    directory: Path
    max_bytes: int
    initial_bytes: int
    final_bytes: int
    deleted_files: tuple[Path, ...]


def _is_temp_part_file(filename: str) -> bool:
    return filename.startswith(".") and ".part." in filename


def enforce_quota(
    local_dir: Path,
    max_bytes: int,
    protected_files: set[Path] | None = None,
    allowed_extensions: tuple[str, ...] | None = None,
    stale_part_max_age_seconds: float = 3600.0,
    min_retention_seconds: float = 0.0,
) -> QuotaResult:
    """Enforce a maximum total size on ``local_dir`` by deleting oldest files first.

    Files are ordered by modification time (``st_mtime``) ascending so the oldest
    datasets are removed first. In-progress temporary ``.part`` files and any
    paths in ``protected_files`` are never deleted. Orphaned ``.part`` files
    older than ``stale_part_max_age_seconds`` are cleaned up. If ``allowed_extensions``
    is provided, only files ending with one of those extensions are candidates for deletion.
    """
    if not local_dir.exists():
        return QuotaResult(
            directory=local_dir,
            max_bytes=max_bytes,
            initial_bytes=0,
            final_bytes=0,
            deleted_files=(),
        )

    resolved_local = local_dir.resolve()
    system_roots = {Path("/").resolve()}
    for root_name in ("etc", "var", "home", "root", "usr", "bin"):
        p = Path(f"/{root_name}")
        if p.exists():
            system_roots.add(p.resolve())
    if resolved_local in system_roots:
        raise ValueError(f"Refusing to enforce quota on protected system directory: {local_dir}")

    protected = {p.resolve() for p in (protected_files or set())}
    normalized_exts = (
        {ext.lower() if ext.startswith(".") else f".{ext.lower()}" for ext in allowed_extensions}
        if allowed_extensions is not None
        else None
    )

    now = time.time()
    entries: list[tuple[float, str, Path, int]] = []
    total_bytes = 0

    for root, _dirs, files in os.walk(local_dir):
        root_path = Path(root)
        for name in files:
            file_path = root_path / name
            try:
                if file_path.is_symlink():
                    continue
                st = file_path.stat()
            except OSError:
                continue

            if _is_temp_part_file(name):
                # Check for abandoned/stale temporary files from crashed runs
                if stale_part_max_age_seconds > 0 and (now - st.st_mtime) > stale_part_max_age_seconds:
                    try:
                        file_path.unlink()
                        logger.info("Removed stale orphaned temporary file: %s", file_path)
                    except OSError:
                        pass
                continue

            total_bytes += st.st_size

            # If extensions are restricted, only consider matching files for deletion
            if normalized_exts is not None and file_path.suffix.lower() not in normalized_exts:
                continue

            # If min_retention_seconds is configured, protect recently created/modified files
            if min_retention_seconds > 0 and (now - st.st_mtime) < min_retention_seconds:
                continue

            entries.append((st.st_mtime, str(file_path), file_path, st.st_size))

    initial_bytes = total_bytes
    if total_bytes <= max_bytes:
        return QuotaResult(
            directory=local_dir,
            max_bytes=max_bytes,
            initial_bytes=initial_bytes,
            final_bytes=total_bytes,
            deleted_files=(),
        )

    # Sort oldest first; break ties deterministically by path string.
    entries.sort(key=lambda item: (item[0], item[1]))

    deleted: list[Path] = []
    for _mtime, _path_str, file_path, size in entries:
        if total_bytes <= max_bytes:
            break
        try:
            if file_path.resolve() in protected:
                continue
            file_path.unlink()
        except OSError as exc:
            logger.warning("Failed to delete %s during quota cleanup: %s", file_path, exc)
            continue
        total_bytes -= size
        deleted.append(file_path)

    # Prune empty subdirectories left behind by deleted datasets
    for root, _dirs, _files in os.walk(local_dir, topdown=False):
        dir_p = Path(root)
        if dir_p != local_dir:
            try:
                if not any(dir_p.iterdir()):
                    dir_p.rmdir()
            except OSError:
                pass

    return QuotaResult(
        directory=local_dir,
        max_bytes=max_bytes,
        initial_bytes=initial_bytes,
        final_bytes=total_bytes,
        deleted_files=tuple(deleted),
    )
