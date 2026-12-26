from collections.abc import Callable
from random import Random

from reprobox.minimize.ddmin import ddmin


def needs(*required: int) -> Callable[[list[int]], bool]:
    return lambda items: set(required) <= set(items)


def test_keeps_only_the_required_items() -> None:
    assert ddmin(range(100), needs(3, 7)) == [3, 7]


def test_keeps_everything_when_everything_is_required() -> None:
    items = [5, 1, 4, 2, 3]
    assert ddmin(items, needs(*items)) == items


def test_returns_an_empty_list_when_nothing_is_required() -> None:
    assert ddmin(range(10), lambda _: True) == []


def test_an_empty_list_stays_empty() -> None:
    assert ddmin([], needs()) == []


def test_equal_and_unhashable_items_are_told_apart_by_position() -> None:
    items = [{"a": 1}, {"a": 1}, {"b": 2}, {"a": 1}]
    assert ddmin(items, lambda kept: kept.count({"a": 1}) >= 2) == [{"a": 1}, {"a": 1}]


def test_a_part_is_tried_on_its_own() -> None:
    # Nothing between the whole list and this part fails, so removing items never reaches it.
    whole = list(range(8))
    assert ddmin(whole, lambda kept: kept in (whole, [2, 3])) == [2, 3]


def test_no_single_item_can_be_removed_from_the_result() -> None:
    random = Random(1)
    for _ in range(200):
        items = random.sample(range(1000), random.randint(1, 30))
        # Any one group is enough, but half of the clashing pair hides the failure, so a
        # shorter list can fail where a longer one does not.
        groups = [
            set(random.sample(items, random.randint(1, min(5, len(items))))) for _ in range(3)
        ]
        clash = set(random.sample(items, min(2, len(items))))

        def fails(
            kept: list[int],
            groups: list[set[int]] = groups,
            clash: set[int] = clash,
            whole: list[int] = items,
        ) -> bool:
            if kept == whole:
                return True
            return any(group <= set(kept) for group in groups) and len(clash & set(kept)) != 1

        result = ddmin(items, fails)

        assert fails(result)
        assert result == [item for item in items if item in result]
        for index in range(len(result)):
            assert not fails(result[:index] + result[index + 1 :])


def test_three_required_items_of_200_take_fewer_than_200_tries() -> None:
    random = Random(1)
    for _ in range(50):
        required = sorted(random.sample(range(200), 3))
        tried: list[list[int]] = []

        def fails(
            kept: list[int], required: list[int] = required, tried: list[list[int]] = tried
        ) -> bool:
            tried.append(kept)
            return set(required) <= set(kept)

        assert ddmin(range(200), fails) == required
        assert len(tried) < 200


def test_the_same_list_is_not_tried_twice() -> None:
    tried: list[tuple[int, ...]] = []

    def fails(kept: list[int]) -> bool:
        tried.append(tuple(kept))
        return {2, 11, 17} <= set(kept)

    ddmin(range(20), fails)

    assert len(tried) == len(set(tried))
