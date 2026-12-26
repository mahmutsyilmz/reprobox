"""Phase 2 is done when the installed command shrinks every sample to its known smallest form."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from reprobox.package import Bundle, Package, digest, load_bundle
from reprobox.runner import Attempt, Outcome, attempt

SAMPLES = Path(__file__).parents[2] / "samples"
LIMIT_SECONDS = 300
REPRODUCED = Outcome.REPRODUCED


def shrink(name: str, tmp_path: Path) -> Bundle:
    repro = shutil.which("repro", path=str(Path(sys.executable).parent))
    assert repro, "the repro command is not installed"
    original = SAMPLES / name / f"{name}.repro"
    before = digest(load_bundle(original))
    smaller = tmp_path / f"{name}.min.repro"
    app = ["--app", str(SAMPLES / name / "broken")]
    env = {**os.environ, "REPROBOX_HOME": str(tmp_path / "home")}

    def run(*argv: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [repro, *argv, *app],
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            timeout=LIMIT_SECONDS,
        )

    done = run("minimize", str(original), "--out", str(smaller), "--yes")
    assert done.returncode == 0, done.stdout + done.stderr
    print(done.stdout)
    assert digest(load_bundle(original)) == before
    again = run("run", str(smaller))  # without --yes: it is trusted
    assert (again.stdout, again.returncode) == ("REPRODUCED 10/10\n", 0), again.stderr
    return load_bundle(smaller)


def definition(bundle: Bundle) -> dict[str, Any]:
    return bundle.spec.model_dump(by_alias=True, exclude_unset=True)


def try_with(
    name: str, bundle: Bundle, files: dict[str, bytes] | None = None, **fields: Any
) -> Attempt:
    # The checks of `expect` play no part here, and a package without their step is not valid.
    spec = Package.model_validate({**definition(bundle), "expect": [], **fields})
    changed = Bundle(spec, bundle.files if files is None else files)
    return attempt(changed, SAMPLES / name / "broken")


def without(items: list[Any], index: int) -> list[Any]:
    return items[:index] + items[index + 1 :]


def test_shop(tmp_path: Path) -> None:
    small = shrink("shop", tmp_path)
    steps = definition(small)["steps"]
    assert [step["http"]["path"].rpartition("/")[2] for step in steps] == [
        "orders",
        "cancel",
        "pay",
    ]
    products = json.loads(small.files["seed/products.json"])
    order = steps[0]["http"]["json"]
    assert products == [{"sku": order["sku"]}]
    assert set(order) == {"sku", "qty"}

    # The last step is the one that `failure` looks at, so a package without it is not valid.
    for index in range(len(steps) - 1):
        assert try_with("shop", small, steps=without(steps, index)).outcome is not REPRODUCED
    for field in order:
        rest = {key: value for key, value in order.items() if key != field}
        first = {**steps[0], "http": {**steps[0]["http"], "json": rest}}
        assert try_with("shop", small, steps=[first, *steps[1:]]).outcome is not REPRODUCED
    for data in (b"[]", b"[{}]"):
        files = {"seed/products.json": data}
        assert try_with("shop", small, files).outcome is not REPRODUCED


def test_rates(tmp_path: Path) -> None:
    small = shrink("rates", tmp_path)
    fields = definition(small)
    assert [step["http"]["path"].partition("&")[0] for step in fields["steps"]] == [
        "/price?currency=usd"
    ]
    (route,) = fields["mocks"]["rates"]
    assert route["path"] == "/usd"
    assert route["json"] == {"rate": None}
    # Not the similar failure of an answer without the field.
    assert "properties of null" in try_with("rates", small).log

    assert try_with("rates", small, steps=[]).outcome is not REPRODUCED
    assert try_with("rates", small, mocks={"rates": []}).outcome is not REPRODUCED
    no_field = try_with("rates", small, mocks={"rates": [{**route, "json": {}}]})
    assert no_field.outcome is not REPRODUCED
    assert "properties of undefined" in no_field.log


def test_report(tmp_path: Path) -> None:
    small = shrink("report", tmp_path)
    assert [step.id for step in small.spec.steps] == ["report"]
    (line,) = small.files["sales.csv"].splitlines()
    assert line.endswith(b",0")
    assert try_with("report", small, {"sales.csv": b""}).outcome is not REPRODUCED
