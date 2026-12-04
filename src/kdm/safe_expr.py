"""Parser biểu thức chỉ đọc (plan mục 7.2).

Hàm tính biểu thức của Keil ghi được vào chip (`g_x = 5`, `g_cnt++`), nên mọi biểu
thức phải đi qua đây. Backend chỉ nhận đối tượng SafeExpr và chỉ gửi đi
`SafeExpr.text` - bản in lại từ cây cú pháp, không bao giờ là chuỗi gốc.

Cú pháp được phép: tên (kể cả `\\module\\var` kiểu Keil), hằng số, `. -> []`,
một ngôi `* & - ~ !`, hai ngôi số học/bit/so sánh/logic, ép kiểu, sizeof.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterator, Union

from .errors import ErrorCode, KdmError

MAX_LENGTH = 256

_BUILTIN_TYPE_WORDS = {"void", "char", "short", "int", "long", "float", "double", "signed",
                       "unsigned", "_Bool", "bool"}
# Tên kiểu được ép kiểu không cần '*': chỉ kiểu chuẩn, để `(ten_ham)(x)` không lọt.
_STD_TYPES = {"int8_t", "int16_t", "int32_t", "int64_t", "uint8_t", "uint16_t", "uint32_t",
              "uint64_t", "size_t", "intptr_t", "uintptr_t"}
_QUALIFIERS = {"const", "volatile"}
_KEYWORDS = {"auto", "break", "case", "continue", "default", "do", "else", "enum", "extern",
             "for", "goto", "if", "inline", "register", "restrict", "return", "static",
             "struct", "switch", "typedef", "union", "while", "asm", "__asm"
             } | _BUILTIN_TYPE_WORDS | _QUALIFIERS

_BINARY_PRECEDENCE = {
    "||": 1, "&&": 2, "|": 3, "^": 4, "&": 5, "==": 6, "!=": 6,
    "<": 7, ">": 7, "<=": 7, ">=": 7, "<<": 8, ">>": 8,
    "+": 9, "-": 9, "*": 10, "/": 10, "%": 10,
}
_UNARY_OPERATORS = {"*", "&", "-", "~", "!"}

_INT_SUFFIX = r"(?:[uU](?:ll|LL|[lL])?|(?:ll|LL|[lL])[uU]?)?"
_TOKEN_RE = re.compile(
    r"(?P<ws>[ \t]+)"
    r"|(?P<float>(?:\d+\.\d*(?:[eE][+-]?\d+)?|\.\d+(?:[eE][+-]?\d+)?|\d+[eE][+-]?\d+)[fFlL]?)"
    r"|(?P<hex>0[xX][0-9a-fA-F]+" + _INT_SUFFIX + r")"
    r"|(?P<int>\d+" + _INT_SUFFIX + r")"
    r"|(?P<char>'(?:[^'\\]|\\[abfnrtv0\\'\"?]|\\x[0-9a-fA-F]{1,2}|\\[0-7]{1,3})')"
    r"|(?P<scoped>\\\\?[A-Za-z_]\w*(?:\\[A-Za-z_]\w*)+)"
    r"|(?P<ident>[A-Za-z_]\w*)"
    r"|(?P<op><<=|>>=|\+\+|--|->|<<|>>|<=|>=|==|!=|&&|\|\||\+=|-=|\*=|/=|%=|&=|\^=|\|="
    r"|//|/\*|[-+*/%&|^~!<>=.\[\]()?:,;{}#])",
    re.ASCII,
)

_FORBIDDEN = {
    "=": "phép gán", "+=": "phép gán", "-=": "phép gán", "*=": "phép gán", "/=": "phép gán",
    "%=": "phép gán", "&=": "phép gán", "^=": "phép gán", "|=": "phép gán",
    "<<=": "phép gán", ">>=": "phép gán", "++": "tăng biến", "--": "giảm biến",
    ",": "dấu phẩy", ";": "dấu chấm phẩy", "?": "toán tử ba ngôi", ":": "dấu ':'",
    "{": "dấu ngoặc nhọn", "}": "dấu ngoặc nhọn", "#": "dấu '#'", "//": "comment",
    "/*": "comment",
}


def _unsafe(message: str) -> KdmError:
    return KdmError(ErrorCode.UNSAFE_EXPR, message)


# ---------------------------------------------------------------- cây cú pháp

@dataclass(frozen=True)
class Num:
    text: str
    value: Union[int, float]


@dataclass(frozen=True)
class Char:
    text: str
    value: int


@dataclass(frozen=True)
class Ident:
    name: str


@dataclass(frozen=True)
class Member:
    obj: "Node"
    field: str
    arrow: bool


@dataclass(frozen=True)
class Index:
    obj: "Node"
    index: "Node"


@dataclass(frozen=True)
class Unary:
    op: str
    operand: "Node"


@dataclass(frozen=True)
class Binary:
    op: str
    left: "Node"
    right: "Node"


@dataclass(frozen=True)
class TypeName:
    base: str
    pointers: int = 0

    def __str__(self) -> str:
        return self.base + (" " + "*" * self.pointers if self.pointers else "")


@dataclass(frozen=True)
class Cast:
    type: TypeName
    operand: "Node"


@dataclass(frozen=True)
class SizeofType:
    type: TypeName


@dataclass(frozen=True)
class SizeofExpr:
    operand: "Node"


Node = Union[Num, Char, Ident, Member, Index, Unary, Binary, Cast, SizeofType, SizeofExpr]


def to_text(node: Node) -> str:
    """In lại cây cú pháp, đóng ngoặc đầy đủ để Keil không thể hiểu khác."""
    if isinstance(node, (Num, Char)):
        return node.text
    if isinstance(node, Ident):
        return node.name
    if isinstance(node, Member):
        return f"{to_text(node.obj)}{'->' if node.arrow else '.'}{node.field}"
    if isinstance(node, Index):
        return f"{to_text(node.obj)}[{to_text(node.index)}]"
    if isinstance(node, Unary):
        return f"({node.op}{to_text(node.operand)})"
    if isinstance(node, Binary):
        return f"({to_text(node.left)} {node.op} {to_text(node.right)})"
    if isinstance(node, Cast):
        return f"(({node.type}){to_text(node.operand)})"
    if isinstance(node, SizeofType):
        return f"sizeof({node.type})"
    if isinstance(node, SizeofExpr):
        return f"sizeof({to_text(node.operand)})"
    raise AssertionError(f"node lạ: {node!r}")


@dataclass(frozen=True)
class SafeExpr:
    node: Node

    @property
    def text(self) -> str:
        return to_text(self.node)

    @property
    def is_lvalue(self) -> bool:
        return is_lvalue(self.node)


def is_lvalue(node: Node) -> bool:
    return isinstance(node, (Ident, Member, Index)) or (
        isinstance(node, Unary) and node.op == "*")


def identifiers(node: Node) -> set[str]:
    """Tên biến gốc xuất hiện trong biểu thức (không gồm tên field và tên kiểu)."""
    if isinstance(node, Ident):
        return {node.name}
    if isinstance(node, Member):
        return identifiers(node.obj)
    if isinstance(node, Index):
        return identifiers(node.obj) | identifiers(node.index)
    if isinstance(node, (Unary, Cast, SizeofExpr)):
        return identifiers(node.operand)
    if isinstance(node, Binary):
        return identifiers(node.left) | identifiers(node.right)
    return set()


def reads(node: Node) -> Iterator[tuple[Node, str]]:
    """Liệt kê các lvalue sẽ bị ĐỌC khi tính biểu thức, để kiểm tra vùng nhớ trước.

    Trả (node, kind): "value" = đọc cả đối tượng; "base" = gốc của `x[i]`, chỉ bị đọc
    khi nó là con trỏ (<= 4 byte).
    """
    yield from _value(node)


def _value(node: Node) -> Iterator[tuple[Node, str]]:
    if isinstance(node, Ident):
        yield node, "value"
    elif isinstance(node, Member):
        yield node, "value"
        yield from (_value(node.obj) if node.arrow else _address(node.obj))
    elif isinstance(node, Index):
        yield node, "value"
        yield from _base(node.obj)
        yield from _value(node.index)
    elif isinstance(node, Unary):
        if node.op == "&":
            yield from _address(node.operand)
        else:
            if node.op == "*":
                yield node, "value"
            yield from _value(node.operand)
    elif isinstance(node, Binary):
        yield from _value(node.left)
        yield from _value(node.right)
    elif isinstance(node, Cast):
        yield from _value(node.operand)


def _address(node: Node) -> Iterator[tuple[Node, str]]:
    """Chỉ tính địa chỉ của node: đọc những gì cần để ra địa chỉ."""
    if isinstance(node, Ident):
        return
    if isinstance(node, Member):
        yield from (_value(node.obj) if node.arrow else _address(node.obj))
    elif isinstance(node, Index):
        yield from _base(node.obj)
        yield from _value(node.index)
    elif isinstance(node, Unary) and node.op == "*":
        yield from _value(node.operand)
    else:
        yield from _value(node)


def _base(node: Node) -> Iterator[tuple[Node, str]]:
    if is_lvalue(node):
        yield node, "base"
        yield from _address(node)
    else:
        yield from _value(node)


# ---------------------------------------------------------------- parser

@dataclass(frozen=True)
class _Token:
    kind: str
    text: str


def _tokenize(text: str) -> list[_Token]:
    if len(text) > MAX_LENGTH:
        raise _unsafe(f"Biểu thức dài hơn {MAX_LENGTH} ký tự")
    for ch in text:
        if ch != "\t" and not (" " <= ch <= "~"):
            raise _unsafe("Biểu thức chứa xuống dòng, ký tự điều khiển hoặc ngoài ASCII")
    tokens: list[_Token] = []
    pos = 0
    while pos < len(text):
        match = _TOKEN_RE.match(text, pos)
        if not match:
            what = "chuỗi ký tự" if text[pos] == '"' else f"ký tự {text[pos]!r}"
            raise _unsafe(f"Không cho phép {what}")
        pos = match.end()
        kind = match.lastgroup
        if kind == "ws":
            continue
        value = match.group()
        if kind == "op" and value in _FORBIDDEN:
            raise _unsafe(f"Không cho phép {_FORBIDDEN[value]} ('{value}')")
        tokens.append(_Token(kind, value))
    if not tokens:
        raise _unsafe("Biểu thức rỗng")
    return tokens


_ESCAPES = {"a": 7, "b": 8, "f": 12, "n": 10, "r": 13, "t": 9, "v": 11, "0": 0,
            "\\": 92, "'": 39, '"': 34, "?": 63}


def _char_value(text: str) -> int:
    body = text[1:-1]
    if not body.startswith("\\"):
        return ord(body)
    esc = body[1:]
    if esc.startswith("x"):
        return int(esc[1:], 16)
    if esc.isdigit():
        return int(esc, 8)
    return _ESCAPES[esc]


def _int_value(text: str) -> int:
    digits = text.rstrip("uUlL")
    if digits[:2].lower() == "0x":
        return int(digits, 16)
    if len(digits) > 1 and digits[0] == "0":
        if any(c in "89" for c in digits):
            raise _unsafe(f"Hằng bát phân không hợp lệ: {text}")
        return int(digits, 8)
    return int(digits, 10)


class _Parser:
    def __init__(self, tokens: list[_Token]):
        self.tokens = tokens
        self.pos = 0

    def peek(self, offset: int = 0) -> _Token | None:
        index = self.pos + offset
        return self.tokens[index] if index < len(self.tokens) else None

    def peek_op(self) -> str | None:
        token = self.peek()
        return token.text if token and token.kind == "op" else None

    def next(self) -> _Token:
        token = self.peek()
        if token is None:
            raise _unsafe("Biểu thức kết thúc giữa chừng")
        self.pos += 1
        return token

    def expect(self, op: str) -> None:
        token = self.next()
        if token.kind != "op" or token.text != op:
            raise _unsafe(f"Cần '{op}' nhưng gặp '{token.text}'")

    def parse(self) -> Node:
        node = self.binary(1)
        if self.peek() is not None:
            token = self.peek()
            if token.text == "(":
                raise _unsafe("Không cho phép gọi hàm")
            raise _unsafe(f"Thừa '{token.text}' trong biểu thức")
        return node

    def binary(self, min_precedence: int) -> Node:
        left = self.unary()
        while True:
            op = self.peek_op()
            precedence = _BINARY_PRECEDENCE.get(op or "")
            if precedence is None or precedence < min_precedence:
                return left
            self.next()
            left = Binary(op, left, self.binary(precedence + 1))

    def unary(self) -> Node:
        token = self.peek()
        if token is None:
            raise _unsafe("Biểu thức kết thúc giữa chừng")
        if token.kind == "op" and token.text in _UNARY_OPERATORS:
            self.next()
            return Unary(token.text, self.unary())
        if token.kind == "ident" and token.text == "sizeof":
            self.next()
            if self.peek_op() == "(":
                saved = self.pos
                self.next()
                type_name = self.try_type_name()
                if type_name is not None:
                    return SizeofType(type_name)
                self.pos = saved
            return SizeofExpr(self.unary())
        if token.kind == "op" and token.text == "(":
            saved = self.pos
            self.next()
            type_name = self.try_type_name()
            if type_name is not None:
                return Cast(type_name, self.unary())
            self.pos = saved
        return self.postfix()

    def try_type_name(self) -> TypeName | None:
        """Sau '(': đọc `type *...)`. Không phải kiểu thì trả None và không đổi vị trí."""
        start = self.pos
        words: list[str] = []
        token = self.peek()
        while token and token.kind == "ident" and token.text in _QUALIFIERS:
            self.next()
            token = self.peek()
        needs_pointer = False
        if token and token.kind == "ident" and token.text in ("struct", "union", "enum"):
            self.next()
            name = self.peek()
            if not name or name.kind != "ident" or name.text in _KEYWORDS:
                self.pos = start
                return None
            self.next()
            words = [token.text, name.text]
        elif token and token.kind == "ident" and token.text in _BUILTIN_TYPE_WORDS:
            while token and token.kind == "ident" and token.text in _BUILTIN_TYPE_WORDS:
                words.append(self.next().text)
                token = self.peek()
        elif token and token.kind == "ident" and token.text not in _KEYWORDS:
            words = [self.next().text]
            # typedef riêng (TIM_TypeDef...) chỉ nhận dạng con trỏ `(T *)`.
            needs_pointer = words[0] not in _STD_TYPES
        else:
            self.pos = start
            return None
        pointers = 0
        while True:
            token = self.peek()
            if token and token.kind == "op" and token.text == "*":
                pointers += 1
            elif not (token and token.kind == "ident" and token.text in _QUALIFIERS):
                break
            self.next()
        if self.peek_op() != ")" or (needs_pointer and pointers == 0):
            self.pos = start
            return None
        self.next()
        return TypeName(" ".join(words), pointers)

    def postfix(self) -> Node:
        node = self.primary()
        while True:
            op = self.peek_op()
            if op in (".", "->"):
                self.next()
                name = self.next()
                if name.kind != "ident" or name.text in _KEYWORDS:
                    raise _unsafe(f"Tên field không hợp lệ: '{name.text}'")
                node = Member(node, name.text, op == "->")
            elif op == "[":
                self.next()
                index = self.binary(1)
                self.expect("]")
                node = Index(node, index)
            elif op == "(":
                raise _unsafe("Không cho phép gọi hàm")
            else:
                return node

    def primary(self) -> Node:
        token = self.next()
        if token.kind in ("int", "hex"):
            return Num(token.text, _int_value(token.text))
        if token.kind == "float":
            return Num(token.text, float(token.text.rstrip("fFlL")))
        if token.kind == "char":
            return Char(token.text, _char_value(token.text))
        if token.kind == "scoped":
            return Ident(token.text)
        if token.kind == "ident":
            if token.text in _KEYWORDS or token.text == "sizeof":
                raise _unsafe(f"Từ khoá không được dùng ở đây: '{token.text}'")
            return Ident(token.text)
        if token.text == "(":
            node = self.binary(1)
            self.expect(")")
            return node
        raise _unsafe(f"Không mong đợi '{token.text}'")


def parse(text: str) -> SafeExpr:
    """Phân tích biểu thức; ném KdmError(UNSAFE_EXPR) nếu không an toàn hoặc sai cú pháp."""
    if not isinstance(text, str):
        raise _unsafe("Biểu thức phải là chuỗi")
    try:
        node = _Parser(_tokenize(text)).parse()
    except RecursionError:
        raise _unsafe("Biểu thức lồng quá sâu") from None
    expr = SafeExpr(node)
    return expr
