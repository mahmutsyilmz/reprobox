"""The sample apps are the ground truth for every later phase, so they are tested directly."""

import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from socketserver import TCPServer
from typing import Any

import pytest
import yaml

SAMPLES = Path(__file__).parents[2] / "samples"
VARIANTS = ["broken", "fixed"]


@pytest.fixture(params=["repository", "Masaüstü klasörü"])
def samples(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Path:
    if request.param == "repository":
        return SAMPLES
    # Python on Windows writes redirected output in the local code page, so the path in a
    # traceback is not UTF-8. The variable makes every system behave like a Turkish Windows.
    monkeypatch.setenv("PYTHONIOENCODING", "cp1254")
    return Path(shutil.copytree(SAMPLES, tmp_path / request.param))


def log_text(tmp_path: Path) -> str:
    return (tmp_path / "log").read_text("utf-8", errors="replace")


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def request(port: int, method: str, path: str, body: Any = None) -> tuple[int, Any]:
    connection = HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        payload = None if body is None else json.dumps(body)
        connection.request(method, path, payload, {"Content-Type": "application/json"})
        response = connection.getresponse()
        return response.status, json.loads(response.read() or b"null")
    finally:
        connection.close()


@contextmanager
def running(argv: list[str], cwd: Path, tmp_path: Path, **env: str) -> Iterator[int]:
    port = free_port()
    with (tmp_path / "log").open("wb") as output:
        app = subprocess.Popen(
            argv,
            cwd=cwd,
            env={**os.environ, "PORT": str(port), "PYTHONUNBUFFERED": "1", **env},
            stdout=output,
            stderr=subprocess.STDOUT,
        )
        try:
            deadline = time.monotonic() + 20
            while True:
                try:
                    # Windows retries a closed port for 2 s unless the timeout is short.
                    socket.create_connection(("127.0.0.1", port), timeout=0.25).close()
                    break
                except OSError:
                    assert app.poll() is None, log_text(tmp_path)
                    assert time.monotonic() < deadline, "app did not start"
                    time.sleep(0.05)
            yield port
        finally:
            app.kill()
            app.wait()


def manifest(name: str) -> dict[str, Any]:
    path = SAMPLES / name / f"{name}.repro" / "repro.yaml"
    loaded: dict[str, Any] = yaml.safe_load(path.read_text("utf-8"))
    return loaded


# shop


@contextmanager
def shop(app: Path, tmp_path: Path, products: Path) -> Iterator[int]:
    db = str(tmp_path / "shop.db")
    load = [sys.executable, "load.py", str(products)]
    subprocess.run(load, cwd=app, env={**os.environ, "DB_PATH": db}, check=True)
    with running([sys.executable, "app.py"], app, tmp_path, DB_PATH=db) as port:
        yield port


@pytest.mark.parametrize(("variant", "status"), [("broken", 500), ("fixed", 409)])
def test_shop_paying_a_cancelled_order(
    variant: str, status: int, samples: Path, tmp_path: Path
) -> None:
    products = tmp_path / "products.json"
    products.write_text('[{"sku": "A1"}]', "utf-8")
    with shop(samples / "shop" / variant, tmp_path, products) as port:
        created, order = request(port, "POST", "/orders", {"sku": "A1", "qty": 2})
        assert created == 201
        assert request(port, "POST", f"/orders/{order['id']}/cancel")[0] == 200
        assert request(port, "POST", f"/orders/{order['id']}/pay")[0] == status
    crashed = "ValueError: negative reservation" in log_text(tmp_path)
    assert crashed == (variant == "broken")


@pytest.mark.parametrize("variant", VARIANTS)
def test_shop_starts_without_a_reverse_dns_lookup(variant: str, tmp_path: Path) -> None:
    # http.server looks up its own name while starting; on macOS that can take over 20 s.
    patch = "import socket\ndef fail(*_): raise SystemExit('DNS')\nsocket.getfqdn = fail\n"
    (tmp_path / "sitecustomize.py").write_text(patch, "utf-8")
    app = SAMPLES / "shop" / variant
    env = {"DB_PATH": str(tmp_path / "x.db"), "PYTHONPATH": str(tmp_path)}
    with running([sys.executable, "app.py"], app, tmp_path, **env) as port:
        assert request(port, "GET", "/health")[0] == 200


@pytest.mark.parametrize("variant", VARIANTS)
def test_shop_normal_use_works(variant: str, tmp_path: Path) -> None:
    products = tmp_path / "products.json"
    products.write_text('[{"sku": "A1"}]', "utf-8")
    with shop(SAMPLES / "shop" / variant, tmp_path, products) as port:
        order = request(port, "POST", "/orders", {"sku": "A1", "qty": 2})[1]
        assert request(port, "POST", f"/orders/{order['id']}/pay")[0] == 200
        assert request(port, "POST", "/orders", {"sku": "missing", "qty": 1})[0] == 404
        assert request(port, "POST", "/orders/999/pay")[0] == 404


@pytest.mark.parametrize(("variant", "last"), [("broken", 500), ("fixed", 409)])
def test_shop_package_fails_only_in_its_last_step(variant: str, last: int, tmp_path: Path) -> None:
    products = SAMPLES / "shop" / "shop.repro" / "seed" / "products.json"
    steps = manifest("shop")["steps"]
    assert len(steps) == 200
    assert len(json.loads(products.read_text("utf-8"))) == 300
    saved: dict[str, str] = {}
    statuses = []
    with shop(SAMPLES / "shop" / variant, tmp_path, products) as port:
        for step in steps:
            call = step["http"]
            path = re.sub(r"\$\{(\w+)\}", lambda name: saved[name[1]], call["path"])
            status, body = request(port, call["method"], path, call.get("json"))
            statuses.append(status)
            for variable in step.get("save", {}):
                saved[variable] = str(body["id"])
    assert statuses[-1] == last
    assert max(statuses[:-1]) < 400


# rates


class LocalServer(ThreadingHTTPServer):
    def server_bind(self) -> None:
        TCPServer.server_bind(self)  # skips the reverse DNS lookup of HTTPServer
        self.server_name, self.server_port = "127.0.0.1", self.server_address[1]


@contextmanager
def exchange(answers: dict[str, Any]) -> Iterator[str]:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps(answers[self.path]).encode())

        def log_message(self, *_: object) -> None: ...

    server = LocalServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()


@contextmanager
def rates(app: Path, tmp_path: Path, answers: dict[str, Any]) -> Iterator[int]:
    node = shutil.which("node")
    assert node, "the rates sample needs Node.js"
    with (
        exchange(answers) as url,
        running([node, "server.js"], app, tmp_path, RATES_URL=url) as port,
    ):
        yield port


@pytest.mark.parametrize("variant", VARIANTS)
def test_rates_converts_a_price(variant: str, tmp_path: Path) -> None:
    with rates(SAMPLES / "rates" / variant, tmp_path, {"/usd": {"rate": 41.5}}) as port:
        assert request(port, "GET", "/price?currency=usd&amount=2") == (200, {"price": "83.00"})


@pytest.mark.parametrize(
    ("answer", "message"),
    [({"rate": None}, "properties of null"), ({}, "properties of undefined")],
)
def test_rates_broken_dies_with_a_message_that_tells_null_from_missing(
    answer: dict[str, None], message: str, samples: Path, tmp_path: Path
) -> None:
    with (
        rates(samples / "rates" / "broken", tmp_path, {"/usd": answer}) as port,
        pytest.raises(OSError),
    ):
        request(port, "GET", "/price?currency=usd&amount=2")
    assert message in log_text(tmp_path)


def test_rates_fixed_reports_the_bad_upstream_answer(tmp_path: Path) -> None:
    with rates(SAMPLES / "rates" / "fixed", tmp_path, {"/usd": {"rate": None}}) as port:
        assert request(port, "GET", "/price?currency=usd&amount=2")[0] == 502
        assert request(port, "GET", "/health")[0] == 200


def test_rates_package_has_the_planned_noise(tmp_path: Path) -> None:
    package = manifest("rates")
    routes = package["mocks"]["rates"]
    answers = {route["path"]: route["json"] for route in routes}
    assert (len(package["steps"]), len(routes), len(answers["/usd"])) == (10, 5, 40)
    paths = [step["http"]["path"] for step in package["steps"]]
    with rates(SAMPLES / "rates" / "broken", tmp_path, answers) as port:
        assert [request(port, "GET", path)[0] for path in paths[:-1]] == [200] * 9
        with pytest.raises(OSError):
            request(port, "GET", paths[-1])
    assert "properties of null" in log_text(tmp_path)


# report


@pytest.mark.parametrize(("variant", "code"), [("broken", 1), ("fixed", 0)])
def test_report_package_line_with_zero_quantity(variant: str, code: int, samples: Path) -> None:
    sales = samples / "report" / "report.repro" / "sales.csv"
    lines = sales.read_text("utf-8").splitlines()
    assert len(lines) == 5000
    assert sum(line.endswith(",0") for line in lines) == 1
    done = subprocess.run(
        [sys.executable, "report.py", str(sales)],
        cwd=samples / "report" / variant,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    assert done.returncode == code
    assert ("ZeroDivisionError" in done.stderr) == (variant == "broken")
    assert ("4999 lines" in done.stdout) == (variant == "fixed")


# packages


@pytest.mark.parametrize("name", ["shop", "rates", "report"])
def test_committed_package_matches_its_generator(name: str, tmp_path: Path) -> None:
    script = SAMPLES / name / "make_package.py"
    subprocess.run([sys.executable, str(script), str(tmp_path / "new")], check=True)

    def contents(root: Path) -> dict[str, bytes]:
        files = (path for path in root.rglob("*") if path.is_file())
        return {path.relative_to(root).as_posix(): path.read_bytes() for path in files}

    assert contents(tmp_path / "new") == contents(SAMPLES / name / f"{name}.repro")
