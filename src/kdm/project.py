"""Tìm dự án, nạp và kiểm tra profile.toml / watch.toml, gom thông tin build."""

from __future__ import annotations

import os
import re
import tomllib
from pathlib import Path
from typing import Literal

from pydantic import (BaseModel, ConfigDict, Field, ValidationError, field_validator,
                      model_validator)

from . import safe_expr
from .chips import ChipProfile, get_chip
from .core.elf import ElfImage, load_elf
from .core.svd import SvdDevice, load_svd
from .errors import ErrorCode, KdmError
from .safety import ReadGuard, Safety, parse_region
from .uvprojx import Target, find_svd, pack_roots, parse_uvprojx, pick_target

PROFILE_PATH = Path(".kdm") / "profile.toml"
WATCH_PATH = Path(".kdm") / "watch.toml"
SOURCE_SUFFIXES = {".c", ".h", ".cpp", ".cc", ".hpp", ".s", ".asm", ".inc"}


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ProjectSection(_Strict):
    name: str = "project"
    uvprojx: str = ""
    target: str = ""
    axf: str = "auto"
    device: str = "auto"
    core: Literal["auto", "m0", "m0plus", "m3", "m4", "m7", "m33", "cortex-m0",
                  "cortex-m0plus", "cortex-m3", "cortex-m4", "cortex-m7", "cortex-m33"] = "auto"
    svd: str = "auto"


class ChipSection(_Strict):
    profile: str = "auto"


class BackendSection(_Strict):
    type: Literal["uvsc", "pyocd", "jlink"] = "uvsc"
    keil_dir: str = "auto"
    uvsc_dll: str = "auto"
    uvsc_port: int | Literal["auto"] = "auto"
    timeout_ms: int = Field(2000, ge=100, le=60000)


class SafetySection(_Strict):
    level: Literal["read", "control", "write"] = "read"
    confirm_control: bool = True
    allow_build: bool = False
    write_regions: list[str] = []
    write_allow: list[str] = []
    estop: str = ""
    halt_warning: str = ""
    periph_deny_extra: list[str] = []
    periph_allow: list[str] = []

    @field_validator("write_regions")
    @classmethod
    def _regions(cls, regions: list[str]) -> list[str]:
        for region in regions:
            try:
                parse_region(region)
            except KdmError as exc:
                raise ValueError(exc.message) from None
        return regions

    @model_validator(mode="after")
    def _write_rules(self):
        try:
            Safety(self.level, self.allow_build, self.write_regions, self.halt_warning,
                   self.write_allow, self.estop)
        except KdmError as exc:
            raise ValueError(exc.message) from None
        return self


class SamplingSection(_Strict):
    max_rate_hz: float = Field(20, gt=0, le=200)
    max_duration_s: float = Field(60, gt=0, le=3600)
    timebase: str = "uwTick"
    timebase_hz: float = Field(1000, gt=0)


class RecorderSection(_Strict):
    enabled: bool = False
    group: str = "core"
    rate_hz: float = Field(5, gt=0, le=50)
    window_s: float = Field(60, gt=0, le=3600)


class OutputSection(_Strict):
    max_elems: int = Field(32, ge=4, le=4096)
    max_depth: int = Field(3, ge=1, le=10)
    max_bytes: int = Field(8192, ge=1024, le=200000)


class PrivacySection(_Strict):
    source_snippets: bool = True


class LoggingSection(_Strict):
    dir: str = ".kdm/logs"
    max_session_mb: float = Field(20, gt=0)
    keep_sessions: int = Field(50, ge=1)


class Profile(_Strict):
    schema_version: Literal[2]
    project: ProjectSection = ProjectSection()
    chip: ChipSection = ChipSection()
    backend: BackendSection = BackendSection()
    safety: SafetySection = SafetySection()
    sampling: SamplingSection = SamplingSection()
    recorder: RecorderSection = RecorderSection()
    output: OutputSection = OutputSection()
    privacy: PrivacySection = PrivacySection()
    logging: LoggingSection = LoggingSection()


class Group(_Strict):
    name: str
    desc: str = ""
    exprs: list[str] = []
    periph: list[str] = []


_REQUIRED = {"range": ("min", "max"), "equals": ("value",), "not_equals": ("value",),
             "must_change": ("within_ms",), "must_not_change": (), "bits_clear": ("mask",),
             "bits_set": ("mask",), "max_rate": ("per_s",), "expr": ()}


class Rule(_Strict):
    id: str
    expr: str
    kind: Literal["range", "equals", "not_equals", "must_change", "must_not_change",
                  "bits_clear", "bits_set", "max_rate", "expr"]
    min: float | None = None
    max: float | None = None
    value: int | float | None = None
    mask: int | None = None
    within_ms: float | None = Field(None, gt=0)
    per_s: float | None = Field(None, ge=0)
    consecutive: int | None = Field(None, ge=1)
    severity: Literal["info", "warning", "error", "critical"] = "warning"
    hint: str = ""

    @model_validator(mode="after")
    def _params(self):
        missing = [p for p in _REQUIRED[self.kind] if getattr(self, p) is None]
        if missing:
            raise ValueError(f"luật kind='{self.kind}' thiếu tham số: {', '.join(missing)}")
        return self


class Watch(_Strict):
    group: list[Group] = []
    rule: list[Rule] = []


def _locate_line(text: str, location: tuple) -> int | None:
    """Số dòng của khoá gây lỗi trong file TOML (location kiểu pydantic)."""
    lines = text.splitlines()
    start = 0
    parts = list(location)
    if parts and isinstance(parts[0], str):
        table = parts[0]
        occurrence = parts[1] if len(parts) > 1 and isinstance(parts[1], int) else 0
        header = re.compile(rf"^\s*\[\[?\s*{re.escape(table)}\s*\]\]?")
        seen = 0
        for number, line in enumerate(lines):
            if header.match(line):
                if seen == occurrence:
                    start = number
                    break
                seen += 1
        else:
            parts_key = table
            for number, line in enumerate(lines):
                if re.match(rf"^\s*{re.escape(parts_key)}\s*=", line):
                    return number + 1
            return None
        keys = [p for p in parts[1:] if isinstance(p, str)]
        if keys:
            key = re.compile(rf"^\s*{re.escape(keys[0])}\s*=")
            for number in range(start + 1, len(lines)):
                if lines[number].lstrip().startswith("["):
                    break
                if key.match(lines[number]):
                    return number + 1
        return start + 1
    return None


def load_toml(path: Path, model: type[BaseModel]):
    try:
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        raise KdmError(ErrorCode.CONFIG_ERROR, f"Không tìm thấy {path}",
                       "Chạy `python -m kdm.cli init` ở gốc dự án.") from None
    except (OSError, UnicodeDecodeError) as exc:
        raise KdmError(ErrorCode.CONFIG_ERROR, f"Không đọc được {path}: {exc}",
                       "File phải lưu UTF-8.") from exc
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise KdmError(ErrorCode.CONFIG_ERROR, f"{path}: sai cú pháp TOML: {exc}",
                       "Sửa đúng dòng được nêu.") from None
    try:
        return model.model_validate(data), text
    except ValidationError as exc:
        messages = []
        for error in exc.errors()[:8]:
            line = _locate_line(text, error["loc"])
            where = ".".join(str(p) for p in error["loc"]) or "(toàn file)"
            messages.append(f"{path.name}:{line or '?'}: {where}: {error['msg']}")
        raise KdmError(ErrorCode.CONFIG_ERROR, "; ".join(messages),
                       "Sửa đúng dòng được nêu.") from None


def load_watch(path: Path) -> Watch:
    if not path.is_file():
        return Watch()
    watch, text = load_toml(path, Watch)
    seen: set[str] = set()
    for index, rule in enumerate(watch.rule):
        line = _locate_line(text, ("rule", index, "expr")) or "?"
        if rule.id in seen:
            raise KdmError(ErrorCode.CONFIG_ERROR,
                           f"{path.name}:{line}: trùng rule id '{rule.id}'", "Đổi id.")
        seen.add(rule.id)
        try:
            safe_expr.parse(rule.expr)
        except KdmError as exc:
            raise KdmError(ErrorCode.CONFIG_ERROR,
                           f"{path.name}:{line}: luật '{rule.id}': {exc.message}",
                           exc.hint) from None
    for index, group in enumerate(watch.group):
        line = _locate_line(text, ("group", index, "exprs")) or "?"
        for expr in group.exprs:
            try:
                safe_expr.parse(expr)
            except KdmError as exc:
                raise KdmError(ErrorCode.CONFIG_ERROR,
                               f"{path.name}:{line}: nhóm '{group.name}', '{expr}': {exc.message}",
                               exc.hint) from None
    return watch


def find_project_dir(explicit: str | None = None, env: dict | None = None,
                     cwd: Path | None = None) -> Path:
    """Thứ tự: tham số project_dir, biến KDM_PROJECT, đi ngược từ cwd."""
    env = os.environ if env is None else env
    for source, value in (("project_dir", explicit), ("KDM_PROJECT", env.get("KDM_PROJECT"))):
        if value:
            path = Path(value).resolve()
            if not (path / PROFILE_PATH).is_file():
                raise KdmError(ErrorCode.CONFIG_ERROR,
                               f"{source} = {path} không có {PROFILE_PATH}",
                               "Chạy `python -m kdm.cli init <thư mục>`.")
            return path
    start = Path(cwd or Path.cwd()).resolve()
    for candidate in (start, *start.parents):
        if (candidate / PROFILE_PATH).is_file():
            return candidate
    below = _projects_below(start)
    if below:
        hint = ("Có dự án KDM trong thư mục con: " + "; ".join(str(p) for p in below)
                + ". Gọi kdm_status(project_dir=<một trong số đó>), hoặc mở client ngay trong "
                  "thư mục dự án, hoặc đặt biến KDM_PROJECT.")
    else:
        hint = ("Gọi kdm_status(project_dir=...) hoặc chạy `python -m kdm.cli init` "
                "ở gốc dự án.")
    raise KdmError(ErrorCode.CONFIG_ERROR,
                   f"Không tìm thấy {PROFILE_PATH} từ {start} trở lên", hint)


def _projects_below(start: Path, limit: int = 5, scan: int = 200) -> list[Path]:
    """Thư mục con (tối đa 2 cấp) của `start` đã có .kdm/profile.toml, để gợi ý khi client
    được mở ở thư mục cha của dự án. Quét có giới hạn, lỗi đọc thư mục thì bỏ qua."""
    found: list[Path] = []

    def children(directory: Path) -> list[Path]:
        try:
            names = sorted(p for p in directory.iterdir() if not p.name.startswith("."))
        except OSError:
            return []
        return [p for p in names[:scan] if p.is_dir()]

    for child in children(start):
        if (child / PROFILE_PATH).is_file():
            found.append(child)
        else:
            found.extend(g for g in children(child) if (g / PROFILE_PATH).is_file())
        if len(found) >= limit:
            break
    return found[:limit]


class ProjectContext:
    """Cấu hình đã nạp của một dự án, cộng axf/SVD/chip suy ra từ đó."""

    def __init__(self, directory: Path, keil_dir: Path | None = None):
        self.directory = Path(directory)
        self.keil_dir = keil_dir
        self._stamp: tuple | None = None
        self.profile: Profile
        self.watch: Watch
        self._target: Target | None = None
        self._target_stamp: tuple | None = None
        self._svd_cache: tuple | None = None
        self.reload()

    # ------------------------------------------------------------ cấu hình

    def _current_stamp(self) -> tuple:
        result = []
        for relative in (PROFILE_PATH, WATCH_PATH):
            try:
                stat = (self.directory / relative).stat()
                result.append((stat.st_mtime_ns, stat.st_size))
            except OSError:
                result.append(None)
        return tuple(result)

    def reload(self) -> bool:
        """Nạp lại nếu profile/watch đổi. Trả True nếu có nạp."""
        stamp = self._current_stamp()
        if stamp == self._stamp:
            return False
        profile, _ = load_toml(self.directory / PROFILE_PATH, Profile)
        watch = load_watch(self.directory / WATCH_PATH)
        self.profile, self.watch, self._stamp = profile, watch, stamp
        self._target_stamp = None
        self._svd_cache = None
        return True

    @property
    def safety(self) -> Safety:
        section = self.profile.safety
        return Safety(section.level, section.allow_build, section.write_regions,
                      section.halt_warning, section.write_allow, section.estop)

    @property
    def log_dir(self) -> Path:
        return self.resolve(self.profile.logging.dir)

    def resolve(self, path: str) -> Path:
        value = Path(path)
        return value if value.is_absolute() else self.directory / value

    def group(self, name: str) -> Group:
        for item in self.watch.group:
            if item.name == name:
                return item
        raise KdmError(ErrorCode.INVALID_ARGUMENT, f"Không có nhóm '{name}' trong watch.toml",
                       "Nhóm có: " + (", ".join(g.name for g in self.watch.group) or "(chưa có)"))

    # ------------------------------------------------------------ build info

    @property
    def uvprojx_path(self) -> Path | None:
        value = self.profile.project.uvprojx
        return self.resolve(value) if value else None

    def target(self) -> Target | None:
        path = self.uvprojx_path
        if path is None:
            return None
        try:
            stamp = (str(path), path.stat().st_mtime_ns, self.profile.project.target)
        except OSError:
            raise KdmError(ErrorCode.CONFIG_ERROR, f"Không tìm thấy {path}",
                           "Sửa project.uvprojx trong profile.toml.") from None
        if stamp != self._target_stamp:
            self._target = pick_target(parse_uvprojx(path), self.profile.project.target)
            self._target_stamp = stamp
        return self._target

    @property
    def device(self) -> str | None:
        if self.profile.project.device != "auto":
            return self.profile.project.device
        target = self.target()
        return target.device if target else None

    @property
    def core(self) -> str | None:
        configured = self.profile.project.core
        if configured != "auto":
            return configured.removeprefix("cortex-")
        target = self.target()
        return target.core if target else None

    @property
    def flash_ranges(self) -> list[tuple[int, int]] | None:
        target = self.target()
        return target.flash_ranges or None if target else None

    @property
    def ram_ranges(self) -> list[tuple[int, int]] | None:
        target = self.target()
        return target.ram_ranges or None if target else None

    def chip(self) -> ChipProfile:
        return get_chip(self.profile.chip.profile, self.device)

    def axf_path(self, from_backend: str | None = None) -> Path | None:
        """Cấu hình tường minh, rồi uVision đang mở, rồi .uvprojx."""
        if self.profile.project.axf != "auto":
            return self.resolve(self.profile.project.axf)
        if from_backend:
            path = Path(from_backend)
            # UVSC báo đường dẫn axf tương đối so với thư mục .uvprojx (vd "Test\Test.axf")
            if not path.is_absolute() and self.uvprojx_path is not None:
                path = self.uvprojx_path.parent / path
            return Path(os.path.normpath(path))
        target = self.target()
        return target.axf if target else None

    def elf(self, from_backend: str | None = None) -> ElfImage:
        path = self.axf_path(from_backend)
        if path is None:
            raise KdmError(ErrorCode.CONFIG_ERROR, "Không biết đường dẫn axf",
                           "Đặt project.uvprojx hoặc project.axf trong profile.toml.")
        return load_elf(path)

    def svd_path(self) -> Path | None:
        if self.profile.project.svd != "auto":
            return self.resolve(self.profile.project.svd)
        key = (self._stamp, self.profile.project.uvprojx)
        if self._svd_cache is None or self._svd_cache[0] != key:
            target = self.target()
            found = (find_svd(target, self.directory, pack_roots(self.keil_dir))
                     if target else None)
            self._svd_cache = (key, found)
        return self._svd_cache[1]

    def svd(self) -> SvdDevice | None:
        path = self.svd_path()
        return load_svd(path) if path else None

    def read_guard(self) -> ReadGuard:
        return ReadGuard(self.chip(), self.svd(), self.profile.safety.periph_deny_extra,
                         self.profile.safety.periph_allow)

    # ------------------------------------------------------------ source

    def source_context(self, file: str, line: int, radius: int = 5) -> list[str] | None:
        """Các dòng quanh `line`, đánh số. None nếu không tìm thấy hoặc không phải source."""
        path = Path(file.replace("\\", "/"))
        if path.suffix.lower() not in SOURCE_SUFFIXES:
            return None
        bases = [self.directory]
        if self.uvprojx_path:
            bases.insert(0, self.uvprojx_path.parent)
        candidates = [path] if path.is_absolute() else [base / path for base in bases]
        found = next((c for c in candidates if c.is_file()), None)
        if found is None:
            return None
        data = found.read_bytes()
        # Source của Keil hay lưu ANSI: thử UTF-8, rồi cp1258, rồi cp1252.
        for encoding in ("utf-8-sig", "cp1258", "cp1252"):
            try:
                text = data.decode(encoding)
                break
            except UnicodeDecodeError:
                continue
        else:
            text = data.decode("latin-1")
        lines = text.splitlines()
        first = max(1, line - radius)
        last = min(len(lines), line + radius)
        return [f"{'>' if n == line else ' '}{n:5d} | {lines[n - 1]}"
                for n in range(first, last + 1)]
