"""Generate a Docmost-compatible jittered fractional position."""

from __future__ import annotations

import argparse
import secrets
from collections.abc import Sequence

CHARS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
BY_CHAR = {char: index for index, char in enumerate(CHARS)}
BASE = len(CHARS)
FIRST = CHARS[0]
FIRST_POSITIVE = "a"
FIRST_NEGATIVE = "Z"
MOST_POSITIVE = "z"
MOST_NEGATIVE = "A"
JITTER_RANGE = BASE**3 // 5
MIN_POSITION_LENGTH = 5
MAX_POSITION_LENGTH = 12


def _distance_between(a: str, b: str) -> int:
    return abs(BY_CHAR[a] - BY_CHAR[b])


def _integer_length_from_second_level(key: str, direction: str) -> int:
    if not key:
        raise ValueError("invalid integer head")
    first = key[0]
    if first > MOST_POSITIVE or first < MOST_NEGATIVE:
        raise ValueError("invalid first character in position")
    if first == MOST_POSITIVE and direction == "positive":
        return (
            _distance_between(first, MOST_NEGATIVE)
            + 1
            + _integer_length_from_second_level(key[1:], direction)
        )
    if first == MOST_NEGATIVE and direction == "negative":
        return (
            _distance_between(first, MOST_POSITIVE)
            + 1
            + _integer_length_from_second_level(key[1:], direction)
        )
    if direction == "positive":
        return _distance_between(first, MOST_NEGATIVE) + 2
    return _distance_between(first, MOST_POSITIVE) + 2


def _integer_length(head: str) -> int:
    if not head:
        raise ValueError("position must not be empty")
    first = head[0]
    if first not in BY_CHAR or first > MOST_POSITIVE or first < MOST_NEGATIVE:
        raise ValueError("invalid first character in position")
    if first == MOST_POSITIVE:
        return (
            _distance_between(first, FIRST_POSITIVE)
            + 1
            + _integer_length_from_second_level(head[1:], "positive")
        )
    if first == MOST_NEGATIVE:
        return (
            _distance_between(first, FIRST_NEGATIVE)
            + 1
            + _integer_length_from_second_level(head[1:], "negative")
        )
    if first >= FIRST_POSITIVE:
        return _distance_between(first, FIRST_POSITIVE) + 2
    return _distance_between(first, FIRST_NEGATIVE) + 2


def _integer_head(key: str) -> str:
    if not key:
        raise ValueError("position must not be empty")
    index = 0
    if key[0] == MOST_POSITIVE:
        while index < len(key) and key[index] == MOST_POSITIVE:
            index += 1
    elif key[0] == MOST_NEGATIVE:
        while index < len(key) and key[index] == MOST_NEGATIVE:
            index += 1
    return key[: index + 1]


def _integer_part(key: str) -> str:
    if any(char not in BY_CHAR for char in key):
        raise ValueError("position must contain only base62 characters")
    length = _integer_length(_integer_head(key))
    if length > len(key):
        raise ValueError(f"invalid position integer length: {key}")
    return key[:length]


def _pad_same_length(a: str, b: str, *, start: bool = False) -> tuple[str, str]:
    length = max(len(a), len(b))
    if start:
        return a.rjust(length, FIRST), b.rjust(length, FIRST)
    return a.ljust(length, FIRST), b.ljust(length, FIRST)


def _add_keys(a: str, b: str) -> str:
    left, right = _pad_same_length(a, b, start=True)
    result: list[str] = []
    carry = 0
    for index in range(len(left) - 1, -1, -1):
        total = BY_CHAR[left[index]] + BY_CHAR[right[index]] + carry
        carry, remainder = divmod(total, BASE)
        result.insert(0, CHARS[remainder])
    if carry:
        result.insert(0, CHARS[carry])
    return "".join(result)


def _subtract_keys(a: str, b: str, *, strip: bool = True) -> str:
    left, right = _pad_same_length(a, b, start=True)
    result: list[str] = []
    borrow = 0
    for index in range(len(left) - 1, -1, -1):
        digit_a = BY_CHAR[left[index]]
        digit_b = BY_CHAR[right[index]] + borrow
        if digit_a < digit_b:
            borrow = 1
            digit_a += BASE
        else:
            borrow = 0
        result.insert(0, CHARS[digit_a - digit_b])
    if borrow:
        raise ValueError("fractional subtraction result is negative")
    while strip and len(result) > 1 and result[0] == FIRST:
        result.pop(0)
    return "".join(result)


def _encode(number: int) -> str:
    if number == 0:
        return FIRST
    result = ""
    while number > 0:
        number, remainder = divmod(number, BASE)
        result = CHARS[remainder] + result
    return result


def _decode(key: str) -> int:
    result = 0
    for char in key:
        result = result * BASE + BY_CHAR[char]
    return result


def _lexical_distance(a: str, b: str) -> int:
    lower, upper = sorted(_pad_same_length(a, b))
    return _decode(_subtract_keys(upper, lower))


def _increment_head(head: str) -> str:
    positive = head >= FIRST_POSITIVE
    next_head = _add_keys(head, CHARS[1])
    head_at_limit = head[-1] == MOST_POSITIVE
    next_at_limit = next_head[-1] == MOST_POSITIVE
    if positive and next_at_limit:
        return next_head + MOST_NEGATIVE
    if not positive and head_at_limit:
        return head[:-1]
    return next_head


def _decrement_head(head: str) -> str:
    positive = head >= FIRST_POSITIVE
    head_at_limit = head[-1] == MOST_NEGATIVE
    if positive and head_at_limit:
        return _subtract_keys(head[:-1], CHARS[1], strip=False)
    if not positive and head_at_limit:
        return head + MOST_POSITIVE
    return _subtract_keys(head, CHARS[1], strip=False)


def _start_on_new_head(head: str, *, upper: bool) -> str:
    length = _integer_length(head)
    fill = CHARS[-1] if upper else FIRST
    return head + fill * (length - len(head))


def _increment_integer(integer: str) -> str:
    if _integer_length(integer) != len(integer):
        raise ValueError(f"invalid integer position: {integer}")
    head = _integer_head(integer)
    digits = integer[len(head) :]
    if any(char != CHARS[-1] for char in digits):
        return head + _add_keys(digits, CHARS[1])
    return _start_on_new_head(_increment_head(head), upper=False)


def _decrement_integer(integer: str) -> str:
    if _integer_length(integer) != len(integer):
        raise ValueError(f"invalid integer position: {integer}")
    head = _integer_head(integer)
    digits = integer[len(head) :]
    if any(char != FIRST for char in digits):
        return head + _subtract_keys(digits, CHARS[1], strip=False)
    return _start_on_new_head(_decrement_head(head), upper=True)


def _midpoint(lower: str, upper: str) -> str:
    padded_lower, padded_upper = _pad_same_length(lower, upper)
    distance = _lexical_distance(padded_lower, padded_upper)
    if distance == 1:
        padded_lower += FIRST
        distance = BASE
    return _add_keys(padded_lower, _encode(distance // 2))


def _key_between(lower: str | None, upper: str | None) -> str:
    if lower is not None:
        _integer_part(lower)
    if upper is not None:
        _integer_part(upper)
    if lower is None and upper is None:
        return FIRST_POSITIVE + FIRST
    if lower is None:
        return _decrement_integer(_integer_part(upper))
    if upper is None:
        return _increment_integer(_integer_part(lower))
    if lower >= upper:
        raise ValueError("lower position must sort before upper position")
    return _midpoint(lower, upper)


def _padding_needed_for_distance(distance: int) -> int:
    gap = JITTER_RANGE - distance
    power = 1
    for length in range(100):
        if power > gap:
            return length
        power *= BASE
    raise ValueError("unable to determine jitter padding")


def _padding_needed_for_jitter(key: str, upper: str | None) -> int:
    integer = _integer_part(key)
    next_integer = _increment_integer(integer)
    needed = 0
    if upper is not None:
        distance = _lexical_distance(key, upper)
        if distance < JITTER_RANGE + 1:
            needed = max(needed, _padding_needed_for_distance(distance))
    distance = _lexical_distance(key, next_integer)
    if distance < JITTER_RANGE + 1:
        needed = max(needed, _padding_needed_for_distance(distance))
    return needed


def _validate_neighbor(value: str | None, name: str) -> None:
    if value is None:
        return
    if not MIN_POSITION_LENGTH <= len(value) <= MAX_POSITION_LENGTH:
        raise ValueError(f"{name} position must be 5-12 characters")
    _integer_part(value)


def generate_position(
    lower: str | None,
    upper: str | None,
    *,
    random_offset: int | None = None,
) -> str:
    """Return a jittered base62 position strictly between the supplied neighbors."""
    _validate_neighbor(lower, "lower")
    _validate_neighbor(upper, "upper")
    key = _key_between(lower, upper)
    padding = _padding_needed_for_jitter(key, upper)
    padded = key.ljust(len(key) + padding, FIRST)
    offset = secrets.randbelow(JITTER_RANGE) if random_offset is None else random_offset
    if not 0 <= offset < JITTER_RANGE:
        raise ValueError("random offset is outside the jitter range")
    result = _add_keys(padded, _encode(offset))
    if not MIN_POSITION_LENGTH <= len(result) <= MAX_POSITION_LENGTH:
        raise ValueError("generated position is outside Docmost's 5-12 character limit")
    if lower is not None and result <= lower:
        raise ValueError("generated position does not follow the lower neighbor")
    if upper is not None and result >= upper:
        raise ValueError("generated position does not precede the upper neighbor")
    return result


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Generate a Docmost fractional position between two neighbors."
    )
    parser.add_argument("--lower", help="Position immediately before the destination")
    parser.add_argument("--upper", help="Position immediately after the destination")
    args = parser.parse_args(argv)
    try:
        print(generate_position(args.lower, args.upper))
    except ValueError as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
