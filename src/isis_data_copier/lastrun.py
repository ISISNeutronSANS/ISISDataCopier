"""Parsing utilities for ISIS lastrun.txt files."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re


@dataclass(frozen=True)
class LastRunInfo:
    """Parsed contents of a lastrun.txt file."""

    raw_content: str
    run_number: str


_DIGITS_RE = re.compile(r"^\d+$")
_TRAILING_DIGITS_RE = re.compile(r"(\d+)$")


def parse_lastrun_content(content: str) -> LastRunInfo | None:
    """Extract the run number from the contents of lastrun.txt.

    Supported formats include:
    - Plain run number: ``00087654`` or ``87654``
    - ISIS/IBEX multi-column format: ``LARMOR 00087654 0`` or ``LARMOR 87654``
    - Prefixed token: ``LARMOR00087654``
    """
    cleaned = content.strip()
    if not cleaned:
        return None

    # Use the first non-empty line in case of trailing lines.
    first_line = next((line.strip() for line in cleaned.splitlines() if line.strip()), "")
    if not first_line:
        return None

    tokens = first_line.split()
    if not tokens:
        return None

    # Format 1: First token is purely digits (e.g. "00087654" or "87654 0")
    if _DIGITS_RE.match(tokens[0]):
        return LastRunInfo(raw_content=cleaned, run_number=tokens[0])

    # Format 2: Second token is purely digits (e.g. "LARMOR 00087654 0")
    if len(tokens) >= 2 and _DIGITS_RE.match(tokens[1]):
        return LastRunInfo(raw_content=cleaned, run_number=tokens[1])

    # Format 3: Prefixed token such as "LARMOR00087654"
    match = _TRAILING_DIGITS_RE.search(tokens[0])
    if match:
        return LastRunInfo(raw_content=cleaned, run_number=match.group(1))

    # Fallback: any purely numeric token on the line
    for token in tokens[2:]:
        if _DIGITS_RE.match(token):
            return LastRunInfo(raw_content=cleaned, run_number=token)

    return None


def read_lastrun_file(path: Path) -> LastRunInfo | None:
    """Read and parse a lastrun.txt file.

    Raises FileNotFoundError or OSError if the file cannot be read.
    """
    text = path.read_text(encoding="utf-8", errors="replace")
    return parse_lastrun_content(text)


def candidate_filenames(
    prefix: str,
    run_number: str,
    digits: int = 8,
    extension: str = ".nxs",
) -> list[str]:
    """Build ordered candidate NeXus filenames for a run number.

    The primary filename zero-pads the run number to ``digits`` (default 8),
    matching ``LARMORXXXXXXXX.nxs``. Fallbacks handle exact raw formatting and
    unpadded run numbers without duplicates.
    """
    ext = extension if extension.startswith(".") else f".{extension}"
    candidates: list[str] = []

    try:
        run_int = int(run_number)
        candidates.extend([
            f"{prefix}{run_int:0{digits}d}{ext}",
            f"{prefix}{run_number}{ext}",
            f"{prefix}{run_int}{ext}",
        ])
        lower_prefix = prefix.lower()
        if lower_prefix != prefix:
            candidates.extend([
                f"{lower_prefix}{run_int:0{digits}d}{ext}",
                f"{lower_prefix}{run_number}{ext}",
                f"{lower_prefix}{run_int}{ext}",
            ])
    except (ValueError, TypeError):
        candidates.append(f"{prefix}{run_number}{ext}")
        if prefix.lower() != prefix:
            candidates.append(f"{prefix.lower()}{run_number}{ext}")

    unique: list[str] = []
    for name in candidates:
        if name not in unique:
            unique.append(name)
    return unique
