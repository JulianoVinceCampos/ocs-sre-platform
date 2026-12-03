"""Append-only JSON Lines writers for CDRs (billing/mediation) and the balance ledger.

Files rotate hourly (``<prefix>-<node>-YYYYMMDDHH.jsonl``) so a mediation collector can
pick up closed files, and each node writes its own files (no cross-node locking).
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import IO, Any

from ocs.charging.models import Clock, LedgerEntry, utc_now


class JsonlWriter:
    def __init__(self, directory: str | Path, prefix: str, node: str, clock: Clock = utc_now) -> None:
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.prefix = prefix
        self.node = node
        self.clock = clock
        self._lock = threading.Lock()
        self._fh: IO[str] | None = None
        self._hour = ""
        self.records = 0

    def _file(self) -> IO[str]:
        hour = self.clock().strftime("%Y%m%d%H")
        if self._fh is None or hour != self._hour:
            if self._fh is not None:
                self._fh.close()
            path = self.directory / f"{self.prefix}-{self.node}-{hour}.jsonl"
            self._fh = open(path, "a", encoding="utf-8")  # noqa: SIM115 - long-lived handle
            self._hour = hour
        return self._fh

    def write_many(self, records: list[dict[str, Any]]) -> None:
        if not records:
            return
        lines = "".join(json.dumps(r, separators=(",", ":"), default=str) + "\n" for r in records)
        with self._lock:
            fh = self._file()
            fh.write(lines)
            fh.flush()
            self.records += len(records)

    def write(self, record: dict[str, Any]) -> None:
        self.write_many([record])

    def close(self) -> None:
        with self._lock:
            if self._fh is not None:
                self._fh.close()
                self._fh = None


class LedgerWriter(JsonlWriter):
    def __init__(self, directory: str | Path, node: str, clock: Clock = utc_now) -> None:
        super().__init__(directory, "ledger", node, clock)

    def __call__(self, entries: list[LedgerEntry]) -> None:
        self.write_many([e.to_dict() for e in entries])


class CdrWriter(JsonlWriter):
    def __init__(self, directory: str | Path, node: str, clock: Clock = utc_now) -> None:
        super().__init__(directory, "cdr", node, clock)
