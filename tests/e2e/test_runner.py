"""Attempts run real processes, because leaving nothing behind is half of the job."""

import re
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import psutil
import pytest

from reprobox.package import Bundle, Package, load_bundle
from reprobox.process import AppProcess
from reprobox.runner import Outcome, attempt, run_many

SAMPLES = Path(__file__).parents[2] / "samples"

# Prints its process id, answers every GET with a text from its environment, and appends to a file
# next to itself and to one in WORK; the answer tells how often each was written.
APP = """
import os, sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from socketserver import TCPServer

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/crash":
            print("fatal: crashed on purpose")
            os._exit(3)
        counts = []
        if self.path == "/write":
            for path in (Path("notes.txt"), Path(os.environ["DATA"])):
                with path.open("a") as notes:
                    notes.write("x")
                counts.append(len(path.read_text()))
        body = f'{{"counts": {counts}, "id": "a7", "path": "{self.path}"}}'.encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass

class Server(HTTPServer):
    def server_bind(self):
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address

print("pid", os.getpid())
Server(("127.0.0.1", int(os.environ["PORT"])), Handler).serve_forever()
"""
ENV = {"PORT": "${PORT}", "DATA": "${WORK}/data.txt"}
SERVER = {"start": [sys.executable, "app.py"], "ready": {"http": "/"}, "env": ENV}
NEVER = [{"log_matches": "this text never appears"}]


@pytest.fixture
def temp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The only place where attempts make their folders."""
    folder = tmp_path / "geçici klasör"
    folder.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(folder))
    return folder


@pytest.fixture
def app_dir(tmp_path: Path) -> Path:
    folder = tmp_path / "uygulama klasörü"
    folder.mkdir()
    (folder / "app.py").write_text(APP, "utf-8")
    return folder


def package(files: dict[str, bytes] | None = None, **fields: Any) -> Bundle:
    content = files or {}
    base = {"format": 1, "name": "test", "files": [*content], "steps": [], "failure": NEVER}
    return Bundle(Package.model_validate({**base, **fields}), content)


def get(step_id: str, path: str, **fields: Any) -> dict[str, Any]:
    return {"id": step_id, "http": {"path": path}, **fields}


def python(code: str, *args: str) -> list[str]:
    return [sys.executable, "-c", code, *args]


def assert_app_is_gone(log: str) -> None:
    match = re.search(r"pid (\d+)", log)
    assert match, log
    assert not psutil.pid_exists(int(match[1]))


# samples


@pytest.mark.parametrize(
    ("name", "variant", "outcome"),
    [
        ("shop", "broken", Outcome.REPRODUCED),
        ("shop", "fixed", Outcome.NOT_REPRODUCED),
        ("rates", "broken", Outcome.REPRODUCED),  # although the app dies in the last step
        ("rates", "fixed", Outcome.NOT_REPRODUCED),
        ("report", "broken", Outcome.REPRODUCED),
        ("report", "fixed", Outcome.NOT_REPRODUCED),
    ],
)
def test_samples(name: str, variant: str, outcome: Outcome, temp: Path) -> None:
    bundle = load_bundle(SAMPLES / name / f"{name}.repro")
    before = set(psutil.Process().children(recursive=True))
    result = attempt(bundle, SAMPLES / name / variant)
    assert result.outcome is outcome, (result.reason, result.log)
    assert len(result.results) == len(bundle.spec.steps)
    assert set(psutil.Process().children(recursive=True)) <= before
    assert not [*temp.iterdir()]


# outcomes


def test_a_crash_that_is_not_the_failure_is_unresolved(app_dir: Path, temp: Path) -> None:
    steps = [get("first", "/"), get("second", "/crash"), get("third", "/")]
    result = attempt(package(app=SERVER, steps=steps), app_dir)
    assert result.outcome is Outcome.UNRESOLVED
    assert result.reason == "step 'second': connection"
    assert [*result.results] == ["first", "second"]
    assert "fatal: crashed on purpose" in result.log
    assert_app_is_gone(result.log)
    assert not [*temp.iterdir()]


def test_a_failure_while_starting_counts(app_dir: Path) -> None:
    (app_dir / "app.py").write_text("raise ValueError('bad config')", "utf-8")
    failure = [{"log_matches": "ValueError: bad config"}]
    result = attempt(package(app=SERVER, steps=[get("a", "/")], failure=failure), app_dir)
    assert result.outcome is Outcome.REPRODUCED
    assert not result.results


def test_what_the_app_logs_after_the_last_answer_counts(app_dir: Path) -> None:
    text = APP.replace(
        "        body = f",
        "        if self.path == '/late':\n            "
        "import threading; threading.Timer(0.05, print, ['written later']).start()\n"
        "        body = f",
    )
    assert text != APP
    (app_dir / "app.py").write_text(text, "utf-8")
    failure = [{"log_matches": "written later"}]
    result = attempt(package(app=SERVER, steps=[get("a", "/late")], failure=failure), app_dir)
    assert result.outcome is Outcome.REPRODUCED


def test_what_the_app_logs_while_it_is_stopped_counts(
    app_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Added from here, because on Windows a stopped app has no chance to write anything.
    stop = AppProcess.stop

    def stop_with_last_words(self: AppProcess) -> None:
        stop(self)
        with self._log_path.open("a", encoding="utf-8") as log:
            log.write("last words\n")

    monkeypatch.setattr(AppProcess, "stop", stop_with_last_words)
    failure = [{"log_matches": "last words"}]
    result = attempt(package(app=SERVER, steps=[get("a", "/")], failure=failure), app_dir)
    assert result.outcome is Outcome.REPRODUCED


@pytest.mark.parametrize(
    ("command", "reason"),
    [
        (python("print('one'); print('no such table'); raise SystemExit(4)"), "no such table"),
        (python("raise SystemExit(4)"), "exit code 4"),
        (["no-such-command"], "command not found: no-such-command"),
        (python("", "${nope}"), "variable is not defined: nope"),
    ],
)
def test_a_failed_setup_is_unresolved(
    command: list[str], reason: str, app_dir: Path, temp: Path
) -> None:
    setup = [python("pass"), command, python("open('later', 'w')")]
    result = attempt(package(app=SERVER, setup=setup, steps=[get("a", "/")]), app_dir)
    assert result.outcome is Outcome.UNRESOLVED
    assert result.reason.startswith("setup command 2: ")
    assert reason in result.reason
    assert not result.results
    assert not (app_dir / "later").exists()
    assert not [*temp.iterdir()]


def test_an_app_that_is_never_ready_is_unresolved(app_dir: Path, temp: Path) -> None:
    app = {**SERVER, "ready": {"log": "never printed", "timeout": 1}}
    result = attempt(package(app=app, steps=[get("a", "/")]), app_dir)
    assert result.outcome is Outcome.UNRESOLVED
    assert re.fullmatch(r"app: not ready: pid \d+", result.reason)
    assert not result.results
    assert_app_is_gone(result.log)
    assert not [*temp.iterdir()]


@pytest.mark.parametrize(
    ("code", "reason"),
    [
        (
            "import no_such_module",
            "app: not ready: ModuleNotFoundError: No module named 'no_such_module'",
        ),
        ("print('last'); print(' '); print()", "app: not ready: last"),
        ("", "app: not ready"),
    ],
    ids=["crash", "blank lines", "silent"],
)
def test_the_reason_tells_what_the_app_wrote_last(code: str, reason: str, app_dir: Path) -> None:
    (app_dir / "app.py").write_text(code, "utf-8")
    result = attempt(package(app=SERVER, steps=[get("a", "/")]), app_dir)
    assert (result.outcome, result.reason) == (Outcome.UNRESOLVED, reason)


def test_an_app_that_cannot_start_is_unresolved(app_dir: Path, temp: Path) -> None:
    app = {**SERVER, "start": ["no-such-command"]}
    result = attempt(package(app=app, steps=[get("a", "/")]), app_dir)
    assert result.outcome is Outcome.UNRESOLVED
    assert result.reason == "app: command not found: no-such-command"
    assert not [*temp.iterdir()]


def test_an_undefined_variable_is_unresolved(app_dir: Path, temp: Path) -> None:
    steps = [get("first", "/"), get("pay", "/cart/${cart_id}/pay")]
    result = attempt(package(app=SERVER, steps=steps), app_dir)
    assert result.outcome is Outcome.UNRESOLVED
    assert result.reason == "step 'pay': variable is not defined: cart_id"
    assert [*result.results] == ["first"]
    assert_app_is_gone(result.log)
    assert not [*temp.iterdir()]


def test_an_undefined_variable_in_the_app_is_unresolved(app_dir: Path) -> None:
    app = {**SERVER, "env": {"URL": "${mock.missing}"}}
    result = attempt(package(app=app, steps=[get("a", "/")]), app_dir)
    assert result.outcome is Outcome.UNRESOLVED
    assert result.reason == "app: variable is not defined: mock.missing"


def test_a_value_that_cannot_be_saved_is_unresolved(app_dir: Path) -> None:
    steps = [get("cart", "/", save={"cart_id": "$.missing"}), get("pay", "/")]
    result = attempt(package(app=SERVER, steps=steps), app_dir)
    assert result.outcome is Outcome.UNRESOLVED
    assert result.reason.startswith("step 'cart': '$.missing'")
    assert [*result.results] == ["cart"]


def test_the_failure_wins_over_a_value_that_cannot_be_saved(app_dir: Path) -> None:
    steps = [get("cart", "/", save={"cart_id": "$.missing"})]
    failure = [{"step": "cart", "status": 200}]
    result = attempt(package(app=SERVER, steps=steps, failure=failure), app_dir)
    assert result.outcome is Outcome.REPRODUCED


def test_a_command_that_ends_with_an_error_is_no_reason_to_stop(tmp_path: Path) -> None:
    steps = [{"id": "a", "run": python("raise SystemExit(2)")}, {"id": "b", "run": python("")}]
    result = attempt(package(steps=steps), tmp_path)
    assert result.outcome is Outcome.NOT_REPRODUCED
    assert [step.exit_code for step in result.results.values()] == [2, 0]


# isolation


def test_background_processes_of_commands_are_closed(app_dir: Path, temp: Path) -> None:
    # The process keeps a file in WORK open, so on Windows the folder cannot go before it does.
    (app_dir / "background.py").write_text(
        "import os, sys, time\n"
        "held = open(sys.argv[1], 'w')\n"
        "with open('pids', 'a') as pids:\n"
        "    print(os.getpid(), file=pids)\n"
        "time.sleep(60)\n",
        "utf-8",
    )
    leave = (
        "import subprocess, sys, time; from pathlib import Path; "
        "subprocess.Popen([sys.executable, 'background.py', sys.argv[1]])\n"
        "while not Path(sys.argv[1]).exists() or len(Path('pids').read_text().split())"
        " < int(sys.argv[2]): time.sleep(0.02)"
    )
    (app_dir / "pids").touch()
    steps = [{"id": "a", "run": python(leave, "${WORK}/two", "2")}]
    for app in ({"app": SERVER}, {}):
        (app_dir / "pids").write_text("")
        bundle = package(setup=[python(leave, "${WORK}/one", "1")], steps=steps, **app)
        result = attempt(bundle, app_dir)
        assert result.outcome is Outcome.NOT_REPRODUCED, result.reason
        pids = [int(pid) for pid in (app_dir / "pids").read_text().split()]
        assert len(pids) == 2
        # A killed orphan keeps its PID until the system collects it, which takes a moment.
        deadline = time.monotonic() + 5
        while any(psutil.pid_exists(pid) for pid in pids):
            assert time.monotonic() < deadline, f"one of {pids} is still there"
            time.sleep(0.02)
        assert not [*temp.iterdir()]


def test_the_app_folder_stays_unchanged_with_copy(app_dir: Path, temp: Path) -> None:
    steps = [get("write", "/write"), {"id": "run", "run": python("open('ran', 'w')")}]
    setup = [python("open('set-up', 'w')")]
    bundle = package(app={**SERVER, "copy": True}, setup=setup, steps=steps)
    result = attempt(bundle, app_dir)
    assert result.outcome is Outcome.NOT_REPRODUCED, result.reason
    assert result.results["run"].exit_code == 0
    assert [path.name for path in app_dir.iterdir()] == ["app.py"]
    assert not [*temp.iterdir()]


@pytest.mark.parametrize("absolute", [True, False])
def test_links_into_the_app_folder_lead_into_the_copy(app_dir: Path, absolute: bool) -> None:
    base = app_dir if absolute else Path("..", app_dir.name)
    (app_dir / "data.txt").write_text("original", "utf-8")
    (app_dir / "folder").mkdir()
    (app_dir / "file-link").symlink_to(base / "data.txt")
    (app_dir / "folder-link").symlink_to(base / "folder", target_is_directory=True)
    code = (
        "from pathlib import Path; Path('file-link').write_text('changed');"
        "Path('folder-link', 'new').write_text('');"
        "print(Path('data.txt').read_text(), Path('folder', 'new').exists(),"
        " Path('file-link').is_symlink(), Path('folder-link').is_symlink())"
    )
    steps = [{"id": "a", "run": python(code)}]
    result = attempt(package(app={**SERVER, "copy": True}, steps=steps), app_dir)
    assert result.results["a"].output == "changed True True True\n"
    assert (app_dir / "data.txt").read_text("utf-8") == "original"
    assert not [*(app_dir / "folder").iterdir()]


@pytest.mark.parametrize("absolute", [True, False])
def test_links_out_of_the_app_folder_still_work_in_the_copy(app_dir: Path, absolute: bool) -> None:
    outside = app_dir.parent / "shared"
    outside.mkdir()
    (outside / "data.txt").write_text("shared data", "utf-8")
    base = outside if absolute else Path("..", "..", "shared")
    links = app_dir / "links"
    links.mkdir()
    (links / "file").symlink_to(base / "data.txt")
    (links / "folder").symlink_to(base, target_is_directory=True)
    code = (
        "from pathlib import Path; links = Path('links');"
        "print((links / 'file').read_text(), (links / 'folder' / 'data.txt').read_text())"
    )
    steps = [{"id": "a", "run": python(code)}]
    result = attempt(package(app={**SERVER, "copy": True}, steps=steps), app_dir)
    assert result.results["a"].output == "shared data shared data\n"


def test_a_broken_link_does_not_prevent_the_copy(app_dir: Path) -> None:
    (app_dir / "broken").symlink_to("missing")
    code = "from pathlib import Path; p = Path('broken'); print(p.is_symlink(), p.exists())"
    steps = [{"id": "a", "run": python(code)}]
    result = attempt(package(app={**SERVER, "copy": True}, steps=steps), app_dir)
    assert result.results["a"].output == "True False\n"


def test_mocks_are_stopped(tmp_path: Path) -> None:
    before = set(threading.enumerate())
    mocks = {"one": [{"path": "/", "json": 1}], "two": [{"path": "/", "json": 2}]}
    show = python("import sys; print(*sys.argv[1:])", "${mock.one}", "${mock.two}")
    result = attempt(package(mocks=mocks, steps=[{"id": "a", "run": show}]), tmp_path)
    urls = result.results["a"].output.split()
    assert len(urls) == 2
    for url in urls:
        with pytest.raises(OSError):
            socket.create_connection(("127.0.0.1", urlsplit(url).port or 0), timeout=1).close()
    for thread in set(threading.enumerate()) - before:
        thread.join(5)  # it may still be on its way out
        assert not thread.is_alive()


def test_attempts_do_not_see_each_others_data(app_dir: Path) -> None:
    bundle = package(app={**SERVER, "copy": True}, steps=[get("write", "/write")])
    for _ in range(2):
        assert b'"counts": [1, 1]' in attempt(bundle, app_dir).results["write"].body


def test_files_are_put_into_work(tmp_path: Path) -> None:
    name = "veri/ürün listesi.json"
    show = (
        "import sys; from pathlib import Path; print(Path(sys.argv[1]).read_bytes() == b'x\\r\\n')"
    )
    steps = [{"id": "show", "run": python(show, "${WORK}/" + name)}]
    result = attempt(package({name: b"x\r\n"}, steps=steps), tmp_path)
    assert result.results["show"].output == "True\n"


# variables and environment


def test_setup_app_and_commands_share_folder_and_environment(
    app_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MY_SECRET", "hunter2")
    show = (
        "import os, sys; from pathlib import Path; "
        "Path(os.environ['DATA']).open('a', encoding='utf-8').write("
        "f\"{Path.cwd().name == 'uygulama klasörü'} {os.environ.get('MY_SECRET')} "
        "{os.environ['PORT'] == sys.argv[1]}\\n\")"
    )
    (app_dir / "app.py").write_text(f"{show}\n{APP}", "utf-8")
    app = {**SERVER, "start": [sys.executable, "app.py", "${PORT}"]}
    read = "import os; print(open(os.environ['DATA']).read())"
    steps = [{"id": "a", "run": python(show, "${PORT}")}, {"id": "b", "run": python(read)}]
    bundle = package(app=app, setup=[python(show, "${PORT}")], steps=steps)
    result = attempt(bundle, app_dir)
    assert result.results["b"].output.split("\n")[:3] == ["True None True"] * 3


def test_commands_without_an_app_get_no_secrets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MY_SECRET", "hunter2")
    show = python("import os; print(os.environ.get('MY_SECRET'), os.getcwd())")
    result = attempt(package(steps=[{"id": "a", "run": show}]), tmp_path)
    assert result.results["a"].output.startswith("None ")
    assert tmp_path.samefile(result.results["a"].output.strip()[5:])


def test_saved_values_and_mocks_are_variables(app_dir: Path) -> None:
    call = "import sys, urllib.request as r; print(r.urlopen(sys.argv[1]).read())"
    mocks = {"rates": [{"path": "/usd/a7", "json": None}]}
    steps = [
        get("cart", "/", save={"cart_id": "$.id"}),
        get("pay", "/cart/${cart_id}"),
        {"id": "ask", "run": python(call, "${mock.rates}/usd/${cart_id}")},
    ]
    result = attempt(package(app=SERVER, mocks=mocks, steps=steps), app_dir)
    assert result.outcome is Outcome.NOT_REPRODUCED, result.reason
    assert b'"path": "/cart/a7"' in result.results["pay"].body
    assert result.results["ask"].output == "b'null'\n"


@pytest.mark.parametrize(
    ("body", "received"),
    [({"json": None}, "got b'null' application/json"), ({}, "got b'' None")],
    ids=["null", "no body"],
)
def test_a_null_body_and_no_body_stay_apart(
    app_dir: Path, body: dict[str, Any], received: str
) -> None:
    # Replacing variables rebuilds the step, which must not turn one into the other.
    echo = APP.replace(
        "    def do_GET",
        "    def do_POST(self):\n"
        "        body = self.rfile.read(int(self.headers.get('Content-Length', 0)))\n"
        "        print('got', body, self.headers.get('Content-Type'))\n"
        "        self.path = '/'\n        self.do_GET()\n\n    def do_GET",
    )
    (app_dir / "app.py").write_text(echo, "utf-8")
    steps = [{"id": "a", "http": {"method": "POST", "path": "/", **body}}]
    failure = [{"log_matches": received}]
    result = attempt(package(app=SERVER, steps=steps, failure=failure), app_dir)
    assert result.outcome is Outcome.REPRODUCED, result.log


# run_many


def test_run_many_counts(tmp_path: Path) -> None:
    # Fails every second time; the counter is in the app folder, which is not copied.
    flaky = python(
        "from pathlib import Path; p = Path('count'); n = p.exists() and len(p.read_text());"
        "p.write_text('x' * (n + 1)); raise SystemExit(n % 2)"
    )
    steps = [{"id": "a", "run": flaky}]
    report = run_many(
        package(steps=steps, failure=[{"step": "a", "exit_code": 1}]), tmp_path, times=4
    )
    outcomes = [Outcome.NOT_REPRODUCED, Outcome.REPRODUCED] * 2
    assert [item.outcome for item in report.attempts] == outcomes
    assert (report.reproduced, report.stable) == (2, False)


def test_run_many_does_not_repeat_an_app_that_is_never_ready(app_dir: Path) -> None:
    (app_dir / "app.py").write_text("raise SystemExit('bad config')", "utf-8")
    report = run_many(package(app=SERVER, steps=[get("a", "/")]), app_dir, times=3)
    assert [item.reason for item in report.attempts] == ["app: not ready: bad config"]
    assert (report.reproduced, report.stable) == (0, False)


def test_run_many_repeats_a_failure_while_starting(app_dir: Path) -> None:
    (app_dir / "app.py").write_text("raise SystemExit('bad config')", "utf-8")
    failure = [{"log_matches": "bad config"}]
    report = run_many(package(app=SERVER, steps=[get("a", "/")], failure=failure), app_dir, times=3)
    assert (len(report.attempts), report.reproduced, report.stable) == (3, 3, True)


def test_run_many_goes_on_if_the_app_was_ready_once(app_dir: Path) -> None:
    once = "from pathlib import Path\nPath('ran').open('x').close()\n"
    (app_dir / "app.py").write_text(once + APP, "utf-8")
    report = run_many(package(app=SERVER, steps=[get("a", "/")]), app_dir, times=3)
    outcomes = [Outcome.NOT_REPRODUCED, Outcome.UNRESOLVED, Outcome.UNRESOLVED]
    assert [item.outcome for item in report.attempts] == outcomes


def test_run_many_is_stable_if_every_attempt_reproduces(tmp_path: Path) -> None:
    steps = [{"id": "a", "run": python("raise SystemExit(1)")}]
    bundle = package(steps=steps, failure=[{"step": "a", "exit_code": 1}])
    report = run_many(bundle, tmp_path)
    assert (len(report.attempts), report.reproduced, report.stable) == (10, 10, True)
