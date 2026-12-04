import pytest

from kdm.core.svd import decode, load_svd, parse_number
from kdm.errors import KdmError

from conftest import SVD


@pytest.fixture(scope="module")
def svd():
    return load_svd(SVD)


def test_numbers():
    assert parse_number("0x10") == 16
    assert parse_number("#101") == 5
    assert parse_number("0b11") == 3
    assert parse_number("4k") == 4096
    assert parse_number("12") == 12


def test_resolve_and_addresses(svd):
    (cr1,) = svd.resolve("tim2.cr1")
    assert (cr1.address, cr1.size) == (0x40000000, 2)
    assert len(svd.resolve("TIM2")) == 8
    with pytest.raises(KdmError):
        svd.resolve("TIM9")
    with pytest.raises(KdmError):
        svd.resolve("TIM2.NOPE")


def test_derived_peripheral_and_register(svd):
    (ccr1,) = svd.resolve("TIM3.CCR1")
    assert ccr1.address == 0x40000434
    assert ccr1.full_name == "TIM3.CCR1"
    (ccr2,) = svd.resolve("TIM2.CCR2")
    assert ccr2.address == 0x40000038


def test_dim_and_cluster(svd):
    names = {r.name: r.address for r in svd.resolve("TIM2")}
    assert names["MB[0]"] == 0x40000040 and names["MB[2]"] == 0x40000048
    dma = {r.name: r.address for r in svd.resolve("DMA1")}
    assert dma == {"ISR": 0x40020000, "CH1.CCR": 0x40020008, "CH1.CNDTR": 0x4002000C,
                   "CH2.CCR": 0x4002001C, "CH2.CNDTR": 0x40020020}


def test_fields_and_enums(svd):
    (cr1,) = svd.resolve("TIM2.CR1")
    fields = {f["name"]: f for f in decode(cr1, 0b0110_0011)}
    assert fields["CEN"]["value"] == 1 and fields["CEN"]["meaning"] == "Enabled"
    assert fields["UDIS"]["meaning"] == "Enabled"        # enum derivedFrom
    assert fields["CMS"]["bits"] == "6:5"
    assert fields["CMS"]["meaning"] == "Center"          # #x1 khớp 11
    other = {f["name"]: f for f in decode(cr1, 0b0100_0000)}
    assert other["CMS"]["meaning"] == "Other"            # isDefault


def test_read_action(svd):
    assert svd.resolve("MAILBOX.RXD")[0].side_effect == "modifyExternal"
    assert "clear" in svd.resolve("MAILBOX.STAT")[0].side_effect
    assert svd.resolve("USART1.DR")[0].side_effect is None


def test_overlap(svd):
    found = {r.full_name for r in svd.registers_overlapping(0x40013802, 4)}
    assert found == {"USART1.SR", "USART1.DR"}


def test_bad_file(tmp_path):
    bad = tmp_path / "bad.svd"
    bad.write_text("<device>", encoding="utf-8")
    with pytest.raises(KdmError):
        load_svd(bad)
