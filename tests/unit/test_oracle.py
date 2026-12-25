from typing import Any

import pytest

from reprobox.oracle import evaluate, is_weak
from reprobox.package import Check
from reprobox.steps import StepResult

LOG = "started\nValueError: negative stock\n"


def checks(*fields: dict[str, Any]) -> list[Check]:
    return [Check.model_validate(item) for item in fields]


def result(**fields: Any) -> StepResult:
    empty = {"status": None, "body": b"", "exit_code": None, "output": "", "error": None}
    return StepResult(**{"id": "any", **empty, **fields})


RESULTS = {
    "pay": result(status=500, body="stok eksi: şişe".encode()),
    "load": result(exit_code=1, output="reading\nbad row 17\n"),
    "lost": result(error="connection"),
}


@pytest.mark.parametrize(
    "check",
    [
        {"step": "pay", "status": 500},
        {"step": "pay", "body_contains": "şişe"},
        {"step": "load", "exit_code": 1},
        {"log_matches": r"ValueError: \w+ stock"},
        {"log_matches": r"bad row \d+"},
        {"step": "pay", "status": 500, "body_contains": "eksi", "log_matches": "negative"},
    ],
)
def test_check_that_holds(check: dict[str, Any]) -> None:
    assert evaluate(checks(check), RESULTS, LOG)


@pytest.mark.parametrize(
    "check",
    [
        {"step": "pay", "status": 409},
        {"step": "pay", "body_contains": "e.si"},
        {"step": "load", "exit_code": 0},
        {"step": "pay", "exit_code": 0},
        {"step": "lost", "status": 500},
        {"log_matches": r"ValueError: \d+"},
        # The log and each output are searched on their own.
        {"log_matches": r"stock\s+reading"},
    ],
)
def test_check_that_does_not_hold(check: dict[str, Any]) -> None:
    assert not evaluate(checks(check), RESULTS, LOG)


@pytest.mark.parametrize(
    "wrong", [{"status": 409}, {"body_contains": "no"}, {"exit_code": 0}, {"log_matches": "no"}]
)
def test_all_fields_of_a_check_must_hold(wrong: dict[str, Any]) -> None:
    results = {"go": result(status=500, body=b"yes", exit_code=1)}
    right = {"step": "go", "status": 500, "body_contains": "yes", "exit_code": 1}
    assert evaluate(checks({**right, "log_matches": "stock"}), results, LOG)
    assert not evaluate(checks({**right, "log_matches": "stock", **wrong}), results, LOG)


def test_all_checks_must_hold() -> None:
    holds, fails = {"step": "pay", "status": 500}, {"log_matches": "KeyError"}
    assert evaluate(checks(holds, holds), RESULTS, LOG)
    assert not evaluate(checks(holds, fails), RESULTS, LOG)
    assert not evaluate(checks(fails, holds), RESULTS, LOG)


@pytest.mark.parametrize("field", [{"status": 500}, {"log_matches": "negative"}])
def test_step_without_a_result_does_not_hold(field: dict[str, Any]) -> None:
    assert not evaluate(checks({"step": "later", **field}), RESULTS, LOG)


def test_only_status_is_weak() -> None:
    status = {"step": "pay", "status": 500}
    assert is_weak(checks(status, {"step": "load", "status": 200}))
    assert not is_weak(checks(status, {"log_matches": "negative"}))
    assert not is_weak(checks({**status, "body_contains": "eksi"}))
    assert not is_weak(checks({"step": "load", "exit_code": 1}))
