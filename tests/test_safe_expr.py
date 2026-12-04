import random

import pytest

from kdm.errors import ErrorCode, KdmError
from kdm.safe_expr import MAX_LENGTH, Cast, Ident, identifiers, parse, reads, to_text

VALID = {
    "g_x": "g_x",
    "g_motor.duty": "g_motor.duty",
    "p->state": "p->state",
    "buf[3]": "buf[3]",
    "a.b[i + 1].c->d": "a.b[(i + 1)].c->d",
    "(rx_head - rx_tail) & 0x1FF <= 256": "((rx_head - rx_tail) & (0x1FF <= 256))",
    "((rx_head - rx_tail) & 0x1FF) <= 256": "(((rx_head - rx_tail) & 0x1FF) <= 256)",
    "a + b * c": "(a + (b * c))",
    "a - b - c": "((a - b) - c)",
    "a - -b": "(a - (-b))",
    "- -x": "(-(-x))",
    "& &x": "(&(&x))",
    "!flag && x != 0 || y == 'a'": "(((!flag) && (x != 0)) || (y == 'a'))",
    "*p": "(*p)",
    "*(uint32_t *)0x20000000": "(*((uint32_t *)0x20000000))",
    "(uint8_t)x": "((uint8_t)x)",
    "(unsigned long long)x << 32u": "(((unsigned long long)x) << 32u)",
    "((USART_TypeDef *)0x40013800)->SR": "((USART_TypeDef *)0x40013800)->SR",
    "(struct foo *)p": "((struct foo *)p)",
    "(const volatile char **)p": "((char **)p)",
    "sizeof(uint32_t)": "sizeof(uint32_t)",
    "sizeof(buf) / sizeof(buf[0])": "(sizeof(buf) / sizeof(buf[0]))",
    "(a) * b": "(a * b)",
    "(a * b)": "(a * b)",
    "\\main\\counter": "\\main\\counter",
    "\\\\proj\\main\\counter + 1": "(\\\\proj\\main\\counter + 1)",
    "x > 1.5e3f": "(x > 1.5e3f)",
    "c == '\\n'": "(c == '\\n')",
    "  g_x  ": "g_x",
}

UNSAFE = [
    "g_x = 5", "g_x=5", "g_x += 1", "g_x -= 1", "g_x *= 2", "g_x /= 2", "g_x %= 2",
    "g_x &= 1", "g_x |= 1", "g_x ^= 1", "g_x <<= 1", "g_x >>= 1",
    "g_cnt++", "++g_cnt", "g_cnt--", "--g_cnt", "a--b", "a++b",
    "f()", "f(1)", "g.method(2)", "p->fn()", "table[0](1)", "(f)(x)", "(*fp)(1)", "(fp)()",
    "_WBYTE(0x40000000, 1)", "(_WBYTE)(1)", "(my_type_name)(x)",
    "a, b", "x; y", "x;", "a ? b : c", "x\ny", "x\r", "x // c", "x /* c */",
    '"text"', "exec(\"reset\")", "`x`", "x @ y", "x $", "x \\", "{x}", "#x", "x = = 1",
    "", "   ", "a b", "a..b", "a.", "->a", "a[", "a]", "(a", "a)", "a +", "1 2",
    "if", "x.return", "int", "09", "+x", "a <: 1", "??=", "x = y == z", "é", "x\x00",
    "a" * (MAX_LENGTH + 1),
]


@pytest.mark.parametrize("text,canonical", VALID.items())
def test_valid_is_reprinted(text, canonical):
    assert parse(text).text == canonical


@pytest.mark.parametrize("text", VALID)
def test_canonical_is_stable(text):
    once = parse(text).text
    assert parse(once).text == once


@pytest.mark.parametrize("text", UNSAFE)
def test_unsafe_rejected(text):
    with pytest.raises(KdmError) as info:
        parse(text)
    assert info.value.code == ErrorCode.UNSAFE_EXPR


def test_non_string_rejected():
    with pytest.raises(KdmError):
        parse(5)


def test_deep_nesting_is_clean_error_or_ok():
    text = "(" * 120 + "x" + ")" * 120
    assert parse(text).text == "x"


def test_random_input_never_yields_side_effect_tokens():
    """Mọi chuỗi được chấp nhận, bản in lại không chứa gán, ++, --, gọi hàm."""
    atoms = ["a", "b", "1", "0x2", "(", ")", "[", "]", ".", "->", "+", "-", "*", "&", "=",
             "==", "<", "!", "~", "++", "--", ",", " ", "uint8_t", "sizeof", "|", "<<"]
    rng = random.Random(7)
    accepted = 0
    for _ in range(30000):
        text = "".join(rng.choice(atoms) for _ in range(rng.randint(1, 9)))
        try:
            expr = parse(text)
        except KdmError:
            continue
        accepted += 1
        out = expr.text
        stripped = out.replace("==", "").replace("<=", "").replace(">=", "").replace("!=", "")
        assert "=" not in stripped, (text, out)
        assert "++" not in out and "--" not in out, (text, out)
        for index, char in enumerate(out):
            if char == "(" and index:
                before = out[index - 1]
                # '(' chỉ được đứng sau toán tử, ngoặc, '[' hoặc sizeof.
                assert not (before.isalnum() or before in "_]") or out[:index].endswith(
                    "sizeof"), (text, out)
    assert accepted > 500


def test_identifiers():
    assert identifiers(parse("g_motor.duty + buf[i] - (uint8_t)x").node) == {
        "g_motor", "buf", "i", "x"}


def _read_texts(text):
    return [(to_text(node), kind) for node, kind in reads(parse(text).node)]


def test_reads_lists_only_what_is_read():
    assert _read_texts("a.b") == [("a.b", "value")]
    assert _read_texts("&a.b") == []
    assert _read_texts("sizeof(*p)") == []
    assert ("p", "value") in _read_texts("p->x")
    assert _read_texts("&p->x") == [("p", "value")]
    assert _read_texts("*p") == [("(*p)", "value"), ("p", "value")]
    assert ("i", "value") in _read_texts("buf[i]")
    assert ("buf", "base") in _read_texts("buf[i]")
    # `(*p).x` chỉ đọc field x, không đọc cả struct.
    assert ("(*p)", "value") not in _read_texts("(*p).x")


def test_cast_only_for_known_types_or_pointers():
    assert isinstance(parse("(uint32_t)x").node, Cast)
    assert isinstance(parse("(T *)x").node, Cast)
    assert parse("(x)").node == Ident("x")
