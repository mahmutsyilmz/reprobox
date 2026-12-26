"""`repro minimize`, with real commands."""

import io
import sys
from pathlib import Path
from typing import Any

import pytest

from reprobox.cli import main
from reprobox.package import Bundle, Package, digest, load_bundle, save_bundle
from reprobox.runner import RunReport, attempt, run_many

# Leaves a mark in the app folder, so that a test can tell how often it ran.
MARK = "open('ran.txt', 'a').write('x')"
# Fails when the data still has the bad line. A traceback shows the code, so the text of the
# failure must not stand in it as it is.
BOOM = (
    f"{MARK}; import sys, pathlib;"
    " sys.exit('bo' + 'om' if 'bad' in pathlib.Path(sys.argv[1]).read_text() else 0)"
)
LINES = b"".join(b"line %d\n" % number for number in range(20)) + b"bad\n"


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "home"
    monkeypatch.setenv("REPROBOX_HOME", str(folder))
    monkeypatch.setattr(sys, "stdin", io.StringIO())  # not a terminal
    return folder


@pytest.fixture
def app(tmp_path: Path) -> Path:
    folder = tmp_path / "uygulama klasörü"
    folder.mkdir()
    return folder


def write(path: Path, code: str = BOOM, **fields: Any) -> Path:
    base = {
        "format": 1,
        "name": "test",
        "files": ["data.txt"],
        "steps": [
            {"id": "noise", "run": [sys.executable, "-c", ""]},
            {"id": "only", "run": [sys.executable, "-c", code, "${WORK}/data.txt"]},
        ],
        "failure": [{"step": "only", "exit_code": 1}, {"log_matches": "boom"}],
    }
    spec = Package.model_validate({**base, **fields})
    save_bundle(Bundle(spec, {"data.txt": LINES}), path)
    return path


def minimize(package: Path, app: Path, *options: str) -> int:
    return main(["minimize", str(package), "--app", str(app), *options])


def runs(app: Path) -> int:
    mark = app / "ran.txt"
    return len(mark.read_text("utf-8")) if mark.exists() else 0


def test_the_smaller_package_is_written_next_to_the_original(
    app: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    package = write(tmp_path / "ödeme hatası.repro")
    before = digest(load_bundle(package))
    assert minimize(package, app, "--yes") == 0
    smaller = tmp_path / "ödeme hatası.min.repro"
    summary, written = capsys.readouterr().out.splitlines()
    assert summary.startswith("steps 2 -> 1, files 1 -> 1, lines 21 -> 1, ")
    assert summary.endswith(" runs")
    assert written.startswith("written: ")
    bundle = load_bundle(smaller)
    assert [step.id for step in bundle.spec.steps] == ["only"]
    assert bundle.files == {"data.txt": b"bad\n"}
    assert digest(load_bundle(package)) == before


def test_the_smaller_package_runs_without_a_question(
    app: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    package = write(tmp_path / "p.repro")
    smaller = tmp_path / "klasör" / "small"
    assert minimize(package, app, "--yes", "--out", str(smaller)) == 0
    assert not (tmp_path / "p.min.repro").exists()
    capsys.readouterr()
    assert main(["run", str(smaller), "--app", str(app)]) == 0
    assert capsys.readouterr() == ("REPRODUCED 10/10\n", "")


def test_the_package_can_be_the_current_folder(
    app: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(write(tmp_path / "p.repro"))
    assert minimize(Path(), app, "--yes") == 0
    assert (tmp_path / "p.min.repro").is_dir()


def test_trust_that_cannot_be_stored_is_only_a_warning(
    app: Path, tmp_path: Path, home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    home.write_text("a file where the folder should be", "utf-8")
    assert minimize(write(tmp_path / "p.repro"), app, "--yes") == 0
    assert (tmp_path / "p.min.repro").is_dir()
    assert "warning: cannot remember" in capsys.readouterr().err


# Fails every second time; the first time it does not.
FLAKY = f"{MARK}; import sys; sys.exit('boom' if len(open('ran.txt').read()) % 2 == 0 else 0)"


@pytest.mark.parametrize(
    ("code", "line"), [(FLAKY, "UNSTABLE 5/10"), (MARK, "NOT REPRODUCED 0/10")]
)
def test_a_package_that_does_not_always_fail_is_refused(
    code: str, line: str, app: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert minimize(write(tmp_path / "p.repro", code), app, "--yes") == 2
    output = capsys.readouterr()
    assert output.out == f"{line}\n"
    assert "not minimized" in output.err
    assert runs(app) == 10
    assert not (tmp_path / "p.min.repro").exists()


def test_a_result_that_does_not_always_fail_is_not_written(
    app: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Without the noise step the failure still comes, but only every second time.
    noise = [sys.executable, "-c", "open('noise.txt', 'w').close()"]
    code = (
        f"{MARK}; import os, sys; noise = os.path.exists('noise.txt');"
        " noise and os.remove('noise.txt');"
        " sys.exit('boom' if noise or len(open('ran.txt').read()) % 2 else 0)"
    )
    steps = [{"id": "noise", "run": noise}, {"id": "only", "run": [sys.executable, "-c", code]}]
    assert minimize(write(tmp_path / "p.repro", steps=steps), app, "--yes") == 2
    output = capsys.readouterr()
    assert output.out == "UNSTABLE 5/10\n"
    assert "nothing was written" in output.err
    assert not (tmp_path / "p.min.repro").exists()


@pytest.mark.parametrize("option", ["--max-runs", "--max-time"])
def test_when_the_budget_ends_the_best_so_far_is_written(
    option: str,
    app: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    if option == "--max-time":
        ticks = iter(range(1000))
        monkeypatch.setattr("reprobox.minimize.engine.monotonic", lambda: next(ticks))
    package = write(tmp_path / "p.repro")
    assert minimize(package, app, "--yes", option, "4") == 2
    summary, _, last = capsys.readouterr().out.splitlines()
    assert summary.startswith("steps 2 -> 1, ")
    assert summary.endswith(f" {4 if option == '--max-runs' else 3} runs")
    assert last == "not guaranteed minimal"
    smaller = load_bundle(tmp_path / "p.min.repro")
    assert len(smaller.files["data.txt"]) > len(b"bad\n")
    assert run_many(smaller, app).stable


def test_ctrl_c_while_shrinking_keeps_the_best_so_far(
    app: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    count = 0

    def interrupted(bundle: Bundle, app_dir: Path) -> object:
        nonlocal count
        count += 1
        if count == 4:
            raise KeyboardInterrupt
        return attempt(bundle, app_dir)

    monkeypatch.setattr("reprobox.cli.attempt", interrupted)
    assert minimize(write(tmp_path / "p.repro"), app, "--yes") == 2
    assert capsys.readouterr().out.endswith("\nnot guaranteed minimal\n")
    assert len(load_bundle(tmp_path / "p.min.repro").spec.steps) == 1


@pytest.mark.parametrize("call", [1, 2])
def test_ctrl_c_during_a_check_writes_nothing(
    call: int,
    app: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    calls = 0

    def interrupted(bundle: Bundle, app_dir: Path) -> RunReport:
        nonlocal calls
        calls += 1
        if calls == call:
            raise KeyboardInterrupt
        return run_many(bundle, app_dir)

    monkeypatch.setattr("reprobox.cli.run_many", interrupted)
    assert minimize(write(tmp_path / "p.repro"), app, "--yes") == 2
    assert capsys.readouterr().out == "UNRESOLVED: interrupted\n"
    assert not (tmp_path / "p.min.repro").exists()


def test_progress_goes_to_stderr(
    app: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert minimize(write(tmp_path / "p.repro"), app, "--yes") == 0
    shown = [line for line in capsys.readouterr().err.splitlines() if " runs: " in line]
    assert shown[-1].endswith("steps 1, files 1, lines 1")
    # Only a smaller size is worth a line.
    sizes = [line.partition(": ")[2] for line in shown]
    assert len(sizes) == len(set(sizes))


def test_an_existing_output_is_not_touched(
    app: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    package = write(tmp_path / "p.repro")
    (tmp_path / "p.min.repro").write_text("mine", "utf-8")
    assert minimize(package, app, "--yes") == 3
    assert "already exists" in capsys.readouterr().err
    assert minimize(package, app, "--yes", "--out", str(package)) == 3
    assert (tmp_path / "p.min.repro").read_text("utf-8") == "mine"
    assert runs(app) == 0


def test_an_output_that_cannot_be_written_is_reported(
    app: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "file").write_text("mine", "utf-8")
    out = str(tmp_path / "file" / "small")
    assert minimize(write(tmp_path / "p.repro"), app, "--yes", "--out", out) == 3
    assert "error: " in capsys.readouterr().err


def test_wrong_usage_runs_nothing(app: Path, tmp_path: Path) -> None:
    package = write(tmp_path / "p.repro")
    assert minimize(package, app) == 3  # not trusted
    assert minimize(tmp_path / "missing", app, "--yes") == 3
    assert minimize(package, tmp_path / "no app", "--yes") == 3
    assert minimize(package, app, "--yes", "--max-runs", "0") == 3
    assert minimize(package, app, "--yes", "--max-time", "soon") == 3
    assert runs(app) == 0
