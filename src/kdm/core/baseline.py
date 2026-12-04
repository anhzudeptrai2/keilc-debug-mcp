"""Snapshot lúc chạy đúng và so lệch (plan mục 4.4)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from ..errors import ErrorCode, KdmError
from ..store.session_log import now_iso

_NAME_RE = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,63}")


def _path(directory: Path, name: str) -> Path:
    if not _NAME_RE.fullmatch(name or ""):
        raise KdmError(ErrorCode.INVALID_ARGUMENT, f"Tên baseline không hợp lệ: '{name}'",
                       "Chỉ dùng chữ, số, '_', '-', '.', tối đa 64 ký tự.")
    return Path(directory) / f"{name}.json"


def save(directory: Path, name: str, values: dict[str, Any], axf_sha256: str | None) -> Path:
    path = _path(directory, name)
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {"name": name, "saved_at": now_iso(), "axf_sha256": axf_sha256, "values": values}
    path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def load(directory: Path, name: str) -> dict:
    path = _path(directory, name)
    if not path.is_file():
        names = sorted(p.stem for p in Path(directory).glob("*.json"))
        raise KdmError(ErrorCode.INVALID_ARGUMENT, f"Chưa có baseline '{name}'",
                       "Baseline có: " + (", ".join(names) or "(chưa có)"))
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
        record["values"].items()
    except (json.JSONDecodeError, KeyError, AttributeError) as exc:
        raise KdmError(ErrorCode.CONFIG_ERROR, f"File baseline hỏng: {path}: {exc}",
                       "Lưu lại baseline.") from None
    return record


def _differences(path: str, before: Any, after: Any, tolerance: float, out: list) -> None:
    if isinstance(before, dict) and isinstance(after, dict):
        for key in sorted(set(before) | set(after)):
            _differences(f"{path}.{key}", before.get(key), after.get(key), tolerance, out)
    elif isinstance(before, list) and isinstance(after, list) and len(before) == len(after):
        for index, (a, b) in enumerate(zip(before, after)):
            _differences(f"{path}[{index}]", a, b, tolerance, out)
    else:
        numbers = all(isinstance(x, (int, float)) for x in (before, after))
        if numbers:
            if abs(after - before) <= abs(before) * tolerance / 100:
                return
            out.append({"expr": path, "baseline": before, "current": after,
                        "delta": after - before})
        elif before != after:
            out.append({"expr": path, "baseline": before, "current": after})


def diff(record: dict, current: dict[str, Any], tolerance_pct: float = 0.0) -> list[dict]:
    """Chỗ lệch quá `tolerance_pct` phần trăm so với giá trị baseline."""
    out: list[dict] = []
    for expr, before in record["values"].items():
        _differences(expr, before, current.get(expr), max(0.0, tolerance_pct), out)
    return out
