"""Command line entry point."""

import argparse
import sys
from pathlib import Path
from typing import NoReturn, TextIO

from reprobox import __version__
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
from reprobox.runner import Outcome, RunReport, run_many
from reprobox.trust import add_trust, is_trusted

EXIT_OK = 0
EXIT_NOT_REPRODUCED = 1
EXIT_UNCLEAR = 2  # unstable or unresolved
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


def _build_parser() -> argparse.ArgumentParser:
    parser = _Parser(prog="repro", description="Reproduce and shrink application bugs.")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    commands = parser.add_subparsers(dest="command", metavar="command")

    init = commands.add_parser("init", help="create a package to fill in")
    init.add_argument("path", type=Path, help="folder to create")

    run = commands.add_parser("run", help="try to reproduce the failure of a package")
    run.add_argument("package", type=Path, help="folder of the package")
    run.add_argument("--app", type=Path, default=Path(), help="folder of the app (default: .)")
    run.add_argument("--times", type=_count, default=10, help="attempts (default: 10)")
    run.add_argument(
        "--yes", action="store_true", help="run the commands of the package without asking"
    )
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
    try:
        add_trust(identity)
    except OSError as error:
        _say(f"warning: cannot remember this answer: {error}", sys.stderr)
    return True


def _report(report: RunReport) -> int:
    count = f"{report.reproduced}/{len(report.attempts)}"
    if report.stable:
        _say(f"REPRODUCED {count}", sys.stdout)
        return EXIT_OK
    if report.reproduced:
        _say(f"UNSTABLE {count}", sys.stdout)
        return EXIT_UNCLEAR
    for attempt in report.attempts:
        if attempt.outcome is Outcome.UNRESOLVED:
            _say(f"UNRESOLVED: {attempt.reason}", sys.stdout)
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


def _run(package: Path, app_dir: Path, times: int, yes: bool) -> int:
    try:
        bundle = load_bundle(package)
    except PackageError as error:
        return _fail(str(error))
    if not app_dir.is_dir():
        return _fail(f"--app: {app_dir} is not a folder")
    if is_weak(bundle.spec.failure):
        _say("warning: failure only checks the status code", sys.stderr)
    if not _may_run(bundle, app_dir.absolute(), yes):
        return EXIT_USAGE
    try:
        report = run_many(bundle, app_dir, times)
    except KeyboardInterrupt:
        _say("UNRESOLVED: interrupted", sys.stdout)
        return EXIT_UNCLEAR
    except Exception as error:
        # Python would exit with 1, which means "not reproduced".
        _say(f"UNRESOLVED: {type(error).__name__}: {error}", sys.stdout)
        return EXIT_UNCLEAR
    return _report(report)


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
    parser.print_help(sys.stderr)
    return EXIT_USAGE
