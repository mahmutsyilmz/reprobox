from typing import Any

import pytest

from reprobox.variables import MissingVariable, expand, references


def test_expands_inside_nested_dicts_and_lists() -> None:
    value = {"path": "/cart/${cart_id}/pay", "items": [{"url": "${mock.rates}/usd"}, 7, None, True]}

    assert expand(value, {"cart_id": "42", "mock.rates": "http://127.0.0.1:9"}) == {
        "path": "/cart/42/pay",
        "items": [{"url": "http://127.0.0.1:9/usd"}, 7, None, True],
    }


def test_expands_every_occurrence_in_a_string() -> None:
    assert expand("${A}-${B}-${A}", {"A": "1", "B": "2"}) == "1-2-1"


def test_missing_variable_is_named() -> None:
    with pytest.raises(MissingVariable) as caught:
        expand({"path": ["/cart/${cart_id}"]}, {"WORK": "x"})

    assert caught.value.name == "cart_id"
    assert "cart_id" in str(caught.value)


@pytest.mark.parametrize(
    ("text", "expected"),
    [("$${X}", "${X}"), ("$${X} ${X}", "${X} 1"), ("costs $5", "costs $5"), ("a$", "a$")],
)
def test_escaped_and_plain_dollar_signs(text: str, expected: str) -> None:
    assert expand(text, {"X": "1"}) == expected


def test_a_replaced_value_is_not_expanded_again() -> None:
    assert expand("${A}", {"A": "${B}"}) == "${B}"


def test_the_input_is_not_changed() -> None:
    value: dict[str, Any] = {"a": ["${X}"]}
    expand(value, {"X": "1"})
    assert value == {"a": ["${X}"]}


def test_references_are_found_wherever_expand_replaces() -> None:
    value = {"${key}": "${A}${mock.m} $${B}", "list": [{"x": "${C}"}, 7, None, True]}
    assert references(value) == {"A", "mock.m", "C"}
