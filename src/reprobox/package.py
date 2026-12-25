"""The package format: a folder with a repro.yaml and the data files it names."""

import hashlib
import json
import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Annotated, Any, Literal, Self

import yaml
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    ValidationError,
    model_validator,
)

DEFINITION = "repro.yaml"

# What Windows does not take as a file or folder name: special characters, a dot or space at the
# end (it drops them), and device names, with any extension.
_NOT_ON_WINDOWS = re.compile(
    r"""
    .*[<>:"|?*\x00-\x1f].*
    | .*[. ]
    | (con|prn|aux|nul|conin\$|conout\$|(com|lpt)[0-9\u00b9\u00b2\u00b3])[ ]*(\..*)?
    """,
    re.VERBOSE | re.IGNORECASE | re.DOTALL,
)


class PackageError(Exception):
    """The package cannot be used; the message says which field is wrong."""


def _data_file(name: str) -> str:
    # Checked with Windows rules everywhere, so that a package is valid on every system or on none.
    path = PurePosixPath(name)
    outside = PureWindowsPath(name).anchor or ".." in path.parts
    if outside or "\\" in name or name == "." or str(path) != name:
        raise ValueError(f"{name!r} must be a plain relative path with forward slashes")
    for part in path.parts:
        if _NOT_ON_WINDOWS.fullmatch(part):
            raise ValueError(f"{name!r}: {part!r} is not a valid file name on Windows")
    if name.lower() == DEFINITION:
        raise ValueError(f"{name!r} is reserved for the definition")
    return name


def _distinct(names: list[str]) -> list[str]:
    # Windows and macOS ignore case, and macOS also ignores how an accented letter is composed.
    paths = [PurePosixPath(unicodedata.normalize("NFC", name).casefold()) for name in names]
    for index, path in enumerate(paths):
        for other, name in zip(paths[:index], names, strict=False):
            if path == other or path in other.parents or other in path.parents:
                raise ValueError(
                    f"{name!r} and {names[index]!r} need the same path on some systems"
                )
    return names


def _pattern(text: str) -> str:
    try:
        re.compile(text)
    except (re.error, OverflowError, RecursionError) as error:
        raise ValueError(f"{text!r} is not a valid regular expression: {error}") from error
    return text


Command = Annotated[list[str], Field(min_length=1)]
DataFile = Annotated[str, AfterValidator(_data_file)]
DataFiles = Annotated[list[DataFile], AfterValidator(_distinct)]


class _Model(BaseModel):
    # YAML has NaN and infinity, JSON does not; as a timeout they would mean nothing either.
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


class HttpRequest(_Model):
    method: str = "GET"
    path: str
    headers: dict[str, str] = {}
    # `null` and "no body" are both None here; "json_" in model_fields_set tells them apart.
    json_: JsonValue = Field(default=None, alias="json")
    body: str | None = None


class Step(_Model):
    id: str
    http: HttpRequest | None = None
    run: Command | None = None
    save: dict[str, str] = {}
    keep: bool = False
    timeout: float = 30.0

    @model_validator(mode="after")
    def _one_action(self) -> Self:
        if (self.http is None) == (self.run is None):
            raise ValueError("set exactly one of http and run")
        return self


class Ready(_Model):
    http: str | None = None
    log: str | None = None
    timeout: float = 20.0


class App(_Model):
    start: Command
    ready: Ready
    env: dict[str, str] = {}
    copy_: bool = Field(default=False, alias="copy")


class MockRoute(_Model):
    method: str = "GET"
    path: str
    status: int = 200
    headers: dict[str, str] = {}
    json_: JsonValue = Field(default=None, alias="json")  # see HttpRequest.json_
    body: str | None = None
    keep: bool = False


class Check(_Model):
    step: str | None = None
    status: int | None = None
    body_contains: str | None = None
    log_matches: Annotated[str, AfterValidator(_pattern)] | None = None
    exit_code: int | None = None

    @model_validator(mode="after")
    def _has_condition(self) -> Self:
        about_step = {
            "status": self.status,
            "body_contains": self.body_contains,
            "exit_code": self.exit_code,
        }
        given = [name for name, value in about_step.items() if value is not None]
        if given and self.step is None:
            raise ValueError(f"{given[0]} needs a step")
        if not given and self.log_matches is None:
            raise ValueError("set at least one of status, body_contains, exit_code, log_matches")
        return self


class Package(_Model):
    format: Literal[1]
    name: str
    source: dict[str, JsonValue] = {}
    app: App | None = None
    files: DataFiles = []
    setup: list[Command] = []
    mocks: dict[str, list[MockRoute]] = {}
    steps: list[Step]
    failure: Annotated[list[Check], Field(min_length=1)]
    expect: list[Check] = []

    @model_validator(mode="after")
    def _references(self) -> Self:
        known: set[str] = set()
        for step in self.steps:
            if step.id in known:
                raise ValueError(f"steps: id {step.id!r} is used more than once")
            if step.http is not None and self.app is None:
                raise ValueError(f"steps: {step.id!r} uses http, which needs app")
            known.add(step.id)
        for field, checks in (("failure", self.failure), ("expect", self.expect)):
            for check in checks:
                if check.step is not None and check.step not in known:
                    raise ValueError(f"{field}: there is no step {check.step!r}")
        return self


@dataclass(frozen=True)
class Bundle:
    """A package in memory: the validated definition and the contents of its files."""

    spec: Package
    files: Mapping[str, bytes]


def _describe(error: ValidationError) -> str:
    lines = []
    for item in error.errors(include_url=False, include_input=False):
        where = ".".join(str(part) for part in item["loc"])
        message = item["msg"].removeprefix("Value error, ")
        lines.append(f"{where}: {message}" if where else message)
    return "\n".join(lines)


def _read_definition(path: Path) -> Package:
    try:
        raw = yaml.safe_load(path.read_text("utf-8"))
    except (OSError, ValueError, yaml.YAMLError) as error:
        raise PackageError(f"{path}: {error}") from error
    except RecursionError as error:
        raise PackageError(f"{path}: nested too deeply") from error
    if not isinstance(raw, dict):
        raise PackageError(f"{path}: must be a mapping of fields")
    # Checked first: a newer format would otherwise be reported as a list of unknown fields.
    if raw.get("format", 1) != 1:
        raise PackageError(f"{path}: format {raw['format']} is not supported")
    try:
        return Package.model_validate(raw)
    except ValidationError as error:
        raise PackageError(f"{path}: {_describe(error)}") from error


def _read_file(root: Path, name: str) -> bytes:
    try:
        path = (root / name).resolve()
        if not path.is_relative_to(root.resolve()):
            raise PackageError(f"files: {name!r} links to a file outside the package")
        return path.read_bytes()
    except (OSError, ValueError) as error:
        raise PackageError(f"files: cannot read {name!r} from the package: {error}") from error


def load_bundle(path: Path) -> Bundle:
    spec = _read_definition(path / DEFINITION)
    return Bundle(spec, {name: _read_file(path, name) for name in spec.files})


def _definition(bundle: Bundle) -> dict[str, Any]:
    # Only what was given is written: this keeps `json: null` apart from no json at all.
    return bundle.spec.model_dump(by_alias=True, exclude_unset=True)


class _Dumper(yaml.SafeDumper):
    """Writes text so that reading it back gives the same text."""


def _represent_text(dumper: yaml.SafeDumper, text: str) -> yaml.ScalarNode:
    # PyYAML writes U+0085 as it is but reads it as a line break; only double quotes escape it.
    style = '"' if "\x85" in text else None
    return dumper.represent_scalar("tag:yaml.org,2002:str", text, style=style)


_Dumper.add_representer(str, _represent_text)


def save_bundle(bundle: Bundle, path: Path) -> None:
    text = yaml.dump(
        _definition(bundle), Dumper=_Dumper, sort_keys=False, allow_unicode=True, width=1000
    )
    try:
        path.mkdir(parents=True)
    except FileExistsError as error:
        raise PackageError(f"{path} already exists") from error
    for name, content in bundle.files.items():
        target = path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    (path / DEFINITION).write_text(text, "utf-8", newline="\n")


def digest(bundle: Bundle) -> str:
    """Identify the definition and the file contents, whatever order the fields are in."""
    contents = {name: hashlib.sha256(data).hexdigest() for name, data in bundle.files.items()}
    text = json.dumps({"spec": _definition(bundle), "files": contents}, sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()
