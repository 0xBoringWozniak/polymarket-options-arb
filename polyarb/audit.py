from __future__ import annotations

import csv
import json
import logging
import re
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Optional


log = logging.getLogger("audit")


class CsvAuditLogger:
    def __init__(self, base_dir: str, enabled: bool = True):
        self.base_dir = Path(base_dir)
        self.enabled = enabled

    def write_row(self, kind: str, row: Mapping, fieldnames: Optional[list[str]] = None,
                  mode: str = "replace"):
        return self.write_rows(kind, [row], fieldnames=fieldnames, mode=mode)

    def write_rows(self, kind: str, rows: Iterable[Mapping],
                   fieldnames: Optional[list[str]] = None,
                   mode: str = "replace"):
        if not self.enabled:
            return None
        try:
            normalized = [self._normalize_row(row) for row in rows]
            if not normalized and mode != "replace":
                return None
            if fieldnames is None:
                fieldnames = self._fieldnames(normalized)
            path = self._path(kind)
            existing_fields = []
            if mode == "append" and path.exists():
                with path.open("r", newline="", encoding="utf-8") as fh:
                    reader = csv.reader(fh)
                    existing_fields = next(reader, [])
            if existing_fields:
                fieldnames = self._merge_fieldnames(existing_fields, fieldnames)
                rows_to_write = list(self._read_existing(path, fieldnames)) + normalized
            else:
                rows_to_write = normalized
            with path.open("w", newline="", encoding="utf-8") as fh:
                writer = csv.DictWriter(fh, fieldnames=fieldnames)
                writer.writeheader()
                for row in rows_to_write:
                    writer.writerow({k: row.get(k, "") for k in fieldnames})
            return str(path)
        except Exception as exc:
            log.debug("csv audit write failed for %s: %s", kind, exc)
            return None

    def _path(self, kind: str) -> Path:
        self.base_dir.mkdir(parents=True, exist_ok=True)
        safe_kind = re.sub(r"[^a-zA-Z0-9_.-]+", "_", kind).strip("_") or "audit"
        return self.base_dir / f"{safe_kind}.csv"

    def _fieldnames(self, rows: list[dict]) -> list[str]:
        names: list[str] = []
        seen = set()
        for row in rows:
            for key in row.keys():
                if key not in seen:
                    seen.add(key)
                    names.append(key)
        return names

    def _merge_fieldnames(self, left: list[str], right: list[str]) -> list[str]:
        names = []
        seen = set()
        for source in (left, right):
            for key in source:
                if key not in seen:
                    seen.add(key)
                    names.append(key)
        return names

    def _read_existing(self, path: Path, fieldnames: list[str]):
        with path.open("r", newline="", encoding="utf-8") as fh:
            for row in csv.DictReader(fh):
                yield {k: row.get(k, "") for k in fieldnames}

    def _normalize_row(self, row: Mapping) -> dict:
        out = {}
        for key, value in dict(row).items():
            out[key] = self._cell_value(value)
        return out

    def _cell_value(self, value):
        if value is None:
            return ""
        if isinstance(value, (str, int, float, bool)):
            return value
        if isinstance(value, datetime):
            return value.astimezone(timezone.utc).isoformat()
        if isinstance(value, Path):
            return str(value)
        if isinstance(value, Mapping):
            return json.dumps(dict(value), sort_keys=True)
        if isinstance(value, (list, tuple, set)):
            return json.dumps(list(value))
        return str(value)
