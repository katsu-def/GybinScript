"""Bitwise helpers for the GBN `bits` library.

GybinScript has no bitwise operators (&, |, ^, <<, >>, ~), so `bits.gbn` exposes them
as functions. Same pattern as `.sys.py` / `.net.py`: GBN scripts never import this
file directly, they go through `bits.gbn` (`@use bits`).

Everything works on non-negative integers of an explicit bit WIDTH (default 16), the
way a register would: results are always masked to that width, so `bnot(0, 16)` is
65535, not -1. Use to_signed()/to_unsigned() to move between the two views.
"""


def _mask(width: int) -> int:
    if width < 1 or width > 64:
        raise ValueError(f"bit width must be between 1 and 64, got {width}")
    return (1 << width) - 1


def band(a: int, b: int) -> int:
    return int(a) & int(b)


def bor(a: int, b: int) -> int:
    return int(a) | int(b)


def bxor(a: int, b: int) -> int:
    return int(a) ^ int(b)


def bnot(value: int, width: int) -> int:
    return (~int(value)) & _mask(width)


def shl(value: int, amount: int, width: int) -> int:
    if amount < 0:
        raise ValueError("shift amount cannot be negative")
    return (int(value) << int(amount)) & _mask(width)


def shr(value: int, amount: int) -> int:
    if amount < 0:
        raise ValueError("shift amount cannot be negative")
    return int(value) >> int(amount)


def rotl(value: int, amount: int, width: int) -> int:
    mask = _mask(width)
    amount = int(amount) % width
    value = int(value) & mask
    return ((value << amount) | (value >> (width - amount))) & mask


def rotr(value: int, amount: int, width: int) -> int:
    mask = _mask(width)
    amount = int(amount) % width
    value = int(value) & mask
    return ((value >> amount) | (value << (width - amount))) & mask


def bit_get(value: int, index: int) -> int:
    return (int(value) >> int(index)) & 1


def bit_set(value: int, index: int) -> int:
    return int(value) | (1 << int(index))


def bit_clear(value: int, index: int) -> int:
    return int(value) & ~(1 << int(index))


def popcount(value: int) -> int:
    return bin(int(value) & 0xFFFFFFFFFFFFFFFF).count("1")


def to_signed(value: int, width: int) -> int:
    mask = _mask(width)
    value = int(value) & mask
    return value - (1 << width) if value >> (width - 1) else value


def to_unsigned(value: int, width: int) -> int:
    return int(value) & _mask(width)


def to_hex(value: int, digits: int) -> str:
    return format(int(value) & 0xFFFFFFFFFFFFFFFF, "0{}X".format(max(int(digits), 1)))


def to_bin(value: int, digits: int) -> str:
    return format(int(value) & 0xFFFFFFFFFFFFFFFF, "0{}b".format(max(int(digits), 1)))


def from_hex(text: str) -> int:
    return int(str(text).strip().lower().replace("0x", "", 1), 16)


def from_bin(text: str) -> int:
    return int(str(text).strip().lower().replace("0b", "", 1), 2)
