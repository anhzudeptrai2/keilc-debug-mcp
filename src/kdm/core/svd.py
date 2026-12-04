"""Parser CMSIS-SVD: ngoại vi, thanh ghi, field, enum, readAction.

Hỗ trợ derivedFrom (peripheral/register/cluster/field/enumeratedValues), cluster,
mảng dim và bitOffset/bitWidth, lsb/msb, bitRange.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field, replace
from pathlib import Path

from ..errors import ErrorCode, KdmError


@dataclass(frozen=True)
class EnumValue:
    name: str
    value: int
    care_mask: int
    description: str = ""


@dataclass(frozen=True)
class Field:
    name: str
    lsb: int
    width: int
    description: str = ""
    enums: tuple[EnumValue, ...] = ()
    default_enum: str | None = None
    read_action: str | None = None


@dataclass(frozen=True)
class Register:
    peripheral: str
    name: str
    address: int
    size: int                      # byte
    access: str | None
    read_action: str | None
    fields: tuple[Field, ...] = ()
    description: str = ""

    @property
    def full_name(self) -> str:
        return f"{self.peripheral}.{self.name}"

    @property
    def side_effect(self) -> str | None:
        """readAction của thanh ghi hoặc của một field bất kỳ trong nó."""
        if self.read_action:
            return self.read_action
        for item in self.fields:
            if item.read_action:
                return f"{item.read_action} (field {item.name})"
        return None


@dataclass
class Peripheral:
    name: str
    base: int
    registers: list[Register] = field(default_factory=list)
    description: str = ""


def parse_number(text: str) -> int:
    value = text.strip().lower().replace("+", "")
    multiplier = 1
    if value.startswith("#"):
        return int(value[1:].replace("x", "0"), 2)
    if value and value[-1] in "kmgt" and not value.startswith("0x"):
        multiplier = 1024 ** ("kmgt".index(value[-1]) + 1)
        value = value[:-1]
    if value.startswith("0x"):
        return int(value, 16) * multiplier
    if value.startswith("0b"):
        return int(value[2:], 2) * multiplier
    return int(value, 10) * multiplier


def _text(element: ET.Element, tag: str, default: str | None = None) -> str | None:
    child = element.find(tag)
    if child is None or child.text is None:
        return default
    return " ".join(child.text.split())


def _number(element: ET.Element, tag: str, default: int | None = None) -> int | None:
    value = _text(element, tag)
    return default if value is None else parse_number(value)


def _dim_instances(element: ET.Element, name: str) -> list[tuple[str, int]]:
    """Bung mảng dim thành [(tên, độ lệch địa chỉ)]."""
    dim = _number(element, "dim")
    if dim is None:
        return [(name, 0)]
    increment = _number(element, "dimIncrement", 0)
    index_text = _text(element, "dimIndex")
    if index_text is None:
        indices = [str(i) for i in range(dim)]
    elif re.fullmatch(r"\d+-\d+", index_text):
        low, high = (int(x) for x in index_text.split("-"))
        indices = [str(i) for i in range(low, high + 1)]
    elif re.fullmatch(r"[A-Z]-[A-Z]", index_text):
        indices = [chr(c) for c in range(ord(index_text[0]), ord(index_text[2]) + 1)]
    else:
        indices = [x.strip() for x in index_text.split(",")]
    result = []
    for position in range(dim):
        index = indices[position] if position < len(indices) else str(position)
        if "[%s]" in name:
            label = name.replace("[%s]", f"[{index}]")
        else:
            label = name.replace("%s", index)
        result.append((label, position * increment))
    return result


class SvdDevice:
    def __init__(self, path: Path):
        self.path = Path(path)
        try:
            root = ET.parse(self.path).getroot()
        except (OSError, ET.ParseError) as exc:
            raise KdmError(ErrorCode.CONFIG_ERROR, f"Không đọc được SVD {self.path}: {exc}",
                           "Sửa project.svd trong profile.toml.") from exc
        self.name = _text(root, "name", "?")
        self._enum_by_name: dict[str, ET.Element] = {}
        for node in root.iter("enumeratedValues"):
            name = _text(node, "name")
            if name:
                self._enum_by_name.setdefault(name, node)
        defaults = {"size": _number(root, "size", 32), "access": _text(root, "access")}
        elements = {}
        for node in root.iterfind("./peripherals/peripheral"):
            elements[_text(node, "name")] = node
        self.peripherals: dict[str, Peripheral] = {}
        for name, node in elements.items():
            for label, offset in _dim_instances(node, name):
                self.peripherals[label.upper()] = self._peripheral(
                    label, offset, node, elements, defaults)

    # ------------------------------------------------------------ parse

    def _peripheral(self, label, offset, node, elements, defaults) -> Peripheral:
        chain = [node]
        seen = {node}
        while chain[-1].get("derivedFrom"):
            parent = elements.get(chain[-1].get("derivedFrom").split(".")[-1])
            if parent is None or parent in seen:
                break
            chain.append(parent)
            seen.add(parent)

        def inherited(tag):
            for item in chain:
                value = _text(item, tag)
                if value is not None:
                    return value
            return None

        base = parse_number(inherited("baseAddress") or "0") + offset
        props = dict(defaults)
        for item in reversed(chain):
            if item.find("size") is not None:
                props["size"] = _number(item, "size")
            if item.find("access") is not None:
                props["access"] = _text(item, "access")
        container = next((item.find("registers") for item in chain
                          if item.find("registers") is not None), None)
        peripheral = Peripheral(label, base, [], inherited("description") or "")
        if container is not None:
            self._registers(peripheral, container, base, "", props, {})
        peripheral.registers.sort(key=lambda r: (r.address, r.name))
        return peripheral

    def _registers(self, peripheral, container, base, prefix, props, inherited_by_name):
        """Duyệt register/cluster; `inherited_by_name` phục vụ derivedFrom trong cùng cấp."""
        by_name: dict[str, ET.Element] = {}
        for child in container:
            if child.tag in ("register", "cluster"):
                by_name[_text(child, "name", "")] = child
        scope = {**inherited_by_name, **by_name}
        for child in container:
            if child.tag not in ("register", "cluster"):
                continue
            chain = [child]
            while chain[-1].get("derivedFrom"):
                parent = scope.get(chain[-1].get("derivedFrom").split(".")[-1])
                if parent is None or parent in chain:
                    break
                chain.append(parent)

            def merged(tag, items=chain):
                for item in items:
                    found = item.find(tag)
                    if found is not None:
                        return found
                return None

            view = ET.Element(child.tag)
            for tag in ("name", "addressOffset", "size", "access", "readAction", "dim",
                        "dimIncrement", "dimIndex", "description", "fields"):
                found = merged(tag)
                if found is not None:
                    view.append(found)
            name = _text(view, "name", "?")
            offset = _number(view, "addressOffset", 0)
            local = dict(props)
            if view.find("size") is not None:
                local["size"] = _number(view, "size")
            if view.find("access") is not None:
                local["access"] = _text(view, "access")
            for label, extra in _dim_instances(view, name):
                address = base + offset + extra
                if child.tag == "cluster":
                    source = next((item for item in chain
                                   if item.find("register") is not None
                                   or item.find("cluster") is not None), child)
                    self._registers(peripheral, source, address, f"{prefix}{label}.", local, scope)
                else:
                    peripheral.registers.append(Register(
                        peripheral=peripheral.name,
                        name=prefix + label,
                        address=address,
                        size=max(1, (local["size"] or 32) // 8),
                        access=local["access"],
                        read_action=_text(view, "readAction"),
                        fields=self._fields(view.find("fields")),
                        description=_text(view, "description", ""),
                    ))

    def _fields(self, container) -> tuple[Field, ...]:
        if container is None:
            return ()
        by_name = {_text(f, "name"): f for f in container.iterfind("field")}
        result = []
        for node in container.iterfind("field"):
            chain = [node]
            while chain[-1].get("derivedFrom"):
                parent = by_name.get(chain[-1].get("derivedFrom").split(".")[-1])
                if parent is None or parent in chain:
                    break
                chain.append(parent)
            view = ET.Element("field")
            for tag in ("name", "description", "bitOffset", "bitWidth", "lsb", "msb",
                        "bitRange", "readAction", "dim", "dimIncrement", "dimIndex"):
                for item in chain:
                    found = item.find(tag)
                    if found is not None:
                        view.append(found)
                        break
            enum_nodes = next((item.findall("enumeratedValues") for item in chain
                               if item.find("enumeratedValues") is not None), [])
            if view.find("bitOffset") is not None:
                lsb = _number(view, "bitOffset")
                width = _number(view, "bitWidth", 1)
            elif view.find("lsb") is not None:
                lsb = _number(view, "lsb")
                width = _number(view, "msb") - lsb + 1
            else:
                match = re.fullmatch(r"\[(\d+):(\d+)\]", _text(view, "bitRange", "") or "")
                if not match:
                    continue
                lsb = int(match.group(2))
                width = int(match.group(1)) - lsb + 1
            enums, default = self._enums(enum_nodes, width)
            for label, extra in _dim_instances(view, _text(view, "name", "?")):
                result.append(Field(label, lsb + extra, width, _text(view, "description", ""),
                                    enums, default, _text(view, "readAction")))
        result.sort(key=lambda f: f.lsb)
        return tuple(result)

    def _enums(self, nodes, width) -> tuple[tuple[EnumValue, ...], str | None]:
        if not nodes:
            return (), None
        node = next((n for n in nodes if _text(n, "usage", "read") in ("read", "read-write")),
                    nodes[0])
        reference = node.get("derivedFrom")
        if reference and node.find("enumeratedValue") is None:
            node = self._enum_by_name.get(reference.split(".")[-1], node)
        values = []
        default = None
        full_mask = (1 << width) - 1
        for item in node.iterfind("enumeratedValue"):
            name = _text(item, "name", "?")
            if _text(item, "isDefault", "false") in ("true", "1"):
                default = name
                continue
            raw = _text(item, "value")
            if raw is None:
                continue
            care = full_mask
            lowered = raw.strip().lower()
            if lowered.startswith("#") or lowered.startswith("0b"):
                bits = lowered[1:] if lowered.startswith("#") else lowered[2:]
                for position, bit in enumerate(reversed(bits)):
                    if bit == "x":
                        care &= ~(1 << position)
                value = int(bits.replace("x", "0"), 2)
            else:
                value = parse_number(raw)
            values.append(EnumValue(name, value, care, _text(item, "description", "")))
        return tuple(values), default

    # ------------------------------------------------------------ tra cứu

    def peripheral(self, name: str) -> Peripheral:
        found = self.peripherals.get(name.upper())
        if found is None:
            raise KdmError(ErrorCode.SYMBOL_NOT_FOUND,
                           f"SVD {self.name} không có ngoại vi '{name}'",
                           "Ngoại vi có trong SVD: " + ", ".join(sorted(
                               p.name for p in self.peripherals.values())[:60]))
        return found

    def resolve(self, spec: str) -> list[Register]:
        """'TIM2' -> mọi thanh ghi; 'TIM2.CR1' -> một thanh ghi."""
        peripheral_name, _, register_name = spec.strip().partition(".")
        peripheral = self.peripheral(peripheral_name)
        if not register_name:
            return list(peripheral.registers)
        matches = [r for r in peripheral.registers if r.name.upper() == register_name.upper()]
        if not matches:
            raise KdmError(ErrorCode.SYMBOL_NOT_FOUND,
                           f"{peripheral.name} không có thanh ghi '{register_name}'",
                           "Thanh ghi có: " + ", ".join(r.name for r in peripheral.registers[:80]))
        return matches

    def registers_overlapping(self, address: int, length: int) -> list[Register]:
        end = address + length
        return [register
                for peripheral in self.peripherals.values()
                for register in peripheral.registers
                if register.address < end and address < register.address + register.size]


def decode(register: Register, raw: int) -> list[dict]:
    result = []
    for item in register.fields:
        value = (raw >> item.lsb) & ((1 << item.width) - 1)
        entry: dict = {"name": item.name,
                       "bits": str(item.lsb) if item.width == 1
                       else f"{item.lsb + item.width - 1}:{item.lsb}",
                       "value": value}
        if item.description:
            entry["desc"] = item.description
        meaning = next((e for e in item.enums
                        if (value & e.care_mask) == (e.value & e.care_mask)), None)
        if meaning is not None:
            entry["meaning"] = (f"{meaning.name}: {meaning.description}"
                                if meaning.description else meaning.name)
        elif item.default_enum:
            entry["meaning"] = item.default_enum
        result.append(entry)
    return result


_CACHE: dict[tuple[str, int, int], SvdDevice] = {}


def load_svd(path: Path) -> SvdDevice:
    path = Path(path)
    try:
        stat = path.stat()
    except OSError as exc:
        raise KdmError(ErrorCode.CONFIG_ERROR, f"Không tìm thấy SVD: {path}",
                       "Sửa project.svd trong profile.toml.") from exc
    key = (str(path.resolve()), stat.st_mtime_ns, stat.st_size)
    if key not in _CACHE:
        if len(_CACHE) > 8:
            _CACHE.clear()
        _CACHE[key] = SvdDevice(path)
    return _CACHE[key]


__all__ = ["EnumValue", "Field", "Register", "Peripheral", "SvdDevice", "decode",
           "load_svd", "parse_number", "replace"]
