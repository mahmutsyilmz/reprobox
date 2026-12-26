import inspect
import json
import sys
from collections.abc import Callable, Iterator
from random import Random
from typing import Any

import pytest

from reprobox.minimize.reducers import reduce_content, reduce_json, reduce_lines


def parsed(test: Callable[[Any], bool]) -> Callable[[bytes], bool]:
    """Fail like an app that reads JSON: anything it cannot read is another failure."""

    def fails(data: bytes) -> bool:
        try:
            return test(json.loads(data))
        except ValueError:
            return False

    return fails


def without_one(value: Any) -> Iterator[Any]:
    """Every value that is `value` with one field or element removed, at any depth."""
    if isinstance(value, dict):
        for key in value:
            yield {name: item for name, item in value.items() if name != key}
            for smaller in without_one(value[key]):
                yield {**value, key: smaller}
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield value[:index] + value[index + 1 :]
            for smaller in without_one(item):
                yield [*value[:index], smaller, *value[index + 1 :]]


def random_value(random: Random, depth: int = 3) -> Any:
    kind = random.randrange(6 if depth else 4)
    if kind == 0:
        return random.randint(1, 9)
    if kind == 1:
        return random.choice(["a", "b", "ş"])
    if kind == 2:
        return None
    if kind == 3:
        return random.choice([True, False])
    items = [random_value(random, depth - 1) for _ in range(random.randint(0, 4))]
    return items if kind == 4 else {f"k{index}": item for index, item in enumerate(items)}


def test_only_the_field_that_matters_is_kept_with_its_null() -> None:
    value: dict[str, Any] = {f"field{index}": index for index in range(39)}
    value["rate"] = None

    result = reduce_json(value, lambda kept: "rate" in kept and kept["rate"] is None)

    assert result == {"rate": None}


def test_one_element_of_a_nested_list_is_kept() -> None:
    value = {
        "page": 1,
        "orders": [
            {"id": order, "lines": [{"sku": f"S{order}-{line}", "qty": 2} for line in range(5)]}
            for order in range(5)
        ],
    }

    def fails(kept: Any) -> bool:
        orders = kept.get("orders", [])
        return any(line.get("sku") == "S3-2" for o in orders for line in o.get("lines", []))

    assert reduce_json(value, fails) == {"orders": [{"lines": [{"sku": "S3-2"}]}]}


def test_text_and_numbers_that_do_not_matter_become_empty_and_zero() -> None:
    value = {"name": "Ayşe", "qty": 12, "price": -1.5, "paid": True, "note": None}

    result = reduce_json(value, lambda kept: kept.keys() == value.keys())

    assert json.dumps(result) == json.dumps(
        {"name": "", "qty": 0, "price": 0, "paid": True, "note": None}
    )


def test_text_and_numbers_that_matter_are_kept() -> None:
    value = {"name": "Ayşe", "qty": 12}
    assert reduce_json(value, lambda kept: kept == value) == value


@pytest.mark.parametrize(("value", "smallest"), [("text", ""), (7, 0), ([1, 2], []), (None, None)])
def test_the_value_itself_is_reduced(value: Any, smallest: Any) -> None:
    assert reduce_json(value, lambda _: True) == smallest


def test_a_change_in_one_place_can_allow_one_in_another() -> None:
    # "a" can only go once "b" is empty, and "b" is looked at after "a".
    def fails(kept: Any) -> bool:
        return "b" in kept and ("a" in kept or kept["b"] == "")

    assert reduce_json({"a": 1, "b": "x"}, fails) == {"b": ""}


def test_no_single_field_or_element_can_be_removed_from_the_result() -> None:
    random = Random(1)
    for _ in range(200):
        value = {"root": [random_value(random) for _ in range(4)]}
        whole = json.dumps(value)
        wanted = random.sample(whole, 3)
        parity = random.randint(0, 1)

        def fails(
            kept: Any, whole: str = whole, wanted: list[str] = wanted, parity: int = parity
        ) -> bool:
            text = json.dumps(kept)
            # The parity makes some shorter values fail where longer ones do not.
            return text == whole or (
                all(text.count(char) >= wanted.count(char) for char in wanted)
                and text.count(",") % 2 == parity
            )

        result = reduce_json(value, fails)

        assert fails(result)
        assert not any(fails(smaller) for smaller in without_one(result))
        assert json.dumps(value) == whole


def test_lines_keep_their_endings() -> None:
    data = b"id,qty\r\n1,5\r\n2,-1\r\n3,8\r\n"

    result = reduce_lines(data, lambda kept: b"id," in kept and b"-1" in kept)

    assert result == b"id,qty\r\n2,-1\r\n"


def test_a_last_line_without_an_ending_gets_none() -> None:
    assert reduce_lines(b"a\nb\nc", lambda kept: b"a" in kept and b"c" in kept) == b"a\nc"


def test_a_json_file_is_reduced_as_a_tree() -> None:
    # One line, so reducing by line could not remove anything.
    data = json.dumps({"city": "İzmir", "rate": None, "days": [1, 2, 3]}).encode()

    result = reduce_content("data/Rates.JSON", data, parsed(lambda kept: "rate" in kept))

    assert json.loads(result) == {"rate": None}


def test_json_text_stays_readable_utf_8() -> None:
    data = '{"city": "İzmir", "x": 1}'.encode()

    result = reduce_content("a.json", data, parsed(lambda kept: kept.get("city") == "İzmir"))

    assert "İzmir" in result.decode("utf-8")


def test_json_with_half_a_character_is_reduced() -> None:
    # Valid JSON, but the text cannot be written as UTF-8 without an escape.
    data = rb'{"name": "\ud83d", "x": 1}'

    result = reduce_content("a.json", data, parsed(lambda kept: kept.get("name") == "\ud83d"))

    assert json.loads(result) == {"name": "\ud83d"}


def test_a_reduced_json_file_does_not_change_again() -> None:
    fails = parsed(lambda kept: kept.get("rate", 0) is None)
    once = reduce_content("a.json", b'{"rate":null,"x":[1,2]}', fails)

    assert reduce_content("a.json", once, fails) == once


@pytest.mark.parametrize("name", ["a.csv", "a.sql", "a.txt", "json"])
def test_other_text_is_reduced_by_line(name: str) -> None:
    data = "bir\r\niki ş\r\nüç\r\n".encode()

    result = reduce_content(name, data, lambda kept: "ş".encode() in kept)

    assert result == "iki ş\r\n".encode()


@pytest.mark.parametrize(
    "data",
    [
        b'{"a": 1,\r\n"b": oops,\r\n"c": 3}\r\n',
        # Python refuses both of these although they are JSON.
        b"1" * 5000 + b"\r\noops\r\n",
        b"[" * 100_000 + b"\r\noops\r\n" + b"]" * 100_000,
    ],
    ids=["broken", "long number", "deep"],
)
def test_json_that_cannot_be_read_is_reduced_by_line(data: bytes) -> None:
    result = reduce_content("a.json", data, lambda kept: b"oops" in kept)

    assert result == next(line for line in data.splitlines(keepends=True) if b"oops" in line)


def test_json_that_only_fails_as_it_was_written_is_reduced_by_line() -> None:
    # The second "id" is lost when the file is read and written again.
    data = b'{\r\n"id": 1,\r\n"x": 2,\r\n"id": 3\r\n}\r\n'

    result = reduce_content("a.json", data, lambda kept: kept.count(b'"id"') == 2)

    assert result == b'"id": 1,\r\n"id": 3\r\n'


@pytest.mark.parametrize("name", ["a.bin", "a.json", "a.txt"])
def test_data_that_is_not_utf_8_is_returned_as_it_is(name: str) -> None:
    data = b"one\n\xff\xfe\ntwo\n"
    assert reduce_content(name, data, lambda _: True) == data


def test_a_byte_order_mark_does_not_hide_json() -> None:
    data = b'\xef\xbb\xbf{"rate": null, "x": 1}'

    result = reduce_content("a.json", data, lambda kept: b'"rate": null' in kept)

    assert json.loads(result) == {"rate": None}


def test_values_nested_deeper_than_python_can_call_are_reduced() -> None:
    value: Any = [1, 2]
    for _ in range(2000):
        value = [value]

    def depth(kept: Any) -> int:
        count = 0
        while isinstance(kept, list) and kept:
            kept, count = kept[0], count + 1
        return count

    result = reduce_json(value, lambda kept: depth(kept) == 2001)

    for _ in range(2000):
        (result,) = result
    assert result == [0]


def test_json_that_is_almost_too_deep_to_write_is_still_reduced() -> None:
    # Python can write some values once, but not again from the deeper calls that reduce them.
    # Where that starts depends on the caller, so a low limit is set and every depth is tried.
    limit = sys.getrecursionlimit()
    sys.setrecursionlimit(len(inspect.stack(0)) + 60)
    try:
        for depth in range(1, 80):
            opening = b"[" * (depth + 1)
            data = opening + b"]" * depth + b"\n,7\n]"

            def fails(kept: bytes, count: int = len(opening)) -> bool:
                return kept.count(b"[") == count

            result = reduce_content("a.json", data, fails)

            assert fails(result)
            assert b"7" not in result
    finally:
        sys.setrecursionlimit(limit)
