"""Kiểu DWARF: dựng kiểu, tìm biến (symbol + DWARF), đi theo biểu thức, giải mã byte."""

import struct

import pytest

from kdm import safe_expr
from kdm.core import typed
from kdm.core.dwarf import AmbiguousName, CType, TypeIndex, location_address
from kdm.core.elf import Symbol, load_elf

from conftest import AXF


# ---------------------------------------------------------------- DIE giả

class Attr:
    def __init__(self, value):
        self.value = value


class Die:
    _counter = 100

    def __init__(self, tag, children=(), type=None, **attrs):
        Die._counter += 1
        self.offset = Die._counter
        self.tag = tag
        self.children = list(children)
        self.ref = type
        self.attributes = {key: Attr(value) for key, value in attrs.items()}
        if type is not None:
            self.attributes["DW_AT_type"] = Attr(0)

    def iter_children(self):
        return iter(self.children)

    def get_DIE_from_attribute(self, name):
        return self.ref


def base(name, size, encoding):
    return Die("DW_TAG_base_type", DW_AT_name=name.encode(), DW_AT_byte_size=size,
               DW_AT_encoding=encoding)


U8, U16, U32 = base("unsigned char", 1, 8), base("unsigned short", 2, 7), base("unsigned int", 4, 7)
I32, FLT = base("int", 4, 5), base("float", 4, 4)


def member(name, kind, offset=0, **extra):
    attrs = {"DW_AT_data_member_location": offset}
    attrs.update(extra)
    if name is not None:
        attrs["DW_AT_name"] = name.encode()
    return Die("DW_TAG_member", type=kind, **attrs)


def struct_die(name, members, size, tag="DW_TAG_structure_type"):
    return Die(tag, members, DW_AT_name=name.encode(), DW_AT_byte_size=size)


def array_die(element, *counts):
    return Die("DW_TAG_array_type", [Die("DW_TAG_subrange_type", DW_AT_upper_bound=n - 1)
                                     for n in counts], type=element)


class FakeElf:
    def __init__(self, *symbols):
        self.symbols = list(symbols)

    def find_all(self, name):
        return [s for s in self.symbols if s.name == name]


def index_of(*variables, symbols=()):
    """variables: (tên, file, external, địa chỉ DWARF hoặc None, DIE kiểu)."""
    index = TypeIndex.__new__(TypeIndex)
    index.elf, index.error, index._memo, index._resolved = FakeElf(*symbols), None, {}, {}
    index._candidates = {}
    for name, file, external, address, kind in variables:
        index._candidates.setdefault(name, []).append((file, external, address, Die(
            "DW_TAG_variable", type=kind)))
    return index


def parse(index, text):
    return typed.resolve(safe_expr.parse(text).node, index, lambda a: 0, lambda n: 0)


# ---------------------------------------------------------------- vị trí

def test_location_address_forms():
    assert location_address([3, 0x78, 0, 0, 0x20]) == 0x20000078
    assert location_address([3, 0x84, 0, 0, 0x20, 0x23, 10]) == 0x2000008E
    assert location_address([3, 0x84, 0, 0, 0x20, 0x23, 0x94, 0x01]) == 0x20000084 + 148
    # biểu thức tính toán (armclang ở vài biến): không đoán
    assert location_address([3, 0x78, 0, 0, 0x20, 0x94, 1, 0x31, 0x1E, 0x30, 0x22]) is None
    assert location_address([0x91, 0x7C]) is None and location_address(None) is None


# ---------------------------------------------------------------- dựng kiểu

def test_struct_members_typedef_names_and_sizes():
    point = struct_die("Point", [member("x", I32, 0), member("y", I32, 4)], 8)
    alias = Die("DW_TAG_typedef", type=point, DW_AT_name=b"Point_t")
    qualified = Die("DW_TAG_volatile_type", type=Die("DW_TAG_const_type", type=alias))
    index = index_of(("origin", "a.c", True, 0x20000000, qualified))
    variable = index.variable("origin")
    assert variable.type.name == "Point_t" and variable.type.size == 8
    assert variable.type.strip().kind == "struct" and variable.type.strip().name == "struct Point"
    assert [(m.name, m.offset, m.type.name) for m in variable.type.strip().members.values()] == [
        ("x", 0, "int"), ("y", 4, "int")]
    assert typed.decode(variable.type, struct.pack("<ii", 3, -4)) == {"x": 3, "y": -4}


def test_self_referencing_struct_through_typedef_pointer():
    # typedef struct Node Node_t; struct Node { Node_t *next; uint32_t v; };
    node = struct_die("Node", [], 8)
    alias = Die("DW_TAG_typedef", type=node, DW_AT_name=b"Node_t")
    pointer = Die("DW_TAG_pointer_type", type=alias, DW_AT_byte_size=4)
    node.children = [member("next", pointer, 0), member("v", U32, 4)]
    index = index_of(("head", "a.c", True, 0x20000100, alias))
    head = index.variable("head").type
    assert head.strip().members["next"].type.name == "Node_t *"
    assert head.strip().members["next"].type.strip().target.strip() is head.strip()
    assert typed.decode(head, struct.pack("<II", 0x20000108, 9)) == {"next": 0x20000108, "v": 9}


def test_arrays_multidimensional_and_scalars():
    index = index_of(("m", "a.c", True, 0x20000200, array_die(U8, 2, 3)),
                     ("v", "a.c", True, 0x20000300, array_die(FLT, 3)))
    grid = index.variable("m").type
    assert (grid.name, grid.size) == ("unsigned char[2][3]", 6)
    assert typed.decode(grid, bytes([1, 2, 3, 4, 5, 6])) == [[1, 2, 3], [4, 5, 6]]
    assert typed.decode(index.variable("v").type, struct.pack("<3f", 1.5, -2, 0)) == [1.5, -2.0, 0.0]


def test_enum_signedness_and_bool():
    colour = Die("DW_TAG_enumeration_type", [
        Die("DW_TAG_enumerator", DW_AT_name=b"A", DW_AT_const_value=-1),
        Die("DW_TAG_enumerator", DW_AT_name=b"B", DW_AT_const_value=2)],
        DW_AT_name=b"colour", DW_AT_byte_size=1)
    flag = base("_Bool", 1, 2)
    index = index_of(("c", "a.c", True, 0x20000000, colour), ("f", "a.c", True, 0x20000001, flag))
    enum = index.variable("c").type
    assert enum.name == "enum colour" and enum.size == 1 and enum.strip().enumerators[2] == "B"
    assert typed.decode(enum, b"\xff") == -1 and typed.decode(enum, b"\x02") == 2
    assert typed.decode(index.variable("f").type, b"\x01") == 1


def test_bitfields_dwarf3_and_dwarf4_encodings():
    # DWARF 3: DW_AT_bit_offset đếm từ bit cao của đơn vị lưu trữ 4 byte
    old = struct_die("Old", [
        member("a", U32, 0, DW_AT_bit_size=3, DW_AT_bit_offset=29, DW_AT_byte_size=4),
        member("b", U32, 0, DW_AT_bit_size=5, DW_AT_bit_offset=24, DW_AT_byte_size=4)], 4)
    # DWARF 4+: DW_AT_data_bit_offset là vị trí bit tuyệt đối
    new = struct_die("New", [
        member("a", U32, 0, DW_AT_bit_size=3, DW_AT_data_bit_offset=0),
        member("b", U32, 0, DW_AT_bit_size=5, DW_AT_data_bit_offset=3)], 4)
    index = index_of(("o", "a.c", True, 0x20000000, old), ("n", "a.c", True, 0x20000010, new))
    for name in ("o", "n"):
        members = index.variable(name).type.strip().members
        assert (members["a"].offset, members["a"].bit_shift, members["a"].bit_size) == (0, 0, 3)
        assert (members["b"].offset, members["b"].bit_shift, members["b"].bit_size) == (0, 3, 5)
        assert typed.decode(index.variable(name).type, bytes([0b11101_101, 0, 0, 0])) == {
            "a": 0b101, "b": 0b11101}
    signed = struct_die("S", [member("s", I32, 0, DW_AT_bit_size=4, DW_AT_data_bit_offset=4)], 4)
    value = index_of(("s", "a.c", True, 0, signed)).variable("s")
    assert value is None                                     # địa chỉ 0 = bị linker bỏ
    value = index_of(("s", "a.c", True, 4, signed)).variable("s")
    assert typed.decode(value.type, bytes([0xF0, 0, 0, 0])) == {"s": -1}


def test_anonymous_union_members_are_flattened():
    inner = struct_die("", [member("i", I32, 0), member("f", FLT, 0)], 4, "DW_TAG_union_type")
    outer = struct_die("Msg", [member("kind", U32, 0), member(None, inner, 4)], 8)
    index = index_of(("m", "a.c", True, 0x20000000, outer))
    members = index.variable("m").type.strip().members
    assert list(members) == ["kind", "i", "f"] and members["f"].offset == 4
    decoded = typed.decode(index.variable("m").type, struct.pack("<If", 7, 2.5))
    assert decoded["kind"] == 7 and decoded["f"] == 2.5


# ---------------------------------------------------------------- địa chỉ và trùng tên

def test_address_comes_from_symbol_table_then_dwarf():
    symbols = [Symbol("g", 0x20000050, 4, "var", True), Symbol("s", 0x20000060, 4, "var", False,
                                                                 "C:\\src\\a.c")]
    index = index_of(("g", "a.c", True, 0x20000000, U32), ("s", "a.c", False, 0x20000000, U32),
                     ("only_dwarf", "a.c", True, 0x20000070, U32), ("gone", "a.c", True, 0, U32),
                     symbols=symbols)
    assert index.variable("g").address == 0x20000050          # symbol của linker thắng DWARF
    assert index.variable("s").address == 0x20000060          # static: symbol local đúng file
    assert index.variable("only_dwarf").address == 0x20000070
    assert index.variable("gone") is None and index.variable("nope") is None


def test_static_with_same_name_in_two_files_is_ambiguous():
    symbols = [Symbol("count", 0x20000010, 4, "var", False, "a.c"),
               Symbol("count", 0x20000014, 4, "var", False, "b.c")]
    index = index_of(("count", "a.c", False, None, U32), ("count", "b.c", False, None, U32),
                     symbols=symbols)
    with pytest.raises(AmbiguousName) as caught:
        index.variable("count")
    assert caught.value.files == ["a.c", "b.c"]


# ---------------------------------------------------------------- đi theo biểu thức

def make_world():
    point = struct_die("Point", [member("x", I32, 0), member("y", I32, 4)], 8)
    pointer = Die("DW_TAG_pointer_type", type=point, DW_AT_byte_size=4)
    node = struct_die("Node", [], 12)
    alias = Die("DW_TAG_typedef", type=node, DW_AT_name=b"Node_t")
    node.children = [member("pos", point, 0), member("next", Die(
        "DW_TAG_pointer_type", type=alias, DW_AT_byte_size=4), 8)]
    return index_of(("pts", "a.c", True, 0x20000100, array_die(point, 4)),
                    ("p", "a.c", True, 0x20000200, pointer),
                    ("head", "a.c", True, 0x20000300, alias),
                    ("i", "a.c", True, 0x20000400, U32))


def test_resolve_members_arrays_and_pointer_chains():
    index = make_world()
    memory = {0x20000200: 0x20000108, 0x2000030C - 4: 0x20000320, 0x20000320 + 8: 0x20000340}
    reads = []

    def read_pointer(address):
        reads.append(address)
        return memory[address]

    def resolved(text, number=2):
        return typed.resolve(safe_expr.parse(text).node, index, read_pointer, lambda n: number)

    place = resolved("pts[2].y")
    assert (place.address, place.type.name) == (0x20000100 + 16 + 4, "int") and reads == []
    assert resolved("pts[i].x").address == 0x20000100 + 2 * 8        # chỉ số là biểu thức
    assert resolved("p->y").address == 0x2000010C and reads == [0x20000200]
    assert resolved("(*p).x").address == 0x20000108
    assert resolved("p[1].x").address == 0x20000108 + 8
    reads.clear()
    assert resolved("head.next->pos.y").address == 0x20000320 + 4
    assert reads == [0x20000300 + 8]


@pytest.mark.parametrize("text", ["nope", "p.x", "pts->nope", "i->x", "i[0]", "*i", "pts[0].z",
                                  "(unsigned char)i", "i + 1"])
def test_resolve_refuses_what_dwarf_cannot_walk(text):
    index = make_world()
    node = safe_expr.parse(text).node
    with pytest.raises(typed.Unresolved):
        typed.resolve(node, index, lambda a: 0x20000000, lambda n: 0)


# ---------------------------------------------------------------- axf thật (fault_lab, ARMCC5)

def test_real_axf_variables_types_and_addresses():
    types = load_elf(AXF).types()
    assert types.error is None
    canary = types.variable("g_canary")
    assert (canary.address, canary.type.size) == (0x20000010, 20)
    assert [(m.name, m.offset, m.type.name) for m in canary.type.strip().members.values()] == [
        ("buf", 0, "uint8_t[16]"), ("value", 16, "uint32_t")]
    data = bytes(range(16)) + struct.pack("<I", 0xDEADBEEF)
    assert typed.decode(canary.type, data) == {"buf": list(range(16)), "value": 0xDEADBEEF}
    static = types.variable("s_random")                       # static cấp file: uVision không thấy
    assert static.address == 0x20000038 and static.type.name == "uint32_t" and not static.external
    assert types.variable("uwTick").address == 0x20000044
    assert typed.resolve(safe_expr.parse("g_canary.buf[3]").node, types, None, None).address \
        == 0x20000013
    assert typed.resolve(safe_expr.parse("s_unaligned_buffer[2]").node, types, None, None).type.name \
        == "uint8_t"


def test_axf_without_dwarf_reports_error(tmp_path):
    types = TypeIndex.__new__(TypeIndex)
    types.elf, types.error, types._memo, types._candidates, types._resolved = (
        FakeElf(), "axf không có DWARF", {}, {}, {})
    assert types.variable("anything") is None and types.names() == []


def test_decode_rejects_unreadable_kinds():
    with pytest.raises(ValueError):
        typed.decode(CType("func", "function", 0), b"")


def test_float32_values_are_shortened_but_exact():
    from kdm.core.ctype import float32
    for text in (10.8611, 0.1, 1.5, 3.4e38, 1e-30, -20.0, 0.0):
        widened = struct.unpack("<f", struct.pack("<f", text))[0]
        assert float32(widened) == float(text)
        assert struct.unpack("<f", struct.pack("<f", float32(widened)))[0] == widened
    assert float32(float("inf")) == float("inf") and float32(float("nan")) != float32(float("nan"))
