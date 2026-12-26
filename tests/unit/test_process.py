import http.client
import os
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path

import psutil
import pytest

from reprobox.package import Ready
from reprobox.process import MARK, AppProcess, child_env, free_port, run_command, stop_marked

StartApp = Callable[..., AppProcess]

SLEEP = "import time; time.sleep(60)"
# Starts a grandchild of the test and writes its PID to the file named by the first argument.
SPAWN = f"""
import pathlib, subprocess, sys, time
child = subprocess.Popen([sys.executable, "-c", {SLEEP!r}])
pathlib.Path(sys.argv[1]).write_text(str(child.pid))
print("spawned")
"""
SERVE = """
import http.server, os, time
class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/slow":
            time.sleep(1)
        self.send_response(503 if self.path == "/other" else 200)
        self.end_headers()
# The plain TCPServer does not look up the host name, which is slow on macOS.
import socketserver
socketserver.TCPServer(("127.0.0.1", int(os.environ["PORT"])), Handler).serve_forever()
"""


def python(code: str, *args: str) -> list[str]:
    return [sys.executable, "-c", code, *args]


def assert_gone(pid_file: Path) -> None:
    pid = int(pid_file.read_text())
    # A killed orphan keeps its PID until the system collects it, which takes a moment.
    deadline = time.monotonic() + 5
    while psutil.pid_exists(pid):
        assert time.monotonic() < deadline, f"process {pid} is still there"
        time.sleep(0.02)


@pytest.fixture
def start_app(tmp_path: Path) -> Iterator[StartApp]:
    apps: list[AppProcess] = []

    def start(
        argv: list[str], cwd: Path = tmp_path, env: Mapping[str, str] | None = None
    ) -> AppProcess:
        app = AppProcess(argv, cwd, child_env(env or {}), tmp_path / "app.log")
        apps.append(app)
        app.start()
        return app

    yield start
    for app in apps:
        app.stop()


# child_env


def test_child_env_passes_only_known_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MY_SECRET", "hunter2")
    env = child_env({})
    assert "MY_SECRET" not in env
    assert env["PATH"] == os.environ["PATH"]
    assert env["PYTHONUNBUFFERED"] == "1"


def test_child_env_extra_values_win() -> None:
    env = child_env({"PATH": "/only/this", "PYTHONUNBUFFERED": "", "DB": "x"})
    assert (env["PATH"], env["PYTHONUNBUFFERED"], env["DB"]) == ("/only/this", "", "x")


def test_python_writes_utf8_whatever_the_system_uses(start_app: StartApp, tmp_path: Path) -> None:
    # Windows uses its code page for a file; these settings make other systems use ASCII.
    system = {"LC_ALL": "C", "PYTHONCOERCECLOCALE": "0", "PYTHONUTF8": "0"}
    (tmp_path / "app.py").write_text("print('stok yetersiz: şapka')", "utf-8")
    argv = [sys.executable, "app.py"]
    result = run_command(argv, tmp_path, child_env(system), 30)
    assert (result.exit_code, result.output.strip()) == (0, "stok yetersiz: şapka")
    app = start_app(argv, env=system)
    assert not app.wait_ready(Ready(log="never printed"), free_port())
    assert app.log_text().strip() == "stok yetersiz: şapka"


def test_the_package_can_choose_another_encoding(tmp_path: Path) -> None:
    env = child_env({"PYTHONIOENCODING": "cp1254"})
    result = run_command(python("print(chr(351))"), tmp_path, env, 30)
    assert result.output.strip() == "\ufffd"


# free_port


def test_free_port_can_be_used() -> None:
    with socket.socket() as server:
        server.bind(("127.0.0.1", free_port()))


# run_command


def test_run_command_returns_exit_code_and_both_streams(tmp_path: Path) -> None:
    code = "import os, sys; print('out', os.environ['X']); print('err', file=sys.stderr); exit(3)"
    result = run_command(python(code), tmp_path, child_env({"X": "1"}), 30)
    assert (result.exit_code, result.timed_out) == (3, False)
    assert result.output.split() == ["out", "1", "err"]


def test_run_command_output_that_is_not_utf8_is_replaced(tmp_path: Path) -> None:
    code = r"import sys; sys.stdout.buffer.write(b'\xfe ' + 'ğ'.encode())"
    assert run_command(python(code), tmp_path, child_env({}), 30).output == "\ufffd ğ"


def test_run_command_gives_no_input(tmp_path: Path) -> None:
    result = run_command(python("print(repr(input()))"), tmp_path, child_env({}), 30)
    assert result.exit_code == 1
    assert "EOFError" in result.output


def test_run_command_timeout_closes_the_whole_tree(tmp_path: Path) -> None:
    pid_file = tmp_path / "pid"
    code = SPAWN + "time.sleep(60)"
    started = time.monotonic()
    result = run_command(python(code, str(pid_file)), tmp_path, child_env({}), 3)
    assert (result.exit_code, result.timed_out) == (None, True)
    assert "spawned" in result.output
    assert time.monotonic() - started < 15
    assert_gone(pid_file)


@pytest.mark.skipif(
    sys.platform == "win32", reason="Windows does not link an orphan to the command that left it"
)
def test_run_command_leaves_no_background_process(tmp_path: Path) -> None:
    pid_file = tmp_path / "pid"
    result = run_command(python(SPAWN, str(pid_file)), tmp_path, child_env({}), 30)
    assert result.exit_code == 0
    assert_gone(pid_file)


def test_unknown_command_is_named(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="no-such-tool"):
        run_command(["no-such-tool"], tmp_path, child_env({}), 5)


def test_command_path_is_relative_to_the_working_folder(tmp_path: Path) -> None:
    script = tmp_path / "bin" / ("tool.cmd" if sys.platform == "win32" else "tool")
    script.parent.mkdir()
    script.write_text("@echo off\necho hello\n" if script.suffix else "#!/bin/sh\necho hello\n")
    script.chmod(0o755)
    result = run_command(["bin/tool"], tmp_path, child_env({}), 30)
    assert (result.exit_code, result.output.strip()) == (0, "hello")


def test_command_name_is_looked_up_only_on_the_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("here", "app", "on path"):
        folder = tmp_path / name
        folder.mkdir()
        (folder / "tool.cmd").write_text(f"@echo {name}\n")
        # npm puts a shell script like this next to its .cmd file.
        (folder / "tool").write_text(f"#!/bin/sh\necho {name}\n")
        (folder / "tool").chmod(0o755)
    monkeypatch.chdir(tmp_path / "here")
    # Many Windows machines have an empty entry on their PATH.
    path = os.pathsep.join(["", str(tmp_path / "on path"), os.environ["PATH"]])
    result = run_command(["tool"], tmp_path / "app", child_env({"PATH": path}), 30)
    assert (result.exit_code, result.output.strip()) == (0, "on path")


# stop_marked


@pytest.mark.skipif(
    sys.platform == "darwin", reason="only Windows needs it, and macOS can hide an environment"
)
def test_stop_marked_ends_only_what_has_the_mark() -> None:
    marked, other = (
        subprocess.Popen(python(SLEEP), env={**child_env({}), MARK: mark})
        for mark in ("this one", "another one")
    )
    try:
        stop_marked("this one")
        marked.wait(5)
        assert other.poll() is None
    finally:
        for process in (marked, other):
            process.kill()
            process.wait()


# AppProcess


def test_app_is_ready_when_the_path_answers(start_app: StartApp) -> None:
    port = free_port()
    app = start_app(python(SERVE), env={"PORT": str(port)})
    assert app.wait_ready(Ready(http="/health"), port)


def test_app_is_not_ready_while_the_path_fails(start_app: StartApp) -> None:
    port = free_port()
    app = start_app(python(SERVE), env={"PORT": str(port)})
    assert app.wait_ready(Ready(http="/health"), port)
    assert not app.wait_ready(Ready(http="/other", timeout=0.5), port)


def test_app_is_ready_when_the_log_has_the_text(start_app: StartApp) -> None:
    code = "import time; time.sleep(0.3); print('Listening (dev)'); time.sleep(60)"
    app = start_app(python(code))
    assert app.wait_ready(Ready(log="Listening (dev)"), free_port())
    assert not app.wait_ready(Ready(log="something else", timeout=0.3), free_port())


def test_app_that_dies_is_not_waited_for(start_app: StartApp) -> None:
    app = start_app(python("print('bye'); raise SystemExit(1)"))
    started = time.monotonic()
    assert not app.wait_ready(Ready(http="/health", timeout=20), free_port())
    assert time.monotonic() - started < 2
    assert "bye" in app.log_text()


@pytest.mark.parametrize("listen", [False, True], ids=["bound", "silent"])
def test_wait_ready_keeps_its_time_limit(listen: bool, start_app: StartApp) -> None:
    app = start_app(python(SLEEP))
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        if listen:
            server.listen()
        started = time.monotonic()
        assert not app.wait_ready(Ready(http="/", timeout=1), server.getsockname()[1])
        assert 0.9 < time.monotonic() - started < 2


def test_wait_ready_connects_with_a_short_limit(
    start_app: StartApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    limits: list[float] = []

    def connect(connection: http.client.HTTPConnection) -> None:
        assert connection.timeout is not None
        limits.append(connection.timeout)
        raise TimeoutError

    app = start_app(python(SLEEP))
    monkeypatch.setattr(http.client.HTTPConnection, "connect", connect)
    assert not app.wait_ready(Ready(http="/", timeout=1), free_port())
    assert limits
    assert max(limits) <= 0.25


def test_wait_ready_accepts_a_slow_answer(start_app: StartApp) -> None:
    port = free_port()
    app = start_app(python(SERVE), env={"PORT": str(port)})
    assert app.wait_ready(Ready(http="/slow", timeout=10), port)


def test_stop_closes_the_whole_tree_and_can_be_repeated(
    start_app: StartApp, tmp_path: Path
) -> None:
    pid_file = tmp_path / "pid"
    app = start_app(python(SPAWN + "time.sleep(60)", str(pid_file)))
    assert app.wait_ready(Ready(log="spawned"), free_port())
    app.stop()
    assert_gone(pid_file)
    app.stop()
    assert "spawned" in app.log_text()


def test_stop_closes_what_a_crashed_app_left(start_app: StartApp, tmp_path: Path) -> None:
    pid_file, crash = tmp_path / "pid", tmp_path / "crash"
    wait = "while not pathlib.Path(sys.argv[2]).exists(): time.sleep(0.02)"
    app = start_app(python(SPAWN + wait, str(pid_file), str(crash)))
    assert app.wait_ready(Ready(log="spawned"), free_port())
    crash.touch()
    time.sleep(1)
    assert not app.wait_ready(Ready(), free_port())
    app.stop()
    assert_gone(pid_file)


@pytest.mark.skipif(sys.platform == "win32", reason="Windows ends an app without asking it")
def test_stop_lets_the_app_finish_its_work(start_app: StartApp, tmp_path: Path) -> None:
    code = """
import pathlib, signal, time
def finish(*_):
    time.sleep(0.5)
    pathlib.Path("finished").touch()
    raise SystemExit
signal.signal(signal.SIGTERM, finish)
print("ready")
time.sleep(60)
"""
    app = start_app(python(code))
    assert app.wait_ready(Ready(log="ready"), free_port())
    app.stop()
    assert (tmp_path / "finished").exists()


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no signal to ignore")
def test_stop_kills_an_app_that_ignores_the_request(start_app: StartApp, tmp_path: Path) -> None:
    code = (
        "import os, signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN);"
        "open('pid', 'w').write(str(os.getpid())); print('ready'); time.sleep(60)"
    )
    app = start_app(python(code))
    assert app.wait_ready(Ready(log="ready"), free_port())
    app.stop()
    assert_gone(tmp_path / "pid")


def test_stop_before_start_does_nothing(tmp_path: Path) -> None:
    app = AppProcess(python(SLEEP), tmp_path, child_env({}), tmp_path / "app.log")
    app.stop()
    assert app.log_text() == ""


def test_folder_with_spaces_and_turkish_letters(start_app: StartApp, tmp_path: Path) -> None:
    folder = tmp_path / "Masaüstü klasörü ğüşİ"
    folder.mkdir()
    (folder / "uygulama ş.py").write_text(
        "import pathlib, sys, time\n"
        "sys.stdout.buffer.write(pathlib.Path('veri ı.txt').read_bytes())\n"
        "sys.stdout.flush()\n"
        "time.sleep(float(sys.argv[1]))\n",
        "utf-8",
    )
    (folder / "veri ı.txt").write_text("ğüşİ", "utf-8")
    argv = [sys.executable, "uygulama ş.py"]
    result = run_command([*argv, "0"], folder, child_env({}), 30)
    assert (result.exit_code, result.output) == (0, "ğüşİ")
    app = start_app([*argv, "60"], cwd=folder)
    assert app.wait_ready(Ready(log="ğüşİ"), free_port())
