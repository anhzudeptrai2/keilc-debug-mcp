"""Đi theo biểu thức lvalue trên kiểu DWARF để ra (địa chỉ, kiểu), và giải mã byte theo kiểu.

Không bao giờ gửi gì cho uVision và không đọc bộ nhớ trừ việc lấy giá trị con trỏ trung gian
qua `read_pointer` do bên gọi đưa vào (bên gọi kiểm chặn đọc ở đó).
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from typing import Any, Callable

from ..safe_expr import Ident, Index, Member as MemberNode, Node, Num, Unary
from .ctype import float32
from .dwarf import CType, TypeIndex


class Unresolved(Exception):
    """Biểu thức không đi được bằng DWARF (biến cục bộ, ép kiểu, hàm...): dùng đường khác."""


@dataclass
class Place:
    address: int
    type: CType
    bit: tuple[int, int] | None = None     # (bit_shift, bit_size) trong các byte tại `address`
    span: int | None = None                # số byte cần đọc (bitfield); mặc định = type.size

    @property
    def size(self) -> int:
        return self.span if self.span is not None else self.type.size


def resolve(node: Node, types: TypeIndex, read_pointer: Callable[[int], int],
            index_value: Callable[[Node], int]) -> Place:
    """Ném `Unresolved` nếu không đi được; `AmbiguousName` nếu tên static trùng nhiều file."""
    if isinstance(node, Ident):
        variable = types.variable(node.name)
        if variable is None:
            raise Unresolved(node.name)
        return Place(variable.address, variable.type)
    if isinstance(node, MemberNode):
        base = resolve(node.obj, types, read_pointer, index_value)
        container = base.type.strip()
        address = base.address
        if node.arrow:
            if container.kind == "ptr" and container.target is not None:
                address = read_pointer(base.address)
                container = container.target.strip()
            elif container.kind == "array" and container.target is not None:
                container = container.target.strip()          # mảng struct dùng như con trỏ
            else:
                raise Unresolved("->")
        elif base.bit is not None:
            raise Unresolved(".")
        if container.kind not in ("struct", "union"):
            raise Unresolved(node.field)
        member = container.members.get(node.field)
        if member is None:
            raise Unresolved(node.field)
        place = Place(address + member.offset, member.type)
        if member.bit_size is not None:
            place.bit, place.span = (member.bit_shift, member.bit_size), member.span
        return place
    if isinstance(node, Index):
        base = resolve(node.obj, types, read_pointer, index_value)
        container = base.type.strip()
        number = _number(node.index, index_value)
        if container.kind == "array" and container.target is not None:
            return Place(base.address + number * container.target.size, container.target)
        if container.kind == "ptr" and container.target is not None:
            target = container.target
            if target.size <= 0:
                raise Unresolved("[]")
            return Place(read_pointer(base.address) + number * target.size, target)
        raise Unresolved("[]")
    if isinstance(node, Unary) and node.op == "*":
        base = resolve(node.operand, types, read_pointer, index_value)
        container = base.type.strip()
        if container.kind == "ptr" and container.target is not None \
                and container.target.strip().kind not in ("func", "void"):
            return Place(read_pointer(base.address), container.target)
        if container.kind == "array" and container.target is not None:
            return Place(base.address, container.target)
        raise Unresolved("*")
    raise Unresolved(type(node).__name__)


def _number(node: Node, index_value: Callable[[Node], int]) -> int:
    if isinstance(node, Num) and isinstance(node.value, int):
        return node.value
    return index_value(node)


# ---------------------------------------------------------------- giải mã

def decode(ctype: CType, data: bytes, bit: tuple[int, int] | None = None) -> Any:
    """Giá trị Python của `data` theo kiểu: số, dict (struct/union), list (mảng)."""
    kind = ctype.strip()
    if bit is not None:
        shift, bits = bit
        value = (int.from_bytes(data, "little") >> shift) & ((1 << bits) - 1)
        if kind.kind == "int" and value >> (bits - 1):
            value -= 1 << bits
        return value
    if kind.kind == "struct" or kind.kind == "union":
        return {name: decode(member.type, data[member.offset:member.offset + member.span],
                             (member.bit_shift, member.bit_size)
                             if member.bit_size is not None else None)
                for name, member in kind.members.items()
                if member.offset + member.span <= len(data)}
    if kind.kind == "array":
        element = kind.target
        step = element.size if element else 0
        if not step or not kind.count:
            return []
        return [decode(element, data[i * step:(i + 1) * step]) for i in range(kind.count)
                if (i + 1) * step <= len(data)]
    size = kind.size
    chunk = data[:size] if size else data
    if kind.kind == "float":
        if size == 4:
            return float32(struct.unpack("<f", chunk)[0])
        if size == 8:
            return struct.unpack("<d", chunk)[0]
    if kind.kind in ("int", "uint", "bool", "ptr", "enum", "float"):
        signed = kind.kind == "int" or (kind.kind == "enum" and kind.signed)
        return int.from_bytes(chunk, "little", signed=signed)
    raise ValueError(f"không giải mã được kiểu {kind.kind} ({ctype.name})")
