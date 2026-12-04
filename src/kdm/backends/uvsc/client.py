"""Kết nối UVSC (plan mục 2.1): một luồng worker duy nhất, timeout, tự kết nối lại khi mất.

Mọi lời gọi vào DLL chạy trên MỘT luồng riêng; luồng gọi chỉ chờ kết quả với timeout. Callback của
UVSC (chạy trong luồng nội bộ của DLL) chỉ đặt cờ/đếm, không bao giờ gọi ngược vào UVSC.

Client chỉ nói chuyện bằng kiểu Python (số, bytes, chuỗi) và ném `UvscError`; đổi sang mã lỗi KDM
là việc của backend. Port phải là cổng của uVision đang chạy: UVSC_PORT_AUTO (0) bị từ chối vì nó
tự mở uVision mới; đóng kết nối luôn để uVision tiếp tục chạy.
"""

from __future__ import annotations

import ctypes as c
import queue
import sys
import threading
from concurrent.futures import Future
from concurrent.futures import TimeoutError as FutureTimeout
from pathlib import Path
from typing import Any, Callable

from . import bindings as b

STATUS_FAILED, STATUS_NOT_INIT, STATUS_TIMEOUT = 1, 3, 4
CONNECTION_STATUSES = (STATUS_FAILED, STATUS_NOT_INIT)
MEM_CHUNK = 1024  # đã kiểm với uVision 5.31; gói UVSOCK tối đa 32768 byte
STACK_MAX = 256


class UvscError(Exception):
    """Lỗi từ UVSC. `uv_status` chỉ có khi status = COMMAND_ERROR (chi tiết từ uVision)."""

    def __init__(self, status: int, message: str = "", uv_status: int | None = None,
                 operation: int | None = None):
        super().__init__(message or b.UVSC_STATUS.get(status, str(status)))
        self.status = status
        self.message = message
        self.uv_status = uv_status
        self.operation = operation

    @property
    def uv_name(self) -> str | None:
        return b.UV_STATUS.get(self.uv_status, str(self.uv_status)) \
            if self.uv_status is not None else None

    @property
    def is_connection_problem(self) -> bool:
        return self.status in CONNECTION_STATUSES

    def __str__(self) -> str:
        parts = [b.UVSC_STATUS.get(self.status, str(self.status))]
        if self.uv_status is not None:
            parts.append(self.uv_name)
        if self.message:
            parts.append(self.message.strip())
        return ": ".join(parts)


def _decode(raw: bytes) -> str:
    return raw.decode("mbcs" if sys.platform == "win32" else "latin-1", "replace")


class UvscClient:
    def __init__(self, dll_path: Path, port: int, timeout_ms: int = 2000,
                 uvsc_factory: Callable[[Path], Any] = b.Uvsc):
        if port <= 0 or port > 65535:
            raise ValueError("port phải là cổng UVSOCK của uVision đang chạy (không dùng 0 = "
                             "UVSC_PORT_AUTO, vì nó tự mở uVision mới)")
        self.dll_path = Path(dll_path)
        self.port = port
        self.timeout = timeout_ms / 1000
        self._factory = uvsc_factory
        self._uvsc = None
        self._handle = -1
        self._callback = b.CALLBACK(self._on_callback)  # giữ tham chiếu suốt vòng đời
        self._queue: queue.Queue = queue.Queue()
        self._worker: threading.Thread | None = None
        self._lock = threading.RLock()
        self.disconnected_flag = False   # uVision báo ngắt (callback loại 2)
        self.async_count = 0
        self.reconnects = 0

    # ------------------------------------------------------------ luồng worker

    def _start_worker(self) -> None:
        if self._worker is None or not self._worker.is_alive():
            self._worker = threading.Thread(target=self._loop, name="kdm-uvsc", daemon=True)
            self._worker.start()

    def _loop(self) -> None:
        while True:
            item = self._queue.get()
            if item is None:
                return
            function, future = item
            if not future.set_running_or_notify_cancel():
                continue
            try:
                future.set_result(function())
            except BaseException as exc:  # noqa: BLE001 - chuyển cho luồng gọi
                future.set_exception(exc)

    def _run(self, function: Callable[[], Any], timeout: float | None = None) -> Any:
        self._start_worker()
        future: Future = Future()
        self._queue.put((function, future))
        try:
            return future.result(self.timeout if timeout is None else timeout)
        except FutureTimeout:
            future.cancel()
            raise UvscError(STATUS_TIMEOUT, "UVSC không trả lời trong "
                                            f"{(timeout or self.timeout):.1f} s") from None

    def _on_callback(self, custom, kind, data) -> None:  # luồng nội bộ của DLL: chỉ đặt cờ
        if kind == b.UVSC_CB_DISCONNECTED:
            self.disconnected_flag = True
        elif kind == b.UVSC_CB_ASYNC_MSG:
            self.async_count += 1

    # ------------------------------------------------------------ kết nối

    @property
    def connected(self) -> bool:
        return self._handle >= 0 and not self.disconnected_flag

    def connect(self) -> dict:
        """Nối vào uVision đang chạy ở `port`. Trả {"uvsc", "uvsock"}."""
        with self._lock:
            return self._run(self._open, max(self.timeout, 10.0))

    def _open(self) -> dict:
        if self._uvsc is None:
            self._uvsc = self._factory(self.dll_path)
        uvsc = self._uvsc
        uvsc_version, uvsock_version = c.c_uint(), c.c_uint()
        uvsc.version(c.byref(uvsc_version), c.byref(uvsock_version))  # vd 229 và 229 = V2.29
        versions = {"uvsc": str(uvsc_version.value), "uvsock": str(uvsock_version.value)}
        status = uvsc.init(b.INIT_MIN_PORT, b.INIT_MAX_PORT)
        if status != 0:
            raise UvscError(status, "UVSC_Init lỗi")
        handle, port = c.c_int(-1), c.c_int(self.port)
        status = uvsc.open(None, c.byref(handle), c.byref(port), None, b.UVSC_RUNMODE_NORMAL,
                           self._callback, None, None, 0, None)
        if status != 0:
            uvsc.uninit()
            raise UvscError(status, f"Không nối được uVision ở cổng {self.port}")
        self._handle = handle.value
        self.disconnected_flag = False
        sock_major, sock_minor = c.c_uint(), c.c_uint()
        if uvsc.sock_version(self._handle, c.byref(sock_major), c.byref(sock_minor)) == 0:
            versions["uvsock"] = f"{sock_major.value}.{sock_minor.value}"
        return versions

    def disconnect(self) -> None:
        """Đóng kết nối, KHÔNG tắt uVision."""
        with self._lock:
            if self._uvsc is not None and self._worker is not None:
                try:
                    self._run(self._close, max(self.timeout, 5.0))
                except UvscError:
                    pass
            if self._worker is not None:
                self._queue.put(None)
                self._worker.join(timeout=2)
                self._worker = None

    def _close(self) -> None:
        if self._uvsc is None:
            return
        if self._handle >= 0:
            self._uvsc.close(self._handle, 0)  # 0 = KHÔNG tắt uVision
            self._handle = -1
        self._uvsc.uninit()

    def _call(self, function: Callable[[], Any]) -> Any:
        """Chạy trên worker; mất kết nối thì nối lại một lần rồi thử lại."""
        with self._lock:
            if self._handle < 0 or self.disconnected_flag:
                self._reopen()
            try:
                return self._run(function)
            except UvscError as exc:
                if not exc.is_connection_problem:
                    raise
                self._reopen()
                return self._run(function)

    def _reopen(self) -> None:
        try:
            self._run(self._close, max(self.timeout, 5.0))
        except UvscError:
            pass
        self._handle = -1
        self._run(self._open, max(self.timeout, 10.0))
        self.reconnects += 1

    # ------------------------------------------------------------ lỗi chi tiết

    def _fail(self, status: int, what: str) -> UvscError:
        """Dựng UvscError; với COMMAND_ERROR hỏi thêm uVision (chạy trên worker)."""
        if status != b.UVSC_COMMAND_ERROR or self._handle < 0:
            return UvscError(status, what)
        operation, uv_status = c.c_int(), c.c_int()
        text = c.create_string_buffer(512)
        if self._uvsc.last_error(self._handle, c.byref(operation), c.byref(uv_status), text,
                                 512) == 0:
            return UvscError(status, _decode(text.value), uv_status.value, operation.value)
        return UvscError(status, what)

    # ------------------------------------------------------------ lệnh đọc

    def status(self) -> bool:
        """True nếu chip đang chạy, False nếu đang dừng. Ném UvscError(NOT_DEBUGGING...)."""
        def work():
            executing = c.c_int(-1)
            status = self._uvsc.dbg_status(self._handle, c.byref(executing))
            if status != 0:
                raise self._fail(status, "DBG_STATUS")
            return executing.value == 1
        return self._call(work)

    def calc(self, text: str) -> tuple[int, int]:
        """Tính biểu thức (ĐÃ qua safe_expr). Trả (vType, giá trị thô 8 byte)."""
        data = text.encode("ascii")
        if len(data) >= b.SSTR_CAPACITY - 1:
            raise ValueError("biểu thức quá dài")

        def work():
            vset = b.VSET()
            vset.str.nLen = len(data)
            vset.str.szStr = data
            vset.val.vType = 0
            # Như mã mẫu Keil: sizeof(VSET) - sizeof(szStr) + nLen + 1
            length = c.sizeof(b.VSET) - b.SSTR_CAPACITY + len(data) + 1
            status = self._uvsc.calc(self._handle, c.byref(vset), length)
            if status != 0:
                raise self._fail(status, "CALC_EXPRESSION")
            return vset.val.vType, vset.val.v
        return self._call(work)

    def mem_read(self, address: int, length: int) -> bytes:
        out = bytearray()
        while length > 0:
            chunk = min(length, MEM_CHUNK)
            out += self._call(lambda a=address, n=chunk: self._mem_read_once(a, n))
            address += chunk
            length -= chunk
        return bytes(out)

    def _mem_read_once(self, address: int, length: int) -> bytes:
        size = c.sizeof(b.AMEM) + length  # như mã mẫu Keil: sizeof(AMEM) + số byte
        buffer = (c.c_ubyte * size)()
        amem = b.AMEM.from_buffer(buffer)
        amem.nAddr = address
        amem.nBytes = length
        status = self._uvsc.mem_read(self._handle, c.addressof(buffer), size)
        if status != 0:
            raise self._fail(status, f"MEM_READ 0x{address:08X}")
        if amem.nErr:
            raise UvscError(b.UVSC_COMMAND_ERROR,
                            f"Không đọc được bộ nhớ tại 0x{amem.ErrAddr:08X}", None, None)
        offset = b.AMEM.aBytes.offset
        return bytes(buffer[offset:offset + length])

    def mem_write(self, address: int, data: bytes) -> None:
        """MỘT lần UVSC_DBG_MEM_WRITE (không chia khối: giữ nguyên tính nguyên tử của word)."""
        if not 0 < len(data) <= MEM_CHUNK:
            raise ValueError(f"MEM_WRITE nhận 1..{MEM_CHUNK} byte")
        return self._call(lambda: self._mem_write_once(address, bytes(data)))

    def _mem_write_once(self, address: int, data: bytes) -> None:
        size = c.sizeof(b.AMEM) + len(data)   # như đường đọc: sizeof(AMEM) + số byte
        buffer = (c.c_ubyte * size)()
        amem = b.AMEM.from_buffer(buffer)
        amem.nAddr = address
        amem.nBytes = len(data)
        offset = b.AMEM.aBytes.offset
        buffer[offset:offset + len(data)] = data
        status = self._uvsc.mem_write(self._handle, c.addressof(buffer), size)
        if status != 0:
            raise self._fail(status, f"MEM_WRITE 0x{address:08X}")
        if amem.nErr:    # header: uVision trả lại cùng struct, nErr/ErrAddr báo byte lỗi
            raise UvscError(b.UVSC_COMMAND_ERROR,
                            f"Không ghi được bộ nhớ tại 0x{amem.ErrAddr:08X}", None, None)

    def _path_request(self, function_name: str) -> str:
        def work():
            request, answer = b.iPATHREQ(), b.SSTR()
            status = getattr(self._uvsc, function_name)(self._handle, c.byref(request),
                                                        c.byref(answer), c.sizeof(b.SSTR))
            if status != 0:
                raise self._fail(status, function_name)
            return _decode(answer.szStr)
        return self._call(work)

    def cur_target(self) -> str:
        return self._path_request("cur_target")

    def output_name(self) -> str:
        """Đường dẫn .axf do uVision báo (tương đối so với thư mục .uvprojx)."""
        return self._path_request("output_name")

    def enum_stack(self) -> list[tuple[int, int, int]]:
        """[(nItem, nAdr, nRetAdr)], chỉ khi chip dừng."""
        def work():
            request = b.iSTKENUM()  # mọi trường = 0 (header)
            frames = (b.STACKENUM * STACK_MAX)()
            count = c.c_int(STACK_MAX)
            status = self._uvsc.enum_stack(self._handle, c.byref(request), frames,
                                           c.byref(count))
            if status != 0:
                raise self._fail(status, "ENUM_STACK")
            return [(frames[i].nItem, frames[i].nAdr, frames[i].nRetAdr)
                    for i in range(min(count.value, STACK_MAX))]
        return self._call(work)

    def to_fileline(self, address: int, full_path: bool = False) -> dict | None:
        """{"line", "file", "function"} hoặc None nếu địa chỉ không ánh xạ được (NO_ADRMAP)."""
        def work():
            request = b.ADRMTFL()
            request.flags = 1 if full_path else 0  # bit 0 = bFull
            request.nAdr = address
            buffer = (c.c_ubyte * 2048)()
            length = c.c_int(2048)
            status = self._uvsc.to_fileline(self._handle, c.byref(request),
                                            c.addressof(buffer), c.byref(length))
            if status != 0:
                raise self._fail(status, "ADR_TOFILELINE")
            header = b.AFLMAP.from_buffer(buffer)
            base = b.AFLMAP.szFile.offset
            end = max(base, min(length.value, len(buffer)))
            tail = bytes(buffer[base:end])

            def string_at(index: int) -> str | None:
                if index <= 0 or index >= len(tail):
                    return None
                text = tail[index:].split(b"\0", 1)[0]
                return _decode(text) if text else None
            return {"line": header.nLine, "file": string_at(header.iFile),
                    "function": string_at(header.iFunc)}
        try:
            return self._call(work)
        except UvscError as exc:
            if exc.uv_name == "NO_ADRMAP":
                return None
            raise
