"""Mức quyền, vùng ghi và chặn đọc có tác dụng phụ (plan mục 7)."""

from __future__ import annotations

import re
from fnmatch import fnmatchcase

from . import safe_expr
from .chips.base import PERIPHERAL_REGION, ChipProfile
from .core.svd import Register, SvdDevice
from .errors import ErrorCode, KdmError

LEVELS = ("read", "control", "write")
MIN_REASON_LENGTH = 5

# Luôn từ chối ghi, bất kể cấu hình (plan mục 7.1).
FORBIDDEN_WRITE = [
    (0x00000000, 0x1FFFFFFF, "vùng code/Flash/option bytes"),
    (0x40000000, 0x5FFFFFFF, "vùng ngoại vi"),
    (0xE0000000, 0xFFFFFFFF, "vùng hệ thống"),
]

_REGION_RE = re.compile(r"\s*(0x[0-9a-fA-F]+)\s*-\s*(0x[0-9a-fA-F]+)\s*$")


def parse_region(text: str) -> tuple[int, int]:
    match = _REGION_RE.match(text)
    if not match:
        raise KdmError(ErrorCode.CONFIG_ERROR, f"Vùng ghi không hợp lệ: '{text}'",
                       'Dạng đúng: "0x20000000-0x20004FFF"')
    low, high = int(match.group(1), 16), int(match.group(2), 16)
    if low > high or high > 0xFFFFFFFF:
        raise KdmError(ErrorCode.CONFIG_ERROR, f"Vùng ghi không hợp lệ: '{text}'",
                       "Địa chỉ đầu phải nhỏ hơn địa chỉ cuối.")
    return low, high


def parse_allow_entry(entry: str) -> tuple[str, str]:
    """('exact', biểu thức chuẩn hoá) hoặc ('prefix', 'app.') cho mục kiểu "app.*"."""
    text = entry.strip()
    if text.endswith("*"):
        prefix = text[:-1].replace(" ", "")
        if not re.fullmatch(r"[A-Za-z_]\w*(?:(?:\.|->)\w+|\[\d+\])*\.", prefix):
            raise KdmError(ErrorCode.CONFIG_ERROR, f"safety.write_allow: mẫu '{entry}' sai",
                           'Mẫu tiền tố có dạng "app.*" (tên biến, dấu chấm, dấu *). Muốn bỏ '
                           "hạn chế thì để write_allow rỗng.")
        return "prefix", prefix
    try:
        parsed = safe_expr.parse(text)
    except KdmError as exc:
        raise KdmError(ErrorCode.CONFIG_ERROR,
                       f"safety.write_allow: '{entry}' không hợp lệ: {exc.message}", "") from None
    if not parsed.is_lvalue:
        raise KdmError(ErrorCode.CONFIG_ERROR,
                       f"safety.write_allow: '{entry}' phải là biến, field hoặc phần tử", "")
    return "exact", parsed.text


def parse_estop(text: str):
    """'app.cmd = 99' -> (SafeExpr của vế trái, số). Vế trái phải là biến ở địa chỉ cố định (không
    qua con trỏ) để dừng khẩn không phải đọc con trỏ nào."""
    from .core.sampler import is_static_path   # nhập muộn: tránh vòng nhập
    lhs, sep, rhs = text.partition("=")
    if not sep or rhs.lstrip().startswith("=") or lhs.rstrip().endswith(("!", "<", ">")):
        raise KdmError(ErrorCode.CONFIG_ERROR, f"safety.estop: '{text}' không phải phép gán",
                       'Dạng đúng: "app.cmd = 99".')
    try:
        target = safe_expr.parse(lhs)
    except KdmError as exc:
        raise KdmError(ErrorCode.CONFIG_ERROR,
                       f"safety.estop: vế trái '{lhs.strip()}' không hợp lệ: {exc.message}",
                       "") from None
    if not target.is_lvalue or not is_static_path(target.node):
        raise KdmError(ErrorCode.CONFIG_ERROR,
                       f"safety.estop: '{lhs.strip()}' phải là biến/field/phần tử chỉ số hằng",
                       "Không dùng con trỏ hay ép kiểu trong lệnh dừng khẩn.")
    try:
        value: int | float = int(rhs.strip(), 0)
    except ValueError:
        try:
            value = float(rhs.strip())
        except ValueError:
            raise KdmError(ErrorCode.CONFIG_ERROR,
                           f"safety.estop: vế phải '{rhs.strip()}' phải là một số",
                           'Dạng đúng: "app.cmd = 99".') from None
    return target, value


class Safety:
    def __init__(self, level: str = "read", allow_build: bool = False,
                 write_regions: list[str] | None = None, halt_warning: str = "",
                 write_allow: list[str] | None = None, estop: str = ""):
        self.level = level
        self.allow_build = allow_build
        self.write_regions = [parse_region(r) for r in (write_regions or [])]
        self.halt_warning = halt_warning
        self.write_allow = list(write_allow or [])
        self._allow = [parse_allow_entry(entry) for entry in self.write_allow]
        self.estop_text = estop.strip()
        self.estop = parse_estop(self.estop_text) if self.estop_text else None
        if self.estop and self._allow and not self.expr_allowed(self.estop[0].text):
            raise KdmError(ErrorCode.CONFIG_ERROR,
                           f"safety.estop ghi '{self.estop[0].text}' nhưng biến này không có "
                           "trong safety.write_allow",
                           "Thêm biến dừng khẩn vào write_allow.")

    def expr_allowed(self, canonical: str) -> bool:
        """write_allow rỗng = không hạn chế. Ngược lại: khớp đúng biểu thức hoặc tiền tố 'app.'."""
        if not self._allow:
            return True
        return any(canonical == value if kind == "exact" else canonical.startswith(value)
                   for kind, value in self._allow)

    def allow_bases(self) -> list[str]:
        """Biểu thức đại diện cho vùng nhớ của từng mục write_allow ('app.*' -> 'app')."""
        return [value if kind == "exact" else value.rstrip(".") for kind, value in self._allow]

    def require_expr_allowed(self, canonical: str) -> None:
        if not self.expr_allowed(canonical):
            shown = ", ".join(self.write_allow[:8]) + (" ..." if len(self.write_allow) > 8 else "")
            raise KdmError(ErrorCode.PERMISSION_DENIED,
                           f"'{canonical}' không nằm trong safety.write_allow",
                           f"Chỉ ghi được: {shown}. Người dùng tự thêm vào write_allow nếu cần.")

    def allows(self, level: str) -> bool:
        return LEVELS.index(self.level) >= LEVELS.index(level)

    def require_level(self, level: str, what: str) -> None:
        if not self.allows(level):
            raise KdmError(
                ErrorCode.PERMISSION_DENIED,
                f"{what} cần mức '{level}', hiện là '{self.level}'",
                f'Người dùng tự đặt safety.level = "{level}" trong .kdm/profile.toml.')

    @staticmethod
    def require_reason(reason: str | None, what: str) -> str:
        text = (reason or "").strip()
        if len(text) < MIN_REASON_LENGTH:
            raise KdmError(ErrorCode.INVALID_ARGUMENT, f"{what} bắt buộc có 'reason'",
                           "Giải thích ngắn gọn vì sao cần thao tác này.")
        return text

    def require_build(self) -> None:
        if not self.allow_build:
            raise KdmError(ErrorCode.PERMISSION_DENIED, "build đang tắt",
                           "Người dùng tự đặt safety.allow_build = true trong .kdm/profile.toml.")

    def check_write(self, address: int, length: int) -> None:
        if length <= 0 or address < 0 or address + length - 1 > 0xFFFFFFFF:
            raise KdmError(ErrorCode.INVALID_ARGUMENT, "Địa chỉ/độ dài ghi không hợp lệ", "")
        end = address + length - 1
        for low, high, label in FORBIDDEN_WRITE:
            if address <= high and end >= low:
                raise KdmError(ErrorCode.OUT_OF_REGION,
                               f"Không được ghi {label} (0x{address:08X})",
                               "KDM không bao giờ ghi vùng này.")
        if not any(low <= address and end <= high for low, high in self.write_regions):
            raise KdmError(
                ErrorCode.OUT_OF_REGION,
                f"0x{address:08X}..0x{end:08X} nằm ngoài safety.write_regions",
                "Người dùng thêm vùng SRAM cho phép vào safety.write_regions.")


class ReadGuard:
    """Chặn mọi đường đọc (periph, memory, biểu thức) chạm thanh ghi có tác dụng phụ."""

    def __init__(self, chip: ChipProfile, svd: SvdDevice | None,
                 deny_extra: list[str] | None = None, allow: list[str] | None = None):
        self.chip = chip
        self.svd = svd
        self.deny = [p.upper() for p in chip.deny_patterns + list(deny_extra or [])]
        self.allow = [p.upper() for p in (allow or [])]

    def blocked_reason(self, register: Register) -> str | None:
        name = register.full_name.upper()
        if any(fnmatchcase(name, pattern) for pattern in self.allow):
            return None
        if register.side_effect:
            return f"SVD readAction={register.side_effect}"
        for pattern in self.deny:
            if fnmatchcase(name, pattern):
                return f"danh sách chặn '{pattern}'"
        return None

    def problems(self, address: int, length: int) -> list[str]:
        """Lý do không nên đọc [address, address+length). Rỗng = an toàn."""
        length = max(length, 1)
        end = address + length - 1
        found = [f"0x{low:08X}: {label}"
                 for low, high, label in self.chip.side_effect_ranges
                 if address <= high and end >= low]
        low, high = PERIPHERAL_REGION
        if not (address <= high and end >= low):
            return found
        if self.svd is None:
            return found + [f"0x{address:08X}: vùng ngoại vi nhưng không có SVD để kiểm tra"]
        registers = self.svd.registers_overlapping(address, length)
        for register in registers:
            reason = self.blocked_reason(register)
            if reason:
                found.append(f"{register.full_name} (0x{register.address:08X}): {reason}")
        covered_to = max(address, low)
        stop = min(end, high)
        for register in sorted(registers, key=lambda r: r.address):
            if register.address > covered_to:
                break
            covered_to = max(covered_to, register.address + register.size)
        if covered_to <= stop and not found:
            found.append(f"0x{covered_to:08X}: không có trong SVD, không xác định được an toàn")
        return found

    def check(self, address: int, length: int, force: bool = False) -> None:
        if force:
            return
        problems = self.problems(address, length)
        if problems:
            shown = "; ".join(problems[:6])
            if len(problems) > 6:
                shown += f"; và {len(problems) - 6} mục nữa"
            raise KdmError(
                ErrorCode.READ_SIDE_EFFECT, f"Đọc bị chặn: {shown}",
                "Đọc các thanh ghi khác, hoặc dùng read_periph(force=true, reason=...) "
                "ở mức control sau khi hỏi người dùng (có thể mất byte nhận/xoá cờ).")
