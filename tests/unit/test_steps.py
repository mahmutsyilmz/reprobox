import json
import socket
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import suppress
from pathlib import Path
from typing import Any

import pytest

from reprobox.package import Step
from reprobox.process import child_env, free_port
from reprobox.steps import SaveError, StepResult, execute_step, extract

OK = b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok"


class App:
    """Answers one request with exactly the given bytes and keeps what it received."""

    def __init__(self, answer: bytes, pause: float, hold: bool) -> None:
        self.received = b""
        self._answer, self._pause, self._hold = answer, pause, hold
        self._done = threading.Event()
        self._listener = socket.create_server(("127.0.0.1", 0))
        self.url = f"http://127.0.0.1:{self._listener.getsockname()[1]}"
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        with suppress(OSError):
            client, _ = self._listener.accept()
            with client:
                self._read(client)
                pieces = [self._answer]
                if self._pause:
                    pieces = [bytes([byte]) for byte in self._answer]
                for piece in pieces:
                    client.sendall(piece)
                    if self._done.wait(self._pause):
                        return
                if self._hold:
                    self._done.wait(10)

    def _read(self, client: socket.socket) -> None:
        while b"\r\n\r\n" not in self.received:
            self.received += self._more(client)
        size = int(self.headers.get("content-length", "0"))
        while len(self.body) < size:
            self.received += self._more(client)

    def _more(self, client: socket.socket) -> bytes:
        if data := client.recv(65536):
            return data
        raise ConnectionError("the client has gone")

    @property
    def line(self) -> str:
        return self.received.partition(b"\r\n")[0].decode()

    @property
    def headers(self) -> dict[str, str]:
        lines = self.received.partition(b"\r\n\r\n")[0].decode().split("\r\n")[1:]
        pairs = [line.partition(": ") for line in lines]
        assert len({name.lower() for name, _, _ in pairs}) == len(pairs), "repeated header"
        return {name.lower(): text for name, _, text in pairs}

    @property
    def body(self) -> bytes:
        return self.received.partition(b"\r\n\r\n")[2]

    def close(self) -> None:
        self._done.set()
        self._listener.close()
        self._thread.join(5)


StartApp = Callable[..., App]


@pytest.fixture
def start_app() -> Iterator[StartApp]:
    apps: list[App] = []

    def start(answer: bytes = OK, pause: float = 0, hold: bool = False) -> App:
        apps.append(App(answer, pause, hold))
        return apps[-1]

    yield start
    for app in apps:
        app.close()


def http_step(url: str | None, timeout: float = 10, **http: Any) -> StepResult:
    step = Step.model_validate({"id": "go", "http": {"path": "/", **http}, "timeout": timeout})
    return execute_step(step, url, Path(), {})


def run_step(cwd: Path, *argv: str, timeout: float = 30) -> StepResult:
    step = Step.model_validate({"id": "go", "run": argv, "timeout": timeout})
    return execute_step(step, None, cwd, child_env({"CITY": "Iğdır"}))


# http


def test_http_step_gives_status_and_body(start_app: StartApp) -> None:
    app = start_app(b"HTTP/1.1 409 Conflict\r\nContent-Length: 4\r\n\r\nno\xff!")
    assert http_step(app.url, path="/cart?a=1&b=%20") == StepResult(
        id="go", status=409, body=b"no\xff!", exit_code=None, output="", error=None
    )
    assert app.line == "GET /cart?a=1&b=%20 HTTP/1.1"
    assert app.body == b""
    assert "content-length" not in app.headers


def test_json_is_sent_with_its_content_type(start_app: StartApp) -> None:
    app = start_app()
    http_step(app.url, method="post", json={"sku": "ğ", "qty": 2})
    assert app.line == "POST / HTTP/1.1"
    assert app.headers["content-type"] == "application/json"
    assert json.loads(app.body) == {"sku": "ğ", "qty": 2}


def test_null_json_is_sent(start_app: StartApp) -> None:
    app = start_app()
    http_step(app.url, method="POST", json=None)
    assert app.body == b"null"
    assert app.headers["content-type"] == "application/json"


def test_given_content_type_is_kept(start_app: StartApp) -> None:
    app = start_app()
    http_step(app.url, method="POST", json={}, headers={"content-type": "application/hal+json"})
    assert app.headers["content-type"] == "application/hal+json"


def test_text_path_and_headers_are_utf8(start_app: StartApp) -> None:
    app = start_app()
    http_step(app.url, method="PUT", path="/şehir a", headers={"X-City": "Iğdır"}, body="şişe")
    assert app.line == "PUT /%C5%9Fehir%20a HTTP/1.1"
    assert app.headers["x-city"] == "Iğdır"
    assert app.body.decode() == "şişe"
    assert "content-type" not in app.headers


def test_length_always_fits_the_body(start_app: StartApp) -> None:
    # A recorded request brings its own framing, which is wrong once the body has been shrunk.
    app = start_app()
    recorded = {"content-length": "1", "Transfer-Encoding": "chunked"}
    http_step(app.url, method="POST", headers=recorded, body="short")
    assert app.body == b"short"
    assert app.headers["content-length"] == "5"
    assert "transfer-encoding" not in app.headers


def test_redirect_is_not_followed(start_app: StartApp) -> None:
    app = start_app(b"HTTP/1.1 302 Found\r\nLocation: /next\r\nContent-Length: 0\r\n\r\n")
    result = http_step(app.url)
    assert (result.status, result.error) == (302, None)


@pytest.mark.parametrize("answer", [b"", b"not http\r\n\r\n"])
def test_lost_connection_is_an_error(start_app: StartApp, answer: bytes) -> None:
    result = http_step(start_app(answer).url)
    assert (result.status, result.error) == (None, "connection")


def test_closed_port_is_a_connection_error() -> None:
    result = http_step(f"http://127.0.0.1:{free_port()}")
    assert (result.status, result.error) == (None, "connection")


def test_what_arrived_before_the_connection_was_lost_is_kept(start_app: StartApp) -> None:
    app = start_app(b"HTTP/1.1 500 Oops\r\nContent-Length: 99\r\n\r\nnegative")
    result = http_step(app.url)
    assert (result.status, result.body, result.error) == (500, b"negative", "connection")


def test_no_answer_in_time_is_a_timeout(start_app: StartApp) -> None:
    result = http_step(start_app(b"", hold=True).url, timeout=0.3)
    assert (result.status, result.error) == (None, "timeout")


def test_timeout_covers_the_whole_answer(start_app: StartApp) -> None:
    # Each byte comes in time, all of them together do not.
    app = start_app(b"HTTP/1.1 200 OK\r\nContent-Length: 999\r\n\r\n", pause=0.1)
    started = time.monotonic()
    assert http_step(app.url, timeout=0.5).error == "timeout"
    assert time.monotonic() - started < 2


def test_request_that_cannot_be_sent_is_an_error(start_app: StartApp) -> None:
    error = http_step(start_app().url, headers={"X-A": "one\r\ntwo"}).error
    assert error is not None
    assert error.startswith("invalid request: ")


# run


def test_run_step_gives_exit_code_and_output(tmp_path: Path) -> None:
    code = (
        "import os, pathlib, sys;"
        "text = pathlib.Path.cwd().name + ' ' + os.environ['CITY'];"
        "sys.stdout.buffer.write(text.encode()); sys.exit(3)"
    )
    folder = tmp_path / "iş yeri"
    folder.mkdir()
    result = run_step(folder, sys.executable, "-c", code)
    assert (result.id, result.status, result.error) == ("go", None, None)
    assert (result.exit_code, result.output) == (3, "iş yeri Iğdır")


def test_run_output_has_the_same_line_ends_everywhere(tmp_path: Path) -> None:
    code = r"import sys; sys.stdout.buffer.write(b'one\r\ntwo\n')"
    assert run_step(tmp_path, sys.executable, "-c", code).output == "one\ntwo\n"


def test_value_can_be_saved_from_run_output(tmp_path: Path) -> None:
    code = "print('{\"id\": 7}')"
    assert extract("$.id", run_step(tmp_path, sys.executable, "-c", code).body) == "7"


def test_run_step_that_takes_too_long_is_a_timeout(tmp_path: Path) -> None:
    code = "import time; print('begun', flush=True); time.sleep(60)"
    result = run_step(tmp_path, sys.executable, "-c", code, timeout=2)
    assert (result.exit_code, result.error) == (None, "timeout")
    assert result.output == "begun\n"


def test_command_that_cannot_start_is_an_error(tmp_path: Path) -> None:
    result = run_step(tmp_path, "no-such-command")
    assert (result.exit_code, result.error) == (None, "command not found: no-such-command")


# extract


@pytest.mark.parametrize(
    ("path", "text"),
    [
        ("$.a.b[0]", "first"),
        ("$.a.b[1]", "7"),
        ("$.a.b[2][0]", "1.50"),
        ("$.ürün-no", "ş"),
        ("$.big", "12345678901234567890123"),
        ("$.yes", "true"),
    ],
)
def test_extract_gives_text(path: str, text: str) -> None:
    body = """{"a": {"b": ["first", 7, [1.50]]}, "ürün-no": "ş",
               "big": 12345678901234567890123, "yes": true}"""
    assert extract(path, body.encode()) == text


def test_extract_from_a_list() -> None:
    assert extract("$[1].id", b'[{"id": 1}, {"id": 2}]') == "2"


@pytest.mark.parametrize(
    "path",
    [
        "$.x",
        "$.a.x",
        "$.a[0]",
        "$.b[2]",
        "$.b.0",
        "$.t[0]",
        "$.a",
        "$.b",
        "$.none",
        "a",
        "$a",
        "$.",
        "$..a",
        "$.b[-1]",
        "$.b[*]",
        "$.b[0",
        "",
        "$.t ",
    ],
)
def test_extract_without_a_value_is_an_error(path: str) -> None:
    with pytest.raises(SaveError) as caught:
        extract(path, b'{"a": {"c": 1}, "b": [1, 2], "t": "text", "none": null}')
    assert repr(path) in str(caught.value)


@pytest.mark.parametrize("body", [b"", b"<html>", b"\xff\xfe\xff", b"[" * 200_000])
def test_extract_from_something_else_than_json_is_an_error(body: bytes) -> None:
    with pytest.raises(SaveError, match="not JSON"):
        extract("$.a", body)
