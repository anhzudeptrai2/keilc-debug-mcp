"""Log phiên dạng JSON Lines: append, flush từng dòng, xoay vòng (plan mục 4.1)."""

from __future__ import annotations

import json
import re
import threading
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Callable

from ..errors import ErrorCode, KdmError

_NAME_RE = re.compile(r"\d{4}-\d{2}-\d{2}_\d{4}(?:_\d+)?\.jsonl")


def now_iso(now: datetime | None = None) -> str:
    return (now or datetime.now()).astimezone().isoformat(timespec="milliseconds")


def unique_path(directory: Path, stem: str, suffix: str) -> Path:
    """Đường dẫn chưa tồn tại: stem.suffix, rồi stem_2.suffix, ..."""
    path = directory / f"{stem}{suffix}"
    number = 2
    while path.exists():
        path = directory / f"{stem}_{number}{suffix}"
        number += 1
    return path


class SessionLog:
    def __init__(self, directory: Path, max_mb: float = 20, keep: int = 50,
                 clock: Callable[[], datetime] = datetime.now):
        self.directory = Path(directory)
        self.max_bytes = int(max_mb * 1024 * 1024)
        self.keep = keep
        self.clock = clock
        self.session = clock().strftime("%Y%m%d-%H%M%S")
        self.seq = 0
        self.path: Path | None = None
        self._lock = threading.Lock()

    def _open_new(self) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        self.path = unique_path(self.directory, self.clock().strftime("%Y-%m-%d_%H%M"), ".jsonl")
        self.path.touch()
        self._rotate()

    def _rotate(self) -> None:
        """Chỉ giữ `keep` file mới nhất do server tự sinh (đúng mẫu tên)."""
        files = [p for p in self.directory.glob("*.jsonl") if _NAME_RE.fullmatch(p.name)]
        files.sort(key=lambda p: (p.stat().st_mtime_ns, p.name))
        excess = len(files) - self.keep
        for old in files:
            if excess <= 0:
                break
            if old != self.path:
                old.unlink(missing_ok=True)
                excess -= 1

    def write(self, event: str, **data) -> None:
        with self._lock:
            if self.path is None or (self.path.exists()
                                     and self.path.stat().st_size >= self.max_bytes):
                self._open_new()
            self.seq += 1
            record = {"ts": now_iso(self.clock()), "session": self.session, "seq": self.seq,
                      "event": event, **data}
            line = json.dumps(record, ensure_ascii=False, default=str)
            with self.path.open("a", encoding="utf-8", newline="\n") as handle:
                handle.write(line + "\n")
                handle.flush()


def read_log(directory: Path, session: str | None = None, tool: str | None = None,
             event: str | None = None, since: str | None = None, limit: int = 50) -> dict:
    """Sự kiện khớp điều kiện, lấy `limit` mục mới nhất. session: id hoặc tên file."""
    directory = Path(directory)
    limit = max(1, min(limit, 500))
    since_time = None
    if since:
        try:
            since_time = datetime.fromisoformat(since)
        except ValueError:
            raise KdmError(ErrorCode.INVALID_ARGUMENT, f"since không đúng ISO 8601: {since}",
                           "Ví dụ 2026-12-01T15:30:00") from None
        if since_time.tzinfo is None:
            since_time = since_time.astimezone()
    files = sorted((p for p in directory.glob("*.jsonl") if _NAME_RE.fullmatch(p.name)),
                   key=lambda p: (p.stat().st_mtime_ns, p.name)) if directory.is_dir() else []
    matched: deque[dict] = deque(maxlen=limit)
    total = 0
    for path in files:
        with path.open(encoding="utf-8", errors="replace") as handle:
            for line in handle:
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if session and session not in (record.get("session"), path.stem, path.name):
                    continue
                if tool and record.get("tool") != tool:
                    continue
                if event and record.get("event") != event:
                    continue
                if since_time:
                    try:
                        if datetime.fromisoformat(record["ts"]) < since_time:
                            continue
                    except (KeyError, ValueError):
                        continue
                total += 1
                matched.append(record)
    return {"matched": total, "returned": len(matched), "events": list(matched),
            "files": [p.name for p in files[-5:]]}
