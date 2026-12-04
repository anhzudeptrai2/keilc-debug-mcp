"""Phân tích HardFault/MemManage/BusFault/UsageFault trên Cortex-M (plan mục 6)."""

from __future__ import annotations

from typing import Callable

from ..backends.base import TargetState
from ..chips.base import SCB
from ..errors import ErrorCode, KdmError
from ..store.session_log import now_iso
from .elf import ElfImage

# (tên, thanh ghi, bit trong CFSR/HFSR, nghĩa, gợi ý kiểm tra, điểm xếp hạng)
CFSR_BITS = [
    ("IACCVIOL", "MMFSR", 0, "Thực thi từ vùng bị cấm", "Con trỏ hàm hỏng, cấu hình MPU", 70),
    ("DACCVIOL", "MMFSR", 1, "Đọc/ghi dữ liệu bị MPU chặn",
     "Xem địa chỉ ở MMFAR nếu MMARVALID = 1", 75),
    ("MUNSTKERR", "MMFSR", 3, "Lỗi khi lấy lại khung stack lúc thoát ngắt",
     "Stack bị ghi đè, EXC_RETURN hỏng", 70),
    ("MSTKERR", "MMFSR", 4, "Lỗi khi đẩy khung stack lúc vào ngắt", "Tràn stack", 78),
    ("MLSPERR", "MMFSR", 5, "Lỗi khi lưu trễ thanh ghi FPU", "Tràn stack trên chip có FPU", 70),
    ("IBUSERR", "BFSR", 8, "Lỗi bus khi nạp lệnh", "Nhảy tới địa chỉ không tồn tại", 72),
    ("PRECISERR", "BFSR", 9, "Đọc/ghi địa chỉ không tồn tại, BFAR chính xác",
     "Con trỏ hỏng, tràn mảng; xem BFAR", 80),
    ("IMPRECISERR", "BFSR", 10, "Lỗi ghi qua bộ đệm, PC không chính xác",
     "Bật DISDEFWBUF trong ACTLR 0xE000E008 (M3/M4) để lỗi thành PRECISERR; KDM không ghi "
     "vùng hệ thống nên người dùng bật trong code hoặc cửa sổ Keil", 55),
    ("UNSTKERR", "BFSR", 11, "Lỗi khi lấy lại khung stack lúc thoát ngắt",
     "Stack bị ghi đè, EXC_RETURN hỏng", 70),
    ("STKERR", "BFSR", 12, "Lỗi khi đẩy khung stack lúc vào ngắt", "Tràn stack", 78),
    ("LSPERR", "BFSR", 13, "Lỗi khi lưu trễ thanh ghi FPU", "Tràn stack trên chip có FPU", 70),
    ("UNDEFINSTR", "UFSR", 16, "Lệnh không hợp lệ", "Chạy vào dữ liệu hoặc Flash trống", 75),
    ("INVSTATE", "UFSR", 17, "Nhảy tới địa chỉ có bit 0 = 0 (mất chế độ Thumb)",
     "Con trỏ hàm thiếu bit 0, vector table sai", 80),
    ("INVPC", "UFSR", 18, "EXC_RETURN không hợp lệ", "Stack hỏng trong ISR", 75),
    ("NOCP", "UFSR", 19, "Dùng FPU khi chưa bật", "CPACR chưa bật CP10/CP11", 85),
    ("STKOF", "UFSR", 20, "Tràn stack theo giới hạn phần cứng (ARMv8-M)", "MSPLIM/PSPLIM", 85),
    ("UNALIGNED", "UFSR", 24, "Truy cập không căn hàng",
     "Ép kiểu con trỏ, LDRD/LDM không căn hàng, bit UNALIGN_TRP", 82),
    ("DIVBYZERO", "UFSR", 25, "Chia cho 0", "Xem phép chia tại dòng gây lỗi", 85),
]
HFSR_BITS = [
    ("VECTTBL", "HFSR", 1, "Lỗi đọc vector table", "VTOR sai", 85),
    ("FORCED", "HFSR", 30, "Lỗi cấu hình bị nâng lên HardFault",
     "Đọc CFSR; bật handler riêng trong SHCSR để tách lỗi", 10),
    ("DEBUGEVT", "HFSR", 31, "Sự kiện debug", "Lệnh BKPT khi không gắn debugger", 60),
]
VALID_FLAGS = [("MMARVALID", 7), ("BFARVALID", 15)]
FAULT_EXCEPTIONS = {3: "HardFault", 4: "MemManage", 5: "BusFault", 6: "UsageFault",
                    7: "SecureFault"}
NO_FAULT_REGISTER_CORES = ("m0", "m0plus")
_VECTOR_NAMES = {2: "NMI", 11: "SVC", 12: "DebugMonitor", 14: "PendSV", 15: "SysTick"}
_GROUP_TYPE = {"MMFSR": "MemManage", "BFSR": "BusFault", "UFSR": "UsageFault",
               "HFSR": "HardFault"}


def decode_bits(cfsr: int, hfsr: int) -> list[dict]:
    result = []
    for table, value in ((CFSR_BITS, cfsr), (HFSR_BITS, hfsr)):
        for name, register, bit, meaning, check, _ in table:
            if value >> bit & 1:
                result.append({"name": name, "register": register, "bit": bit,
                               "meaning": meaning, "check": check})
    return result


def read32(backend, address: int) -> int:
    return int.from_bytes(backend.read_memory(address, 4), "little")


def read_fault_registers(backend) -> dict[str, int]:
    return {name: read32(backend, address) for name, address in SCB.items()}


def has_fault_flags(cfsr: int, hfsr: int) -> bool:
    return bool(decode_bits(cfsr, hfsr))


def _hex(value: int) -> str:
    return f"0x{value:08X}"


class _Analyzer:
    def __init__(self, backend, core: str | None, elf: ElfImage | None,
                 flash_ranges, ram_ranges, source, device: str | None):
        self.backend = backend
        self.core = core
        self.elf = elf
        self.flash = flash_ranges or [(0x00000000, 0x1FFFFFFF)]
        self.ram = ram_ranges or [(0x20000000, 0x3FFFFFFF)]
        self.source = source
        self.device = device
        self.notes: list[str] = []
        self.limitations: list[str] = []
        self.causes: dict[str, dict] = {}

    def in_code(self, address: int) -> bool:
        return any(low <= address <= high for low, high in self.flash + self.ram)

    @staticmethod
    def safe_to_read(address: int, length: int) -> bool:
        """SP/PC hỏng có thể trỏ vào ngoại vi: đọc ở đó có thể xoá cờ hoặc mất dữ liệu."""
        end = address + length - 1
        return end < 0x40000000 or (0x60000000 <= address and end < 0xE0000000)

    def locate(self, address: int, map_address: int | None = None) -> dict:
        target = address if map_address is None else map_address
        result: dict = {"address": _hex(address)}
        try:
            frame = self.backend.addr_to_line(target)
        except KdmError as exc:
            if exc.code != ErrorCode.NOT_SUPPORTED:
                raise
            frame = None
        if frame:
            result.update({k: v for k, v in (("function", frame.function), ("file", frame.file),
                                             ("line", frame.line)) if v is not None})
        if "function" not in result and self.elf:
            symbol = self.elf.symbol_at(target)
            if symbol:
                result["function"] = symbol.name
        return result

    def cause(self, key: str, score: int, title: str, evidence: list[str], next_check: str):
        current = self.causes.get(key)
        if current is None or score > current["score"]:
            self.causes[key] = {"score": score, "title": title, "evidence": evidence,
                                "next_check": next_check}

    # ------------------------------------------------------------ khung stack

    def _handler_is_bare_loop(self, pc: int) -> bool:
        """Handler mặc định của startup Keil là `B .` (0xE7FE), không đẩy gì thêm."""
        if not self.elf:
            return False
        symbol = self.elf.symbol_at(pc)
        if not symbol or "Handler" not in symbol.name or symbol.address != pc:
            return False
        try:
            return self.backend.read_memory(pc, 2) == b"\xfe\xe7"
        except KdmError:
            return False

    def _plausible(self, words: list[int], need_thumb: bool) -> bool:
        lr, pc, xpsr = words[5], words[6], words[7]
        lr_ok = (lr >> 8) == 0xFFFFFF or (lr & 1 and self.in_code(lr & ~1))
        pc_ok = not pc & 1 and (self.in_code(pc) or pc >= 0xFFFFFFF0)
        return bool(lr_ok and pc_ok and (not need_thumb or xpsr >> 24 & 1))

    def stack_frame(self, registers: dict, bit_names: set[str]) -> dict | None:
        exc_return = registers.get("LR", 0)
        if exc_return >> 8 != 0xFFFFFF:
            self.limitations.append(
                "LR không còn là EXC_RETURN (handler đã gọi hàm khác hoặc đã step trong "
                "handler): không dựng được khung stack, chỉ dựa vào call stack của Keil.")
            return None
        uses_psp = bool(exc_return & 4)
        has_fpu = not exc_return & 0x10
        base = registers.get("PSP") if uses_psp else registers.get("MSP", registers.get("SP"))
        if base is None:
            self.limitations.append("Không đọc được MSP/PSP.")
            return None
        if not self.safe_to_read(base, 32):
            self.limitations.append(
                f"SP = {_hex(base)} nằm trong vùng ngoại vi/hệ thống: stack pointer đã hỏng, "
                "không đọc khung stack.")
            self.cause("bad-sp", 96, "Stack pointer trỏ ra ngoài bộ nhớ: stack đã hỏng",
                       [f"SP = {_hex(base)}"],
                       "Tìm nơi ghi đè con trỏ stack hoặc đổi MSP/PSP (RTOS, bootloader).")
            return None
        bare = self._handler_is_bare_loop(registers.get("PC", 0))
        certain = uses_psp or bare
        chosen = None
        for offset in ([0] if certain else range(0, 68, 4)):
            if not self.safe_to_read(base + offset, 32):
                break
            try:
                raw = self.backend.read_memory(base + offset, 32)
            except KdmError:
                continue
            words = [int.from_bytes(raw[i:i + 4], "little") for i in range(0, 32, 4)]
            if certain or self._plausible(words, "INVSTATE" not in bit_names):
                chosen = (offset, words)
                break
        info = {"value": _hex(exc_return), "stack": "PSP" if uses_psp else "MSP",
                "fpu_frame": has_fpu}
        if chosen is None:
            self.limitations.append(
                "Không tìm được khung stack hợp lý (không chắc chắn): stack có thể đã hỏng.")
            return {"exc_return": info, "frame": None}
        offset, words = chosen
        if not certain:
            self.limitations.append(
                f"Không chắc chắn: handler không phải vòng `B .`, khung stack được đoán ở "
                f"SP+{offset}. Đối chiếu với call stack của Keil.")
        entry_sp = base + offset
        size = 0x68 if has_fpu else 0x20
        padding = 4 if words[7] >> 9 & 1 else 0
        names = ("R0", "R1", "R2", "R3", "R12", "LR", "PC", "xPSR")
        return {"exc_return": info, "confident": certain, "entry_sp": entry_sp,
                "pre_fault_sp": entry_sp + size + padding,
                "frame": dict(zip(names, words))}


def diagnose(backend, *, core: str | None = None, elf: ElfImage | None = None,
             flash_ranges=None, ram_ranges=None,
             source: Callable[[str, int], list[str] | None] | None = None,
             firmware_match: bool | None = None, device: str | None = None) -> dict:
    """Trả báo cáo lỗi; report["detected"] = True/False/None (None = không xác định được)."""
    status = backend.status()
    if status.state == TargetState.NOT_DEBUGGING:
        raise KdmError(ErrorCode.NOT_DEBUGGING, "Keil chưa vào debug session")
    halted = status.state == TargetState.HALTED
    work = _Analyzer(backend, core, elf, flash_ranges, ram_ranges, source, device)
    report: dict = {"time": now_iso(), "detected": False, "fault_type": None, "core": core,
                    "state": status.state.value,
                    "axf_sha256": elf.sha256 if elf else None,
                    "firmware_match": firmware_match}
    has_registers = core not in NO_FAULT_REGISTER_CORES
    values: dict[str, int] = {}
    bits: list[dict] = []
    if has_registers:
        values = read_fault_registers(backend)
        bits = decode_bits(values["CFSR"], values["HFSR"])
        report["registers"] = {name: _hex(v) for name, v in values.items()}
        report["bits"] = bits
        flags = [name for name, bit in VALID_FLAGS if values["CFSR"] >> bit & 1]
        report["valid_flags"] = flags
    else:
        work.limitations.append(
            "Cortex-M0/M0+ không có CFSR, HFSR, MMFAR, BFAR: chỉ dựa vào PC, LR trong khung "
            "stack và lệnh tại PC.")
    bit_names = {b["name"] for b in bits}

    registers: dict[str, int] = {}
    ipsr = 0
    in_handler = None
    if halted:
        registers = backend.read_core_registers()
        ipsr = registers.get("xPSR", 0) & 0x1FF
        report["ipsr"] = ipsr
        symbol = elf.symbol_at(registers.get("PC", 0)) if elf else None
        if symbol and "Fault_Handler" in symbol.name:
            in_handler = symbol.name
        report["in_handler"] = in_handler
    elif has_registers:
        work.notes.append(
            "Chip đang chạy: các bit trong CFSR/HFSR giữ nguyên tới khi bị xoá. Cần halt "
            "(mức control, hỏi người dùng) để lấy khung stack."
            if bits else "Chip đang chạy và không có cờ lỗi nào.")
    else:
        report["detected"] = None
        work.notes.append("Lõi M0/M0+ đang chạy: không xác định được lỗi nếu chưa halt.")

    in_fault = halted and (ipsr in FAULT_EXCEPTIONS or in_handler is not None)
    if halted and ipsr and not in_fault:
        # Dừng trong ISR/handler thường (không phải fault): manh mối của ISR chiếm CPU (case 8).
        vector = _VECTOR_NAMES.get(ipsr) or (f"IRQ{ipsr - 16}" if ipsr >= 16 else f"exception {ipsr}")
        symbol = elf.symbol_at(registers.get("PC", 0)) if elf else None
        report["in_isr"] = {"ipsr": ipsr, "vector": vector,
                            **({"function": symbol.name} if symbol else {})}
        work.notes.append(
            f"Chip dừng trong handler ngoại lệ {vector} (IPSR={ipsr})"
            + (f", hàm {symbol.name}" if symbol else "")
            + ". Không có cờ lỗi. Nếu chương trình chính 'đơ' và timebase đứng yên thì ISR này đang "
              "chiếm CPU (vòng lặp vô hạn, chờ cờ không bao giờ lên, hoặc ưu tiên quá cao): xem "
              "call_stack và mã của handler.")
    if bits or in_fault:
        report["detected"] = True
        if ipsr in FAULT_EXCEPTIONS:
            report["fault_type"] = FAULT_EXCEPTIONS[ipsr]
        elif in_handler:
            report["fault_type"] = in_handler.replace("_Handler", "")
        else:
            groups = [b["register"] for b in bits]
            first = next((g for g in ("MMFSR", "BFSR", "UFSR") if g in groups), "HFSR")
            report["fault_type"] = _GROUP_TYPE[first]
        if halted and not in_fault:
            work.notes.append(
                "Có cờ lỗi nhưng PC không ở trong fault handler: lỗi có thể đã xảy ra trước đó.")

    frame = None
    if in_fault:
        analysis = work.stack_frame(registers, bit_names)
        if analysis:
            report["exc_return"] = analysis["exc_return"]
            frame = analysis.get("frame")
        if frame:
            report["stack_frame"] = {name: _hex(v) for name, v in frame.items()}
            report["stack"] = {"entry_sp": _hex(analysis["entry_sp"]),
                               "pre_fault_sp": _hex(analysis["pre_fault_sp"]),
                               "confident": analysis["confident"]}
            report["pc"] = work.locate(frame["PC"])
            lr = frame["LR"]
            # Ánh xạ địa chỉ ngay trước điểm trở về để ra dòng chứa lời gọi.
            report["lr"] = (work.locate(lr & ~1, (lr & ~1) - 2) if lr >> 8 != 0xFFFFFF
                            else {"address": _hex(lr), "function": "(EXC_RETURN: lỗi trong ISR)"})
    if halted and report["detected"]:
        try:
            stack = backend.call_stack(False, 16)
            report["call_stack"] = [
                {k: v for k, v in (("address", _hex(f.address)), ("function", f.function),
                                   ("file", f.file), ("line", f.line)) if v is not None}
                for f in stack]
        except KdmError as exc:
            if exc.code != ErrorCode.NOT_SUPPORTED:
                work.limitations.append(f"Không lấy được call stack: {exc.message}")
        if report.get("exc_return", {}).get("stack") == "PSP":
            try:
                running = [t.name for t in backend.rtos_tasks() if t.state.lower() == "running"]
                if running:
                    report["rtos_task"] = running[0]
            except KdmError:
                pass

    location = report.get("pc") or {}
    if source and location.get("file") and location.get("line"):
        snippet = source(location["file"], location["line"])
        if snippet:
            report["source"] = snippet
    if (not has_registers and halted and report["detected"] and frame
            and work.in_code(frame["PC"])):
        try:
            report["disassembly"] = backend.disassemble(frame["PC"], 4)
        except KdmError:
            work.limitations.append("Không giải mã được lệnh tại PC.")

    if report["detected"]:
        _rank(work, report, values, bits, bit_names, registers, frame)
    if firmware_match is False:
        work.notes.insert(0, "FIRMWARE_MISMATCH: chip chạy firmware khác axf, mọi ánh xạ địa "
                             "chỉ sang dòng code đều không đáng tin. Nạp lại trước khi kết luận.")
    if elf is None:
        work.limitations.append("Không có axf: thiếu tên hàm và vùng stack.")
    if (device or "").upper().startswith("STM32") and report["detected"] and any(
            key.startswith("null") for key in work.causes):
        work.notes.append("Trên STM32, địa chỉ 0 ánh xạ tới Flash: đọc qua con trỏ NULL thường "
                          "không gây lỗi mà trả dữ liệu rác.")
    ranked = sorted(work.causes.values(), key=lambda c: -c["score"])
    report["causes"] = [{"rank": i + 1, "title": c["title"], "evidence": c["evidence"],
                         "next_check": c["next_check"]} for i, c in enumerate(ranked)]
    report["notes"] = work.notes
    report["limitations"] = work.limitations
    return report


def _rank(work: _Analyzer, report: dict, values: dict, bits: list[dict], bit_names: set[str],
          registers: dict, frame: dict | None) -> None:
    where = report.get("pc") or {}
    at = ""
    if where.get("file"):
        at = f" tại {where['file']}:{where.get('line')}"
    elif where.get("function"):
        at = f" trong {where['function']}"
    caller = report.get("lr") or {}
    caller_text = ""
    if caller.get("function"):
        caller_text = f"LR trong khung trỏ về {caller['function']}"
        if caller.get("file"):
            caller_text += f" ({caller['file']}:{caller.get('line')})"
    cfsr = values.get("CFSR", 0)
    cfsr_text = f"CFSR={_hex(cfsr)}"
    used: set[str] = set()

    # Con trỏ hàm NULL / hỏng.
    if frame:
        pc = frame["PC"]
        if pc < 0x100 and (bit_names & {"INVSTATE", "IBUSERR", "IACCVIOL", "UNDEFINSTR"}
                           or not bits):
            evidence = [f"PC trong khung = {_hex(pc)}"] + ([cfsr_text] if bits else [])
            if caller_text:
                evidence.append(caller_text + " (nơi gọi)")
            work.cause("null-call", 95, "Gọi con trỏ hàm NULL", evidence,
                       "Xem lời gọi qua con trỏ ở nơi gọi; đọc giá trị con trỏ hàm đó.")
            used |= {"INVSTATE", "IBUSERR", "IACCVIOL"}
        elif "INVSTATE" in bit_names and not pc & 1 and work.in_code(pc):
            target = where.get("function")
            evidence = [f"PC trong khung = {_hex(pc)} (chẵn, trong vùng code"
                        + (f", đầu hàm {target}" if target else "") + ")", cfsr_text]
            if caller_text:
                evidence.append(caller_text + " (nơi gọi)")
            work.cause("thumb-bit", 92, "INVSTATE: nhảy tới địa chỉ chẵn trong vùng code (thiếu bit Thumb)",
                       evidence,
                       "Xem lời gọi qua con trỏ ở nơi gọi: địa chỉ hàm Thumb phải lẻ. Tìm phép "
                       "mask/ép kiểu làm mất bit 0, hoặc vector table có mục thiếu bit 0.")
            used.add("INVSTATE")
        elif pc & 1 or pc >= 0xFFFFFFF0 or not work.in_code(pc):
            work.cause("bad-pc", 88, f"PC = {_hex(pc)} không hợp lệ (lẻ hoặc ngoài "
                       "Flash/RAM): con trỏ hàm hỏng hoặc stack bị ghi đè",
                       [f"PC trong khung = {_hex(pc)}"] + ([caller_text] if caller_text else []),
                       "Kiểm tra con trỏ hàm/biến cục bộ dạng mảng ở nơi gọi; đề xuất "
                       "watchpoint ghi lên con trỏ đó.")
            used |= {"IBUSERR", "IACCVIOL"}

    # Tràn stack.
    bounds = work.elf.stack_bounds() if work.elf else None
    if bounds:
        bottom = bounds[0]
        candidates = []
        if "MSP" in registers:
            candidates.append(("MSP hiện tại", registers["MSP"]))
        stack = report.get("stack")
        if stack and report.get("exc_return", {}).get("stack") == "MSP":
            candidates.append(("SP trước lỗi", int(stack["pre_fault_sp"], 16)))
        low = [(label, sp) for label, sp in candidates if sp < bottom]
        if low:
            work.cause("stack-overflow", 92, "Tràn stack chính (MSP xuống dưới đáy vùng stack)",
                       [f"{label} = {_hex(sp)} < đáy stack {_hex(bottom)}" for label, sp in low]
                       + ([cfsr_text] if bits else []),
                       "Tìm đệ quy hoặc mảng cục bộ lớn trong call stack; tăng Stack_Size để "
                       "xác nhận.")
            used |= {"STKERR", "MSTKERR"}

    # Địa chỉ lỗi bộ nhớ.
    for flag, bit_name, register, label in (("BFARVALID", "PRECISERR", "BFAR", "bus"),
                                            ("MMARVALID", "DACCVIOL", "MMFAR", "MPU")):
        if flag not in report.get("valid_flags", []) or bit_name not in bit_names:
            continue
        address = values[register]
        evidence = [cfsr_text, f"{register}={_hex(address)}"] + ([f"PC{at}"] if at else [])
        if address < 0x100:
            work.cause(f"null-{label}", 93,
                       f"Truy cập qua con trỏ NULL (offset 0x{address:X} là vị trí field "
                       "trong struct)", evidence,
                       "Xem con trỏ struct tại dòng lỗi và nơi gán nó.")
        else:
            work.cause(f"addr-{label}", 84,
                       f"Đọc/ghi địa chỉ không hợp lệ {_hex(address)}"
                       if label == "bus" else f"MPU chặn truy cập {_hex(address)}", evidence,
                       "Xem con trỏ/chỉ số mảng tại dòng lỗi; đề xuất watchpoint ghi lên con "
                       "trỏ đó.")
        used.add(bit_name)

    # Từng bit còn lại.
    for name, register, bit, meaning, check, score in CFSR_BITS + HFSR_BITS:
        if name not in bit_names or name in used:
            continue
        source_register = "HFSR" if register == "HFSR" else "CFSR"
        evidence = [f"{source_register}={_hex(values[source_register])} (bit {bit} {name})"]
        if at:
            evidence.append(f"PC{at}" + (" (không chính xác)" if name == "IMPRECISERR" else ""))
        work.cause(name, score, f"{name}: {meaning}", evidence, check)

    if not work.causes:
        evidence = [f"IPSR={report.get('ipsr')}"] + ([f"PC{at}"] if at else [])
        if caller_text:
            evidence.append(caller_text)
        work.cause("unknown", 30, "Lỗi không có cờ chi tiết", evidence,
                   "Xem lệnh tại PC trong khung stack và call stack; đặt breakpoint trước đó.")
