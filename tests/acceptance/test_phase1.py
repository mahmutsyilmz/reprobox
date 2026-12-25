"""Phase 1 is done when the installed command reproduces every sample and leaves nothing behind."""

import os
import shutil
import subprocess
import sys
from contextlib import suppress
from pathlib import Path

import psutil
import pytest

SAMPLES = Path(__file__).parents[2] / "samples"


def processes_using(temp: Path) -> list[int]:
    """Find processes by the TEMP they were given, which every child of `repro` inherits."""
    found = []
    for process in psutil.process_iter():
        with suppress(psutil.Error, OSError):
            if process.environ().get("TEMP") == str(temp):
                found.append(process.pid)
    return found


def environment(temp: Path) -> dict[str, str]:
    places = dict.fromkeys(("TEMP", "TMP", "TMPDIR"), str(temp))
    return {**os.environ, **places, "REPROBOX_HOME": str(temp.parent / "home")}


def test_a_process_left_behind_would_be_found(tmp_path: Path) -> None:
    wait = "print('up', flush=True); input()"
    with subprocess.Popen(
        [sys.executable, "-c", wait],
        env=environment(tmp_path),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    ) as process:
        assert process.stdout is not None
        process.stdout.readline()
        assert process.pid in processes_using(tmp_path)
        process.kill()


@pytest.mark.parametrize(
    ("variant", "line", "code"),
    [("broken", "REPRODUCED 10/10", 0), ("fixed", "NOT REPRODUCED 0/10", 1)],
)
@pytest.mark.parametrize("name", ["shop", "rates", "report"])
def test_sample(name: str, variant: str, line: str, code: int, tmp_path: Path) -> None:
    temp = tmp_path / "temp"
    temp.mkdir()
    repro = shutil.which("repro", path=str(Path(sys.executable).parent))
    assert repro, "the repro command is not installed"
    sample = SAMPLES / name
    done = subprocess.run(
        [repro, "run", str(sample / f"{name}.repro"), "--app", str(sample / variant), "--yes"],
        env=environment(temp),
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    assert (done.stdout, done.returncode) == (f"{line}\n", code), done.stderr
    assert processes_using(temp) == []
    assert [*temp.iterdir()] == []
