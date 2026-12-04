"""So Flash trên chip với .axf (plan mục 5.5).

Đọc bảng vector (512 byte đầu) cùng 8 khối 256 byte chọn cố định theo hash axf,
so CRC32 với nội dung file. Tổng khoảng 2.5 KB.
"""

from __future__ import annotations

import random
import zlib
from typing import Callable

from ..errors import KdmError
from .elf import ElfImage

VECTOR_BYTES = 512
BLOCK_COUNT = 8
BLOCK_BYTES = 256

ReadMemory = Callable[[int, int], bytes]


def plan_blocks(image: ElfImage, flash_ranges=None) -> list[tuple[int, bytes]]:
    """Danh sách (địa chỉ, byte mong đợi) cần so."""
    segments = image.flash_segments(flash_ranges)
    if not segments:
        return []
    first_addr, first_data = segments[0]
    blocks = [(first_addr, first_data[:VECTOR_BYTES])]
    candidates = [(addr + off, data[off:off + BLOCK_BYTES])
                  for addr, data in segments
                  for off in range(0, len(data), BLOCK_BYTES)]
    candidates = [c for c in candidates
                  if not (first_addr <= c[0] < first_addr + len(blocks[0][1]))]
    rng = random.Random(int(image.sha256[:16], 16))
    chosen = rng.sample(candidates, min(BLOCK_COUNT, len(candidates)))
    return blocks + sorted(chosen)


def check(read_memory: ReadMemory, image: ElfImage, flash_ranges=None) -> dict:
    """Trả {"match": True|False|None, ...}. None = không kiểm được."""
    blocks = plan_blocks(image, flash_ranges)
    if not blocks:
        return {"match": None, "reason": "axf không có vùng nạp trong Flash", "checked_bytes": 0}
    mismatches = []
    checked = 0
    for address, expected in blocks:
        try:
            actual = read_memory(address, len(expected))
        except KdmError as exc:
            return {"match": None, "reason": f"không đọc được Flash: {exc.message}",
                    "checked_bytes": checked}
        checked += len(expected)
        if len(actual) != len(expected) or zlib.crc32(actual) != zlib.crc32(expected):
            mismatches.append(f"0x{address:08X}")
    result = {"match": not mismatches, "checked_bytes": checked,
              "axf_sha256": image.sha256}
    if mismatches:
        result["mismatch_at"] = mismatches
    return result
