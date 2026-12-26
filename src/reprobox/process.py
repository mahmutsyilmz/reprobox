"""Start commands and apps, and leave none of their processes behind."""

import http.client
import os
import shutil
import socket
import string
import subprocess
import sys
import tempfile
import time
from collections.abc import Mapping
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import IO
from urllib.parse import quote

import psutil

from reprobox.package import Ready

# Everything else stays out, so that secrets of this machine do not reach the app.
_PASSED_ON = [
    "PATH",
    "PATHEXT",
    "SYSTEMROOT",
    "SYSTEMDRIVE",
    "WINDIR",
    "COMSPEC",
    "TEMP",
    "TMP",
    "TMPDIR",
    "HOME",
    "USERPROFILE",
    "APPDATA",
    "LOCALAPPDATA",
    "LANG",
    "LC_ALL",
]

MARK = "REPROBOX_ATTEMPT"  # the variable that tells which attempt a process belongs to
_PATHEXT = ".COM;.EXE;.BAT;.CMD"  # what Windows uses if the variable is missing
_STOP_SECONDS = 3.0
# Windows keeps trying a closed port for 2 s unless the limit is short.
_CONNECT_SECONDS = 0.25
_POLL_SECONDS = 0.05


def child_env(extra: Mapping[str, str]) -> dict[str, str]:
    """Return the complete environment of a child process."""
    passed = {name: os.environ[name] for name in _PASSED_ON if name in os.environ}
    # Output is read as UTF-8, but Python on Windows writes its code page into a file.
    return {**passed, "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8", **extra}


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


class _Tree:
    """A process and everything it started."""

    def __init__(
        self, argv: list[str], cwd: Path, env: Mapping[str, str], output: IO[bytes]
    ) -> None:
        program = _find(argv[0], cwd, env)
        if program is None:
            raise FileNotFoundError(f"command not found: {argv[0]}")
        self.root = subprocess.Popen(  # noqa: S603 - running the package's commands is the job
            [program, *argv[1:]],
            cwd=cwd,
            env=dict(env),
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=subprocess.STDOUT,
            start_new_session=True,  # no effect on Windows
        )
        self._known: set[psutil.Process] = set()

    def descendants(self) -> set[psutil.Process]:
        """Return the live processes below the root, also those whose parent has died."""
        found = {process for process in self._known if _alive(process)}
        if self.root.poll() is None:
            found |= _children(self.root.pid)
        if sys.platform != "win32":
            for pid in psutil.pids():
                with suppress(OSError, psutil.Error):
                    if pid != self.root.pid and os.getsid(pid) == self.root.pid:
                        found.add(psutil.Process(pid))
        for process in tuple(found):
            found |= _children(process.pid)
        # Windows cannot find an orphan later, so whatever was seen once is remembered.
        self._known = {process for process in found if _alive(process)}
        return self._known

    def stop(self) -> None:
        for kill in (False, True):
            for process in self.descendants():
                with suppress(psutil.Error):
                    (process.kill if kill else process.terminate)()
            (self.root.kill if kill else self.root.terminate)()
            deadline = time.monotonic() + _STOP_SECONDS
            while self.descendants() or self.root.poll() is None:
                if time.monotonic() >= deadline:
                    break
                time.sleep(0.02)
            else:
                return


def _find(name: str, cwd: Path, env: Mapping[str, str]) -> str | None:
    """Look up a name on the child's PATH, and a path from the child's folder."""
    # `which` gets one full path at a time: with a bare name it also looks in the current folder
    # of this process on Windows, and before Python 3.12 it adds no extension to a path.
    folders = [""]
    if Path(name).name == name:
        folders = [folder for folder in env.get("PATH", "").split(os.pathsep) if folder]
    suffixes = [""]
    if sys.platform == "win32":
        # A file without a known extension cannot be started; npm puts one next to each .cmd file.
        known = [ext for ext in os.environ.get("PATHEXT", _PATHEXT).split(";") if ext]
        suffixes = known
        if name.lower().endswith(tuple(ext.lower() for ext in known)):
            suffixes = ["", *known]
    for folder in folders:
        for suffix in suffixes:
            if program := shutil.which(f"{cwd.absolute() / folder / name}{suffix}"):
                return program
    return None


def _alive(process: psutil.Process) -> bool:
    # A zombie has ended; only its parent can remove it.
    try:
        return process.is_running() and process.status() != psutil.STATUS_ZOMBIE
    except psutil.Error:
        return False


def _children(pid: int) -> set[psutil.Process]:
    with suppress(psutil.Error):
        return set(psutil.Process(pid).children(recursive=True))
    return set()


def stop_marked(mark: str) -> None:
    """End every process that has this value of MARK in its environment.

    Finds what a command left behind on Windows, where nothing links it to the command. It looks
    at all processes of the system, which takes a while: use it once per attempt.
    """
    deadline = time.monotonic() + _STOP_SECONDS
    while found := [process for process in psutil.process_iter() if _has_mark(process, mark)]:
        for process in found:
            with suppress(psutil.Error):
                process.kill()
        psutil.wait_procs(found, timeout=max(deadline - time.monotonic(), 0))
        # Again, because one of them may have started another one in the meantime.
        if time.monotonic() >= deadline:
            break


def _has_mark(process: psutil.Process, mark: str) -> bool:
    # The processes of other users do not show their environment.
    with suppress(OSError, psutil.Error):
        return process.environ().get(MARK) == mark
    return False


@dataclass(frozen=True)
class CommandResult:
    exit_code: int | None  # None if the time ran out
    output: str
    timed_out: bool


def run_command(
    argv: list[str], cwd: Path, env: Mapping[str, str], timeout: float
) -> CommandResult:
    """Run a command to its end; `env` is complete, see child_env. OSError if it cannot start."""
    # A file, because a pipe stays open for as long as a background process holds it.
    with tempfile.TemporaryFile() as output:
        tree = _Tree(argv, cwd, env, output)
        exit_code = None
        try:
            with suppress(subprocess.TimeoutExpired):
                exit_code = tree.root.wait(timeout)
        finally:
            tree.stop()
        output.seek(0)
        text = output.read().decode("utf-8", errors="replace")
    return CommandResult(exit_code, text, timed_out=exit_code is None)


class AppProcess:
    """The app under test; `env` is complete, see child_env."""

    def __init__(self, argv: list[str], cwd: Path, env: Mapping[str, str], log_path: Path) -> None:
        self._argv = argv
        self._cwd = cwd
        self._env = env
        self._log_path = log_path
        self._tree: _Tree | None = None

    def start(self) -> None:
        """Start the app; OSError if that is not possible."""
        with self._log_path.open("wb") as log:
            self._tree = _Tree(self._argv, self._cwd, self._env, log)

    def wait_ready(self, ready: Ready, port: int) -> bool:
        """Wait until every given condition holds; False if the app ends or the time runs out."""
        deadline = time.monotonic() + ready.timeout
        while self._tree is not None and self._tree.root.poll() is None:
            if (ready.log is None or ready.log in self.log_text()) and (
                ready.http is None or _answers(port, ready.http, deadline)
            ):
                self._tree.descendants()  # remember them in case the app crashes later
                return True
            left = deadline - time.monotonic()
            if left <= 0:
                return False
            time.sleep(min(_POLL_SECONDS, left))
        return False

    def stop(self) -> None:
        """End the app and everything it started; does nothing the second time."""
        if self._tree is not None:
            self._tree.stop()
            self._tree = None

    def log_text(self) -> str:
        if not self._log_path.exists():
            return ""
        return self._log_path.read_text("utf-8", errors="replace")


def _answers(port: int, path: str, deadline: float) -> bool:
    left = deadline - time.monotonic()
    if left <= 0:
        return False
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=min(_CONNECT_SECONDS, left))
    try:
        connection.connect()
        # Only connecting has the short limit; a slow answer is still an answer.
        connection.sock.settimeout(max(deadline - time.monotonic(), 0.01))
        connection.request("GET", quote(path, safe=string.punctuation))
        return connection.getresponse().status < 400
    except (OSError, http.client.HTTPException):
        return False
    finally:
        connection.close()
