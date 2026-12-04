import json
import shutil
from datetime import datetime, timedelta

import pytest

from kdm import cli
from kdm.core import baseline
from kdm.errors import KdmError
from kdm.project import ProjectContext
from kdm.store import journal
from kdm.store.session_log import SessionLog, read_log

from conftest import AXF, UVPROJX, make_project


class Clock:
    def __init__(self):
        self.now = datetime(2026, 12, 1, 15, 30)

    def __call__(self):
        self.now += timedelta(minutes=1)
        return self.now


def test_log_lines_and_rotation(tmp_path):
    log = SessionLog(tmp_path, max_mb=0.001, keep=3, clock=Clock())
    keep_me = tmp_path / "ghi_chu.jsonl"            # không phải file của server
    keep_me.write_text("{}\n", encoding="utf-8")
    for index in range(40):
        log.write("tool_call", tool=f"t{index % 2}", payload="x" * 200)
    files = sorted(p.name for p in tmp_path.glob("2026*.jsonl"))
    assert len(files) == 3 and keep_me.exists()
    lines = (tmp_path / files[-1]).read_text(encoding="utf-8").splitlines()
    assert all(json.loads(line)["session"] == log.session for line in lines)
    result = read_log(tmp_path, tool="t1", limit=2)
    assert result["returned"] == 2 and result["events"][-1]["seq"] == 40


def test_read_log_filters(tmp_path):
    clock = Clock()
    log = SessionLog(tmp_path, clock=clock)
    log.write("session_start")
    log.write("tool_call", tool="a")
    cut = clock.now + timedelta(seconds=30)
    log.write("tool_call", tool="b")
    assert [e["tool"] for e in read_log(tmp_path, since=cut.isoformat())["events"]] == ["b"]
    assert read_log(tmp_path, event="session_start")["matched"] == 1
    assert read_log(tmp_path, session="khong")["matched"] == 0
    assert read_log(tmp_path, session=log.path.name)["matched"] == 3
    assert read_log(tmp_path / "chua_co")["events"] == []
    with pytest.raises(KdmError):
        read_log(tmp_path, since="hom qua")
    log.path.write_text(log.path.read_text(encoding="utf-8") + "dòng hỏng\n", encoding="utf-8")
    assert read_log(tmp_path)["matched"] == 3


def test_journal_keeps_existing(tmp_path):
    path = tmp_path / "journal.md"
    path.write_text("# Nhật ký\n\nghi chú tay", encoding="utf-8")
    for title in ("một", "hai"):
        journal.append(path, title, "t", "e", "r", "f\nxuống dòng")
    text = path.read_text(encoding="utf-8")
    assert text.startswith("# Nhật ký\n\nghi chú tay\n")
    result = journal.read(path, limit=1)
    assert result["total"] == 2 and "hai" in result["entries"][0]
    assert "f xuống dòng" in result["entries"][0]


@pytest.mark.parametrize("name", ["", "..", "../a", "a/b", ".an", "a" * 65])
def test_baseline_names(tmp_path, name):
    with pytest.raises(KdmError):
        baseline.save(tmp_path, name, {}, None)


def test_baseline_diff_nested():
    record = {"values": {"s": {"a": 1, "b": [1, 2]}, "t": "x"}}
    out = baseline.diff(record, {"s": {"a": 1, "b": [1, 3]}, "t": None})
    assert [d["expr"] for d in out] == ["s.b[1]", "t"]


# ------------------------------------------------------------ CLI

def cube_layout(root):
    (root / "MDK-ARM" / "Objects").mkdir(parents=True)
    (root / "MDK-ARM" / "demo.uvprojx").write_text(UVPROJX, encoding="utf-8")
    shutil.copy(AXF, root / "MDK-ARM" / "Objects" / "fault_lab.axf")
    return root


def test_init_creates_valid_project(tmp_path, capsys):
    root = cube_layout(tmp_path / "dự án 1")
    assert cli.main(["init", str(root)]) == 0
    context = ProjectContext(root)
    assert context.device == "STM32F103C8"
    assert context.profile.project.uvprojx == "MDK-ARM/demo.uvprojx"
    groups = {g.name: g.exprs for g in context.watch.group}
    assert "uwTick" in groups["core"] and "g_loop_cnt" in groups["fault_lab"]
    assert (root / ".kdm" / "journal.md").is_file() and (root / "CLAUDE.md").is_file()
    assert ".kdm/logs/" in (root / ".gitignore").read_text(encoding="utf-8")
    assert "FREEZE" in capsys.readouterr().out


def test_init_never_overwrites(tmp_path):
    root = cube_layout(tmp_path)
    (root / "CLAUDE.md").write_text("của tôi", encoding="utf-8")
    (root / ".gitignore").write_text("build/", encoding="utf-8")
    assert cli.main(["init", str(root)]) == 0
    profile = root / ".kdm" / "profile.toml"
    profile.write_text(profile.read_text(encoding="utf-8") + "# sửa tay\n", encoding="utf-8")
    assert cli.main(["init", str(root)]) == 0
    assert "# sửa tay" in profile.read_text(encoding="utf-8")
    assert (root / "CLAUDE.md").read_text(encoding="utf-8") == "của tôi"
    ignore = (root / ".gitignore").read_text(encoding="utf-8")
    assert ignore.startswith("build/\n") and ignore.count(".kdm/logs/") == 1


def test_init_without_axf_uses_template(tmp_path):
    root = cube_layout(tmp_path)
    (root / "MDK-ARM" / "Objects" / "fault_lab.axf").unlink()
    assert cli.main(["init", str(root)]) == 0
    assert ProjectContext(root).watch.rule[0].id == "systick-alive"


def test_init_scan_needs_confirmation(tmp_path, monkeypatch):
    one, two = cube_layout(tmp_path / "one"), cube_layout(tmp_path / "two")
    monkeypatch.setattr("builtins.input", lambda prompt: "n")
    assert cli.main(["init", "--scan", str(tmp_path)]) == 1
    assert not (one / ".kdm").exists()
    assert cli.main(["init", "--scan", str(tmp_path), "--yes"]) == 0
    assert (one / ".kdm" / "profile.toml").is_file()
    assert (two / ".kdm" / "profile.toml").is_file()


def test_doctor_without_keil(tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("KDM_UVSC_HEADERS", raising=False)
    monkeypatch.setattr(cli.locate, "find_keil_dir", lambda configured="auto": None)
    root = make_project(tmp_path)
    assert cli.main(["doctor", "--project", str(root)]) == 1
    out = capsys.readouterr().out
    assert "Không tìm thấy Keil" in out and "profile hợp lệ" in out and "SVD" in out
    assert "Phase 1" not in out and "Thiếu header" not in out      # header không bắt buộc nữa


def fake_keil(tmp_path, socket_port=None):
    keil = tmp_path / "keil"
    (keil / "UV4").mkdir(parents=True)
    (keil / "UV4" / "UV4.exe").write_bytes(b"")
    (keil / "UV4" / cli.locate.dll_name()).write_bytes(b"")
    (keil / "TOOLS.INI").write_text(
        "[UV2]\n" + (f"SocketPort={socket_port}\n" if socket_port else ""))
    return keil


def test_doctor_flags_uvsock_disabled(tmp_path, capsys, monkeypatch):
    keil = fake_keil(tmp_path)
    monkeypatch.setattr(cli.locate, "find_keil_dir", lambda configured="auto": keil)
    root = make_project(tmp_path / "p")
    assert cli.main(["doctor", "--project", str(root)]) == 1
    out = capsys.readouterr().out
    assert "[FAIL] UVSOCK chưa bật" in out and "SocketPort" in out


def test_doctor_connects_to_running_uvision(tmp_path, capsys, monkeypatch):
    from pathlib import Path
    from fake_uvsc import World
    from kdm.backends import uvsc
    keil = fake_keil(tmp_path, socket_port=4823)
    world = World()
    world.registers["PC"] = 0x08000100
    monkeypatch.setattr(cli.locate, "find_keil_dir", lambda configured="auto": keil)
    monkeypatch.setattr(cli.locate, "running_uvision", lambda: [Path("UV4.exe")])
    monkeypatch.setattr(uvsc, "create_backend", lambda section=None, **kw: uvsc.UvscBackend(
        keil_dir=str(keil), uvsc_factory=world.factory))
    root = make_project(tmp_path / "p")
    cli.main(["doctor", "--project", str(root)])
    out = capsys.readouterr().out
    assert "UVSOCK bật ở cổng 4823" in out
    assert "[OK  ] Nối được uVision: UVSC 2.29, UVSOCK 2.29, cổng 4823" in out
    assert "Trạng thái target: halted, PC=0x08000100" in out
    assert ("open", 4823) in world.calls and world.count("close") == 1
    world.always["open"] = 1                                       # uVision từ chối kết nối
    cli.main(["doctor", "--project", str(root)])
    assert "[FAIL] Không nối được uVision" in capsys.readouterr().out


def test_tail_log(tmp_path, capsys):
    root = make_project(tmp_path)
    SessionLog(root / ".kdm" / "logs" / "sessions").write("session_start")
    assert cli.main(["tail-log", "--project", str(root)]) == 0
    assert "session_start" in capsys.readouterr().out
