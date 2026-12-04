"""Lệnh dòng lệnh: init | doctor | probe | tail-log | serve."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

from .backends.uvsc import locate
from .core.elf import load_elf
from .errors import KdmError
from .project import PROFILE_PATH, WATCH_PATH, ProjectContext, find_project_dir
from .service import KdmService
from .store.session_log import read_log
from .uvprojx import Target, find_svd, pack_roots, parse_uvprojx, pick_target

TEMPLATES = Path(__file__).resolve().parents[2] / "templates"
SKIP_DIRS = {"$recycle.bin", "node_modules", ".git", ".venv", "system volume information"}
_VENDOR_FILE = re.compile(
    r"^(stm32\w*_(hal|ll)\w*|stm32\w*_(it|hal_msp)|system_\w+|startup\w*|core_\w+|"
    r"cmsis\w*|heap_\d|port|tasks|queue|list|timers|rtx\w*|eventrecorder|itm_retarget)$",
    re.I)


def find_projects(root: Path, max_depth: int = 8) -> list[Path]:
    found = []
    root = Path(root).resolve()
    for directory, names, files in os.walk(root):
        depth = len(Path(directory).relative_to(root).parts)
        names[:] = [] if depth >= max_depth else [
            n for n in names if n.lower() not in SKIP_DIRS]
        found += [Path(directory) / f for f in files if f.lower().endswith(".uvprojx")]
    return sorted(found)


def project_root(uvprojx: Path) -> Path:
    """Gốc dự án: thư mục cha của MDK-ARM (kiểu CubeMX), không thì thư mục chứa uvprojx."""
    folder = uvprojx.parent
    return folder.parent if folder.name.lower() == "mdk-arm" else folder


def _template(name: str) -> str:
    return (TEMPLATES / name).read_text(encoding="utf-8")


def _toml_text(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def suggest_watch(target: Target) -> str | None:
    """watch.toml ban đầu từ biến toàn cục trong axf, nhóm theo file nguồn."""
    if target.axf is None or not target.axf.is_file():
        return None
    try:
        elf = load_elf(target.axf)
        by_file = elf.global_variables_by_file()
    except Exception as exc:  # noqa: BLE001 - gợi ý là tuỳ chọn
        print(f"  (không gợi ý được watch.toml từ axf: {exc})")
        return None
    groups: dict[str, list[str]] = {}
    for filename, names in sorted(by_file.items()):
        stem = Path(filename).stem
        if _VENDOR_FILE.match(stem):
            continue
        usable = [n for n in names if (s := elf.find(n)) and s.kind == "var" and s.size]
        if usable:
            key = re.sub(r"[^A-Za-z0-9_-]", "_", stem)
            groups.setdefault(key, []).extend(usable)
    core = ["uwTick"] if elf.find("uwTick") else []
    core += [n for names in groups.values() for n in names
             if re.search(r"loop|heart|alive|state", n, re.I)][:3]
    if not core and not groups:
        return None
    lines = ["# Gợi ý tự sinh từ biến toàn cục trong axf - sửa theo dự án.", ""]

    def group(name, desc, exprs):
        quoted = ", ".join(f'"{e}"' for e in exprs[:12])
        lines.extend(["[[group]]", f'name = "{name}"', f'desc = "{_toml_text(desc)}"',
                      f"exprs = [{quoted}]", ""])

    if core:
        group("core", "Nhịp hệ thống, dùng cho flight recorder", core)
    for name, exprs in groups.items():
        if name != "core":
            group(name, f"Biến trong {name}", exprs)
    lines.extend(["# Ví dụ luật (bỏ dấu # để dùng):", "# [[rule]]",
                  '# id = "main-loop-alive"', '# expr = "g_loop_cnt"',
                  '# kind = "must_change"', "# within_ms = 200", '# severity = "critical"', ""])
    return "\n".join(lines)


def _create(path: Path, content: str) -> None:
    if path.exists():
        print(f"  giữ nguyên  {path}")
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8", newline="\n")
    print(f"  tạo         {path}")


def init_project(directory: Path, uvprojx: Path | None = None,
                 target_name: str | None = None) -> None:
    directory = Path(directory).resolve()
    if uvprojx is None:
        found = find_projects(directory, max_depth=4)
        if not found:
            raise SystemExit(f"Không thấy file .uvprojx trong {directory}")
        if len(found) > 1:
            listing = "\n".join(f"  {p}" for p in found)
            raise SystemExit(f"Có nhiều project, chọn bằng --uvprojx:\n{listing}")
        uvprojx = found[0]
    uvprojx = Path(uvprojx).resolve()
    target = pick_target(parse_uvprojx(uvprojx), target_name)
    try:
        relative = uvprojx.relative_to(directory).as_posix()
    except ValueError:
        relative = uvprojx.as_posix()
    print(f"Dự án {directory} (target {target.name}, {target.device})")
    profile = (_template("profile.toml")
               .replace("__NAME__", _toml_text(directory.name))
               .replace("__UVPROJX__", _toml_text(relative))
               .replace("__TARGET__", _toml_text(target.name)))
    _create(directory / PROFILE_PATH, profile)
    _create(directory / WATCH_PATH, suggest_watch(target) or _template("watch.toml"))
    _create(directory / ".kdm" / "journal.md", _template("journal.md"))
    (directory / ".kdm" / "baselines").mkdir(parents=True, exist_ok=True)
    _create(directory / "CLAUDE.md",
            _template("CLAUDE.project.md").replace("__NAME__", directory.name)
            .replace("__DEVICE__", target.device or "?"))
    ignore = directory / ".gitignore"
    snippet = _template("gitignore.snippet")
    existing = ignore.read_text(encoding="utf-8", errors="replace") if ignore.is_file() else ""
    if ".kdm/logs/" in existing:
        print(f"  giữ nguyên  {ignore}")
    else:
        separator = "" if not existing or existing.endswith("\n") else "\n"
        ignore.write_text(existing + separator + snippet, encoding="utf-8", newline="\n")
        print(f"  cập nhật    {ignore}")
    if (target.device or "").upper().startswith("STM32"):
        print("  Gợi ý: để timer/watchdog dừng khi halt, thêm vào đầu main() "
              "(bản Debug): __HAL_DBGMCU_FREEZE_IWDG(); __HAL_DBGMCU_FREEZE_WWDG(); và các "
              "macro freeze của timer điều khiển tải.")


def cmd_init(args) -> int:
    if args.scan:
        found = find_projects(args.scan)
        if not found:
            print("Không thấy file .uvprojx nào.")
            return 1
        by_root: dict[Path, list[Path]] = {}
        for path in found:
            by_root.setdefault(project_root(path), []).append(path)
        for number, (root, files) in enumerate(by_root.items(), 1):
            print(f"{number}. {root}  ({', '.join(f.name for f in files)})")
        if not args.yes and input(f"Init {len(by_root)} dự án? [y/N] ").strip().lower() != "y":
            print("Đã huỷ, không tạo gì.")
            return 1
        failed = 0
        for root, files in by_root.items():
            if len(files) > 1:
                print(f"Bỏ qua {root}: nhiều uvprojx, init riêng bằng --uvprojx.")
                failed += 1
                continue
            try:
                init_project(root, files[0])
            except (KdmError, OSError) as exc:
                print(f"Lỗi ở {root}: {getattr(exc, 'message', exc)}")
                failed += 1
        return 1 if failed else 0
    init_project(Path(args.directory or "."), args.uvprojx, args.target)
    return 0


# ---------------------------------------------------------------- doctor

class _Report:
    def __init__(self):
        self.failed = 0

    def line(self, status: str, text: str) -> None:
        if status == "FAIL":
            self.failed += 1
        print(f"[{status:4}] {text}")


def _tools_ini_problems(keil: Path) -> list[str]:
    ini = keil / "TOOLS.INI"
    if not ini.is_file():
        return []
    text = ini.read_text(encoding="mbcs" if sys.platform == "win32" else "latin-1",
                         errors="replace")
    paths = re.findall(r'(?m)^PATH="([^"]+)"', text)
    return sorted({p for p in paths if re.match(r"[A-Za-z]:", p) and not Path(p).is_dir()})


def _sources_newer(uvprojx: Path, axf: Path) -> list[str]:
    built = axf.stat().st_mtime
    text = uvprojx.read_text(encoding="utf-8", errors="replace")
    newer = []
    for raw in re.findall(r"<FilePath>([^<]+)</FilePath>", text):
        source = (uvprojx.parent / raw.replace("\\", "/"))
        if source.suffix.lower() in (".c", ".h", ".cpp", ".s") and source.is_file() \
                and source.stat().st_mtime > built:
            newer.append(source.name)
    return newer


def _doctor_connect(report: _Report, backend_section, project) -> None:
    """Nối thử vào uVision (chỉ đọc) và đối chiếu axf đang debug với profile."""
    from .backends.uvsc import UvscBackend, create_backend
    backend = create_backend(backend_section) if backend_section else UvscBackend()
    try:
        backend.connect()
        report.line("OK", f"Nối được uVision: UVSC {backend.version()['uvsc']}, "
                          f"UVSOCK {backend.version()['uvsock']}, cổng {backend.version()['port']}")
        status = backend.status()
        report.line("OK", f"Trạng thái target: {status.state.value}"
                          + (f", PC={status.pc:#010x}" if status.pc is not None else ""))
        if status.state.value == "not_debugging":
            report.line("WARN", "uVision chưa vào debug session (Ctrl+F5) nên chưa đọc được biến")
        info = backend.project_info()
        report.line("OK", f"uVision đang mở target {info.target!r}, output {info.axf!r}")
        if project is not None and info.axf and project.profile.project.uvprojx:
            expected = project.axf_path()
            actual = project.axf_path(info.axf)
            if expected and actual and os.path.normcase(expected) != os.path.normcase(actual):
                report.line("WARN", f"axf của uVision ({actual}) khác axf trong profile "
                                    f"({expected}): kiểm tra project.target trong profile")
    except KdmError as exc:
        report.line("FAIL", f"Không nối được uVision: {exc.message}"
                    + (f" ({exc.hint})" if exc.hint else ""))
    finally:
        backend.disconnect()


def cmd_doctor(args) -> int:
    report = _Report()
    report.line("OK", f"Python {sys.version.split()[0]} {locate.python_bits()}-bit "
                      f"-> cần {locate.dll_name()}")
    project = None
    try:
        project = ProjectContext(find_project_dir(args.project))
        report.line("OK", f"profile hợp lệ: {project.directory / PROFILE_PATH}")
    except KdmError as exc:
        report.line("FAIL", exc.message)
    configured = project.profile.backend.keil_dir if project else "auto"
    keil = locate.find_keil_dir(configured)
    if keil is None:
        report.line("FAIL", "Không tìm thấy Keil (UV4\\UV4.exe)")
    else:
        report.line("OK", f"Keil: {keil}")
        dll = keil / "UV4" / locate.dll_name()
        report.line("OK" if dll.is_file() else "FAIL", f"DLL UVSC: {dll}")
        for path in _tools_ini_problems(keil):
            report.line("WARN", f"TOOLS.INI trỏ tới thư mục không tồn tại: {path} (Keil có thể "
                                "không build/debug được; cân nhắc cài lại)")
    # Header Keil chỉ cần khi sửa bindings; lúc chạy backend dùng struct đã viết tay và kiểm
    # kích thước (bindings.check_layout), nên thiếu header không phải lỗi.
    header_dirs = [Path(p) for p in [os.environ.get("KDM_UVSC_HEADERS")] if p]
    if keil:
        header_dirs.append(keil)
    headers = locate.find_headers(header_dirs)
    if all(path is not None for path in headers.values()):
        report.line("OK", "Có header UVSC (chỉ cần khi cập nhật bindings)")
    else:
        report.line("OK", "Không có header UVSC: không sao, backend không cần khi chạy")
    port = None
    backend_section = project.profile.backend if project else None
    if isinstance(getattr(backend_section, "uvsc_port", None), int):
        port = backend_section.uvsc_port
        report.line("OK", f"UVSOCK: dùng backend.uvsc_port={port} trong profile")
    elif keil:
        port = locate.socket_port(keil)
        if port is None:
            report.line("FAIL", f"UVSOCK chưa bật: {keil}\\TOOLS.INI không có SocketPort. Trong "
                                "uVision: Edit > Configuration > Other > UVSOCK, tick Enable, "
                                "đặt Port rồi khởi động lại uVision")
        else:
            report.line("OK", f"UVSOCK bật ở cổng {port} (TOOLS.INI)")
    running = locate.running_uvision()
    report.line("OK" if running else "WARN",
                "uVision đang chạy: " + ", ".join(map(str, running)) if running
                else "uVision chưa chạy")
    if keil and port and running:
        _doctor_connect(report, backend_section, project)
    if project:
        try:
            target = project.target()
            if target is None:
                report.line("WARN", "profile chưa đặt project.uvprojx")
            else:
                report.line("OK", f"target {target.name}: {target.device}, {target.core}, "
                                  f"tối ưu {target.optimization.get('level')}")
                if target.optimization.get("level") in ("-O2", "-O3"):
                    report.line("WARN", "Mức tối ưu cao: nhiều biến sẽ bị optimized out; nên "
                                        "dùng -O0/-O1 cho target Debug")
                axf = project.axf_path()
                if axf is None or not axf.is_file():
                    report.line("FAIL", f"Không thấy axf: {axf} (build trong Keil)")
                else:
                    report.line("OK", f"axf: {axf}")
                    from .core.elf import load_elf
                    types = load_elf(axf).types()
                    if types.error:
                        report.line("WARN", f"axf không đọc được kiểu DWARF ({types.error}): "
                                            "struct, mảng struct và biến static sẽ không đọc được. "
                                            "Bật Options for Target > C/C++ > Debug Information")
                    else:
                        report.line("OK", f"DWARF: {len(types.names())} biến cấp file có kiểu "
                                          "(đọc được struct, mảng, static)")
                    newer = _sources_newer(project.uvprojx_path, axf)
                    if newer:
                        report.line("WARN", "Source mới hơn axf: " + ", ".join(newer[:5]))
                svd = (project.svd_path() if project.profile.project.svd != "auto"
                       else find_svd(target, project.directory, pack_roots(keil)))
                if svd and svd.is_file():
                    report.line("OK", f"SVD: {svd}")
                else:
                    report.line("FAIL", f"Không thấy SVD cho {target.device}: cài Device Family "
                                        "Pack hoặc đặt project.svd")
        except KdmError as exc:
            report.line("FAIL", exc.message)
    print(f"\n{report.failed} mục lỗi.")
    return 1 if report.failed else 0


def cmd_probe(args) -> int:
    """Thử kết nối backend và in trạng thái (chỉ đọc)."""
    service = KdmService()
    try:
        result = service.call("kdm_status", {"project_dir": args.project} if args.project else {})
    finally:
        service.close()
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    return 0 if result.get("connected") else 1


def cmd_tail_log(args) -> int:
    try:
        project = ProjectContext(find_project_dir(args.project))
    except KdmError as exc:
        print(exc.message)
        return 1
    result = read_log(project.log_dir / "sessions", event=args.event, limit=args.lines)
    for event in result["events"]:
        print(json.dumps(event, ensure_ascii=False))
    return 0


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    parser = argparse.ArgumentParser(prog="kdm", description="Keil Debug MCP")
    commands = parser.add_subparsers(dest="command", required=True)

    init = commands.add_parser("init", help="Tạo .kdm/ cho dự án (không ghi đè file đã có)")
    init.add_argument("directory", nargs="?")
    init.add_argument("--uvprojx", type=Path)
    init.add_argument("--target")
    init.add_argument("--scan", type=Path, help="Tìm mọi .uvprojx dưới thư mục này")
    init.add_argument("--yes", action="store_true", help="Không hỏi xác nhận khi --scan")
    init.set_defaults(handler=cmd_init)

    for name, handler, help_text in (("doctor", cmd_doctor, "Kiểm tra môi trường"),
                                     ("probe", cmd_probe, "Thử kết nối Keil, in trạng thái")):
        sub = commands.add_parser(name, help=help_text)
        sub.add_argument("--project")
        sub.set_defaults(handler=handler)

    tail = commands.add_parser("tail-log", help="In các sự kiện log mới nhất")
    tail.add_argument("--project")
    tail.add_argument("--event")
    tail.add_argument("-n", "--lines", type=int, default=20)
    tail.set_defaults(handler=cmd_tail_log)

    serve = commands.add_parser("serve", help="Chạy MCP server qua stdio")
    serve.set_defaults(handler=None)

    args = parser.parse_args(argv)
    if args.command == "serve":
        from .server import main as serve_main
        return serve_main()
    try:
        return args.handler(args)
    except KdmError as exc:
        print(f"Lỗi {exc.code.value}: {exc.message}\n{exc.hint}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
