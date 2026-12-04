"""Đọc .axf: bảng symbol và các vùng nạp (không giải mã kiểu dữ liệu; DWARF đầy đủ ở Phase 8)."""

from __future__ import annotations

import hashlib
import io
import re
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path

from elftools.common.exceptions import ELFError
from elftools.elf.elffile import ELFFile

from ..errors import ErrorCode, KdmError

# Vùng code/Flash mặc định của Cortex-M khi không biết IROM của chip.
DEFAULT_FLASH_RANGES = [(0x00000000, 0x1FFFFFFF)]


@dataclass(frozen=True)
class Symbol:
    name: str
    address: int
    size: int
    kind: str          # "var" | "func" | "section" | "other"
    is_global: bool
    source_file: str | None = None
    section: str | None = None


class ElfImage:
    def __init__(self, path: Path):
        self.path = Path(path)
        try:
            data = self.path.read_bytes()
        except OSError as exc:
            raise KdmError(ErrorCode.CONFIG_ERROR, f"Không đọc được axf {self.path}: {exc}",
                           "Build project trong Keil hoặc sửa project.axf trong profile.toml.") from exc
        self.sha256 = hashlib.sha256(data).hexdigest()
        self.symbols: list[Symbol] = []
        self.load_segments: list[tuple[int, bytes]] = []
        try:
            self._parse(ELFFile(io.BytesIO(data)))
        except ELFError as exc:
            raise KdmError(ErrorCode.CONFIG_ERROR, f"File ELF không hợp lệ: {self.path}: {exc}",
                           "Kiểm tra project.axf trong profile.toml.") from exc
        self._data = data
        self._types = None
        self._by_name: dict[str, list[Symbol]] = {}
        for symbol in self.symbols:
            self._by_name.setdefault(symbol.name, []).append(symbol)

    def _parse(self, elf: ELFFile) -> None:
        self.entry = elf["e_entry"]
        for segment in elf.iter_segments():
            if segment["p_type"] == "PT_LOAD" and segment["p_filesz"]:
                self.load_segments.append((segment["p_paddr"], segment.data()))
        self.load_segments.sort()
        table = elf.get_section_by_name(".symtab")
        if table is None:
            return
        sections = [section.name for section in elf.iter_sections()]
        current_file = None
        for sym in table.iter_symbols():
            kind_raw = sym["st_info"]["type"]
            if kind_raw == "STT_FILE":
                current_file = sym.name
                continue
            name = sym.name
            if not name or name.startswith("$"):
                continue
            kind = {"STT_OBJECT": "var", "STT_FUNC": "func",
                    "STT_SECTION": "section"}.get(kind_raw, "other")
            address = sym["st_value"]
            if kind == "func":
                address &= ~1  # bỏ bit Thumb
            is_global = sym["st_info"]["bind"] != "STB_LOCAL"
            index = sym["st_shndx"]
            section = (sections[index] if isinstance(index, int) and index < len(sections)
                       else None)
            self.symbols.append(Symbol(name, address, sym["st_size"], kind, is_global,
                                       None if is_global else current_file, section))

    # ------------------------------------------------------------ tra cứu

    def find(self, name: str) -> Symbol | None:
        matches = self._by_name.get(name)
        if not matches:
            return None
        return sorted(matches, key=lambda s: (not s.is_global, s.kind == "section"))[0]

    def find_all(self, name: str) -> list[Symbol]:
        return list(self._by_name.get(name, []))

    def search(self, pattern: str, kind: str | None = None, limit: int = 100) -> list[Symbol]:
        if not any(c in pattern for c in "*?["):
            pattern = f"*{pattern}*"
        needle = pattern.lower()
        found = [s for s in self.symbols
                 if s.kind in ("var", "func") and (kind is None or s.kind == kind)
                 and fnmatchcase(s.name.lower(), needle)]
        found.sort(key=lambda s: (s.name, s.address))
        return found[:limit]

    def symbol_at(self, address: int, kind: str | None = "func") -> Symbol | None:
        best = None
        for symbol in self.symbols:
            if symbol.kind == "section" or (kind and symbol.kind != kind):
                continue
            end = symbol.address + max(symbol.size, 1)
            if symbol.address <= address < end:
                if best is None or symbol.size < best.size:
                    best = symbol
        return best

    def stack_bounds(self) -> tuple[int, int] | None:
        """(đáy, đỉnh) vùng stack chính, từ symbol startup của Keil hoặc linker script."""
        mem = self.find("Stack_Mem")
        top = self.find("__initial_sp")
        if mem and top:
            return mem.address, top.address
        stack = self.find("STACK")
        if stack and stack.size:
            return stack.address, stack.address + stack.size
        base = self.find("Image$$ARM_LIB_STACK$$ZI$$Base")
        limit = self.find("Image$$ARM_LIB_STACK$$ZI$$Limit")
        if base and limit:
            return base.address, limit.address
        low, high = self.find("_sstack"), self.find("_estack")
        if low and high:
            return low.address, high.address
        return None

    def flash_segments(self, flash_ranges: list[tuple[int, int]] | None = None
                       ) -> list[tuple[int, bytes]]:
        ranges = flash_ranges or DEFAULT_FLASH_RANGES
        return [(addr, data) for addr, data in self.load_segments
                if any(lo <= addr <= hi for lo, hi in ranges)]

    def types(self):
        """Chỉ mục kiểu/biến cấp file từ DWARF (dựng một lần, cache theo ElfImage)."""
        if self._types is None:
            from .dwarf import TypeIndex
            self._types = TypeIndex(self)
        return self._types

    def global_variables_by_file(self) -> dict[str, list[str]]:
        """Biến cấp file (global và static) nhóm theo file nguồn, đọc phần DWARF tối thiểu."""
        elf = ELFFile(io.BytesIO(self._data))
        if not elf.has_dwarf_info():
            return {}
        result: dict[str, list[str]] = {}
        for unit in elf.get_dwarf_info().iter_CUs():
            top = unit.get_top_DIE()
            raw = top.attributes.get("DW_AT_name")
            if raw is None:
                continue
            filename = re.split(r"[\\/]", raw.value.decode("utf-8", "replace"))[-1]
            for die in top.iter_children():
                if die.tag != "DW_TAG_variable" or "DW_AT_location" not in die.attributes:
                    continue
                name = die.attributes.get("DW_AT_name")
                if name is None:
                    continue
                text = name.value.decode("utf-8", "replace")
                names = result.setdefault(filename, [])
                if text not in names:
                    names.append(text)
        return {key: value for key, value in result.items() if value}


_CACHE: dict[tuple[str, int, int], ElfImage] = {}


def load_elf(path: Path) -> ElfImage:
    """Cache theo đường dẫn + thời gian sửa + kích thước; axf đổi thì nạp lại."""
    path = Path(path)
    try:
        stat = path.stat()
    except OSError as exc:
        raise KdmError(ErrorCode.CONFIG_ERROR, f"Không tìm thấy axf: {path}",
                       "Build project trong Keil hoặc sửa project.axf trong profile.toml.") from exc
    key = (str(path.resolve()), stat.st_mtime_ns, stat.st_size)
    if key not in _CACHE:
        if len(_CACHE) > 8:
            _CACHE.clear()
        _CACHE[key] = ElfImage(path)
    return _CACHE[key]
