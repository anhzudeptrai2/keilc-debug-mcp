"""ELF và firmware_match trên .axf thật (build từ fault lab bằng ARMCC 5)."""

from kdm.backends.fake import FakeBackend
from kdm.core import firmware_match
from kdm.core.elf import load_elf

from conftest import AXF, HEX

FLASH = [(0x08000000, 0x0800FFFF)]


def read_hex(path):
    memory, base = {}, 0
    for line in path.read_text().split():
        data = bytes.fromhex(line[1:])
        count, address, kind = data[0], int.from_bytes(data[1:3], "big"), data[3]
        if kind == 0:
            for index, byte in enumerate(data[4:4 + count]):
                memory[base + address + index] = byte
        elif kind == 4:
            base = int.from_bytes(data[4:6], "big") << 16
    return memory


def flash_backend():
    backend = FakeBackend({})
    for address, data in load_elf(AXF).load_segments:
        backend.poke(address, data)
    return backend


def test_load_segments_equal_hex_file():
    """Byte KDM mong đợi trên Flash phải đúng bằng file hex nạp xuống chip."""
    expected = read_hex(HEX)
    actual = {address + i: b for address, data in load_elf(AXF).load_segments
              for i, b in enumerate(data)}
    assert actual == expected


def test_symbols():
    elf = load_elf(AXF)
    run = elf.find("fault_lab_run")
    assert run.kind == "func" and run.address % 2 == 0
    assert elf.symbol_at(run.address + 4).name == "fault_lab_run"
    assert elf.find("g_canary").size == 20
    assert not elf.find("recurse").is_global
    assert elf.find("recurse").source_file.endswith("fault_lab.c")
    assert "rx_head" in {s.name for s in elf.search("rx_", "var")}
    assert elf.search("fault_lab_*", "func")
    assert elf.find("khong_co") is None


def test_stack_bounds():
    low, high = load_elf(AXF).stack_bounds()
    assert high - low == 0x400 and low >= 0x20000000


def test_globals_by_file():
    by_file = load_elf(AXF).global_variables_by_file()
    assert "g_loop_cnt" in by_file["fault_lab.c"]
    assert "uwTick" in by_file["main_standalone.c"]


def test_match():
    result = firmware_match.check(flash_backend().read_memory, load_elf(AXF), FLASH)
    assert result["match"] is True
    assert 512 <= result["checked_bytes"] <= 512 + 8 * 256


def test_blocks_are_deterministic():
    elf = load_elf(AXF)
    assert firmware_match.plan_blocks(elf, FLASH) == firmware_match.plan_blocks(elf, FLASH)


def test_mismatch_in_vector_table():
    backend = flash_backend()
    backend.poke(0x08000004, b"\x00\x00\x00\x00")
    result = firmware_match.check(backend.read_memory, load_elf(AXF), FLASH)
    assert result["match"] is False and result["mismatch_at"] == ["0x08000000"]


def test_mismatch_in_sampled_block():
    elf = load_elf(AXF)
    address, data = firmware_match.plan_blocks(elf, FLASH)[-1]
    backend = flash_backend()
    backend.poke(address, bytes([data[0] ^ 0xFF]))
    assert firmware_match.check(backend.read_memory, elf, FLASH)["match"] is False


def test_unreadable_flash_is_unknown():
    result = firmware_match.check(FakeBackend({}).read_memory, load_elf(AXF), FLASH)
    assert result["match"] is None
