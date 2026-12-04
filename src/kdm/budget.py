"""Giới hạn kích thước kết quả tool để không tràn context (plan mục 5.5)."""

from __future__ import annotations

import json
from typing import Any

_PROTECTED_KEYS = {"error", "warnings", "report_path", "series_path", "dump_path", "path"}


def size_of(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def summarize(value: Any, max_elems: int, max_depth: int) -> tuple[Any, bool]:
    """Tóm tắt mảng dài và cắt struct quá sâu. Trả (giá trị mới, đã cắt hay chưa)."""
    truncated = False

    def walk(item: Any, depth: int) -> Any:
        nonlocal truncated
        if isinstance(item, (dict, list)) and depth >= max_depth:
            truncated = True
            return f"... (sâu hơn max_depth={max_depth})"
        if isinstance(item, dict):
            return {key: walk(child, depth + 1) for key, child in item.items()}
        if isinstance(item, list):
            if len(item) <= max_elems:
                return [walk(child, depth + 1) for child in item]
            truncated = True
            edge = max(1, min(8, max_elems // 2))
            summary: dict[str, Any] = {"_summary": "array", "length": len(item)}
            if all(_is_number(x) for x in item):
                summary.update(min=min(item), max=max(item),
                               nonzero=sum(1 for x in item if x != 0))
            summary["first"] = [walk(x, depth + 1) for x in item[:edge]]
            summary["last"] = [walk(x, depth + 1) for x in item[-edge:]]
            return summary
        return item

    return walk(value, 0), truncated


def _shrink(item: Any, max_list: int, max_str: int) -> Any:
    if isinstance(item, dict):
        return {k: (v if k in _PROTECTED_KEYS else _shrink(v, max_list, max_str))
                for k, v in item.items()}
    if isinstance(item, list):
        if len(item) > max_list:
            head = max(1, max_list * 2 // 3)
            tail = max(1, max_list - head)
            item = (item[:head] + [f"... bỏ {len(item) - head - tail} phần tử ..."]
                    + item[-tail:])
        return [_shrink(v, max_list, max_str) for v in item]
    if isinstance(item, str) and len(item) > max_str:
        return item[:max_str] + f"... (bỏ {len(item) - max_str} ký tự)"
    return item


def fit(result: dict, max_bytes: int) -> tuple[dict, bool]:
    """Ép kết quả về <= max_bytes. Trả (kết quả, đã cắt hay chưa)."""
    if size_of(result) <= max_bytes:
        return result, False
    shrunk = result
    for max_list, max_str in ((48, 2000), (24, 800), (12, 300), (6, 160)):
        shrunk = _shrink(shrunk, max_list, max_str)
        if size_of(shrunk) <= max_bytes:
            return shrunk, True
    shrunk = dict(shrunk)
    candidates = sorted((k for k in shrunk if k not in _PROTECTED_KEYS),
                        key=lambda k: size_of(shrunk[k]), reverse=True)
    for key in candidates:
        shrunk[key] = {"_truncated": True, "bytes": size_of(result.get(key))}
        if size_of(shrunk) <= max_bytes:
            return shrunk, True
    minimal = {k: v for k, v in shrunk.items() if k in _PROTECTED_KEYS}
    minimal["_truncated"] = True
    return minimal, True
