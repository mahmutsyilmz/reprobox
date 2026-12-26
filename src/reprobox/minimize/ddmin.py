"""Delta debugging: find a small part of a list that still passes a test."""

from collections.abc import Callable, Sequence
from itertools import pairwise
from typing import TypeVar

T = TypeVar("T")


def ddmin(items: Sequence[T], test: Callable[[list[T]], bool]) -> list[T]:
    """Return a part of `items`, in order, from which no single item can be removed.

    `test(list(items))` must be true. No list is tested twice.
    """
    seen: dict[tuple[int, ...], bool] = {}

    def holds(indexes: tuple[int, ...]) -> bool:
        if indexes not in seen:
            seen[indexes] = test([items[index] for index in indexes])
        return seen[indexes]

    current = tuple(range(len(items)))
    if not current or holds(()):
        return []
    parts = 2
    while len(current) > 1:
        bounds = [len(current) * part // parts for part in range(parts + 1)]
        spans = list(pairwise(bounds))
        chunk = next((current[a:b] for a, b in spans if holds(current[a:b])), None)
        if chunk is not None:
            current, parts = chunk, 2
            continue
        rest = next(
            (current[:a] + current[b:] for a, b in spans if holds(current[:a] + current[b:])), None
        )
        if rest is not None:
            current, parts = rest, max(parts - 1, 2)
        elif parts < len(current):
            parts = min(parts * 2, len(current))
        else:
            break
    return [items[index] for index in current]
