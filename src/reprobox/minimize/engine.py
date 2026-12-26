"""Shrink a package part by part, as long as a test says that it still fails the same way."""

from collections.abc import Callable, Container, Mapping
from dataclasses import dataclass
from time import monotonic
from typing import Any

from pydantic import ValidationError

from reprobox.minimize.ddmin import ddmin
from reprobox.minimize.reducers import reduce_content, reduce_json
from reprobox.package import Bundle, Package, digest
from reprobox.variables import references

# A part of the definition as written in repro.yaml. It is never changed, only copied.
_Fields = dict[str, Any]


@dataclass(frozen=True)
class Budget:
    """When to stop early. A run that has begun is not cut short."""

    max_runs: int | None = None
    max_seconds: float | None = None


@dataclass(frozen=True)
class Size:
    steps: int
    mocks: int  # answers, not services
    files: int
    lines: int  # of all files together


@dataclass(frozen=True)
class MinimizeResult:
    bundle: Bundle
    runs: int
    complete: bool  # False: stopped early, so more could perhaps be removed
    before: Size
    after: Size


def minimize(
    bundle: Bundle,
    test: Callable[[Bundle], bool],
    budget: Budget = Budget(),
    on_progress: Callable[[Size, int], None] | None = None,
) -> MinimizeResult:
    """Return a smaller package that passes `test`, which `bundle` itself must pass.

    `on_progress` gets the smallest size so far and the number of runs, after each run. When the
    budget ends or the user interrupts, the result is the smallest package found until then.
    """
    search = _Search(bundle, test, budget, on_progress)
    try:
        search.run()
        complete = True
    except (_BudgetSpent, KeyboardInterrupt):
        complete = False
    return MinimizeResult(search.best, search.runs, complete, _size(bundle), _size(search.best))


def _size(bundle: Bundle) -> Size:
    return Size(
        steps=len(bundle.spec.steps),
        mocks=sum(len(routes) for routes in bundle.spec.mocks.values()),
        files=len(bundle.files),
        lines=sum(len(data.splitlines()) for data in bundle.files.values()),
    )


class _BudgetSpent(Exception):  # noqa: N818 - not an error
    """No further run is allowed."""


class _Search:
    def __init__(
        self,
        bundle: Bundle,
        test: Callable[[Bundle], bool],
        budget: Budget,
        on_progress: Callable[[Size, int], None] | None,
    ) -> None:
        self.best = bundle
        self.runs = 0
        self._test = test
        self._max_runs = budget.max_runs
        self._deadline = None if budget.max_seconds is None else monotonic() + budget.max_seconds
        self._on_progress = on_progress
        self._known = {digest(bundle): True}

    def run(self) -> None:
        self._cut_tail()
        before = None
        while before != (before := digest(self.best)):
            self._remove_steps()
            self._remove_files()
            self._remove_routes()
            self._shrink_requests()
            self._shrink_answers()
            self._shrink_files()

    def _holds(self, definition: _Fields, files: Mapping[str, bytes] | None = None) -> bool:
        """Tell whether a candidate still fails; if it does, it is the best one from now on."""
        try:
            spec = Package.model_validate(definition)
        except ValidationError:  # for example, `expect` names a step that is gone
            return False
        if _cannot_fail(spec):
            return False
        candidate = Bundle(spec, self.best.files if files is None else files)
        key = digest(candidate)
        if key not in self._known:
            self._known[key] = self._run(candidate)
        elif self._known[key]:
            self.best = candidate
        return self._known[key]

    def _run(self, candidate: Bundle) -> bool:
        spent = self._max_runs is not None and self.runs >= self._max_runs
        if spent or (self._deadline is not None and monotonic() >= self._deadline):
            raise _BudgetSpent
        self.runs += 1
        failed = self._test(candidate)
        if failed:
            self.best = candidate
        if self._on_progress is not None:
            self._on_progress(_size(self.best), self.runs)
        return failed

    def _definition(self) -> _Fields:
        # Only what was given: this keeps `json: null` apart from no json at all.
        return self.best.spec.model_dump(by_alias=True, exclude_unset=True)

    def _cut_tail(self) -> None:
        """Remove what comes after the last step that a check looks at."""
        spec = self.best.spec
        checked = {check.step for check in (*spec.failure, *spec.expect)}
        last = max((i for i, step in enumerate(spec.steps) if step.id in checked), default=None)
        if last is not None:
            definition = self._definition()
            steps = definition["steps"]
            kept = [step for step in steps[last + 1 :] if step.get("keep")]
            self._holds({**definition, "steps": steps[: last + 1] + kept})

    def _remove_steps(self) -> None:
        definition = self._definition()
        steps = definition["steps"]

        def test(chosen: list[int]) -> bool:
            return self._holds({**definition, "steps": _choose(steps, set(chosen))})

        ddmin(_removable(steps), test)

    def _remove_files(self) -> None:
        definition = self._definition()
        files = self.best.files

        def test(names: list[str]) -> bool:
            smaller = _with(definition, "files", names)
            return self._holds(smaller, {name: files[name] for name in names})

        ddmin(list(files), test)

    def _remove_routes(self) -> None:
        # A service stays, even without answers: the app may need its address to start.
        definition = self._definition()
        mocks = definition.get("mocks", {})
        places = [(name, index) for name in mocks for index in _removable(mocks[name])]

        def test(chosen: list[tuple[str, int]]) -> bool:
            smaller = {
                name: _choose(routes, {index for service, index in chosen if service == name})
                for name, routes in mocks.items()
            }
            return self._holds({**definition, "mocks": smaller})

        ddmin(places, test)

    def _shrink_requests(self) -> None:
        for index, step in enumerate(self.best.spec.steps):
            if step.http is not None and not step.keep:
                self._shrink_request(index)

    def _shrink_request(self, index: int) -> None:
        definition = self._definition()
        steps = definition["steps"]

        def test(http: _Fields) -> bool:
            smaller = _replace(steps, index, {**steps[index], "http": http})
            return self._holds({**definition, "steps": smaller})

        _shrink_message(steps[index]["http"], test)

    def _shrink_answers(self) -> None:
        for name, routes in self.best.spec.mocks.items():
            for index, route in enumerate(routes):
                if not route.keep:
                    self._shrink_answer(name, index)

    def _shrink_answer(self, name: str, index: int) -> None:
        definition = self._definition()
        mocks = definition["mocks"]

        def test(route: _Fields) -> bool:
            smaller = {**mocks, name: _replace(mocks[name], index, route)}
            return self._holds({**definition, "mocks": smaller})

        _shrink_message(mocks[name][index], test)

    def _shrink_files(self) -> None:
        for name in self.best.files:
            self._shrink_file(name)

    def _shrink_file(self, name: str) -> None:
        definition = self._definition()
        files = self.best.files
        reduce_content(
            name, files[name], lambda data: self._holds(definition, {**files, name: data})
        )


def _cannot_fail(spec: Package) -> bool:
    """Tell whether a step lacks its variable and so ends every attempt before the failure.

    Trying such a package is only a waste of time, and with steps that build on each other most
    candidates are like that.
    """
    saved: set[str] = set()
    lacking = False
    checked = {check.step for check in spec.failure}
    for step in spec.steps:
        needed = references([step.http and step.http.model_dump(by_alias=True), step.run])
        lacking = lacking or any(
            name not in saved and name not in ("WORK", "PORT") and not name.startswith("mock.")
            for name in needed
        )
        if lacking and step.id in checked:
            return True
        saved.update(step.save)
    return False


def _shrink_message(message: _Fields, test: Callable[[_Fields], bool]) -> None:
    """Shrink the body and the headers of a request or an answer."""
    for key in ("json", "body"):
        if key in message:
            message = _shrink_body(message, key, test)
    headers = list(message.get("headers", {}).items())
    ddmin(headers, lambda kept: test(_with(message, "headers", dict(kept))))


def _shrink_body(message: _Fields, key: str, test: Callable[[_Fields], bool]) -> _Fields:
    without = {name: value for name, value in message.items() if name != key}
    if test(without):
        return without
    body = message[key]
    if key == "json":
        body = reduce_json(body, lambda smaller: test({**message, key: smaller}))
    elif body is not None:
        # The name only says to try JSON first; other text is shrunk by line.
        data = reduce_content(
            "body.json",
            body.encode("utf-8", "surrogatepass"),
            lambda smaller: test({**message, key: smaller.decode("utf-8")}),
        )
        body = data.decode("utf-8", "surrogatepass")
    return {**message, key: body}


def _with(fields: _Fields, key: str, value: Any) -> _Fields:
    """Return `fields` with a new value for `key`, or without the key if the value is empty."""
    if value:
        return {**fields, key: value}
    return {name: old for name, old in fields.items() if name != key}


def _removable(items: list[_Fields]) -> list[int]:
    return [index for index, item in enumerate(items) if not item.get("keep")]


def _choose(items: list[_Fields], chosen: Container[int]) -> list[_Fields]:
    """Return the chosen items and those that must be kept, in their order."""
    return [item for index, item in enumerate(items) if index in chosen or item.get("keep")]


def _replace(items: list[_Fields], index: int, new: _Fields) -> list[_Fields]:
    return [*items[:index], new, *items[index + 1 :]]
