import pytest

from kdm import budget
from kdm.core import build_output, ctype


def test_long_array_summarised():
    value, truncated = budget.summarize(list(range(100)), max_elems=32, max_depth=3)
    assert truncated
    assert value["length"] == 100 and value["min"] == 0 and value["max"] == 99
    assert value["nonzero"] == 99
    assert value["first"] == list(range(8)) and value["last"] == list(range(92, 100))


def test_short_array_untouched():
    value, truncated = budget.summarize([1, 2, 3], 32, 3)
    assert value == [1, 2, 3] and not truncated


def test_depth_limit():
    value, truncated = budget.summarize({"a": {"b": {"c": 1}}}, 32, 2)
    assert truncated and "max_depth" in value["a"]["b"]


def test_fit_keeps_protected_keys_and_limit():
    result = {"data": ["x" * 100 for _ in range(500)], "report_path": "p" * 50,
              "warnings": [{"code": "NON_ATOMIC", "message": "m"}]}
    fitted, truncated = budget.fit(result, 2048)
    assert truncated and budget.size_of(fitted) <= 2048
    assert fitted["report_path"] == "p" * 50 and fitted["warnings"] == result["warnings"]


def test_fit_many_keys():
    result = {f"k{i}": "y" * 300 for i in range(100)}
    fitted, truncated = budget.fit(result, 1024)
    assert truncated and budget.size_of(fitted) <= 1024


def test_fit_noop():
    result = {"a": 1}
    assert budget.fit(result, 1024) == (result, False)


@pytest.mark.parametrize("name,kind,size", [
    ("uint16_t", "uint", 2), ("int", "int", 4), ("unsigned char", "uint", 1),
    ("char", "uint", 1), ("volatile uint32_t", "uint", 4), ("float", "float", 4),
    ("uint8_t *", "ptr", 4), ("int64_t", "int", 8)])
def test_scalar_types(name, kind, size):
    assert ctype.scalar(name) == ctype.Scalar(kind, size)


def test_unknown_types():
    assert ctype.scalar("motor_t") is None
    assert ctype.scalar("uint8_t[4]") is None
    assert ctype.scalar(None) is None


def test_encode_decode_range():
    info = ctype.Scalar("int", 2)
    assert ctype.decode(ctype.encode(-5, info), info) == -5
    with pytest.raises(ValueError):
        ctype.encode(40000, info)
    with pytest.raises(ValueError):
        ctype.encode(1.5, info)
    with pytest.raises(ValueError):
        ctype.encode(2, ctype.Scalar("bool", 1))


def test_build_output_formats():
    text = "\n".join([
        r'..\Core\Src\main.c(90): error:  #20: identifier "x" is undefined',
        r"..\Core\Src\spi.c(12): warning:  #177-D: variable was declared but never referenced",
        "../Core/Src/gpio.c:7:3: error: use of undeclared identifier 'y'",
        r".\Obj\a.axf: Error: L6218E: Undefined symbol foo (referred from main.o).",
        r'".\Obj\a.axf" - 3 Error(s), 1 Warning(s).',
    ])
    parsed = build_output.parse(text)
    assert parsed["error_count"] == 3 and parsed["warning_count"] == 1
    assert parsed["errors"][0] == {"file": r"..\Core\Src\main.c", "line": 90,
                                   "msg": '#20: identifier "x" is undefined'}
    assert parsed["errors"][1]["line"] == 7
    assert parsed["errors"][2]["msg"].startswith("L6218E")
    assert parsed["warnings"][0]["line"] == 12
