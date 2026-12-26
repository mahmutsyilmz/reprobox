"""Shrink the contents of a package: JSON as a tree, any other text by line."""

import json
from collections.abc import Callable
from pathlib import PurePosixPath
from typing import Any

from reprobox.minimize.ddmin import ddmin

# The keys and indexes that lead to a value inside a JSON value.
_Path = tuple[Any, ...]


def reduce_json(value: Any, test: Callable[[Any], bool]) -> Any:
    """Return a smaller `value` from which no single field or element can be removed.

    Text and numbers that do not matter become "" and 0. `test(value)` must be true.
    """
    changed = True
    while changed:
        changed = False
        # Outer values come first: what is removed there need not be looked at inside. This is a
        # list and not recursion, because JSON can be nested deeper than Python can call.
        paths: list[_Path] = [()]
        for path in paths:
            part = _get(value, path)
            smaller = _shrink(part, _inside(value, path, test))
            if smaller is not part:
                value = _put(value, path, smaller)
                changed = True
            if isinstance(smaller, dict):
                paths.extend((*path, key) for key in smaller)
            elif isinstance(smaller, list):
                paths.extend((*path, index) for index in range(len(smaller)))
    return value


def _inside(value: Any, path: _Path, test: Callable[[Any], bool]) -> Callable[[Any], bool]:
    """Test what stands at `path` as a part of the whole value."""
    return lambda new: test(_put(value, path, new))


def _shrink(part: Any, test: Callable[[Any], bool]) -> Any:
    """Shrink one value without looking inside it; return `part` itself if nothing can go."""
    if isinstance(part, dict):
        fields = ddmin(list(part.items()), lambda kept: test(dict(kept)))
        return dict(fields) if len(fields) < len(part) else part
    if isinstance(part, list):
        items = ddmin(part, test)
        return items if len(items) < len(part) else part
    if isinstance(part, str) and part and test(""):
        return ""
    # True and False are numbers in Python, but not in JSON.
    if isinstance(part, int | float) and not isinstance(part, bool) and part and test(0):
        return 0
    return part


def _get(value: Any, path: _Path) -> Any:
    for key in path:
        value = value[key]
    return value


def _put(value: Any, path: _Path, new: Any) -> Any:
    """Return `value` with `new` at `path`. Only what is on the way is copied."""
    if not path:
        return new
    root = value.copy()
    parent = root
    for key in path[:-1]:
        parent[key] = parent[key].copy()
        parent = parent[key]
    parent[path[-1]] = new
    return root


def reduce_lines(data: bytes, test: Callable[[bytes], bool]) -> bytes:
    """Return the lines of `data`, with their endings, from which no single one can be removed.

    `test(data)` must be true.
    """
    return b"".join(ddmin(data.splitlines(keepends=True), lambda kept: test(b"".join(kept))))


def reduce_content(name: str, data: bytes, test: Callable[[bytes], bool]) -> bytes:
    """Shrink the file `name` in the way that fits it. `test(data)` must be true."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return data
    if PurePosixPath(name).suffix.lower() == ".json":
        try:
            value = json.loads(text.removeprefix("\ufeff"))
            written = _json_bytes(value)
        except (ValueError, RecursionError):
            return reduce_lines(data, test)
        # Reading and writing drops the layout and repeated keys, and the failure can need them.
        if test(written):
            try:
                return _json_bytes(reduce_json(value, lambda smaller: test(_json_bytes(smaller))))
            except RecursionError:
                # Writing worked above, but reduce_json writes from deeper calls.
                return reduce_lines(data, test)
    return reduce_lines(data, test)


def _json_bytes(value: Any) -> bytes:
    # Half of a surrogate pair is not valid UTF-8; its backslash escape is also its JSON escape.
    text = json.dumps(value, ensure_ascii=False, indent=2) + "\n"
    return text.encode("utf-8", "backslashreplace")
