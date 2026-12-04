"""Dự án giả + chip giả dùng chung cho các test."""

from __future__ import annotations

import copy
import json
import shutil
from pathlib import Path

import pytest

from kdm.backends.fake import FakeBackend
from kdm.core.elf import load_elf
from kdm.service import KdmService

FIXTURES = Path(__file__).parent / "fixtures"
AXF = FIXTURES / "fault_lab.axf"
HEX = FIXTURES / "fault_lab.hex"
SVD = FIXTURES / "test.svd"

UVPROJX = """<?xml version="1.0" encoding="UTF-8"?>
<Project><Targets><Target>
  <TargetName>Debug</TargetName>
  <TargetOption>
    <TargetCommonOption>
      <Device>STM32F103C8</Device>
      <Cpu>IRAM(0x20000000-0x20004FFF) IROM(0x8000000-0x800FFFF) CPUTYPE("Cortex-M3")</Cpu>
      <SFDFile></SFDFile>
      <OutputDirectory>Objects\\</OutputDirectory>
      <OutputName>fault_lab</OutputName>
    </TargetCommonOption>
    <TargetArmAds><Cads><Optim>1</Optim></Cads></TargetArmAds>
  </TargetOption>
  <Groups><Group><Files><File><FilePath>../Src/main.c</FilePath></File></Files></Group></Groups>
</Target></Targets></Project>
"""

WATCH = """
[[group]]
name = "core"
exprs = ["uwTick", "g_loop_cnt"]

[[group]]
name = "motor"
exprs = ["g_motor.duty", "g_motor.state"]
periph = ["TIM2.CR1", "TIM2.ARR"]

[[group]]
name = "uart"
exprs = ["rx_head", "rx_tail", "rx_overflow_cnt"]

[[rule]]
id = "duty-range"
expr = "g_motor.duty"
kind = "range"
min = 0
max = 1000
severity = "error"
hint = "duty lon hon ARR"

[[rule]]
id = "loop-alive"
expr = "g_loop_cnt"
kind = "must_change"
within_ms = 200
severity = "critical"

[[rule]]
id = "rx-buf-bound"
expr = "((rx_head - rx_tail) & 0x1FF) <= 256"
kind = "expr"
"""


def profile_text(level="read", extra_safety="", extra="") -> str:
    svd = SVD.as_posix()
    return f"""schema_version = 2

[project]
name = "demo"
uvprojx = "MDK-ARM/demo.uvprojx"
target = "Debug"
svd = "{svd}"

[safety]
level = "{level}"
{extra_safety}
{extra}
"""


def make_project(root: Path, level="read", extra_safety="", extra="", watch=WATCH) -> Path:
    (root / ".kdm").mkdir(parents=True, exist_ok=True)
    (root / "MDK-ARM" / "Objects").mkdir(parents=True, exist_ok=True)
    (root / ".kdm" / "profile.toml").write_text(profile_text(level, extra_safety, extra),
                                                encoding="utf-8")
    (root / ".kdm" / "watch.toml").write_text(watch, encoding="utf-8")
    (root / "MDK-ARM" / "demo.uvprojx").write_text(UVPROJX, encoding="utf-8")
    shutil.copy(AXF, root / "MDK-ARM" / "Objects" / "fault_lab.axf")
    return root


def _word(address: int, value: int = 0) -> dict:
    return {"addr": hex(address), "u32": value}


def target_spec(root: Path | None = None) -> dict:
    """STM32F103 giả đang chạy đúng firmware fault_lab."""
    elf = load_elf(AXF)
    memory = [{"addr": hex(a), "hex": d.hex()} for a, d in elf.load_segments]
    memory += [
        {"addr": "0x20000000", "zero": 0x1000},
        {"addr": "0xE000ED00", "zero": 0x40},
        {"addr": "0xE000E010", "zero": 0x10},
        {"addr": "0xE0042004", "u32": 0},
        {"addr": "0xE0001000", "u32": 0x40000000},
        {"addr": "0xE0002000", "u32": 0x00000060},
        {"addr": "0x40021000", "zero": 0x40},
        _word(0x40021018, (1 << 14) | (1 << 2)),   # USART1, GPIOA
        _word(0x4002101C, 1),                      # TIM2
        {"addr": "0x40000000", "zero": 0x50},
        {"addr": "0x40000400", "zero": 0x50},
        {"addr": "0x40013800", "zero": 0x10},
        _word(0x40013800, 0xC0),
        _word(0x40013804, 0x5A),
        {"addr": "0x40005000", "zero": 0x0C},
    ]
    spec = {
        "version": {"uvision": "5.31-fake", "uvsock": "2.x-fake"},
        "state": "running",
        "memory": memory,
        "types": {
            "motor_t": {"size": 8, "fields": {"duty": [0, "uint16_t"], "rpm": [2, "uint16_t"],
                                              "state": [4, "uint8_t"], "err": [6, "int16_t"]}},
            "USART_TypeDef": {"size": 16, "fields": {
                "SR": [0, "uint32_t"], "DR": [4, "uint32_t"], "BRR": [8, "uint32_t"],
                "CR1": [12, "uint32_t"]}},
            "UART_HandleTypeDef": {"size": 8, "fields": {
                "Instance": [0, "USART_TypeDef *"], "count": [4, "uint32_t"]}},
        },
        "symbols": {
            "g_loop_cnt": {"addr": "0x20000004", "type": "uint32_t", "value": 5},
            "rx_head": {"addr": "0x20000024", "type": "uint16_t", "value": 10},
            "rx_tail": {"addr": "0x20000026", "type": "uint16_t", "value": 8},
            "rx_overflow_cnt": {"addr": "0x20000028", "type": "uint32_t", "value": 0},
            "uwTick": {"addr": "0x20000044", "type": "uint32_t", "value": 1000},
            "g_motor": {"addr": "0x20000100", "type": "motor_t",
                        "value": {"duty": 500, "rpm": 1200, "state": 2, "err": -3}},
            "huart1": {"addr": "0x20000120", "type": "UART_HandleTypeDef",
                       "value": {"Instance": "0x40013800", "count": 4}},
            "g_ptr": {"addr": "0x20000130", "type": "uint32_t *", "value": "0x20000004"},
            "g_buf": {"addr": "0x20000800", "type": "uint8_t[1024]"},
            "g_float": {"addr": "0x20000140", "type": "float", "value": 1.5},
            "opt_var": {"type": "int", "optimized_out": True},
        },
        "functions": {
            "fault_lab_run": {"addr": "0x080001C2", "size": 140, "file": "fault_lab.c",
                              "line": 150},
        },
        "lines": {"0x080001C2": ["fault_lab_run", "fault_lab.c", 150]},
    }
    if root is not None:
        spec["project"] = {"uvprojx": str(root / "MDK-ARM" / "demo.uvprojx"), "target": "Debug",
                           "axf": str(root / "MDK-ARM" / "Objects" / "fault_lab.axf")}
    return spec


class FakeClock:
    def __init__(self):
        self.now = 100.0
        self.on_sleep = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds
        for hook in self.on_sleep:
            hook(seconds)


class Rig:
    """Service + backend giả + đồng hồ giả trên một dự án tạm."""

    def __init__(self, root: Path, level="read", extra_safety="", extra="", spec=None,
                 watch=WATCH):
        self.root = make_project(root, level, extra_safety, extra, watch)
        self.clock = FakeClock()
        self.backend = FakeBackend(copy.deepcopy(spec or target_spec(self.root)), self.clock)
        self.service = KdmService(cwd=self.root, env={}, clock=self.clock,
                                  sleep=self.clock.sleep,
                                  backend_factory=lambda project: self.backend)

    def call(self, tool: str, /, **arguments) -> dict:
        result = self.service.call(tool, arguments)
        json.dumps(result)  # mọi kết quả phải là JSON
        return result


@pytest.fixture
def rig_factory(tmp_path):
    created = []

    def build(**options) -> Rig:
        rig = Rig(tmp_path / f"proj{len(created)}", **options)
        created.append(rig)
        return rig

    yield build
    for rig in created:
        rig.service.close()


@pytest.fixture
def rig(rig_factory) -> Rig:
    return rig_factory()


def error_code(result: dict) -> str | None:
    return result.get("error", {}).get("code")


def warning_codes(result: dict) -> set[str]:
    return {w["code"] for w in result.get("warnings", [])}
