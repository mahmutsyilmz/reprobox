"""Stand in for the external services of an app with prepared answers."""

import json
import sys
from collections.abc import Callable, Sequence
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from socketserver import TCPServer
from threading import Lock, Thread
from typing import Any
from urllib.parse import unquote

from reprobox.package import MockRoute

# These describe how the answer is sent, not what it says, so the server sets them itself.
_FRAMING = {"connection", "content-length", "transfer-encoding"}


def _without_query(path: str) -> str:
    return path.partition("?")[0]


def _key(method: str, path: str) -> tuple[str, str]:
    return method.upper(), unquote(_without_query(path))


def _content(route: MockRoute) -> bytes:
    if "json_" in route.model_fields_set:
        return json.dumps(route.json_).encode()
    return (route.body or "").encode()


def _headers(route: MockRoute) -> dict[str, str]:
    headers = {name: text for name, text in route.headers.items() if name.lower() not in _FRAMING}
    has_type = any(name.lower() == "content-type" for name in headers)
    if "json_" in route.model_fields_set and not has_type:
        headers["Content-Type"] = "application/json"
    return headers


class _Handler(BaseHTTPRequestHandler):
    server: "_Server"
    protocol_version = "HTTP/1.1"
    # Headers and body are two writes; without this the second can wait for the first to be seen.
    disable_nagle_algorithm = True

    def __getattr__(self, name: str) -> Any:
        # The base class looks for do_GET, do_POST and so on; any method can be mocked.
        if name.startswith("do_"):
            return self._answer
        raise AttributeError(name)

    def _answer(self) -> None:
        self._skip_body()
        route = self.server.choose(self.command, self.path)
        content = _content(route)
        # Not send_response, which adds the date: the same package gives the same answer.
        self.send_response_only(route.status)
        for name, text in _headers(route).items():
            # http.server writes headers as Latin-1; this makes the bytes on the wire UTF-8.
            self.send_header(name, text.encode().decode("latin-1"))
        self.send_header("Connection", "close")
        no_body = route.status in (204, 304)
        if not no_body:
            self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        if not no_body and self.command != "HEAD":
            self.wfile.write(content)

    def _skip_body(self) -> None:
        # Closing with unread data resets the connection, and the answer can be lost.
        if "chunked" in self.headers.get("Transfer-Encoding", "").lower():
            while size := int(self.rfile.readline().partition(b";")[0] or b"0", 16):
                self.rfile.read(size + 2)
            while self.rfile.readline().strip():
                pass
        else:
            self.rfile.read(int(self.headers.get("Content-Length", 0)))

    def log_message(self, format: str, *args: Any) -> None:
        pass


class _Server(ThreadingHTTPServer):
    # The default of 5 waiting connections is too few for an app that asks for many at once.
    request_queue_size = 128

    def __init__(self, choose: Callable[[str, str], MockRoute]) -> None:
        self.choose = choose
        super().__init__(("127.0.0.1", 0), _Handler)

    def server_bind(self) -> None:
        # HTTPServer asks DNS for its own name here, which can take over 20 s on macOS.
        TCPServer.server_bind(self)
        self.server_name, self.server_port = "127.0.0.1", self.socket.getsockname()[1]

    def handle_error(self, request: Any, client_address: Any) -> None:
        # An app that crashes or is stopped drops its connections; that is no error here.
        if not isinstance(sys.exception(), ConnectionError):
            super().handle_error(request, client_address)


class MockServer:
    """One mocked service. Requests without a route get a 501 and are listed in `unmatched`."""

    def __init__(self, routes: Sequence[MockRoute]) -> None:
        self.unmatched: list[str] = []
        self._routes: dict[tuple[str, str], list[MockRoute]] = {}
        for route in routes:
            self._routes.setdefault(_key(route.method, route.path), []).append(route)
        self._lock = Lock()
        self._server: _Server | None = None

    def start(self) -> str:
        self._server = _Server(self._choose)
        # The default interval of 0.5 s would be added to every stop().
        Thread(target=self._server.serve_forever, args=(0.05,), daemon=True).start()
        return f"http://127.0.0.1:{self._server.server_port}"

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None

    def _choose(self, method: str, path: str) -> MockRoute:
        with self._lock:
            routes = self._routes.get(_key(method, path))
            if routes:
                return routes.pop(0) if len(routes) > 1 else routes[0]
            request = f"{method} {_without_query(path)}"
            self.unmatched.append(request)
        return MockRoute(path=path, status=501, body=f"repro: no mock for {request}")
