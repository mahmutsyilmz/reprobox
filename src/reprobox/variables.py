"""Replace ${NAME} in package values."""

import re
from collections.abc import Mapping
from typing import Any

_REFERENCE = re.compile(r"\$\$\{|\$\{([^}]*)\}")


class MissingVariable(Exception):  # noqa: N818 - the name is fixed by the plan
    def __init__(self, name: str) -> None:
        super().__init__(f"variable is not defined: {name}")
        self.name = name


def expand(value: Any, variables: Mapping[str, str]) -> Any:
    """Return a copy with every ${NAME} replaced; $${ stands for a literal ${."""

    def replacement(match: re.Match[str]) -> str:
        name = match[1]
        if name is None:
            return "${"
        if name not in variables:
            raise MissingVariable(name)
        return variables[name]

    if isinstance(value, str):
        return _REFERENCE.sub(replacement, value)
    if isinstance(value, dict):
        return {key: expand(item, variables) for key, item in value.items()}
    if isinstance(value, list):
        return [expand(item, variables) for item in value]
    return value


def references(value: Any) -> set[str]:
    """Return the names of all variables that `value` needs."""
    if isinstance(value, str):
        return {match[1] for match in _REFERENCE.finditer(value) if match[1] is not None}
    if isinstance(value, dict):
        value = list(value.values())
    if isinstance(value, list):
        return set().union(*map(references, value))
    return set()
