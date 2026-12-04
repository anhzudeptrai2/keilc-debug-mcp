import pytest

from kdm.errors import ErrorCode, KdmError
from kdm.project import (PROFILE_PATH, Profile, ProjectContext, find_project_dir, load_toml,
                         load_watch)
from kdm.uvprojx import find_svd, parse_cpu, parse_uvprojx, pick_target

from conftest import UVPROJX, make_project, profile_text


def write(path, text):
    path.write_text(text, encoding="utf-8")
    return path


def config_error(function, *args) -> str:
    with pytest.raises(KdmError) as info:
        function(*args)
    assert info.value.code == ErrorCode.CONFIG_ERROR
    return info.value.message


@pytest.mark.parametrize("text,line,fragment", [
    ('schema_version = 2\n[safety]\nlevel = "root"\n', 3, "safety.level"),
    ('schema_version = 2\n\n[safety]\nlevle = "read"\n', 4, "levle"),
    ('schema_version = 1\n', 1, "schema_version"),
    ('schema_version = 2\n[sampling]\nmax_rate_hz = 20\nmax_duration_s = -1\n', 4,
     "max_duration_s"),
    ('schema_version = 2\n[safety]\nwrite_regions = ["sai"]\n', 3, "safety.write_regions"),
    ('schema_version = 2\n[khong]\na = 1\n', 2, "khong"),
])
def test_profile_errors_point_to_line(tmp_path, text, line, fragment):
    message = config_error(load_toml, write(tmp_path / "profile.toml", text), Profile)
    assert f"profile.toml:{line}:" in message and fragment in message


def test_toml_syntax_error(tmp_path):
    message = config_error(load_toml, write(tmp_path / "p.toml", "schema_version = \n"), Profile)
    assert "line 1" in message


def test_bom_and_defaults(tmp_path):
    path = tmp_path / "p.toml"
    path.write_text("schema_version = 2\n", encoding="utf-8-sig")
    profile, _ = load_toml(path, Profile)
    assert profile.safety.level == "read" and profile.safety.allow_build is False
    assert profile.sampling.max_rate_hz == 20 and profile.output.max_bytes == 8192


@pytest.mark.parametrize("text,line,fragment", [
    ('[[rule]]\nid = "a"\nexpr = "x"\nkind = "range"\nmin = 1\n', 1, "max"),
    ('[[rule]]\nid = "a"\nexpr = "x"\nkind = "equals"\nvalue = 1\n\n'
     '[[rule]]\nid = "b"\nexpr = "x = 1"\nkind = "expr"\n', 9, "gán"),
    ('[[group]]\nname = "g"\nexprs = ["f()"]\n', 3, "gọi hàm"),
    ('[[rule]]\nid = "a"\nexpr = "x"\nkind = "equals"\nvalue = 1\n'
     '[[rule]]\nid = "a"\nexpr = "y"\nkind = "equals"\nvalue = 1\n', 8, "trùng"),
])
def test_watch_errors(tmp_path, text, line, fragment):
    message = config_error(load_watch, write(tmp_path / "watch.toml", text))
    assert f"watch.toml:{line}:" in message and fragment in message


def test_missing_watch_is_empty(tmp_path):
    watch = load_watch(tmp_path / "watch.toml")
    assert watch.group == [] and watch.rule == []


def test_find_project_order(tmp_path):
    a = make_project(tmp_path / "a")
    b = make_project(tmp_path / "b")
    deep = b / "MDK-ARM" / "Objects"
    assert find_project_dir(None, {}, deep) == b.resolve()
    assert find_project_dir(None, {"KDM_PROJECT": str(a)}, deep) == a.resolve()
    assert find_project_dir(str(b), {"KDM_PROJECT": str(a)}, deep) == b.resolve()
    config_error(find_project_dir, str(tmp_path), {}, deep)
    config_error(find_project_dir, None, {}, tmp_path)


def test_find_project_hint_lists_child_projects(tmp_path):
    child = make_project(tmp_path / "Test")
    nested = make_project(tmp_path / "group" / "Other")
    with pytest.raises(KdmError) as info:
        find_project_dir(None, {}, tmp_path)
    hint = info.value.hint
    assert str(child.resolve()) in hint
    assert str(nested.resolve()) in hint and "project_dir" in hint
    empty = tmp_path / "trong"
    empty.mkdir()
    with pytest.raises(KdmError) as info:
        find_project_dir(None, {}, empty)
    assert "thư mục con" not in info.value.hint and "init" in info.value.hint


def test_context(tmp_path):
    root = make_project(tmp_path)
    context = ProjectContext(root)
    assert context.device == "STM32F103C8" and context.core == "m3"
    assert context.flash_ranges == [(0x08000000, 0x0800FFFF)]
    assert context.chip().name == "stm32f1"
    assert context.axf_path().name == "fault_lab.axf"
    assert context.elf().find("g_loop_cnt")
    assert context.svd().name == "KDMTEST"
    assert context.reload() is False
    write(root / PROFILE_PATH, profile_text("control"))
    assert context.reload() is True and context.safety.level == "control"


@pytest.mark.parametrize("encoding", ["utf-8", "cp1258", "cp1252"])
def test_source_context_encodings(tmp_path, encoding):
    root = make_project(tmp_path)
    context = ProjectContext(root)
    (root / "Src").mkdir()
    accent = "café" if encoding != "utf-8" else "tiếng Việt"
    lines = [f"int a{i};" for i in range(1, 21)]
    lines[9] = f"// {accent}"
    (root / "Src" / "main.c").write_bytes("\n".join(lines).encode(encoding))
    snippet = context.source_context("../Src/main.c", 10)
    assert len(snippet) == 11 and snippet[5].startswith(">   10 |") and accent in snippet[5]
    assert context.source_context("..\\Src\\main.c", 1)[0].startswith(">    1 |")
    assert context.source_context("../Src/khong.c", 1) is None


def test_source_context_only_source_files(tmp_path):
    root = make_project(tmp_path)
    context = ProjectContext(root)
    assert context.source_context(str(root / ".kdm" / "profile.toml"), 1) is None


# ------------------------------------------------------------ uvprojx

def test_parse_cpu_formats():
    core, flash, ram = parse_cpu('IRAM(0x20000000,0x5000) IRAM2(0x2001C000-0x2001FFFF) '
                                 'IROM(0x8000000,0x10000) CPUTYPE("Cortex-M4") FPU2')
    assert core == "m4"
    assert flash == [(0x08000000, 0x0800FFFF)]
    assert ram == [(0x20000000, 0x20004FFF), (0x2001C000, 0x2001FFFF)]


def test_targets(tmp_path):
    two = UVPROJX.replace("</Target></Targets>", """</Target><Target>
      <TargetName>Release</TargetName><uAC6>1</uAC6><TargetOption><TargetCommonOption>
      <Device>STM32F407VETx</Device></TargetCommonOption></TargetOption></Target></Targets>""")
    path = write(tmp_path / "x.uvprojx", two)
    targets = parse_uvprojx(path)
    assert [t.name for t in targets] == ["Debug", "Release"]
    assert targets[0].optimization == {"compiler": "ARMCC5", "raw": "1", "level": "-O0"}
    assert targets[0].axf == tmp_path / "Objects" / "fault_lab.axf"
    assert targets[1].compiler == "ARMCLANG6" and targets[1].optimization["raw"] is None
    assert pick_target(targets, "Release").device == "STM32F407VETx"
    assert pick_target(targets, "").name == "Debug"
    config_error(pick_target, targets, "Khong")
    config_error(parse_uvprojx, write(tmp_path / "bad.uvprojx", "<Project>"))


def svd_file(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    return write(path, "<device/>")


def test_find_svd(tmp_path):
    target = parse_uvprojx(write(tmp_path / "x.uvprojx", UVPROJX))[0]
    project, packs = tmp_path / "proj", tmp_path / "packs"
    project.mkdir()
    assert find_svd(target, project, [packs]) is None
    base = packs / "Keil" / "STM32F1xx_DFP" / "2.4.1" / "SVD"
    svd_file(base / "STM32F101xx.svd")
    wanted = svd_file(base / "STM32F103xx.svd")
    assert find_svd(target, project, [packs]) == wanted
    local = svd_file(project / "STM32F103.svd")
    assert find_svd(target, project, [packs]) == local
    target.sfd_file = "$$Device:STM32F103C8$SVD\\STM32F103xx.svd"
    target.pack_id = "Keil.STM32F1xx_DFP.2.4.1"
    assert find_svd(target, project, [packs]) == wanted
