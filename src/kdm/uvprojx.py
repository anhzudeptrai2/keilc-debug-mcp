"""Đọc .uvprojx: target, device, vùng nhớ, output, SVD, mức tối ưu."""

from __future__ import annotations

import os
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

from .errors import ErrorCode, KdmError

_MEMORY_RE = re.compile(
    r"\bI(RAM|ROM)\d?\(\s*(0x[0-9A-Fa-f]+)\s*([-,])\s*(0x[0-9A-Fa-f]+)\s*\)")
_CORES = {"cortex-m0": "m0", "cortex-m0+": "m0plus", "cortex-m3": "m3", "cortex-m4": "m4",
          "cortex-m7": "m7", "cortex-m23": "m0plus", "cortex-m33": "m33"}
# ARMCC5: Optim 4 = -O3 đã kiểm bằng file .dep trên máy; các số khác theo thứ tự menu.
_ARMCC5_LEVELS = {"1": "-O0", "2": "-O1", "3": "-O2", "4": "-O3"}


@dataclass
class Target:
    name: str
    device: str | None = None
    core: str | None = None
    flash_ranges: list[tuple[int, int]] = field(default_factory=list)
    ram_ranges: list[tuple[int, int]] = field(default_factory=list)
    sfd_file: str | None = None
    pack_id: str | None = None
    axf: Path | None = None
    compiler: str = "ARMCC5"
    optim_raw: str | None = None

    @property
    def optimization(self) -> dict:
        if self.optim_raw is None:
            return {"raw": None, "level": "không rõ"}
        if self.compiler == "ARMCC5" and self.optim_raw in _ARMCC5_LEVELS:
            return {"compiler": self.compiler, "raw": self.optim_raw,
                    "level": _ARMCC5_LEVELS[self.optim_raw]}
        return {"compiler": self.compiler, "raw": self.optim_raw,
                "level": "xem Options for Target > C/C++"}


def parse_cpu(text: str) -> tuple[str | None, list, list]:
    flash, ram = [], []
    for kind, start, separator, second in _MEMORY_RE.findall(text or ""):
        low = int(start, 16)
        value = int(second, 16)
        high = value if separator == "-" else low + value - 1
        (flash if kind == "ROM" else ram).append((low, high))
    core = None
    match = re.search(r'CPUTYPE\("([^"]+)"\)', text or "")
    if match:
        core = _CORES.get(match.group(1).lower())
    return core, flash, ram


def parse_uvprojx(path: Path) -> list[Target]:
    path = Path(path)
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError) as exc:
        raise KdmError(ErrorCode.CONFIG_ERROR, f"Không đọc được {path}: {exc}",
                       "Sửa project.uvprojx trong profile.toml.") from exc
    targets = []
    for node in root.iterfind("./Targets/Target"):
        common = node.find("./TargetOption/TargetCommonOption")
        if common is None:
            continue

        def text(tag, parent=common):
            value = parent.findtext(tag)
            return value.strip() if value and value.strip() else None

        core, flash, ram = parse_cpu(text("Cpu") or "")
        name = node.findtext("TargetName", "").strip()
        output_dir = (text("OutputDirectory") or ".\\").replace("\\", "/")
        output_name = text("OutputName") or name
        targets.append(Target(
            name=name,
            device=text("Device"),
            core=core,
            flash_ranges=flash,
            ram_ranges=ram,
            sfd_file=text("SFDFile"),
            pack_id=text("PackID"),
            axf=Path(os.path.normpath(path.parent / output_dir / f"{output_name}.axf")),
            compiler="ARMCLANG6" if (node.findtext("uAC6") or "").strip() == "1" else "ARMCC5",
            optim_raw=(node.findtext("./TargetOption/TargetArmAds/Cads/Optim") or "").strip()
            or None,
        ))
    if not targets:
        raise KdmError(ErrorCode.CONFIG_ERROR, f"Không thấy target nào trong {path}",
                       "Mở project bằng Keil để kiểm tra file.")
    return targets


def pick_target(targets: list[Target], name: str | None) -> Target:
    if not name:
        return targets[0]
    for target in targets:
        if target.name == name:
            return target
    raise KdmError(ErrorCode.CONFIG_ERROR, f"Không có target '{name}' trong project Keil",
                   "Target có: " + ", ".join(t.name for t in targets))


def pack_roots(keil_dir: Path | None) -> list[Path]:
    roots = []
    if os.environ.get("CMSIS_PACK_ROOT"):
        roots.append(Path(os.environ["CMSIS_PACK_ROOT"]))
    if os.environ.get("LOCALAPPDATA"):
        roots.append(Path(os.environ["LOCALAPPDATA"]) / "Arm" / "Packs")
    if keil_dir:
        roots.append(keil_dir / "ARM" / "PACK")
    return [r for r in roots if r.is_dir()]


def _device_match(stem: str, device: str) -> int:
    """Số ký tự cố định khớp (0 = không khớp). 'x' trong tên SVD khớp mọi ký tự."""
    pattern = "".join("[A-Z0-9]" if ch == "x" else re.escape(ch.upper()) for ch in stem)
    if re.match(pattern, device.upper()):
        return sum(1 for ch in stem if ch != "x")
    return 0


def find_svd(target: Target, project_dir: Path, roots: list[Path]) -> Path | None:
    """SFDFile trong uvprojx trước, rồi file .svd trong dự án, rồi thư mục Pack."""
    wanted = None
    if target.sfd_file:
        relative = re.sub(r"^\$\$Device:[^$]*\$", "", target.sfd_file).replace("\\", "/")
        wanted = Path(relative).name
        direct = Path(relative)
        if direct.is_absolute() and direct.is_file():
            return direct
        if target.pack_id:
            parts = target.pack_id.split(".")
            if len(parts) >= 5:
                for root in roots:
                    candidate = root / parts[0] / parts[1] / ".".join(parts[2:]) / relative
                    if candidate.is_file():
                        return candidate
        for root in roots:
            found = sorted(root.glob(f"*/*/*/{relative}"), reverse=True)
            if found:
                return found[0]
    local = [p for pattern in ("*.svd", "*/*.svd") for p in project_dir.glob(pattern)]
    packs = [p for root in roots for p in root.glob("*/*DFP/*/**/*.svd")]
    for group in (local, packs):
        if wanted:
            exact = [p for p in group if p.name.lower() == wanted.lower()]
            if exact:
                return sorted(exact, reverse=True)[0]
        if target.device:
            scored = [(_device_match(p.stem, target.device), p) for p in group]
            scored = [item for item in scored if item[0] >= 7]
            if scored:
                return max(scored, key=lambda item: (item[0], str(item[1])))[1]
    return None
