"""Nhật ký bug .kdm/journal.md (plan mục 4.3). Claude ghi, người dùng duyệt."""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path

from ..errors import ErrorCode, KdmError

HEADER = "# Nhật ký bug\n\nClaude ghi qua tool journal, bạn duyệt.\n"
_ENTRY_RE = re.compile(r"(?m)^## ")


def read(path: Path, limit: int = 10) -> dict:
    path = Path(path)
    if not path.is_file():
        return {"total": 0, "entries": []}
    text = path.read_text(encoding="utf-8", errors="replace")
    starts = [m.start() for m in _ENTRY_RE.finditer(text)]
    entries = [text[a:b].strip() for a, b in zip(starts, starts[1:] + [len(text)])]
    limit = max(1, limit)
    return {"total": len(entries), "entries": entries[-limit:]}


def _one_line(value: str) -> str:
    return " ".join(str(value).split())


def append(path: Path, title: str, symptom: str, evidence: str, root_cause: str, fix: str,
           rule: str = "", status: str = "đề xuất, chờ duyệt",
           today: date | None = None) -> str:
    required = {"title": title, "symptom": symptom, "evidence": evidence,
                "root_cause": root_cause, "fix": fix}
    missing = [name for name, value in required.items() if not _one_line(value or "")]
    if missing:
        raise KdmError(ErrorCode.INVALID_ARGUMENT, f"journal append thiếu: {', '.join(missing)}",
                       "Điền đủ tiêu đề, triệu chứng, bằng chứng, nguyên nhân, cách sửa.")
    entry = "\n".join([
        f"## {(today or date.today()).isoformat()} · {_one_line(title)}",
        f"- Triệu chứng: {_one_line(symptom)}",
        f"- Bằng chứng: {_one_line(evidence)}",
        f"- Nguyên nhân gốc: {_one_line(root_cause)}",
        f"- Cách sửa: {_one_line(fix)}",
        f"- Rule thêm vào watch.toml: {_one_line(rule) or '(chưa có)'}",
        f"- Trạng thái: {_one_line(status)}",
    ])
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = path.read_text(encoding="utf-8", errors="replace") if path.is_file() else HEADER
    separator = "" if existing.endswith("\n\n") else ("\n" if existing.endswith("\n") else "\n\n")
    path.write_text(existing + separator + entry + "\n", encoding="utf-8", newline="\n")
    return entry
