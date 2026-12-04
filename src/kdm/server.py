"""MCP server KDM qua stdio. Chỉ khai báo tool/resource/prompt; logic ở service.py.

Không bao giờ print ra stdout: đó là kênh giao thức MCP.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import sys
from pathlib import Path
from typing import Any, Literal

from mcp.server.fastmcp import Context, FastMCP
from mcp.server.lowlevel.server import NotificationOptions
from mcp.server.stdio import stdio_server
from mcp.types import ToolAnnotations

from . import __version__
from .errors import KdmError
from .project import PROFILE_PATH, WATCH_PATH
from .service import ALL_TOOLS, CONTROL_TOOLS, WRITE_TOOLS, KdmService

INSTRUCTIONS = (
    "KDM đọc trạng thái vi điều khiển trong phiên debug Keil uVision đang mở. Bắt đầu bằng "
    "kdm_status. Không kết luận từ một mẫu atomic=false đơn lẻ. Chỉ gọi tool điều khiển/ghi "
    "khi người dùng đồng ý và nhắc halt_warning trước khi dừng chip.")

DEBUG_PROMPT = """## Debug vi điều khiển với KDM
Khi tôi nhờ debug hoặc kiểm tra chip:
1. Gọi kdm_status.
   - not_debugging: nhắc tôi bấm Start/Stop Debug Session trong Keil.
   - FIRMWARE_MISMATCH: nhắc tôi nạp lại trước; coi mọi ánh xạ dòng là không đáng tin.
   - PROJECT_MISMATCH: hỏi tôi đang debug project nào.
2. Đọc journal để biết các bug đã gặp.
3. Nếu chip đang lỗi hoặc CFSR/HFSR khác 0: gọi diagnose_fault trước tiên.
4. Đọc các nhóm liên quan tới triệu chứng (snapshot hoặc read_vars).
5. Cần xem xu hướng thì dùng watch hoặc recorder dump, không halt.
6. Nêu giả thuyết kèm giá trị đã đọc làm bằng chứng và bước đọc tiếp theo. Không kết luận từ
   một mẫu atomic:false đơn lẻ; chú ý optimized_out và PERIPH_CLOCK_OFF.
7. Chỉ halt/step/reset/đặt breakpoint khi tôi đồng ý; nhắc halt_warning trước. Nghi bộ nhớ bị
   ghi đè thì đề xuất watchpoint ghi lên biến đó.
8. Tìm ra nguyên nhân: gọi journal append và đề xuất rule mới cho watch.toml.
9. Sau khi sửa code: build (nếu được phép), nhờ tôi nạp, gọi kdm_status kiểm firmware_match,
   rồi kiểm lại triệu chứng.
"""

_PURE_READS = {"kdm_status", "read_vars", "read_memory", "read_registers", "lookup",
               "read_log", "call_stack", "watch", "snapshot", "read_output", "rtos_tasks"}
_HALTING_TOOLS = {"halt", "step", "run_to", "breakpoint", "reset"}


class KdmServer:
    def __init__(self, service: KdmService):
        self.service = service
        self.mcp = FastMCP("kdm", instructions=INSTRUCTIONS, log_level="WARNING")
        self.mcp._mcp_server.version = __version__
        self._functions = self._define_tools()
        self._registered: dict[str, str] = {}
        self._define_resources()

    async def _invoke(self, name: str, arguments: dict, ctx: Context) -> str:
        # locals() trong hàm lồng còn chứa biến tự do (invoke): chỉ lấy đúng tham số của tool.
        parameters = inspect.signature(self._functions[name]).parameters
        arguments = {k: v for k, v in arguments.items() if k in parameters and k != "ctx"}
        result = await asyncio.to_thread(self.service.call, name, arguments)
        if self.sync_tools():
            try:
                await ctx.session.send_tool_list_changed()
            except Exception as exc:  # noqa: BLE001 - client không nhận thông báo vẫn dùng được
                print(f"kdm: không gửi được list_changed: {exc}", file=sys.stderr)
        return json.dumps(result, ensure_ascii=False, separators=(",", ":"), default=str)

    def sync_tools(self) -> bool:
        """Đăng ký đúng các tool thuộc mức quyền đang bật. True nếu danh sách đổi."""
        enabled = self.service.enabled_tools()
        warning = ""
        if self.service.project is not None:
            warning = self.service.project.profile.safety.halt_warning
        wanted = {}
        for name in ALL_TOOLS:
            if name not in enabled:
                continue
            description = self._functions[name].__doc__.strip()
            if warning and name in _HALTING_TOOLS:
                description = (f"CẢNH BÁO KHI DỪNG CHIP: {warning}. Nhắc người dùng điều này "
                               f"trước khi gọi.\n{description}")
            wanted[name] = description
        if wanted == self._registered:
            return False
        for name in self._registered:
            self.mcp.remove_tool(name)
        for name, description in wanted.items():
            dangerous = name in CONTROL_TOOLS or name in WRITE_TOOLS or name == "build"
            self.mcp.add_tool(
                self._functions[name], name=name, description=description,
                annotations=ToolAnnotations(readOnlyHint=name in _PURE_READS,
                                            destructiveHint=dangerous),
                structured_output=False)
        self._registered = wanted
        return True

    # ------------------------------------------------------------ tool

    def _define_tools(self) -> dict:
        invoke = self._invoke

        async def kdm_status(ctx: Context, project_dir: str | None = None) -> str:
            """Trạng thái kết nối, project, chip, firmware_match, lỗi, freeze/watchdog, mức quyền. Tự kết nối. Gọi đầu tiên."""
            return await invoke("kdm_status", locals(), ctx)

        async def read_vars(ctx: Context, exprs: list[str],
                            fmt: Literal["auto", "hex", "dec", "bin"] = "auto",
                            max_elems: int | None = None, max_depth: int | None = None) -> str:
            """Đọc biến/biểu thức chỉ đọc (vd "g_motor.duty", "buf[3]", "p->state"). Mảng dài được tóm tắt."""
            return await invoke("read_vars", locals(), ctx)

        async def read_memory(ctx: Context, addr: str | int, length: int,
                              width: Literal[8, 16, 32] = 32) -> str:
            """Đọc khối nhớ (<= 4096 byte), trả hex theo word. Vùng có tác dụng phụ khi đọc bị chặn."""
            return await invoke("read_memory", locals(), ctx)

        async def read_registers(ctx: Context,
                                 set: Literal["core", "fault", "all"] = "core") -> str:
            """Thanh ghi lõi (cần halt) và/hoặc thanh ghi lỗi SCB đã giải mã (đọc được khi chạy)."""
            return await invoke("read_registers", locals(), ctx)

        async def read_periph(ctx: Context, names: list[str], force: bool = False,
                              reason: str | None = None) -> str:
            """Thanh ghi ngoại vi giải mã theo SVD, vd ["TIM2", "USART1.SR"]. force=true (mức control + reason) mới đọc thanh ghi có tác dụng phụ."""
            return await invoke("read_periph", locals(), ctx)

        async def lookup(ctx: Context, symbol: str | None = None, pattern: str | None = None,
                         kind: Literal["var", "func"] | None = None,
                         addr: str | int | None = None,
                         file_line: str | None = None) -> str:
            """Tra đúng một trong: symbol, pattern (+kind), addr -> hàm/dòng, file_line -> addr."""
            return await invoke("lookup", locals(), ctx)

        async def read_log(ctx: Context, session: str | None = None, tool: str | None = None,
                           event: str | None = None, since: str | None = None,
                           limit: int = 50) -> str:
            """Đọc sự kiện trong log phiên của KDM theo bộ lọc."""
            return await invoke("read_log", locals(), ctx)

        async def call_stack(ctx: Context, locals: bool = False, max_frames: int = 16) -> str:
            """Call stack (và biến cục bộ nếu locals=true). Chỉ khi chip đang dừng."""
            arguments = {"max_frames": max_frames, "locals": locals}
            return await invoke("call_stack", arguments, ctx)

        async def diagnose_fault(ctx: Context) -> str:
            """Phân tích HardFault/MemManage/BusFault/UsageFault: loại lỗi, file:dòng, nguyên nhân xếp hạng. Lưu báo cáo."""
            return await invoke("diagnose_fault", {}, ctx)

        async def watch(ctx: Context, exprs: list[str] | None = None, group: str | None = None,
                        interval_ms: int = 100, duration_ms: int = 5000,
                        until: str | None = None) -> str:
            """Lấy mẫu biến theo thời gian khi chip chạy: thống kê, vi phạm luật; `until` dừng khi điều kiện đúng."""
            return await invoke("watch", locals(), ctx)

        async def snapshot(ctx: Context, group: str | None = None,
                           exprs: list[str] | None = None,
                           periph: list[str] | None = None) -> str:
            """Biến + ngoại vi + kết quả luật tức thời trong một lần gọi (nhóm khai báo trong watch.toml)."""
            return await invoke("snapshot", locals(), ctx)

        async def recorder(ctx: Context, action: Literal["start", "stop", "status", "dump"],
                           group: str | None = None, rate_hz: float | None = None,
                           window_s: float | None = None) -> str:
            """Flight recorder chạy nền: giữ lịch sử biến ngay trước lúc lỗi; dump để xem."""
            return await invoke("recorder", locals(), ctx)

        async def baseline(ctx: Context, action: Literal["save", "diff"], name: str,
                           group: str | None = None, exprs: list[str] | None = None,
                           tolerance_pct: float = 0.0) -> str:
            """Lưu giá trị lúc chạy đúng (save) hoặc so với hiện tại (diff)."""
            return await invoke("baseline", locals(), ctx)

        async def journal(ctx: Context, action: Literal["read", "append"], limit: int = 10,
                          title: str = "", symptom: str = "", evidence: str = "",
                          root_cause: str = "", fix: str = "", rule: str = "",
                          status: str = "đề xuất, chờ duyệt") -> str:
            """Nhật ký bug: read lúc đầu phiên; append khi tìm ra nguyên nhân (người dùng duyệt)."""
            return await invoke("journal", locals(), ctx)

        async def read_output(ctx: Context, channel: Literal["itm", "serial", "evtr"] = "itm",
                              since: float | None = None, max_lines: int = 100) -> str:
            """Output debug: printf qua ITM, cửa sổ serial, Event Recorder."""
            return await invoke("read_output", locals(), ctx)

        async def rtos_tasks(ctx: Context) -> str:
            """Danh sách task RTOS, trạng thái, ưu tiên, stack."""
            return await invoke("rtos_tasks", {}, ctx)

        async def halt(ctx: Context, reason: str) -> str:
            """Dừng CPU (cần người dùng đồng ý). Timer/PWM có thể vẫn chạy."""
            return await invoke("halt", locals(), ctx)

        async def run(ctx: Context, reason: str) -> str:
            """Cho CPU chạy tiếp."""
            return await invoke("run", locals(), ctx)

        async def step(ctx: Context, reason: str, count: int = 1,
                       mode: Literal["into", "over", "out", "instr"] = "into") -> str:
            """Step khi chip đang dừng."""
            return await invoke("step", locals(), ctx)

        async def run_to(ctx: Context, location: str, reason: str,
                         timeout_ms: int = 5000) -> str:
            """Chạy tới tên hàm, 'file.c:dòng' hoặc địa chỉ; quá giờ thì halt và báo vị trí."""
            return await invoke("run_to", locals(), ctx)

        async def reset(ctx: Context, reason: str, halt_after: bool = True) -> str:
            """Reset chip. Nếu đang lỗi, tự lưu báo cáo lỗi trước."""
            return await invoke("reset", locals(), ctx)

        async def breakpoint(ctx: Context, action: Literal["set", "clear", "list"], reason: str,
                             kind: Literal["exec", "read", "write", "access"] = "exec",
                             location: str | None = None, expr: str | None = None,
                             condition: str | None = None, count: int = 1,
                             id: int | str | None = None) -> str:
            """Breakpoint/watchpoint. kind read/write/access dùng expr. clear chỉ xoá cái do KDM tạo (id hoặc "all")."""
            return await invoke("breakpoint", locals(), ctx)

        async def build(ctx: Context, reason: str, target: str | None = None) -> str:
            """Build trong Keil, trả lỗi/cảnh báo dạng file, dòng. Không nạp Flash."""
            return await invoke("build", locals(), ctx)

        async def write_var(ctx: Context, expr: str, value: int | float | str,
                            reason: str) -> str:
            """Ghi MỘT biến số nguyên/float/enum/bool (địa chỉ+kiểu theo DWARF) lúc chip đang chạy, không halt. Chỉ biến trong safety.write_allow (nếu có) và vùng safety.write_regions. Trả old_value, new_value đọc lại, tick, verified (biến lệnh firmware tự xoá thì verified=false là bình thường)."""
            return await invoke("write_var", locals(), ctx)

        async def write_memory(ctx: Context, addr: str | int, bytes: str,
                               reason: str) -> str:
            """Ghi chuỗi hex (1..256 byte) vào SRAM trong safety.write_regions, một lần MEM_WRITE. Không ghi Flash/ngoại vi/vùng hệ thống; write_allow khác rỗng thì chỉ ghi vào vùng nhớ của các biến được phép."""
            return await invoke("write_memory", locals(), ctx)

        async def test_step(ctx: Context, reason: str,
                            writes: list[dict[str, Any]] | None = None,
                            wait_until: str | None = None, timeout_ms: int = 10000,
                            sample: list[str] | None = None, interval_ms: int = 100) -> str:
            """Một bước test: ghi lần lượt writes=[{"expr","value"}] (kiểm hết trước, lỗi thì không ghi lần nào), chờ biểu thức wait_until đúng trong timeout_ms trong khi lấy mẫu `sample`. Hết giờ, lỗi lấy mẫu hoặc luật error/critical bị vi phạm thì TỰ GHI lệnh dừng khẩn safety.estop. Lưu ý: nếu biến kết quả còn giá trị cũ từ lần trước, hãy ghi nó về 0 trong writes trước, kẻo wait_until đúng ngay."""
            return await invoke("test_step", locals(), ctx)

        async def estop(ctx: Context, reason: str) -> str:
            """Dừng khẩn: ghi ngay lệnh safety.estop (vd "app.cmd = 99"), không kiểm firmware, không chờ tool khác. Dùng khi robot/thiết bị chạy sai."""
            return await invoke("estop", locals(), ctx)

        defined = locals()
        return {name: defined[name] for name in ALL_TOOLS}

    # ------------------------------------------------------------ resource, prompt

    def _define_resources(self) -> None:
        def read_file(relative: Path) -> str:
            try:
                project = self.service.ensure_project()
            except KdmError as exc:
                return json.dumps(exc.to_dict(), ensure_ascii=False)
            path = project.directory / relative
            return path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""

        @self.mcp.resource("kdm://profile", mime_type="text/plain")
        def profile() -> str:
            """profile.toml của dự án hiện tại."""
            return read_file(PROFILE_PATH)

        @self.mcp.resource("kdm://watch", mime_type="text/plain")
        def watch_config() -> str:
            """watch.toml: nhóm biến và luật."""
            return read_file(WATCH_PATH)

        @self.mcp.resource("kdm://journal", mime_type="text/markdown")
        def journal_text() -> str:
            """Nhật ký bug của dự án."""
            return read_file(Path(".kdm") / "journal.md")

        @self.mcp.prompt(name="debug_session")
        def debug_session() -> str:
            """Quy trình debug chung với KDM."""
            return DEBUG_PROMPT

    async def run_stdio(self) -> None:
        low = self.mcp._mcp_server
        async with stdio_server() as (read_stream, write_stream):
            await low.run(read_stream, write_stream, low.create_initialization_options(
                notification_options=NotificationOptions(tools_changed=True)))


def main() -> int:
    service = KdmService()
    server = KdmServer(service)
    server.sync_tools()
    try:
        asyncio.run(server.run_stdio())
    except KeyboardInterrupt:
        pass
    finally:
        service.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
