"""Kiểu dữ liệu và biến cấp file đọc từ DWARF trong .axf (pyelftools).

UVSC không cho biết bố cục struct/union/mảng struct và không thấy biến `static` ngoài phạm vi PC,
nên backend lấy KIỂU từ đây và địa chỉ từ bảng symbol (linker đã chốt). Phạm vi: biến cấp file
(global và static của file), không có biến cục bộ/tham số (vị trí trên stack/thanh ghi) và không
có static bên trong hàm.

Chấp nhận mọi lỗi DWARF bằng cách bỏ qua phần hỏng: thiếu thông tin chỉ làm backend quay về
đường tính của uVision, không bao giờ làm sai giá trị.
"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Iterator

from elftools.common.exceptions import DWARFError, ELFError
from elftools.elf.elffile import ELFFile

if TYPE_CHECKING:
    from .elf import ElfImage

# DW_ATE_*
_ATE_KIND = {2: "bool", 4: "float", 5: "int", 6: "int", 7: "uint", 8: "uint", 0x10: "uint"}
_TAG_TRANSPARENT = {"DW_TAG_const_type", "DW_TAG_volatile_type", "DW_TAG_restrict_type",
                    "DW_TAG_atomic_type"}
_DW_OP_ADDR, _DW_OP_PLUS_UCONST = 0x03, 0x23


@dataclass(eq=False)
class Member:
    name: str
    offset: int                       # byte, tính từ đầu struct (với bitfield: byte chứa bit đầu)
    type: "CType"
    bit_size: int | None = None       # None = không phải bitfield
    bit_shift: int = 0                # vị trí bit thấp nhất trong byte tại `offset` (little-endian)

    @property
    def span(self) -> int:
        """Số byte cần đọc để lấy hết trường."""
        if self.bit_size is None:
            return self.type.size
        return (self.bit_shift + self.bit_size + 7) // 8


@dataclass(eq=False)
class CType:
    kind: str    # int | uint | float | bool | ptr | enum | struct | union | array | func | void | typedef
    _name: str = ""
    _size: int = 0
    target: "CType | None" = None      # ptr: kiểu đích; array: kiểu phần tử; typedef: kiểu gốc
    count: int | None = None           # array: số phần tử của chiều này
    members: dict[str, Member] = field(default_factory=dict)
    enumerators: dict[int, str] = field(default_factory=dict)
    signed: bool = False               # enum có giá trị âm

    @property
    def name(self) -> str:
        if self.kind == "ptr":
            return f"{self.target.name if self.target else 'void'} *"
        if self.kind == "array":
            inner = self.target.name if self.target else "?"
            dim = self.count if self.count is not None else ""
            if self.target is not None and self.target.kind == "array":
                head, _, tail = inner.partition("[")       # int[2][3]: chiều ngoài đứng trước
                return f"{head}[{dim}][{tail}"
            return f"{inner}[{dim}]"
        return self._name

    @property
    def size(self) -> int:
        if self.kind == "typedef":
            return self.target.size if self.target else 0
        if self.kind == "array":
            return (self.count or 0) * (self.target.size if self.target else 0)
        return self._size

    def strip(self) -> "CType":
        """Bỏ các lớp typedef."""
        current = self
        while current.kind == "typedef" and current.target is not None:
            current = current.target
        return current


VOID = CType("void", "void", 0)


@dataclass
class Variable:
    name: str
    file: str | None            # tên file nguồn (không đường dẫn) của CU chứa khai báo
    external: bool
    address: int
    type: CType


class AmbiguousName(Exception):
    def __init__(self, name: str, files: list[str]):
        super().__init__(f"'{name}' có ở nhiều file: {', '.join(files)}")
        self.name, self.files = name, files


def _basename(path: str) -> str:
    return re.split(r"[\\/]", path)[-1]


def _uleb(data: list[int], start: int) -> tuple[int, int]:
    result = shift = 0
    index = start
    while index < len(data):
        byte = data[index]
        index += 1
        result |= (byte & 0x7F) << shift
        shift += 7
        if not byte & 0x80:
            break
    return result, index


def location_address(value) -> int | None:
    """Địa chỉ từ biểu thức vị trí đơn giản `DW_OP_addr [DW_OP_plus_uconst n]`; khác thì None."""
    if not isinstance(value, list) or len(value) < 5 or value[0] != _DW_OP_ADDR:
        return None
    address = int.from_bytes(bytes(value[1:5]), "little")
    rest = value[5:]
    if not rest:
        return address
    if rest[0] == _DW_OP_PLUS_UCONST:
        offset, end = _uleb(rest, 1)
        if end == len(rest):
            return address + offset
    return None


def _constant(attribute) -> int | None:
    """Giá trị nguyên của thuộc tính hằng hoặc khối `DW_OP_plus_uconst n` (DWARF 2/3)."""
    if attribute is None:
        return None
    value = attribute.value
    if isinstance(value, int):
        return value
    if isinstance(value, list) and value and value[0] == _DW_OP_PLUS_UCONST:
        number, end = _uleb(value, 1)
        return number if end == len(value) else None
    return None


class TypeIndex:
    """Chỉ mục biến cấp file và kiểu của một .axf. Dựng một lần, dùng lại cho mọi lần đọc."""

    def __init__(self, elf: "ElfImage"):
        self.elf = elf
        self.error: str | None = None
        self._memo: dict[int, CType] = {}
        self._candidates: dict[str, list[tuple[str | None, bool, int | None, object]]] = {}
        self._resolved: dict[str, Variable | None] = {}
        try:
            self._scan(ELFFile(io.BytesIO(elf._data)))
        except (ELFError, DWARFError, KeyError, ValueError, AttributeError, IndexError,
                TypeError) as exc:
            self.error = f"{type(exc).__name__}: {exc}"

    # ------------------------------------------------------------ quét DIE cấp file

    def _scan(self, elf: ELFFile) -> None:
        if not elf.has_dwarf_info():
            self.error = "axf không có DWARF (build với -g)"
            return
        for unit in elf.get_dwarf_info().iter_CUs():
            top = unit.get_top_DIE()
            raw = top.attributes.get("DW_AT_name")
            file = _basename(raw.value.decode("utf-8", "replace")) if raw else None
            for die in top.iter_children():
                if die.tag != "DW_TAG_variable" or "DW_AT_declaration" in die.attributes:
                    continue
                name = die.attributes.get("DW_AT_name")
                if name is None or "DW_AT_type" not in die.attributes:
                    continue
                location = die.attributes.get("DW_AT_location")
                self._candidates.setdefault(name.value.decode("utf-8", "replace"), []).append(
                    (file, "DW_AT_external" in die.attributes,
                     location_address(location.value) if location else None, die))

    def names(self) -> list[str]:
        return sorted(self._candidates)

    # ------------------------------------------------------------ biến

    def variable(self, name: str) -> Variable | None:
        """Biến cấp file tên `name`, hoặc None nếu DWARF không có (hoặc không xác định được địa
        chỉ). Ném `AmbiguousName` khi nhiều biến static cùng tên ở các file khác nhau."""
        if name in self._resolved:
            found = self._resolved[name]
        else:
            found = self._resolve(name)
            self._resolved[name] = found
        return found

    def _resolve(self, name: str) -> Variable | None:
        found: dict[int, Variable] = {}
        for file, external, dwarf_address, die in self._candidates.get(name, []):
            address = self._symbol_address(name, file, external)
            if address is None:
                address = dwarf_address
            if address is None or address == 0 or address in found:
                continue
            try:
                ctype = self.build(die.get_DIE_from_attribute("DW_AT_type"))
            except (DWARFError, KeyError, ValueError, RecursionError):
                continue
            found[address] = Variable(name, file, external, address, ctype)
        if len(found) > 1:
            raise AmbiguousName(name, sorted({v.file or "?" for v in found.values()}))
        return next(iter(found.values()), None)

    def _symbol_address(self, name: str, file: str | None, external: bool) -> int | None:
        """Địa chỉ linker đã chốt: symbol global, hoặc symbol local của đúng file."""
        for symbol in self.elf.find_all(name):
            if symbol.kind != "var":
                continue
            if external and symbol.is_global:
                return symbol.address
            if not external and not symbol.is_global and symbol.source_file \
                    and file and _basename(symbol.source_file) == file:
                return symbol.address
        return None

    # ------------------------------------------------------------ kiểu

    def build(self, die) -> CType:
        """CType của DIE kiểu (đệ quy, có nhớ; struct/ptr tự tham chiếu an toàn)."""
        if die is None:
            return VOID
        if die.offset in self._memo:
            return self._memo[die.offset]
        tag = die.tag

        def referenced():
            return (die.get_DIE_from_attribute("DW_AT_type")
                    if "DW_AT_type" in die.attributes else None)

        def text(attribute: str) -> str:
            raw = die.attributes.get(attribute)
            return raw.value.decode("utf-8", "replace") if raw else ""

        def size() -> int:
            raw = die.attributes.get("DW_AT_byte_size")
            return raw.value if raw and isinstance(raw.value, int) else 0

        if tag in _TAG_TRANSPARENT:
            made = self.build(referenced())
            self._memo[die.offset] = made
            return made
        if tag == "DW_TAG_base_type":
            encoding = die.attributes.get("DW_AT_encoding")
            made = CType(_ATE_KIND.get(encoding.value if encoding else 0, "uint"),
                         text("DW_AT_name"), size())
        elif tag == "DW_TAG_pointer_type":
            made = CType("ptr", "", size() or 4)
            self._memo[die.offset] = made
            made.target = self.build(referenced())
            return made
        elif tag == "DW_TAG_typedef":
            made = CType("typedef", text("DW_AT_name"))
            self._memo[die.offset] = made
            made.target = self.build(referenced())
            return made
        elif tag in ("DW_TAG_structure_type", "DW_TAG_union_type", "DW_TAG_class_type"):
            kind = "union" if tag == "DW_TAG_union_type" else "struct"
            tagname = text("DW_AT_name")
            made = CType(kind, f"{kind} {tagname}" if tagname else f"{kind} {{...}}", size())
            self._memo[die.offset] = made
            self._fill_members(made, die)
            return made
        elif tag == "DW_TAG_enumeration_type":
            made = CType("enum", f"enum {text('DW_AT_name')}".strip(), size() or 4)
            self._memo[die.offset] = made
            for child in die.iter_children():
                if child.tag == "DW_TAG_enumerator":
                    value = child.attributes.get("DW_AT_const_value")
                    label = child.attributes.get("DW_AT_name")
                    if value is not None and isinstance(value.value, int) and label:
                        made.enumerators.setdefault(value.value, label.value.decode())
                        made.signed = made.signed or value.value < 0
            return made
        elif tag == "DW_TAG_array_type":
            return self._build_array(die, self.build(referenced()))
        elif tag == "DW_TAG_subroutine_type":
            made = CType("func", "function", 0)
        else:
            made = CType("void", tag, 0)
        self._memo[die.offset] = made
        return made

    def _build_array(self, die, element: CType) -> CType:
        counts: list[int | None] = []
        for child in die.iter_children():
            if child.tag != "DW_TAG_subrange_type":
                continue
            upper = child.attributes.get("DW_AT_upper_bound")
            count = child.attributes.get("DW_AT_count")
            if count is not None and isinstance(count.value, int):
                counts.append(count.value)
            elif upper is not None and isinstance(upper.value, int):
                counts.append(upper.value + 1)
            else:
                counts.append(None)       # mảng không rõ kích thước (flexible, extern [])
        counts = counts or [None]
        made = element
        for count in reversed(counts):    # [a][b] = mảng a của (mảng b của phần tử)
            made = CType("array", target=made, count=count)
        self._memo[die.offset] = made
        return made

    def _fill_members(self, owner: CType, die) -> None:
        for child in die.iter_children():
            if child.tag != "DW_TAG_member":
                continue
            raw = child.attributes.get("DW_AT_name")
            name = raw.value.decode("utf-8", "replace") if raw else None
            kind = self.build(child.get_DIE_from_attribute("DW_AT_type")
                              if "DW_AT_type" in child.attributes else None)
            base = _constant(child.attributes.get("DW_AT_data_member_location")) or 0
            bit_size = child.attributes.get("DW_AT_bit_size")
            offset, shift, bits = base, 0, None
            if bit_size is not None:
                bits = bit_size.value
                data_bit = child.attributes.get("DW_AT_data_bit_offset")        # DWARF 4+
                old_bit = child.attributes.get("DW_AT_bit_offset")              # DWARF 2/3
                if data_bit is not None:
                    position = data_bit.value
                elif old_bit is not None:
                    storage = child.attributes.get("DW_AT_byte_size")
                    unit_bits = 8 * (storage.value if storage is not None else kind.size)
                    position = base * 8 + (unit_bits - old_bit.value - bits)
                else:
                    position = base * 8
                offset, shift = position // 8, position % 8
            if name is None:
                inner = kind.strip()
                if inner.kind in ("struct", "union"):      # struct/union vô danh: gộp lên
                    for sub in inner.members.values():
                        owner.members.setdefault(sub.name, Member(
                            sub.name, offset + sub.offset, sub.type, sub.bit_size, sub.bit_shift))
                continue
            owner.members.setdefault(name, Member(name, offset, kind, bits, shift))


def index_variables(index: TypeIndex) -> Iterator[Variable]:
    """Mọi biến cấp file xác định được (dùng cho kiểm tra chéo và tra cứu)."""
    for name in index.names():
        try:
            found = index.variable(name)
        except AmbiguousName:
            continue
        if found is not None:
            yield found
