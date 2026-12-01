"""Local storage quota enforcement (oldest-first deletion)."""

from __future__ import annotations

from dataclasses import dataclass
import logging
import os
from pathlib import Path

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
) -> QuotaResult:
    """Enforce a maximum total size on ``local_dir`` by deleting oldest files first.

    Files are ordered by modification time (``st_mtime``) ascending so the oldest
    datasets are removed first. In-progress temporary ``.part`` files and any
    paths in ``protected_files`` are never deleted.
    """
    if not local_dir.exists():
        return QuotaResult(
            directory=local_dir,
            max_bytes=max_bytes,
            initial_bytes=0,
            final_bytes=0,
            deleted_files=(),
        )

    protected = {p.resolve() for p in (protected_files or set())}

    entries: list[tuple[float, str, Path, int]] = []
    total_bytes = 0

    for root, _dirs, files in os.walk(local_dir):
        root_path = Path(root)
        for name in files:
            if _is_temp_part_file(name):
                continue
            file_path = root_path / name
            try:
                if file_path.is_symlink():
                    continue
                st = file_path.stat()
            except OSError:
                continue
            total_bytes += st.st_size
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

    return QuotaResult(
        directory=local_dir,
        max_bytes=max_bytes,
        initial_bytes=initial_bytes,
        final_bytes=total_bytes,
        deleted_files=tuple(deleted),
    )
