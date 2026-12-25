"""Run a package from a clean start and tell whether its failure happened."""

import os
import shutil
import sys
import tempfile
import time
import uuid
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path

from reprobox.mocks import MockServer
from reprobox.oracle import evaluate
from reprobox.package import App, Bundle, Step
from reprobox.process import (
    MARK,
    AppProcess,
    child_env,
    free_port,
    run_command,
    stop_marked,
)
from reprobox.steps import SaveError, StepResult, execute_step, extract
from reprobox.variables import MissingVariable, expand

_SETUP_SECONDS = 120.0
_SETTLE_SECONDS = 0.2  # for what the app still logs after its last answer
_CLEANUP_SECONDS = 3.0


class Outcome(Enum):
    REPRODUCED = "reproduced"
    NOT_REPRODUCED = "not_reproduced"
    UNRESOLVED = "unresolved"


@dataclass(frozen=True)
class Attempt:
    outcome: Outcome
    reason: str  # why it is unresolved, otherwise empty
    results: Mapping[str, StepResult]  # of the steps that ran, also the one that went wrong
    log: str  # what the app wrote
    never_ready: bool = False  # the app started, but did not get ready


@dataclass(frozen=True)
class RunReport:
    attempts: tuple[Attempt, ...]
    reproduced: int
    stable: bool  # every attempt reproduced the failure


class _Unresolved(Exception):  # noqa: N818 - an outcome, not an error of this program
    """Something went wrong that says nothing about the failure."""


def _with_last_line(reason: str, output: str) -> str:
    """Add the last line that is not blank: most programs say there what went wrong."""
    last = output.strip().rpartition("\n")[2].strip()
    return f"{reason}: {last}" if last else reason


@contextmanager
def _blame(what: str) -> Iterator[None]:
    """Name the part of the package that could not be used."""
    try:
        yield
    except (MissingVariable, SaveError, OSError, ValueError) as error:
        raise _Unresolved(f"{what}: {error}") from error


@dataclass
class _Run:
    """The state of one attempt."""

    bundle: Bundle
    app_dir: Path
    root: Path
    variables: dict[str, str] = field(default_factory=dict)
    results: dict[str, StepResult] = field(default_factory=dict)
    log: str = ""
    never_ready: bool = False
    mark: str = field(default_factory=lambda: uuid.uuid4().hex)

    def execute(self) -> None:
        mocks: list[MockServer] = []
        try:
            for name, routes in self.bundle.spec.mocks.items():
                server = MockServer(routes)
                with _blame(f"mock {name!r}"):
                    self.variables[f"mock.{name}"] = server.start()
                mocks.append(server)
            # After the mocks have theirs, so that none of them can take it.
            port = free_port()
            self.variables["PORT"] = str(port)
            self._prepare_folders()
            self._run_app(port)
        finally:
            for server in mocks:
                server.stop()

    def _prepare_folders(self) -> None:
        work = self.root / "work"
        self.variables["WORK"] = str(work)
        with _blame("files"):
            work.mkdir()
            for name, content in self.bundle.files.items():
                target = work / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(content)
        app = self.bundle.spec.app
        if app is not None and app.copy_:
            with _blame("app: cannot copy its folder"):
                copy = self.root / "app"
                _copy_app(self.app_dir, copy)
                self.app_dir = copy

    def _run_app(self, port: int) -> None:
        app = self.bundle.spec.app
        if app is None:
            env = self._env({})
            self._run_setup(env)
            self._run_steps(None, env)
            return
        with _blame("app"):
            app = App.model_validate(
                expand(app.model_dump(by_alias=True, exclude_unset=True), self.variables)
            )
        env = self._env(app.env)
        self._run_setup(env)
        process = AppProcess(app.start, self.app_dir, env, self.root / "app.log")
        try:
            with _blame("app"):
                process.start()
            if not process.wait_ready(app.ready, port):
                self.never_ready = True
                raise _Unresolved(_with_last_line("app: not ready", process.log_text()))
            try:
                self._run_steps(f"http://127.0.0.1:{port}", env)
            finally:
                time.sleep(_SETTLE_SECONDS)
        finally:
            process.stop()
            self.log = process.log_text()

    def _env(self, extra: Mapping[str, str]) -> dict[str, str]:
        return {**child_env(extra), MARK: self.mark}

    def _run_setup(self, env: Mapping[str, str]) -> None:
        for number, command in enumerate(self.bundle.spec.setup, 1):
            what = f"setup command {number}"
            with _blame(what):
                argv = expand(command, self.variables)
                result = run_command(argv, self.app_dir, env, _SETUP_SECONDS)
            if result.timed_out:
                raise _Unresolved(f"{what}: timeout")
            if result.exit_code != 0:
                reason = f"{what}: exit code {result.exit_code}"
                raise _Unresolved(_with_last_line(reason, result.output))

    def _run_steps(self, base_url: str | None, env: Mapping[str, str]) -> None:
        for step in self.bundle.spec.steps:
            with _blame(f"step {step.id!r}"):
                result = execute_step(self._expanded(step), base_url, self.app_dir, env)
                self.results[step.id] = result
                if result.error is not None:
                    raise _Unresolved(f"step {step.id!r}: {result.error}")
                for name, path in step.save.items():
                    self.variables[name] = extract(path, result.body)

    def _expanded(self, step: Step) -> Step:
        # Only what was given is passed on: this keeps `json: null` apart from no json at all.
        fields = step.model_dump(by_alias=True, exclude_unset=True)
        for action in ("http", "run"):
            if action in fields:
                fields[action] = expand(fields[action], self.variables)
        return Step.model_validate(fields)


def _copy_app(source: Path, copy: Path) -> None:
    """Copy a folder; links into it lead into the copy, all others to where they led before."""
    # Links stay links: the tools in node_modules/.bin find their files through them.
    shutil.copytree(source, copy, symlinks=True)
    inside = os.path.realpath(source)
    for folder, folders, files in os.walk(copy):
        for link in (Path(folder, name) for name in (*folders, *files)):
            if not link.is_symlink():
                continue
            original = source / link.relative_to(copy)
            target = Path(os.path.realpath(original))
            if target.is_relative_to(inside):
                target = copy / target.relative_to(inside)
            link.unlink()
            link.symlink_to(target, target_is_directory=original.is_dir())


@contextmanager
def _temporary_folder() -> Iterator[Path]:
    folder = tempfile.TemporaryDirectory(prefix="repro-", ignore_cleanup_errors=True)
    try:
        yield Path(folder.name)
    finally:
        # Windows can hold a file for a moment after its process has ended.
        deadline = time.monotonic() + _CLEANUP_SECONDS
        folder.cleanup()
        while Path(folder.name).exists() and time.monotonic() < deadline:
            time.sleep(0.05)
            folder.cleanup()


def attempt(bundle: Bundle, app_dir: Path) -> Attempt:
    """Run the package once; nothing of it is left behind, whatever happens."""
    reason = ""
    with _temporary_folder() as root:
        run = _Run(bundle, app_dir.absolute(), root)
        try:
            run.execute()
        except _Unresolved as error:
            reason = str(error)
        finally:
            if sys.platform == "win32":  # elsewhere the session of a command finds them
                stop_marked(run.mark)
    # First of all the failure itself: it may be the very thing that ended the attempt.
    if evaluate(bundle.spec.failure, run.results, run.log):
        return Attempt(Outcome.REPRODUCED, "", run.results, run.log)
    outcome = Outcome.UNRESOLVED if reason else Outcome.NOT_REPRODUCED
    return Attempt(outcome, reason, run.results, run.log, run.never_ready)


def run_many(bundle: Bundle, app_dir: Path, times: int = 10) -> RunReport:
    """Repeat the attempt, each time from a clean start.

    An app that does not get ready the first time is not tried again: each try can take long.
    """
    attempts: list[Attempt] = []
    while len(attempts) < times:
        attempts.append(attempt(bundle, app_dir))
        if attempts[0].never_ready:
            break
    reproduced = sum(item.outcome is Outcome.REPRODUCED for item in attempts)
    return RunReport(tuple(attempts), reproduced, stable=0 < reproduced == len(attempts))
