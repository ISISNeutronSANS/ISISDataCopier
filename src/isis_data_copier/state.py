"""Persistent state tracking for processed instrument runs."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import threading
import time

logger = logging.getLogger(__name__)


@dataclass
class InstrumentState:
    """Last observed lastrun state for a single instrument."""

    last_raw_content: str
    last_run_number: str
    last_copied_file: str | None = None
    updated_at: str = ""


class StateStore:
    """JSON-backed store persisting per-instrument lastrun state across restarts."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._data: dict[str, InstrumentState] = {}
        self._lock = threading.Lock()

    def load(self) -> None:
        with self._lock:
            if not self.path.is_file():
                self._data = {}
                return
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                if not isinstance(raw, dict):
                    raise ValueError("State root must be a JSON object")
                loaded: dict[str, InstrumentState] = {}
                for name, entry in raw.items():
                    if not isinstance(entry, dict):
                        continue
                    loaded[name] = InstrumentState(
                        last_raw_content=str(entry.get("last_raw_content", "")),
                        last_run_number=str(entry.get("last_run_number", "")),
                        last_copied_file=entry.get("last_copied_file"),
                        updated_at=str(entry.get("updated_at", "")),
                    )
                self._data = loaded
            except Exception as exc:
                logger.warning("Could not load state file %s (%s); starting fresh", self.path, exc)
                self._data = {}

    def get(self, instrument_name: str) -> InstrumentState | None:
        with self._lock:
            return self._data.get(instrument_name)

    def update(
        self,
        instrument_name: str,
        raw_content: str,
        run_number: str,
        copied_file: Path | None = None,
    ) -> None:
        with self._lock:
            previous = self._data.get(instrument_name)
            last_copied = (
                str(copied_file)
                if copied_file is not None
                else (previous.last_copied_file if previous else None)
            )
            self._data[instrument_name] = InstrumentState(
                last_raw_content=raw_content,
                last_run_number=run_number,
                last_copied_file=last_copied,
                updated_at=datetime.now(timezone.utc).isoformat(),
            )
            self.save()

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {name: asdict(state) for name, state in self._data.items()}
        tmp_path = self.path.parent / f".{self.path.name}.tmp.{os.getpid()}.{time.monotonic_ns()}"
        try:
            tmp_path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
            os.replace(tmp_path, self.path)
        except Exception:
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass
            raise
