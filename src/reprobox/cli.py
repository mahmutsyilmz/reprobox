"""Command line entry point."""

import argparse
import sys
from collections.abc import Callable
from pathlib import Path
from typing import NoReturn, TextIO

from reprobox import __version__
from reprobox.minimize.engine import Budget, Size, minimize
from reprobox.oracle import is_weak
from reprobox.package import (
    DEFINITION,
    Bundle,
    Package,
    PackageError,
    digest,
    load_bundle,
    save_bundle,
)
from reprobox.runner import Outcome, RunReport, attempt, run_many
from reprobox.trust import add_trust, is_trusted

EXIT_OK = 0
EXIT_NOT_REPRODUCED = 1
EXIT_UNCLEAR = 2  # unstable, unresolved or stopped early
EXIT_USAGE = 3  # also an invalid package and one that is not trusted

_TEMPLATE = {
    "format": 1,
    "app": {
        "start": ["python", "app.py"],
        "ready": {"http": "/health"},
        "env": {"PORT": "${PORT}"},
    },
    "steps": [{"id": "first", "http": {"method": "GET", "path": "/"}}],
    "failure": [
        {"step": "first", "status": 500},
        {"log_matches": "text of the error in the log"},
    ],
}

_SIZE_LABELS = {"steps": "steps", "mocks": "mock answers", "files": "files", "lines": "lines"}


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        # argparse exits with 2, which `repro` reserves for "unstable or unresolved".
        self.print_usage(sys.stderr)
        self.exit(EXIT_USAGE, f"{self.prog}: error: {message}\n")


def _count(text: str) -> int:
    # argparse would name this function in its own message for a ValueError.
    message = f"must be a whole number of at least 1, not {text!r}"
    try:
        number = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(message) from None
    if number < 1:
        raise argparse.ArgumentTypeError(message)
    return number


def _add_common(command: argparse.ArgumentParser) -> None:
    command.add_argument("package", type=Path, help="folder of the package")
    command.add_argument("--app", type=Path, default=Path(), help="folder of the app (default: .)")
    command.add_argument(
        "--yes", action="store_true", help="run the commands of the package without asking"
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = _Parser(prog="repro", description="Reproduce and shrink application bugs.")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    commands = parser.add_subparsers(dest="command", metavar="command")

    init = commands.add_parser("init", help="create a package to fill in")
    init.add_argument("path", type=Path, help="folder to create")

    run = commands.add_parser("run", help="try to reproduce the failure of a package")
    _add_common(run)
    run.add_argument("--times", type=_count, default=10, help="attempts (default: 10)")

    shrink = commands.add_parser("minimize", help="remove what the failure does not need")
    _add_common(shrink)
    shrink.add_argument(
        "--out", type=Path, help="folder to create (default: <name>.min.repro next to the package)"
    )
    shrink.add_argument("--max-runs", type=_count, help="stop shrinking after this many attempts")
    shrink.add_argument("--max-time", type=_count, help="stop shrinking after this many seconds")
    return parser


def _say(text: str, stream: TextIO) -> None:
    """Write a line; what a terminal would act on or cannot show is written as an escape."""
    visible = "".join(
        char if char.isprintable() or char == "\n" else ascii(char)[1:-1] for char in text
    )
    encoding = stream.encoding or "utf-8"
    print(visible.encode(encoding, "backslashreplace").decode(encoding), file=stream, flush=True)


def _fail(message: str) -> int:
    _say(f"error: {message}", sys.stderr)
    return EXIT_USAGE


def _show_commands(spec: Package, app_dir: Path) -> None:
    # As Python lists: they show where an argument ends and escape line breaks.
    lines = [f"setup: {command}" for command in spec.setup]
    if spec.app is not None:
        lines.append(f"start: {spec.app.start}")
        # A variable such as LD_PRELOAD can run code as well.
        lines += [f"env: {name!r} = {value!r}" for name, value in spec.app.env.items()]
    lines += [f"step {step.id!r}: {step.run}" for step in spec.steps if step.run is not None]
    _say(f"This package is not trusted yet. It runs these commands in {app_dir}:", sys.stderr)
    for line in lines:
        _say(f"  {line}", sys.stderr)


def _may_run(bundle: Bundle, app_dir: Path, yes: bool) -> bool:
    identity = digest(bundle)
    if is_trusted(identity):
        return True
    _show_commands(bundle.spec, app_dir)
    if yes:
        return True
    if sys.stdin is None or sys.stdin.closed or not sys.stdin.isatty():
        _fail("there is no terminal to ask on; use --yes if you trust the package")
        return False
    print("Run them? [y/N] ", end="", file=sys.stderr, flush=True)
    try:
        answer = sys.stdin.readline()
    except KeyboardInterrupt:
        print(file=sys.stderr)  # the question has no line break of its own
        answer = ""
    if answer.strip().lower() not in ("y", "yes"):
        _fail("the package is not trusted")
        return False
    _remember(identity)
    return True


def _remember(identity: str) -> None:
    try:
        add_trust(identity)
    except OSError as error:
        _say(f"warning: cannot remember that this package is trusted: {error}", sys.stderr)


def _report(report: RunReport) -> int:
    count = f"{report.reproduced}/{len(report.attempts)}"
    if report.stable:
        _say(f"REPRODUCED {count}", sys.stdout)
        return EXIT_OK
    if report.reproduced:
        _say(f"UNSTABLE {count}", sys.stdout)
        return EXIT_UNCLEAR
    for item in report.attempts:
        if item.outcome is Outcome.UNRESOLVED:
            _say(f"UNRESOLVED: {item.reason}", sys.stdout)
            return EXIT_UNCLEAR
    _say(f"NOT REPRODUCED {count}", sys.stdout)
    return EXIT_NOT_REPRODUCED


def _init(path: Path) -> int:
    spec = Package.model_validate({**_TEMPLATE, "name": path.name.removesuffix(".repro")})
    try:
        save_bundle(Bundle(spec, {}), path)
    except (PackageError, OSError) as error:
        return _fail(str(error))
    _say(f"created {path}; now describe the bug in {path / DEFINITION}", sys.stdout)
    return EXIT_OK


def _open(package: Path, app_dir: Path, yes: bool) -> Bundle | None:
    """Load a package that may run; None if it may not, which the user has then been told."""
    try:
        bundle = load_bundle(package)
    except PackageError as error:
        _fail(str(error))
        return None
    if not app_dir.is_dir():
        _fail(f"--app: {app_dir} is not a folder")
        return None
    if is_weak(bundle.spec.failure):
        _say("warning: failure only checks the status code", sys.stderr)
    return bundle if _may_run(bundle, app_dir.absolute(), yes) else None


def _guarded(action: Callable[[], int]) -> int:
    try:
        return action()
    except KeyboardInterrupt:
        _say("UNRESOLVED: interrupted", sys.stdout)
    except Exception as error:
        # Python would exit with 1, which means "not reproduced".
        _say(f"UNRESOLVED: {type(error).__name__}: {error}", sys.stdout)
    return EXIT_UNCLEAR


def _run(package: Path, app_dir: Path, times: int, yes: bool) -> int:
    bundle = _open(package, app_dir, yes)
    if bundle is None:
        return EXIT_USAGE
    return _guarded(lambda: _report(run_many(bundle, app_dir, times)))


def _minimize(package: Path, app_dir: Path, out: Path | None, budget: Budget, yes: bool) -> int:
    if out is None:
        # "." and ".." do not say what the folder is called.
        named = package if package.name not in ("", "..") else package.resolve()
        out = named.with_name(f"{named.name.removesuffix('.repro')}.min.repro")
    # Before the work and not only after it.
    if out.exists() or out.is_symlink():
        return _fail(f"{out} already exists")
    bundle = _open(package, app_dir, yes)
    if bundle is None:
        return EXIT_USAGE
    return _guarded(lambda: _shrink(bundle, app_dir, out, budget))


def _shrink(bundle: Bundle, app_dir: Path, out: Path, budget: Budget) -> int:
    report = run_many(bundle, app_dir)
    if not report.stable:
        _report(report)
        _say("error: not minimized: the failure must happen in every attempt", sys.stderr)
        return EXIT_UNCLEAR

    shown = None

    def show_progress(size: Size, runs: int) -> None:
        nonlocal shown
        if size != shown:
            shown = size
            _say(f"{runs} runs: {_sizes(size)}", sys.stderr)

    result = minimize(
        bundle,
        lambda candidate: attempt(candidate, app_dir).outcome is Outcome.REPRODUCED,
        budget,
        show_progress,
    )
    _say("checking the result", sys.stderr)
    report = run_many(result.bundle, app_dir)
    if not report.stable:
        _report(report)
        _say("error: the smaller package does not always fail; nothing was written", sys.stderr)
        return EXIT_UNCLEAR
    try:
        save_bundle(result.bundle, out)
    except (PackageError, OSError) as error:
        return _fail(str(error))
    # The user has agreed to its commands: they are those of the original.
    _remember(digest(result.bundle))
    _say(f"{_sizes(result.before, result.after)}, {result.runs} runs", sys.stdout)
    _say(f"written: {out}", sys.stdout)
    if not result.complete:
        _say("not guaranteed minimal", sys.stdout)
        return EXIT_UNCLEAR
    return EXIT_OK


def _sizes(before: Size, after: Size | None = None) -> str:
    """Name what the package has, or had `before`, with the numbers."""
    parts = []
    for field, label in _SIZE_LABELS.items():
        old = getattr(before, field)
        new = "" if after is None else f" -> {getattr(after, field)}"
        if old or field == "steps":
            parts.append(f"{label} {old}{new}")
    return ", ".join(parts)


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as stop:
        return stop.code if isinstance(stop.code, int) else EXIT_OK
    if args.command == "init":
        return _init(args.path)
    if args.command == "run":
        return _run(args.package, args.app, args.times, args.yes)
    if args.command == "minimize":
        budget = Budget(args.max_runs, args.max_time)
        return _minimize(args.package, args.app, args.out, budget, args.yes)
    parser.print_help(sys.stderr)
    return EXIT_USAGE
