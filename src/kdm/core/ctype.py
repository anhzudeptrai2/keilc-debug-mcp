"""Kiểu vô hướng trên Arm 32-bit: nhận diện theo tên, mã hoá và giải mã byte."""

from __future__ import annotations

import re
import struct
from dataclasses import dataclass


@dataclass(frozen=True)
class Scalar:
    kind: str   # "int" | "uint" | "float" | "bool" | "ptr"
    size: int


_NAMED = {
    # char không dấu mặc định trên Arm.
    "char": Scalar("uint", 1), "signed char": Scalar("int", 1),
    "unsigned char": Scalar("uint", 1),
    "bool": Scalar("bool", 1), "_Bool": Scalar("bool", 1),
    "short": Scalar("int", 2), "short int": Scalar("int", 2),
    "signed short": Scalar("int", 2), "unsigned short": Scalar("uint", 2),
    "unsigned short int": Scalar("uint", 2),
    "int": Scalar("int", 4), "signed": Scalar("int", 4), "signed int": Scalar("int", 4),
    "unsigned": Scalar("uint", 4), "unsigned int": Scalar("uint", 4),
    "long": Scalar("int", 4), "long int": Scalar("int", 4),
    "signed long": Scalar("int", 4), "unsigned long": Scalar("uint", 4),
    "unsigned long int": Scalar("uint", 4),
    "long long": Scalar("int", 8), "long long int": Scalar("int", 8),
    "signed long long": Scalar("int", 8), "unsigned long long": Scalar("uint", 8),
    "unsigned long long int": Scalar("uint", 8),
    "float": Scalar("float", 4), "double": Scalar("float", 8),
    "long double": Scalar("float", 8),
    "size_t": Scalar("uint", 4), "uintptr_t": Scalar("uint", 4), "intptr_t": Scalar("int", 4),
}
_STDINT = re.compile(r"(u?)int(8|16|32|64)_t")


def scalar(type_name: str | None) -> Scalar | None:
    """None nếu không phải kiểu vô hướng nhận ra được (struct, mảng, enum, typedef lạ)."""
    if not type_name:
        return None
    text = " ".join(w for w in type_name.replace("*", " * ").split()
                    if w not in ("const", "volatile"))
    if text.endswith("]"):
        return None
    if text.endswith("*"):
        return Scalar("ptr", 4)
    if text in _NAMED:
        return _NAMED[text]
    match = _STDINT.fullmatch(text)
    if match:
        return Scalar("uint" if match.group(1) else "int", int(match.group(2)) // 8)
    return None


def float32(value: float) -> float:
    """Số float32 ở dạng ngắn nhất vẫn đọc lại đúng (10.8611 thay vì 10.861100196838379)."""
    if value != value or value in (float("inf"), float("-inf")):
        return value
    for digits in range(6, 10):
        short = float(f"{value:.{digits}g}")
        try:
            if struct.unpack("<f", struct.pack("<f", short))[0] == value:
                return short
        except OverflowError:
            break
    return value


def decode(data: bytes, info: Scalar) -> int | float:
    if len(data) != info.size:
        raise ValueError(f"cần {info.size} byte, nhận {len(data)}")
    if info.kind == "float":
        if info.size == 4:
            return float32(struct.unpack("<f", data)[0])
        return struct.unpack("<d", data)[0]
    return int.from_bytes(data, "little", signed=info.kind == "int")


def encode(value: int | float, info: Scalar) -> bytes:
    """Ném ValueError nếu giá trị không biểu diễn được trong kiểu."""
    if info.kind == "float":
        try:
            return struct.pack("<f" if info.size == 4 else "<d", float(value))
        except OverflowError as exc:
            raise ValueError("giá trị vượt phạm vi float") from exc
    if isinstance(value, float):
        if not value.is_integer():
            raise ValueError("kiểu nguyên không nhận số lẻ")
        value = int(value)
    if info.kind == "bool" and value not in (0, 1):
        raise ValueError("bool chỉ nhận 0 hoặc 1")
    bits = info.size * 8
    low, high = ((-(1 << (bits - 1)), (1 << (bits - 1)) - 1) if info.kind == "int"
                 else (0, (1 << bits) - 1))
    if not low <= value <= high:
        raise ValueError(f"giá trị {value} ngoài phạm vi [{low}, {high}]")
    return value.to_bytes(info.size, "little", signed=info.kind == "int")
