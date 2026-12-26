import json
from collections.abc import Callable, Iterator
from typing import Any

import pytest

from reprobox.minimize import engine
from reprobox.minimize.engine import Budget, MinimizeResult, Size, minimize
from reprobox.package import Bundle, Package, digest

APP = {"start": ["app"], "ready": {"http": "/"}}


def _bundle(files: dict[str, bytes] | None = None, **fields: Any) -> Bundle:
    files = files or {}
    definition = {
        "format": 1,
        "name": "test",
        "app": APP,
        "failure": [{"log_matches": "boom"}],
        "files": list(files),
        "steps": [],
        **fields,
    }
    return Bundle(Package.model_validate(definition), files)


def _step(name: str, **fields: Any) -> dict[str, Any]:
    return {"id": name, "http": {"path": f"/{name}"}, **fields}


def _definition(bundle: Bundle) -> dict[str, Any]:
    return bundle.spec.model_dump(by_alias=True, exclude_unset=True)


def _ids(bundle: Bundle) -> list[str]:
    return [step.id for step in bundle.spec.steps]


def _needs(*names: str) -> Callable[[Bundle], bool]:
    return lambda bundle: set(names) <= set(_ids(bundle))


class _Recorder:
    """A test function that remembers what it was asked."""

    def __init__(self, test: Callable[[Bundle], bool]) -> None:
        self.test = test
        self.asked: list[Bundle] = []

    def __call__(self, bundle: Bundle) -> bool:
        self.asked.append(bundle)
        return self.test(bundle)


def test_steps_after_the_last_checked_one_go_first() -> None:
    steps = [_step(str(number)) for number in range(10)]
    test = _Recorder(_needs("2", "4", "6"))
    # Not a half of the steps: removing halves would find that one without looking at the checks.
    result = minimize(_bundle(steps=steps, failure=[{"step": "6", "status": 500}]), test)
    assert _ids(test.asked[0]) == ["0", "1", "2", "3", "4", "5", "6"]
    assert _ids(result.bundle) == ["2", "4", "6"]
    assert result.complete


def test_a_step_that_expect_names_stays() -> None:
    steps = [_step(name) for name in "abcd"]
    bundle = _bundle(steps=steps, expect=[{"step": "c", "status": 409}])
    test = _Recorder(_needs("a"))
    result = minimize(bundle, test)
    assert _ids(result.bundle) == ["a", "c"]
    # Packages without it are not valid, so they are not even tried.
    assert all("c" in _ids(asked) for asked in test.asked)


def test_kept_steps_and_routes_stay_as_they_are() -> None:
    http = {"method": "POST", "path": "/", "headers": {"X-A": "1"}, "json": {"a": 1}}
    route = {"path": "/", "headers": {"X-B": "2"}, "json": {"b": 2}}
    kept_step = {"id": "kept", "http": http, "keep": True}
    kept_route = {**route, "keep": True}
    bundle = _bundle(
        steps=[_step("before"), kept_step, _step("checked"), {**kept_step, "id": "late"}],
        mocks={"rates": [route, kept_route, route]},
        failure=[{"step": "checked", "status": 500}],
    )
    definition = _definition(minimize(bundle, lambda _: True).bundle)
    assert definition["steps"] == [kept_step, _step("checked"), {**kept_step, "id": "late"}]
    assert definition["mocks"] == {"rates": [kept_route]}


def test_files_are_removed_and_then_shrunk() -> None:
    files = {
        "noise.txt": b"x\n",
        "rows.csv": b"id,count\n1,2\n2,0\n3,4\n",
        "seed/data.json": b'{"a": 1, "rate": null, "b": [1, 2]}',
    }

    def test(bundle: Bundle) -> bool:
        data = bundle.files.get("seed/data.json")
        rows = bundle.files.get("rows.csv", b"")
        return data is not None and "rate" in json.loads(data) and b"2,0\n" in rows

    result = minimize(_bundle(files), test)
    assert set(result.bundle.files) == set(result.bundle.spec.files)
    assert result.bundle.files["rows.csv"] == b"2,0\n"
    assert json.loads(result.bundle.files["seed/data.json"]) == {"rate": None}
    assert len(result.bundle.files) == 2


def test_mock_answers_are_removed_and_then_shrunk() -> None:
    noise = {f"field{number}": number for number in range(40)}
    answer = {"path": "/usd", "headers": {"X-A": "1"}, "json": {**noise, "rate": None}}
    bundle = _bundle(mocks={"rates": [{"path": "/eur"}, answer, {"path": "/gbp"}], "other": []})

    def test(candidate: Bundle) -> bool:
        return any(
            isinstance(route.json_, dict) and route.json_.get("rate", 1) is None
            for route in candidate.spec.mocks["rates"]
        )

    definition = _definition(minimize(bundle, test).bundle)
    # The services stay: the app gets their addresses.
    assert definition["mocks"] == {"rates": [{"path": "/usd", "json": {"rate": None}}], "other": []}


def test_requests_are_shrunk() -> None:
    http = {
        "path": "/",
        "headers": {"X-Need": "1", "X-Noise": "2"},
        "json": {"sku": "A1", "note": "noise", "qty": 0},
    }
    steps = [
        {"id": "json", "http": http},
        {"id": "text", "http": {"path": "/", "body": "one\ntwo\nthree\n"}},
        {"id": "json text", "http": {"path": "/", "body": '{"a": 1, "b": null}'}},
        {"id": "unused", "http": {"path": "/", "body": "x", "headers": {"X-Noise": "2"}}},
        {"id": "null", "http": {"path": "/", "json": None}},
    ]

    def test(bundle: Bundle) -> bool:
        if len(bundle.spec.steps) < 5:
            return False
        first, text, json_text, _, null = (step.http for step in bundle.spec.steps)
        assert first and text and json_text and null
        return (
            "X-Need" in first.headers
            and isinstance(first.json_, dict)
            and "sku" in first.json_
            and "two\n" in (text.body or "")
            and '"b": null' in (json_text.body or "")
            and "json_" in null.model_fields_set
        )

    definition = _definition(minimize(_bundle(steps=steps), test).bundle)
    first, text, json_text, unused, null = (step["http"] for step in definition["steps"])
    assert first == {"path": "/", "headers": {"X-Need": "1"}, "json": {"sku": ""}}
    assert text == {"path": "/", "body": "two\n"}
    assert json.loads(json_text["body"]) == {"b": None}
    assert unused == {"path": "/"}
    assert null == {"path": "/", "json": None}


def test_a_later_part_can_free_an_earlier_one() -> None:
    # The step is needed only as long as the file has its second line.
    def test(bundle: Bundle) -> bool:
        data = bundle.files.get("a.txt", b"")
        return b"1\n" in data and (b"2\n" not in data or "a" in _ids(bundle))

    result = minimize(_bundle({"a.txt": b"1\n2\n"}, steps=[_step("a")]), test)
    assert _ids(result.bundle) == []
    assert result.bundle.files == {"a.txt": b"1\n"}


def _noisy() -> Bundle:
    return _bundle(
        {"a.txt": b"1\n2\n3\n", "b.txt": b"4\n"},
        steps=[_step(str(number)) for number in range(60)],
        mocks={"m": [{"path": f"/{number}", "json": {"x": 1, "y": [1, 2]}} for number in range(5)]},
    )


def _noisy_fails(bundle: Bundle) -> bool:
    routes = bundle.spec.mocks["m"]
    return (
        _needs("7", "31", "58")(bundle)
        and b"2\n" in bundle.files.get("a.txt", b"")
        and any(isinstance(route.json_, dict) and route.json_.get("y") for route in routes)
    )


def test_no_candidate_is_tried_twice() -> None:
    bundle = _noisy()
    test = _Recorder(_noisy_fails)
    result = minimize(bundle, test)
    digests = [digest(asked) for asked in test.asked]
    assert len(digests) == len(set(digests)) == result.runs
    assert digest(bundle) not in digests


def _removals(bundle: Bundle) -> Iterator[Bundle]:
    """Every package that lacks one step, route, field of an answer, file or line."""
    definition = _definition(bundle)

    def changed(files: dict[str, bytes] | None = None, **fields: Any) -> Bundle:
        contents = dict(bundle.files) if files is None else files
        spec = Package.model_validate({**definition, "files": list(contents), **fields})
        return Bundle(spec, contents)

    steps = definition["steps"]
    for index in range(len(steps)):
        yield changed(steps=steps[:index] + steps[index + 1 :])
    routes = definition["mocks"]["m"]
    for index, route in enumerate(routes):
        before, after = routes[:index], routes[index + 1 :]
        yield changed(mocks={"m": before + after})
        for key in route["json"]:
            smaller = {name: value for name, value in route["json"].items() if name != key}
            yield changed(mocks={"m": [*before, {**route, "json": smaller}, *after]})
    for name, data in bundle.files.items():
        yield changed({other: text for other, text in bundle.files.items() if other != name})
        lines = data.splitlines(keepends=True)
        for index in range(len(lines)):
            rest = b"".join(lines[:index] + lines[index + 1 :])
            yield changed({**bundle.files, name: rest})


def test_nothing_more_can_be_removed_from_a_complete_result() -> None:
    result = minimize(_noisy(), _noisy_fails)
    assert result.complete
    assert _noisy_fails(result.bundle)
    removals = list(_removals(result.bundle))
    assert len(removals) == 3 + 1 + 1 + 1 + 1
    assert not any(_noisy_fails(smaller) for smaller in removals)
    assert result.before == Size(steps=60, mocks=5, files=2, lines=4)
    assert result.after == Size(steps=3, mocks=1, files=1, lines=1)


def _assert_partial(result: MinimizeResult) -> None:
    assert not result.complete
    assert _noisy_fails(result.bundle)
    assert result.after.steps < result.before.steps


def test_the_budget_limits_the_runs() -> None:
    test = _Recorder(_noisy_fails)
    result = minimize(_noisy(), test, Budget(max_runs=20))
    assert result.runs == len(test.asked) <= 20
    _assert_partial(result)


def test_a_budget_that_is_just_enough_gives_a_complete_result() -> None:
    runs = minimize(_noisy(), _noisy_fails).runs
    assert minimize(_noisy(), _noisy_fails, Budget(max_runs=runs)).complete
    assert not minimize(_noisy(), _noisy_fails, Budget(max_runs=runs - 1)).complete


def test_the_budget_limits_the_time(monkeypatch: pytest.MonkeyPatch) -> None:
    now = 100.0

    def test(bundle: Bundle) -> bool:
        nonlocal now
        now += 1
        return _noisy_fails(bundle)

    monkeypatch.setattr(engine, "monotonic", lambda: now)
    result = minimize(_noisy(), test, Budget(max_seconds=20))
    assert result.runs == 20
    _assert_partial(result)


def test_an_interrupt_gives_the_best_package_so_far() -> None:
    asked = 0

    def test(bundle: Bundle) -> bool:
        nonlocal asked
        asked += 1
        if asked == 20:
            raise KeyboardInterrupt
        return _noisy_fails(bundle)

    result = minimize(_noisy(), test)
    assert result.runs == 20
    _assert_partial(result)


def test_the_input_does_not_change() -> None:
    bundle = _noisy()
    before = digest(bundle)
    minimize(bundle, _noisy_fails)
    assert digest(bundle) == before
    assert bundle == _noisy()


def test_another_failure_of_the_app_is_not_taken_for_this_one() -> None:
    def log(bundle: Bundle) -> str:
        if not _needs("guard")(bundle):
            return "KeyError: guard"
        return "ValueError: boom" if _needs("a", "b")(bundle) else ""

    def test(bundle: Bundle) -> bool:
        return (bundle.spec.failure[0].log_matches or "") in log(bundle)

    steps = [_step(name) for name in ("x", "a", "guard", "y", "b", "z")]
    result = minimize(_bundle(steps=steps), test)
    assert _ids(result.bundle) == ["a", "guard", "b"]
    assert result.bundle.spec.failure == _bundle().spec.failure


def test_progress_is_reported_after_each_run() -> None:
    seen: list[tuple[Size, int]] = []
    result = minimize(
        _noisy(), _noisy_fails, on_progress=lambda size, runs: seen.append((size, runs))
    )
    assert [runs for _, runs in seen] == list(range(1, result.runs + 1))
    assert seen[-1][0] == result.after


def _uses(text: str, variable: str = "x", **fields: Any) -> tuple[Bundle, _Recorder]:
    """A package whose last step needs nothing for the failure but has `text` in its request."""
    steps = [
        _step("a", save={variable: "$.id"}),
        _step("b"),
        {"id": "c", "http": {"path": "/", "headers": {"X": text}}, "keep": True},
    ]
    failure = [{"step": "c", "status": 500}]
    return _bundle(**{"steps": steps, "failure": failure, **fields}), _Recorder(_needs("c"))


def test_a_step_without_its_saved_variable_is_not_tried() -> None:
    # It would end the attempt before the step that `failure` looks at.
    bundle, test = _uses("${x}")
    result = minimize(bundle, test)
    assert _ids(result.bundle) == ["a", "c"]
    assert all("a" in _ids(asked) for asked in test.asked)


@pytest.mark.parametrize(
    ("text", "variable", "fields"),
    [
        ("$${x}", "x", {}),  # not a variable
        ("${PORT}", "PORT", {}),  # also has a value without the step
        ("${mock.m}", "mock.m", {"mocks": {"m": []}}),
        ("${x}", "x", {"failure": [{"log_matches": "boom"}]}),  # can come before the step
        ("${x}", "x", {"failure": [{"step": "b", "status": 500}]}),
    ],
)
def test_only_a_hopeless_package_is_not_tried(
    text: str, variable: str, fields: dict[str, Any]
) -> None:
    bundle, test = _uses(text, variable, **fields)
    minimize(bundle, test)
    assert any("a" not in _ids(asked) for asked in test.asked)
