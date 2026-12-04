"""Lưu báo cáo lỗi: JSON đầy đủ + bản tóm tắt Markdown (plan mục 4.2)."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from .session_log import unique_path


def _location(item: dict | None) -> str:
    if not item:
        return "không rõ"
    text = item.get("address", "?")
    if item.get("function"):
        text += f" trong {item['function']}"
    if item.get("file"):
        text += f" ({item['file']}:{item.get('line', '?')})"
    return text


def render_markdown(report: dict) -> str:
    out = [f"# Báo cáo lỗi: {report.get('fault_type') or 'không phát hiện lỗi'}", "",
           f"- Thời điểm: {report.get('time')}",
           f"- Lõi: {report.get('core') or 'không rõ'}; trạng thái chip: {report.get('state')}",
           f"- axf SHA-256: {report.get('axf_sha256') or 'không rõ'}",
           f"- Firmware khớp axf: {report.get('firmware_match')}"]
    if report.get("bits"):
        out += ["", "## Bit lỗi", ""]
        out += [f"- **{b['name']}** ({b['register']} bit {b['bit']}): {b['meaning']}. "
                f"{b['check']}" for b in report["bits"]]
    if report.get("registers"):
        out += ["", "## Thanh ghi lỗi", ""]
        out += [f"- {name} = {value}" for name, value in report["registers"].items()]
    if report.get("pc") or report.get("lr"):
        out += ["", "## Vị trí", "", f"- PC: {_location(report.get('pc'))}",
                f"- LR: {_location(report.get('lr'))}"]
    frame = report.get("stack_frame")
    if frame:
        out += ["", "## Khung stack", ""]
        out += [f"- {name} = {value}" for name, value in frame.items()]
    if report.get("source"):
        out += ["", "## Source quanh PC", "", "```c", *report["source"], "```"]
    if report.get("call_stack"):
        out += ["", "## Call stack", ""]
        out += [f"{i}. {_location(f)}" for i, f in enumerate(report["call_stack"])]
    if report.get("rtos_task"):
        out += ["", f"Task RTOS đang chạy: {report['rtos_task']}"]
    if report.get("causes"):
        out += ["", "## Nguyên nhân khả nghi", ""]
        for cause in report["causes"]:
            out.append(f"{cause['rank']}. **{cause['title']}**")
            out += [f"   - Bằng chứng: {item}" for item in cause["evidence"]]
            out.append(f"   - Kiểm tra tiếp: {cause['next_check']}")
    for title, key in (("Ghi chú", "notes"), ("Hạn chế", "limitations")):
        if report.get(key):
            out += ["", f"## {title}", ""] + [f"- {item}" for item in report[key]]
    return "\n".join(out) + "\n"


def save(directory: Path, report: dict, now: datetime | None = None) -> tuple[Path, Path]:
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    kind = (report.get("fault_type") or "unknown").lower()
    stem = f"{(now or datetime.now()).strftime('%Y-%m-%d_%H%M')}_{kind}"
    json_path = unique_path(directory, stem, ".json")
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    md_path = json_path.with_suffix(".md")
    md_path.write_text(render_markdown(report), encoding="utf-8")
    return json_path, md_path
