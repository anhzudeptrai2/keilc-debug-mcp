"""Tìm thư mục Keil và DLL UVSC phù hợp. Không dựa vào TOOLS.INI (plan mục 0)."""

from __future__ import annotations

import ctypes
import os
import re
import struct
import sys
from pathlib import Path

HEADER_NAMES = ("UVSC_C.h", "UVSOCK.h")


def python_bits() -> int:
    return struct.calcsize("P") * 8


def dll_name() -> str:
    return "UVSC64.dll" if python_bits() == 64 else "UVSC.dll"


def running_uvision() -> list[Path]:
    """Đường dẫn các UV4.exe đang chạy (chỉ Windows)."""
    if sys.platform != "win32":
        return []
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    psapi = ctypes.WinDLL("psapi", use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    psapi.EnumProcesses.argtypes = [ctypes.POINTER(wintypes.DWORD), wintypes.DWORD,
                                    ctypes.POINTER(wintypes.DWORD)]
    ids = (wintypes.DWORD * 4096)()
    used = wintypes.DWORD()
    if not psapi.EnumProcesses(ids, ctypes.sizeof(ids), ctypes.byref(used)):
        return []
    found = []
    for pid in ids[: used.value // ctypes.sizeof(wintypes.DWORD)]:
        handle = kernel32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
        if not handle:
            continue
        try:
            buffer = ctypes.create_unicode_buffer(1024)
            size = wintypes.DWORD(1024)
            if kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
                path = Path(buffer.value)
                if path.name.lower() == "uv4.exe":
                    found.append(path)
        finally:
            kernel32.CloseHandle(handle)
    return found


def _registry_dirs() -> list[Path]:
    if sys.platform != "win32":
        return []
    import winreg

    result = []
    for key in (r"SOFTWARE\WOW6432Node\Keil\Products\MDK", r"SOFTWARE\Keil\Products\MDK"):
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key) as handle:
                value, _ = winreg.QueryValueEx(handle, "Path")
                path = Path(value)
                result.append(path.parent if path.name.upper() == "ARM" else path)
        except OSError:
            continue
    return result


def find_keil_dir(configured: str = "auto") -> Path | None:
    """Thứ tự: cấu hình, UV4.exe đang chạy, KEIL_DIR, registry, thư mục mặc định."""
    if configured != "auto":
        path = Path(configured)
        return path if (path / "UV4").is_dir() else None
    candidates = [exe.parent.parent for exe in running_uvision()]
    if os.environ.get("KEIL_DIR"):
        candidates.append(Path(os.environ["KEIL_DIR"]))
    candidates += _registry_dirs()
    candidates += [Path(f"{drive}:/Keil_v5") for drive in "CDEF"]
    return next((p for p in candidates if (p / "UV4" / "UV4.exe").is_file()), None)


def socket_port(keil: Path) -> int | None:
    """Cổng UVSOCK mà uVision đã lưu (`SocketPort=` trong TOOLS.INI, sau khi bật Edit >
    Configuration > Other > UVSOCK). None nếu chưa bật hoặc không đọc được."""
    ini = Path(keil) / "TOOLS.INI"
    try:
        text = ini.read_text(encoding="mbcs" if sys.platform == "win32" else "latin-1",
                             errors="replace")
    except OSError:
        return None
    match = re.search(r"(?mi)^\s*SocketPort\s*=\s*(\d+)\s*$", text)
    if not match:
        return None
    port = int(match.group(1))
    return port if 0 < port <= 65535 else None


def find_headers(extra_dirs: list[Path]) -> dict[str, Path | None]:
    result: dict[str, Path | None] = {}
    for name in HEADER_NAMES:
        result[name] = next((p for d in extra_dirs if d.is_dir() for p in d.rglob(name)), None)
    return result
