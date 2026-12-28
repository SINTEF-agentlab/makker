"""Numbers as a person writes them, for what is shown to one."""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Sequence

MINUS, THIN_SPACE = "\N{MINUS SIGN}", "\N{NARROW NO-BREAK SPACE}"

_RAISED = str.maketrans("-0123456789", "⁻⁰¹²³⁴⁵⁶⁷⁸⁹")
# A number by itself, so not a part of a file's name.
_POWER = re.compile(r"(?<![\w.])(\d+(?:\.\d+)?)e([+-]?\d+)(?!\w|\.\w)", re.IGNORECASE)


def powers(text: str) -> str:
    """``text`` with its powers of ten written out: 5.6e-06 is 5.6·10⁻⁶."""
    return _POWER.sub(lambda m: f"{m[1]}·10{str(int(m[2])).translate(_RAISED)}", text)


def column(values: Sequence[float | None]) -> list[str]:
    """The numbers of a column, written alike so that they can be compared: with the same
    decimals, all whole or all as powers of ten, and with a digit or two more where
    different ones would look the same. Numbers too far apart for that are written each for
    itself."""

    def all_as(write: Callable[[float], str]) -> list[str]:
        return ["" if value is None else write(value).replace("-", MINUS) for value in values]

    each = all_as(_short)
    sizes = [abs(value) for value in values if value]
    if not sizes:
        return each
    low, high = min(sizes), max(sizes)
    ways = [each]
    if low >= 1 and 10_000 <= high < 1e9:
        ways = [all_as(_whole), each]
    elif (low < 1e-3 and high < 0.01) or low >= 1e6:
        ways = [all_as(lambda value, n=n: _power(value, n)) for n in (1, 2)]
    elif low >= 1e-3 and high < min(10_000, 30 * low):
        before = max(math.floor(math.log10(high)) + 1, 0)  # digits before the point
        after = min(max(len(text.partition(".")[2]) for text in each), max(4 - before, 0))
        ways = [
            all_as(lambda value, n=n: f"{value:.{n}f}")
            for n in range(after, after + 3)
            if n == after or before + n <= 5
        ]
    return next((way for way in ways if len(set(way)) == len(set(values))), ways[0])


def _short(value: float) -> str:
    """A number with the three digits that matter, or as a power of ten."""
    size = abs(value)
    if size and not 1e-3 <= size < 1e6:
        return _power(value, 1).replace(".0·", "·")
    if size >= 10_000:
        return _whole(value)
    # Four digits stay together: they may be a year.
    return f"{value:.0f}" if size >= 1000 else f"{value:.{3 if size < 100 else 4}g}"


def _whole(value: float) -> str:
    return f"{value:,.0f}".replace(",", THIN_SPACE)


def _power(value: float, digits: int) -> str:
    return powers(f"{value:.{digits}e}") if value else "0"
