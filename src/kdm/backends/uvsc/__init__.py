"""Backend UVSC (Keil uVision): đọc (plan Phase 1) và ghi bộ nhớ khi chip chạy (Phase 4, phần ghi).

Header: gói Arm apnt_198 v1.0 (UVSOCK.h V2.29), xem docs/uvsc_api_notes.md. `bindings.py` là
ràng buộc ctypes, `client.py` quản lý kết nối (một luồng worker, timeout, tự nối lại),
`backend.py` cài giao diện DebugBackend.
"""

from __future__ import annotations

from .backend import UvscBackend


def create_backend(backend=None, **options) -> UvscBackend:
    """Tạo backend từ mục `[backend]` của profile (hoặc tham số rời). Chưa nối uVision: gọi
    `connect()`."""
    if backend is not None:
        options = {"keil_dir": backend.keil_dir, "dll": backend.uvsc_dll,
                   "port": backend.uvsc_port, "timeout_ms": backend.timeout_ms, **options}
    return UvscBackend(**options)
