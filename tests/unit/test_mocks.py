import errno
import http.client
import json
import socket
import struct
import sys
import time
from collections.abc import Callable, Iterator
from http.client import HTTPMessage
from typing import Any
from urllib.parse import urlsplit

import pytest

from reprobox.mocks import MockServer
from reprobox.package import MockRoute

Serve = Callable[..., tuple[MockServer, str]]
# Two shorts on Windows, two ints elsewhere.
LINGER_ZERO = struct.pack("hh" if sys.platform == "win32" else "ii", 1, 0)
Answer = tuple[int, HTTPMessage, bytes]


def route(**fields: Any) -> MockRoute:
    return MockRoute.model_validate(fields)


def connect(url: str) -> http.client.HTTPConnection:
    return http.client.HTTPConnection(urlsplit(url).netloc, timeout=10)


def request(url: str, path: str, method: str = "GET", **options: Any) -> Answer:
    connection = connect(url)
    try:
        connection.request(method, path, **options)
        response = connection.getresponse()
        return response.status, response.headers, response.read()
    finally:
        connection.close()


def send(url: str, data: bytes) -> bytes:
    """Send exactly these bytes, which http.client could refuse or change."""
    with socket.create_connection(("127.0.0.1", urlsplit(url).port or 0), timeout=10) as client:
        client.sendall(data)
        return b"".join(iter(lambda: client.recv(4096), b""))


@pytest.fixture
def serve() -> Iterator[Serve]:
    servers: list[MockServer] = []

    def start(*routes: MockRoute) -> tuple[MockServer, str]:
        server = MockServer(routes)
        servers.append(server)
        return server, server.start()

    yield start
    for server in servers:
        server.stop()


def test_matching_route_answers(serve: Serve) -> None:
    server, url = serve(
        route(method="POST", path="/usd", status=201, headers={"X-Id": "7"}, json={"rate": 41.2})
    )
    assert url.startswith("http://127.0.0.1:")
    status, headers, body = request(url, "/usd", "POST")
    assert (status, headers["X-Id"], json.loads(body)) == (201, "7", {"rate": 41.2})
    assert headers["Content-Type"] == "application/json"
    assert server.unmatched == []


def test_null_json_is_not_an_empty_body(serve: Serve) -> None:
    _, url = serve(route(path="/null", json=None), route(path="/empty"))
    assert request(url, "/null")[2] == b"null"
    assert request(url, "/empty")[2] == b""


def test_text_body_and_headers_are_utf8(serve: Serve) -> None:
    _, url = serve(route(path="/", headers={"X-City": "Iğdır"}, body="şişe"))
    _, headers, body = request(url, "/")
    assert body.decode("utf-8") == "şişe"
    assert headers["X-City"].encode("latin-1").decode("utf-8") == "Iğdır"
    assert headers["Content-Type"] is None


def test_given_content_type_is_kept(serve: Serve) -> None:
    _, url = serve(route(path="/", headers={"content-type": "application/hal+json"}, json={}))
    assert request(url, "/")[1].get_all("Content-Type") == ["application/hal+json"]


def test_length_always_fits_the_body(serve: Serve) -> None:
    # A recorded response brings its own framing, which is wrong once the body has been shrunk.
    recorded = {"content-length": "999", "Transfer-Encoding": "chunked", "Connection": "keep-alive"}
    _, url = serve(route(path="/", headers=recorded, body="short"))
    _, headers, body = request(url, "/")
    assert body == b"short"
    assert headers.get_all("Content-Length") == ["5"]
    assert headers["Transfer-Encoding"] is None
    assert headers.get_all("Connection") == ["close"]


def test_repeated_route_answers_in_order_then_repeats_the_last(serve: Serve) -> None:
    _, url = serve(
        route(path="/a", json=1),
        route(path="/b", json="other"),
        route(path="/a", json=2),
        route(method="PUT", path="/a", json="put"),
    )
    assert [request(url, "/a")[2] for _ in range(2)] == [b"1", b"2"]
    assert request(url, "/a", "PUT")[2] == b'"put"'
    assert request(url, "/b")[2] == b'"other"'
    assert [request(url, "/a")[2] for _ in range(2)] == [b"2", b"2"]


def test_unmatched_request_is_reported(serve: Serve) -> None:
    server, url = serve(route(method="POST", path="/x"))
    status, _, body = request(url, "/x")
    assert (status, body.decode()) == (501, "repro: no mock for GET /x")
    assert server.unmatched == ["GET /x"]


def test_query_is_ignored(serve: Serve) -> None:
    server, url = serve(route(path="/usd?day=1", json=1))
    assert request(url, "/usd?day=2")[2] == b"1"
    assert request(url, "/usd")[2] == b"1"
    assert request(url, "/eur?token=1")[0] == 501
    assert server.unmatched == ["GET /eur"]


def test_escaped_path_matches_the_plain_one(serve: Serve) -> None:
    _, url = serve(route(path="/döviz kuru", json=1))
    assert request(url, "/d%C3%B6viz%20kuru")[2] == b"1"


# The bytes of "à" and "Å" hold 0xA0 and 0x85, which are white space in Latin-1.
@pytest.mark.parametrize("path", ["/ö", "/à", "/Å/b"])
def test_path_sent_as_plain_utf8_matches(serve: Serve, path: str) -> None:
    server, url = serve(route(path=path, body="found"))
    assert send(url, f"GET {path}?q=ö HTTP/1.1\r\n\r\n".encode()).endswith(b"\r\n\r\nfound")
    assert server.unmatched == []


def test_unmatched_path_is_the_same_plain_or_escaped(serve: Serve) -> None:
    server, url = serve()
    send(url, "GET /ö HTTP/1.1\r\n\r\n".encode())
    request(url, "/%C3%B6")
    send(url, b"GET /\xff HTTP/1.1\r\n\r\n")
    assert server.unmatched == ["GET /%C3%B6", "GET /%C3%B6", "GET /%FF"]


def test_header_name_is_utf8(serve: Serve, capfd: pytest.CaptureFixture[str]) -> None:
    server, url = serve(route(path="/", headers={"X-ş": "ğ"}, body="ok"))
    answer = send(url, b"GET / HTTP/1.1\r\n\r\n")
    assert "\r\nX-ş: ğ\r\n" in answer.decode()
    assert answer.endswith(b"\r\n\r\nok")
    server.stop()
    assert capfd.readouterr() == ("", "")


@pytest.mark.parametrize(
    "rest",
    [
        b"Content-Length: abc\r\n\r\n",
        b"Content-Length: -1\r\n\r\n",
        b"Transfer-Encoding: chunked\r\n\r\nxyz\r\n",
        b"Transfer-Encoding: chunked\r\n\r\n-5\r\n",
    ],
)
def test_bad_body_length_is_a_bad_request(
    serve: Serve, capfd: pytest.CaptureFixture[str], rest: bytes
) -> None:
    server, url = serve(route(method="POST", path="/", json=1), route(method="POST", path="/"))
    assert send(url, b"POST / HTTP/1.1\r\n" + rest).startswith(b"HTTP/1.1 400 ")
    # The bad request did not use up the first answer.
    assert request(url, "/", "POST")[2] == b"1"
    server.stop()
    assert capfd.readouterr() == ("", "")


def test_huge_body_length_prints_nothing(serve: Serve, capfd: pytest.CaptureFixture[str]) -> None:
    server, url = serve(route(method="POST", path="/", json=1))
    with socket.create_connection(("127.0.0.1", urlsplit(url).port or 0), timeout=10) as client:
        client.sendall(b"POST / HTTP/1.1\r\nContent-Length: " + b"9" * 30 + b"\r\n\r\nx")
        client.shutdown(socket.SHUT_WR)
        assert client.recv(4096).startswith(b"HTTP/1.1 200 ")
    server.stop()
    assert capfd.readouterr() == ("", "")


@pytest.mark.parametrize("method", ["DELETE", "PROPFIND"])
def test_any_method_can_be_mocked(serve: Serve, method: str) -> None:
    _, url = serve(route(method=method.lower(), path="/", body="done"))
    assert request(url, "/", method)[2] == b"done"


@pytest.mark.parametrize(("method", "status"), [("HEAD", 200), ("GET", 204), ("GET", 304)])
def test_answers_that_have_no_body(serve: Serve, method: str, status: int) -> None:
    _, url = serve(route(method=method, path="/", status=status, body="must not be sent"))
    with socket.create_connection(("127.0.0.1", urlsplit(url).port or 0), timeout=10) as client:
        client.sendall(f"{method} / HTTP/1.1\r\nHost: x\r\n\r\n".encode())
        answer = b"".join(iter(lambda: client.recv(4096), b""))
    assert answer.startswith(f"HTTP/1.1 {status} ".encode())
    assert answer.endswith(b"\r\n\r\n")


@pytest.mark.parametrize("chunked", [False, True])
def test_large_request_body_does_not_lose_the_answer(serve: Serve, chunked: bool) -> None:
    # Closing a connection that has unread data resets it, and the client may never see the answer.
    _, url = serve(route(method="POST", path="/", json="ok"))
    data = b"x" * 5_000_000
    body = iter([data, data]) if chunked else data
    assert request(url, "/", "POST", body=body, encode_chunked=chunked)[2] == b'"ok"'


def test_requests_are_answered_side_by_side(serve: Serve) -> None:
    _, url = serve(route(path="/", json=1))
    with socket.create_connection(("127.0.0.1", urlsplit(url).port or 0)):
        assert request(url, "/")[2] == b"1"


def test_start_does_not_look_up_the_host_name(
    serve: Serve, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(name: str = "") -> str:
        raise AssertionError("asked DNS")

    monkeypatch.setattr(socket, "getfqdn", fail)
    _, url = serve(route(path="/", json=1))
    assert request(url, "/")[2] == b"1"


def test_requests_bad_requests_and_lost_clients_print_nothing(
    serve: Serve, capfd: pytest.CaptureFixture[str]
) -> None:
    server, url = serve(route(path="/", json=1))
    request(url, "/")
    with socket.create_connection(("127.0.0.1", urlsplit(url).port or 0), timeout=10) as client:
        client.sendall(b"not http\r\n\r\n")
        assert b"400" in client.recv(4096)
    client = socket.create_connection(("127.0.0.1", urlsplit(url).port or 0))
    client.sendall(b"GET / HTTP/1.1\r\n")
    # Close with a reset, as the system does for an app that is killed.
    client.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, LINGER_ZERO)
    client.close()
    time.sleep(0.3)
    server.stop()
    assert capfd.readouterr() == ("", "")


def test_refused_socket_option_prints_nothing(
    serve: Serve, capfd: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # What macOS does for a connection that the client has already reset.
    refused = []
    original = socket.socket.setsockopt

    def setsockopt(self: socket.socket, level: int, option: int, value: Any) -> None:
        if (level, option) == (socket.IPPROTO_TCP, socket.TCP_NODELAY):
            refused.append(option)
            raise OSError(errno.EINVAL, "Invalid argument")
        original(self, level, option, value)

    monkeypatch.setattr(socket.socket, "setsockopt", setsockopt)
    server, url = serve(route(path="/", json=1))
    assert send(url, b"GET / HTTP/1.1\r\n\r\n").endswith(b"\r\n\r\n1")
    server.stop()
    assert refused
    assert capfd.readouterr() == ("", "")


def test_stop_closes_the_port_quickly_and_can_be_repeated(serve: Serve) -> None:
    server, url = serve(route(path="/"))
    started = time.monotonic()
    server.stop()
    assert time.monotonic() - started < 0.4
    server.stop()
    with pytest.raises(OSError):
        request(url, "/")


def test_stop_before_start_does_nothing() -> None:
    MockServer([]).stop()
