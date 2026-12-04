"""Mã lỗi và cảnh báo chung (plan mục 5.4)."""

from __future__ import annotations

from enum import Enum


class ErrorCode(str, Enum):
    NOT_CONNECTED = "NOT_CONNECTED"
    UVSOCK_DISABLED = "UVSOCK_DISABLED"
    NOT_DEBUGGING = "NOT_DEBUGGING"
    TARGET_RUNNING = "TARGET_RUNNING"
    TARGET_HALTED = "TARGET_HALTED"
    PERMISSION_DENIED = "PERMISSION_DENIED"
    UNSAFE_EXPR = "UNSAFE_EXPR"
    SYMBOL_NOT_FOUND = "SYMBOL_NOT_FOUND"
    READ_SIDE_EFFECT = "READ_SIDE_EFFECT"
    OUT_OF_REGION = "OUT_OF_REGION"
    NOT_SUPPORTED = "NOT_SUPPORTED"
    TIMEOUT = "TIMEOUT"
    BACKEND_ERROR = "BACKEND_ERROR"
    # Bổ sung so với plan v2: lỗi cấu hình và tham số sai.
    CONFIG_ERROR = "CONFIG_ERROR"
    INVALID_ARGUMENT = "INVALID_ARGUMENT"


class WarnCode(str, Enum):
    FIRMWARE_MISMATCH = "FIRMWARE_MISMATCH"
    PROJECT_MISMATCH = "PROJECT_MISMATCH"
    NON_ATOMIC = "NON_ATOMIC"
    OPTIMIZED_OUT = "OPTIMIZED_OUT"
    PERIPH_CLOCK_OFF = "PERIPH_CLOCK_OFF"
    WATCHDOG_ACTIVE = "WATCHDOG_ACTIVE"
    LOW_POWER_DEBUG_OFF = "LOW_POWER_DEBUG_OFF"
    TIMEBASE_HOST = "TIMEBASE_HOST"
    TIMEBASE_STALLED = "TIMEBASE_STALLED"
    TRUNCATED = "TRUNCATED"
    WRITE_NOT_VERIFIED = "WRITE_NOT_VERIFIED"
    ESTOP_FIRED = "ESTOP_FIRED"
    ESTOP_FAILED = "ESTOP_FAILED"


DEFAULT_HINTS = {
    ErrorCode.NOT_CONNECTED: "Gọi kdm_status để kết nối; chạy `kdm doctor` nếu vẫn lỗi.",
    ErrorCode.UVSOCK_DISABLED: "Trong Keil: Edit > Configuration > Other > bật 'Enable' ở mục "
    "UVSOCK (TCP/IP) Settings, rồi khởi động lại uVision.",
    ErrorCode.NOT_DEBUGGING: "Bấm Start/Stop Debug Session (Ctrl+F5) trong Keil rồi gọi lại.",
    ErrorCode.TARGET_RUNNING: "Chip đang chạy. Cần halt (mức control, hỏi người dùng trước).",
    ErrorCode.TARGET_HALTED: "Chip đang dừng. Cần run (mức control, hỏi người dùng trước).",
    ErrorCode.UNSAFE_EXPR: "Chỉ dùng tên biến, . -> [], toán tử đọc, ép kiểu và sizeof.",
    ErrorCode.SYMBOL_NOT_FOUND: "Dùng lookup(pattern=...) để tìm đúng tên symbol.",
    ErrorCode.NOT_SUPPORTED: "Backend hiện tại không hỗ trợ chức năng này.",
}


class KdmError(Exception):
    """Lỗi trả về cho client theo mẫu {"error": {code, message, hint}}."""

    def __init__(self, code: ErrorCode, message: str, hint: str | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint if hint is not None else DEFAULT_HINTS.get(code, "")

    def to_dict(self) -> dict:
        return {"error": {"code": self.code.value, "message": self.message, "hint": self.hint}}


class Warnings:
    """Gom cảnh báo không chặn kết quả; trùng (code, message) thì chỉ giữ một."""

    def __init__(self) -> None:
        self._items: list[dict] = []
        self._seen: set[tuple[str, str]] = set()

    def add(self, code: WarnCode, message: str) -> None:
        key = (code.value, message)
        if key not in self._seen:
            self._seen.add(key)
            self._items.append({"code": code.value, "message": message})

    def has(self, code: WarnCode) -> bool:
        return any(item["code"] == code.value for item in self._items)

    def to_list(self) -> list[dict]:
        return list(self._items)
