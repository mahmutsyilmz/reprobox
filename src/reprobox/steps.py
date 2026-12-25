"""Run the steps of a package: one HTTP request or one command each."""

import http.client
import json
import re
import socket
import string
import time
from collections.abc import Mapping
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

from reprobox.mocks import body_bytes, header_fields
from reprobox.package import HttpRequest, Step
from reprobox.process import run_command

_PATH = re.compile(r"\$(\.[^.\[\]]+|\[[0-9]+\])*")
_PATH_PART = re.compile(r"\.([^.\[\]]+)|\[([0-9]+)\]")


class SaveError(Exception):
    """A value to save is not in the answer."""


@dataclass(frozen=True)
class StepResult:
    id: str
    status: int | None  # None if no answer came, and for commands
    body: bytes  # for commands the output, so that values can be saved from it
    exit_code: int | None
    output: str
    error: str | None  # "connection", "timeout" or why the step could not start


def execute_step(step: Step, base_url: str | None, cwd: Path, env: Mapping[str, str]) -> StepResult:
    """Run a step whose variables are replaced; `env` is complete, see child_env."""
    if step.run is not None:
        return _run(step.id, step.run, cwd, env, step.timeout)
    if step.http is None or base_url is None:
        return _failed(step.id, "invalid request: there is no app to send it to")
    return _send(step.id, step.http, base_url, step.timeout)


def _failed(step_id: str, error: str) -> StepResult:
    return StepResult(step_id, None, b"", None, "", error)


def _run(
    step_id: str, argv: list[str], cwd: Path, env: Mapping[str, str], timeout: float
) -> StepResult:
    try:
        result = run_command(argv, cwd, env, timeout)
    except (OSError, ValueError) as error:
        return _failed(step_id, str(error))
    # The same package has to match on every system.
    output = result.output.replace("\r\n", "\n")
    error_name = "timeout" if result.timed_out else None
    return StepResult(step_id, None, output.encode(), result.exit_code, output, error_name)


class _DeadlineSocket(socket.socket):
    """Has one time limit for everything; the usual one starts again with each read."""

    def __init__(self, timeout: float) -> None:
        super().__init__(socket.AF_INET, socket.SOCK_STREAM)
        self._deadline = time.monotonic() + timeout

    def limit(self) -> None:
        left = self._deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError
        self.settimeout(left)

    def sendall(self, *args: Any) -> None:
        self.limit()
        super().sendall(*args)

    def recv_into(self, *args: Any) -> int:
        self.limit()
        return super().recv_into(*args)


def _send(step_id: str, request: HttpRequest, base_url: str, timeout: float) -> StepResult:
    address = urlsplit(base_url)
    host, port = address.hostname or "", address.port or 80
    status, body, error_name = None, b"", None
    with _DeadlineSocket(timeout) as client:
        connection = http.client.HTTPConnection(host, port)
        connection.sock = client
        try:
            client.limit()
            client.connect((host, port))
            # Headers and body are two writes; without this the second can wait for the first to
            # be seen. macOS refuses the option if the app has already closed the connection.
            with suppress(OSError):
                client.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            connection.request(
                request.method.upper(),
                quote(request.path, safe=string.punctuation),
                body=body_bytes(request) or None,
                headers={name: text.encode() for name, text in header_fields(request).items()},
            )
            with connection.getresponse() as response:
                status = response.status
                body = response.read()
        except TimeoutError:
            error_name = "timeout"
        except http.client.IncompleteRead as error:
            body, error_name = error.partial, "connection"
        except (OSError, http.client.HTTPException):
            error_name = "connection"
        except ValueError as error:
            error_name = f"invalid request: {error}"
        finally:
            connection.close()
    return StepResult(step_id, status, body, None, "", error_name)


def extract(path: str, body: bytes) -> str:
    """Return the text, number or boolean at a path such as $.a.b[0]."""
    if not _PATH.fullmatch(path):
        raise SaveError(f"{path!r} is not a path like $.a.b[0]")
    try:
        # Numbers stay as they are written: 1.50 must not become 1.5.
        value: Any = json.loads(body, parse_int=str, parse_float=str)
    except (ValueError, RecursionError) as error:
        raise SaveError(f"{path!r}: the answer is not JSON") from error
    for part in _PATH_PART.finditer(path):
        key, index = part.groups()
        if key is not None and isinstance(value, dict) and key in value:
            value = value[key]
        elif index is not None and isinstance(value, list) and int(index) < len(value):
            value = value[int(index)]
        else:
            raise SaveError(f"{path!r}: the answer has no {part[0]!r} there")
    if isinstance(value, bool):
        return json.dumps(value)
    if isinstance(value, str):
        return value
    raise SaveError(f"{path!r} is not a text, number or boolean")
