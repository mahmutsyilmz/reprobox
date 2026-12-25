"""`repro init` and `repro run`, with real commands: none may run without consent."""

import io
import sys
from pathlib import Path
from typing import Any

import pytest

from reprobox.cli import main
from reprobox.package import Bundle, Package, load_bundle, save_bundle

# Leaves a mark in the app folder, so that a test can tell whether and how often it ran.
MARK = "open('ran.txt', 'a').write('x')"
BOOM = f"{MARK}; raise SystemExit('boom')"
FAILURE = [{"step": "only", "exit_code": 1}, {"log_matches": "boom"}]


class Terminal(io.StringIO):
    def isatty(self) -> bool:
        return True


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "home"
    monkeypatch.setenv("REPROBOX_HOME", str(folder))
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\n"))  # not a terminal
    return folder


@pytest.fixture
def app(tmp_path: Path) -> Path:
    folder = tmp_path / "uygulama klasörü"
    folder.mkdir()
    return folder


def python(code: str) -> list[str]:
    return [sys.executable, "-c", code]


def write(path: Path, code: str = BOOM, **fields: Any) -> Path:
    base = {
        "format": 1,
        "name": "test",
        "steps": [{"id": "only", "run": python(code)}],
        "failure": FAILURE,
    }
    save_bundle(Bundle(Package.model_validate({**base, **fields}), {}), path)
    return path


def run(package: Path, app: Path, *options: str) -> int:
    return main(["run", str(package), "--app", str(app), *options])


def answer(monkeypatch: pytest.MonkeyPatch, text: str) -> None:
    monkeypatch.setattr(sys, "stdin", Terminal(text))


def runs(app: Path) -> int:
    mark = app / "ran.txt"
    return len(mark.read_text("utf-8")) if mark.exists() else 0


# trust


def test_without_a_terminal_nothing_runs(
    app: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    package = write(tmp_path / "p", setup=[python(MARK)])
    assert run(package, app) == 3
    assert runs(app) == 0
    output = capsys.readouterr()
    assert output.out == ""
    assert "--yes" in output.err


@pytest.mark.parametrize("stdin", [None, "closed"])
def test_a_missing_or_closed_input_is_no_terminal(
    stdin: str | None, app: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stream = io.StringIO()
    stream.close()
    monkeypatch.setattr(sys, "stdin", None if stdin is None else stream)
    assert run(write(tmp_path / "p"), app) == 3
    assert runs(app) == 0


@pytest.mark.parametrize("text", ["n\n", "\n", "", "yo\n"])
def test_anything_but_yes_runs_nothing(
    text: str, app: Path, tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    answer(monkeypatch, text)
    assert run(write(tmp_path / "p"), app) == 3
    assert runs(app) == 0
    assert not home.exists()


class Interrupted(Terminal):
    """The user presses Ctrl-C instead of answering."""

    def readline(self, size: int | None = -1, /) -> str:
        raise KeyboardInterrupt


def test_ctrl_c_at_the_question_is_a_no(
    app: Path,
    tmp_path: Path,
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(sys, "stdin", Interrupted())
    assert run(write(tmp_path / "p"), app) == 3
    assert capsys.readouterr().err.endswith("[y/N] \nerror: the package is not trusted\n")
    assert runs(app) == 0
    assert not home.exists()


def test_every_command_and_the_environment_are_shown(
    app: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    package = write(
        tmp_path / "p",
        app={
            "start": ["start-it", "şu"],
            "ready": {"http": "/"},
            "env": {"LD_PRELOAD": "evil.so"},
        },
        setup=[["first-setup"], ["second-setup", "a b"]],
        steps=[
            {"id": "get", "http": {"path": "/"}},
            {"id": "only", "run": ["run-it", "\x1b[2K\r\u202e\nhidden"]},
        ],
    )
    assert run(package, app) == 3
    shown = capsys.readouterr().err
    for text in ("start-it", "şu", "LD_PRELOAD", "evil.so", "first-setup", "second-setup", "a b"):
        assert text in shown
    # Nothing in a package may hide what is shown.
    assert r"'run-it', '\x1b[2K\r\u202e\nhidden'" in shown
    assert not {"\x1b", "\r", "\u202e"} & set(shown)


def test_consent_is_remembered_until_the_package_changes(
    app: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    package = write(tmp_path / "p")
    answer(monkeypatch, "y\n")
    assert run(package, app, "--times", "1") == 0
    answer(monkeypatch, "")  # would be a no
    assert run(package, app, "--times", "1") == 0
    assert runs(app) == 2
    definition = package / "repro.yaml"
    definition.write_text(definition.read_text("utf-8").replace("boom'", "boom!'"), "utf-8")
    capsys.readouterr()
    assert run(package, app, "--times", "1") == 3
    assert "Run them?" in capsys.readouterr().err
    assert runs(app) == 2


def test_yes_is_only_for_this_run(app: Path, tmp_path: Path, home: Path) -> None:
    package = write(tmp_path / "p")
    assert run(package, app, "--times", "1", "--yes") == 0
    assert not home.exists()
    assert run(package, app, "--times", "1") == 3


def test_consent_counts_even_if_it_cannot_be_stored(
    app: Path,
    tmp_path: Path,
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home.write_text("a file where the folder should be", "utf-8")
    answer(monkeypatch, "yes\n")
    assert run(write(tmp_path / "p"), app, "--times", "1") == 0
    assert "warning: cannot remember" in capsys.readouterr().err


# results

# Fails every second time; the first time it does not.
FLAKY = f"{MARK}; import sys; sys.exit('boom' if len(open('ran.txt').read()) % 2 == 0 else 0)"


@pytest.mark.parametrize(
    ("fields", "line", "code"),
    [
        ({"code": BOOM}, "REPRODUCED 4/4", 0),
        ({"code": MARK}, "NOT REPRODUCED 0/4", 1),
        ({"code": FLAKY}, "UNSTABLE 2/4", 2),
        (
            {"code": MARK, "setup": [python("raise SystemExit('no\\x1b data')")]},
            "UNRESOLVED: setup command 1: exit code 1: no\\x1b data",
            2,
        ),
    ],
)
def test_result_line_and_exit_code(
    fields: dict[str, Any],
    line: str,
    code: int,
    app: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert run(write(tmp_path / "p", **fields), app, "--times", "4", "--yes") == code
    assert capsys.readouterr().out == f"{line}\n"


def test_one_unresolved_attempt_is_enough_not_to_say_not_reproduced(
    app: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    second_fails = f"{MARK}; import sys; sys.exit(len(open('ran.txt').read()) == 2)"
    package = write(tmp_path / "p", code="", setup=[python(second_fails)])
    assert run(package, app, "--times", "3", "--yes") == 2
    assert capsys.readouterr().out == "UNRESOLVED: setup command 1: exit code 1\n"


def test_ctrl_c_during_the_run_is_unresolved(
    app: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def interrupted(*_: object) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr("reprobox.cli.run_many", interrupted)
    assert run(write(tmp_path / "p"), app, "--yes") == 2
    assert capsys.readouterr().out == "UNRESOLVED: interrupted\n"


def test_an_unexpected_error_is_not_taken_for_not_reproduced(
    app: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    serve = (
        "import http.server, os, socketserver; socketserver.TCPServer(('127.0.0.1',"
        " int(os.environ['PORT'])), http.server.SimpleHTTPRequestHandler).serve_forever()"
    )
    package = write(
        tmp_path / "p",
        app={"start": python(serve), "ready": {"http": "/"}, "env": {"PORT": "${PORT}"}},
        steps=[{"id": "only", "http": {"path": "/"}, "timeout": 1e308}],
    )
    assert run(package, app, "--yes") == 2
    output = capsys.readouterr().out
    assert output.startswith("UNRESOLVED: OverflowError: ")
    assert output.count("\n") == 1


def test_default_is_ten_times_in_the_current_folder(
    app: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    package = write(tmp_path / "p")
    monkeypatch.chdir(app)
    assert main(["run", str(package), "--yes"]) == 0
    assert capsys.readouterr().out == "REPRODUCED 10/10\n"
    assert runs(app) == 10


@pytest.mark.parametrize("weak", [True, False])
def test_a_weak_failure_gets_a_warning(
    weak: bool, app: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    checks: list[dict[str, Any]] = [{"step": "only", "status": 500}]
    if not weak:
        checks.append({"log_matches": "boom"})
    run(write(tmp_path / "p", failure=checks), app, "--times", "1", "--yes")
    warned = "warning: failure only checks the status code\n" in capsys.readouterr().err
    assert warned == weak


def test_text_that_the_terminal_cannot_show_does_not_stop_the_run(
    app: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    errors = io.BytesIO()
    monkeypatch.setattr(sys, "stderr", io.TextIOWrapper(errors, "cp1252", write_through=True))
    package = write(tmp_path / "p", code=f"{BOOM} # ğ")
    assert run(package, app, "--times", "1", "--yes") == 0
    assert b"\\u011f" in errors.getvalue()


# wrong usage


def test_wrong_usage_exits_with_3(
    app: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    package = write(tmp_path / "p")
    assert run(tmp_path / "missing", app, "--yes") == 3
    assert "missing" in capsys.readouterr().err
    assert run(package, tmp_path / "no app", "--yes") == 3
    assert "no app" in capsys.readouterr().err
    for times in ("0", "-1", "many"):
        assert run(package, app, "--yes", "--times", times) == 3
        expected = f"argument --times: must be a whole number of at least 1, not {times!r}\n"
        assert capsys.readouterr().err.endswith(expected)
    assert main(["run"]) == 3
    assert runs(app) == 0


# init


def test_init_writes_a_package_that_loads(tmp_path: Path) -> None:
    path = tmp_path / "yeni klasör" / "ödeme: hatası.repro"
    if sys.platform == "win32":
        path = path.with_name("ödeme hatası.repro")
    assert main(["init", str(path)]) == 0
    assert load_bundle(path).spec.name == path.stem


@pytest.mark.parametrize("kind", ["file", "folder"])
def test_init_does_not_write_to_an_existing_path(
    kind: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "there"
    if kind == "file":
        path.write_text("mine", "utf-8")
    else:
        path.mkdir()
    assert main(["init", str(path)]) == 3
    assert "already exists" in capsys.readouterr().err
    assert path.read_text("utf-8") == "mine" if kind == "file" else not [*path.iterdir()]


def test_init_reports_a_path_that_cannot_be_made(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "file").write_text("mine", "utf-8")
    assert main(["init", str(tmp_path / "file" / "package")]) == 3
    assert "error: " in capsys.readouterr().err
