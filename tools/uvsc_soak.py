"""Thử độ bền backend UVSC trên uVision thật (chỉ đọc): đọc một biểu thức nhiều lần, rồi nối/ngắt
nhiều lần. Dùng cho "Xong khi" của Phase 1.

    .venv\\Scripts\\python.exe tools\\uvsc_soak.py --expr uwTick --count 1000 --cycles 5

Chạy hai lần: một lần lúc chip đang chạy, một lần lúc chip dừng. Không ghi gì vào chip.
Tắt debug session giữa chừng cũng được: script báo NOT_DEBUGGING rồi tự đọc tiếp khi bạn vào lại.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from kdm import safe_expr  # noqa: E402
from kdm.backends.uvsc import UvscBackend  # noqa: E402
from kdm.errors import KdmError  # noqa: E402


def read_many(backend: UvscBackend, expr: str, count: int) -> int:
    node = safe_expr.parse(expr)
    errors, values = 0, []
    started = time.perf_counter()
    for index in range(count):
        try:
            values.append(backend.eval_expression(node).value)
        except KdmError as exc:
            errors += 1
            if errors <= 5:
                print(f"  lần {index}: {exc.code.value}: {exc.message}")
    elapsed = time.perf_counter() - started
    if values:
        rising = all(a <= b for a, b in zip(values, values[1:]))
        print(f"{count} lần đọc '{expr}': {elapsed:.1f}s ({elapsed * 1000 / count:.1f} ms/lần), "
              f"lỗi={errors}, đầu={values[0]!r}, cuối={values[-1]!r}, không giảm={rising}, "
              f"nối lại={backend.client.reconnects if backend.client else '?'}")
    else:
        print(f"{count} lần đọc '{expr}': toàn lỗi ({errors})")
    return errors


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")      # console cp1252 không in được tiếng Việt
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--expr", default="uwTick", help="biểu thức đọc (mặc định uwTick)")
    parser.add_argument("--count", type=int, default=1000)
    parser.add_argument("--cycles", type=int, default=5, help="số lần nối/ngắt liên tiếp")
    args = parser.parse_args()

    backend = UvscBackend()
    try:
        backend.connect()
    except KdmError as exc:
        print(f"Không nối được: {exc.message} ({exc.hint})")
        return 1
    print("trạng thái:", backend.status().state.value)
    failures = read_many(backend, args.expr, args.count)
    backend.disconnect()

    for cycle in range(1, args.cycles + 1):
        fresh = UvscBackend()
        try:
            fresh.connect()
            state = fresh.status().state.value
            value = fresh.eval_expression(safe_expr.parse(args.expr)).value if state != "not_debugging" else None
            print(f"chu kỳ {cycle}: {state}, {args.expr}={value!r}")
        except KdmError as exc:
            failures += 1
            print(f"chu kỳ {cycle}: {exc.code.value}: {exc.message}")
        finally:
            fresh.disconnect()
        time.sleep(0.5)
    print("XONG, không lỗi." if not failures else f"XONG, {failures} lỗi.")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
