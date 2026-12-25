"""Decide whether what happened is the failure that the package describes."""

import re
from collections.abc import Mapping, Sequence

from reprobox.package import Check
from reprobox.steps import StepResult


def evaluate(checks: Sequence[Check], results: Mapping[str, StepResult], log: str) -> bool:
    """Tell whether every field of every check holds."""
    texts = [log, *(result.output for result in results.values())]
    return all(_holds(check, results, texts) for check in checks)


def _holds(check: Check, results: Mapping[str, StepResult], texts: Sequence[str]) -> bool:
    if check.log_matches is not None:
        pattern = re.compile(check.log_matches)
        if not any(pattern.search(text) for text in texts):
            return False
    if check.step is None:
        return True
    result = results.get(check.step)
    return (
        result is not None
        and check.status in (None, result.status)
        and check.exit_code in (None, result.exit_code)
        and (check.body_contains is None or check.body_contains.encode() in result.body)
    )


def is_weak(checks: Sequence[Check]) -> bool:
    """Tell whether only status codes are checked, which another failure can also give."""
    return all(
        check.body_contains is None and check.log_matches is None and check.exit_code is None
        for check in checks
    )
