"""Tách lỗi/cảnh báo từ output build của Keil (ARMCC5, ARMCLANG6, armlink)."""

from __future__ import annotations

import re

_PATTERNS = [
    # ..\Core\Src\main.c(90): error:  #20: identifier "x" is undefined
    re.compile(r"^(?P<file>[^(\n]+?)\((?P<line>\d+)\):\s*(?P<sev>fatal error|error|warning)"
               r"\s*:\s*(?P<msg>.*)$", re.I),
    # ../Core/Src/main.c:90:5: error: use of undeclared identifier 'x'
    re.compile(r"^(?P<file>(?:[A-Za-z]:)?[^:\n]+):(?P<line>\d+):(?:\d+:)?\s*"
               r"(?P<sev>fatal error|error|warning):\s*(?P<msg>.*)$", re.I),
    # .\Obj\a.axf: Error: L6218E: Undefined symbol foo (referred from main.o).
    re.compile(r"^(?:(?P<file>.*?):\s*)?(?P<sev>Error|Warning):\s*(?P<msg>[LA]\d{4}\w:.*)$"),
]
_SUMMARY = re.compile(r"(\d+)\s+Error\(s\),\s*(\d+)\s+Warning\(s\)")


def parse(output: str) -> dict:
    errors, warnings = [], []
    for raw in output.splitlines():
        line = raw.strip()
        for pattern in _PATTERNS:
            match = pattern.match(line)
            if not match:
                continue
            groups = match.groupdict()
            item = {"file": (groups.get("file") or "").strip() or None,
                    "line": int(groups["line"]) if groups.get("line") else None,
                    "msg": groups["msg"].strip()}
            (warnings if groups["sev"].lower() == "warning" else errors).append(item)
            break
    result = {"errors": errors, "warnings": warnings}
    summary = _SUMMARY.search(output)
    if summary:
        result["error_count"], result["warning_count"] = (int(summary.group(1)),
                                                          int(summary.group(2)))
    else:
        result["error_count"], result["warning_count"] = len(errors), len(warnings)
    return result
