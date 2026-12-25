import copy
import json
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import yaml

from reprobox.package import PackageError, digest, load_bundle, save_bundle

SAMPLES = Path(__file__).parents[2] / "samples"

# The example from section 5 of the design.
EXAMPLE = """\
format: 1
name: negative-stock
source: {commit: 4f2a91c}
app:
  start: ["python", "app.py"]
  ready: {http: /health, timeout: 20}
  env: {PORT: "${PORT}", DB_PATH: "${WORK}/shop.db", RATES_URL: "${mock.rates}"}
files: [seed/orders.json]
setup:
  - ["python", "load.py", "${WORK}/seed/orders.json"]
mocks:
  rates:
    - {method: GET, path: /usd, status: 200, json: {rate: 41.2}}
steps:
  - {id: cart, http: {method: POST, path: /cart, json: {sku: A1, qty: 2}}, save: {cart_id: "$.id"}}
  - {id: pay, http: {method: POST, path: "/cart/${cart_id}/pay"}}
failure:
  - {step: pay, status: 500}
  - {log_matches: "ValueError: negative stock"}
expect:
  - {step: pay, status: 409}
"""

MINIMAL: dict[str, Any] = {
    "format": 1,
    "name": "tool",
    "steps": [{"id": "go", "run": ["tool"]}],
    "failure": [{"step": "go", "exit_code": 1}],
}


def write(folder: Path, spec: str | dict[str, Any], files: dict[str, bytes] | None = None) -> Path:
    text = spec if isinstance(spec, str) else yaml.safe_dump(spec, allow_unicode=True)
    folder.mkdir(parents=True)
    (folder / "repro.yaml").write_text(text, "utf-8")
    for name, content in (files or {}).items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes(content)
    return folder


def minimal(**changes: Any) -> dict[str, Any]:
    return {**copy.deepcopy(MINIMAL), **changes}


def with_app(http: dict[str, Any]) -> dict[str, Any]:
    return minimal(
        app={"start": ["app"], "ready": {"http": "/"}},
        steps=[{"id": "go", "http": http}],
        failure=[{"step": "go", "status": 500}],
    )


def test_loads_the_example_from_the_design(tmp_path: Path) -> None:
    bundle = load_bundle(write(tmp_path / "p", EXAMPLE, {"seed/orders.json": b"[]"}))

    spec = bundle.spec
    assert spec.name == "negative-stock"
    assert spec.source == {"commit": "4f2a91c"}
    assert spec.app is not None
    assert spec.app.start == ["python", "app.py"]
    assert (spec.app.ready.http, spec.app.ready.log, spec.app.ready.timeout) == (
        "/health",
        None,
        20,
    )
    assert spec.app.env["RATES_URL"] == "${mock.rates}"
    assert spec.app.copy_ is False
    assert spec.setup == [["python", "load.py", "${WORK}/seed/orders.json"]]
    assert spec.mocks["rates"][0].json_ == {"rate": 41.2}
    cart, pay = spec.steps
    assert cart.http is not None and pay.http is not None
    assert (cart.http.method, cart.http.json_) == ("POST", {"sku": "A1", "qty": 2})
    assert cart.save == {"cart_id": "$.id"}
    assert (pay.keep, pay.timeout, pay.run) == (False, 30, None)
    assert (spec.failure[0].step, spec.failure[0].status) == ("pay", 500)
    assert spec.failure[1].log_matches == "ValueError: negative stock"
    assert spec.expect[0].status == 409
    assert bundle.files == {"seed/orders.json": b"[]"}


@pytest.mark.parametrize("name", ["shop", "rates", "report"])
def test_sample_packages_survive_a_round_trip(name: str, tmp_path: Path) -> None:
    bundle = load_bundle(SAMPLES / name / f"{name}.repro")
    save_bundle(bundle, tmp_path / "copy")

    loaded = load_bundle(tmp_path / "copy")
    assert loaded == bundle
    assert digest(loaded) == digest(bundle)


def test_a_package_without_an_app_is_valid(tmp_path: Path) -> None:
    assert load_bundle(write(tmp_path / "p", MINIMAL)).spec.app is None


UNKNOWN_FIELDS: list[tuple[str, dict[str, Any]]] = [
    ("sleep", minimal(sleep=1)),
    ("retries", minimal(steps=[{"id": "go", "run": ["tool"], "retries": 2}])),
    ("cookies", with_app({"path": "/", "cookies": {}})),
    ("json_", with_app({"path": "/", "json_": 1})),
    ("keep", minimal(failure=[{"step": "go", "exit_code": 1, "keep": True}])),
    ("delay", minimal(mocks={"rates": [{"path": "/", "delay": 1}]})),
]

REJECTED: list[tuple[str, str, dict[str, Any]]] = [
    *(("unknown field " + field, field, spec) for field, spec in UNKNOWN_FIELDS),
    ("newer format", "format 2 is not supported", minimal(format=2, new_field=1)),
    ("no format", "format", {k: v for k, v in MINIMAL.items() if k != "format"}),
    (
        "http and run together",
        "exactly one of http and run",
        minimal(
            app={"start": ["app"], "ready": {"http": "/"}},
            steps=[{"id": "go", "run": ["tool"], "http": {"path": "/"}}],
        ),
    ),
    ("neither http nor run", "exactly one of http and run", minimal(steps=[{"id": "go"}])),
    ("http step without app", "needs app", minimal(steps=[{"id": "go", "http": {"path": "/"}}])),
    ("repeated step id", "more than once", minimal(steps=[{"id": "go", "run": ["tool"]}] * 2)),
    (
        "failure names no step",
        "failure: there is no step",
        minimal(failure=[{"step": "gone", "exit_code": 1}]),
    ),
    (
        "expect names no step",
        "expect: there is no step",
        minimal(expect=[{"step": "gone", "exit_code": 0}]),
    ),
    ("status without step", "status", minimal(failure=[{"status": 500}])),
    ("body without step", "body_contains", minimal(failure=[{"body_contains": "x"}])),
    ("exit code without step", "exit_code", minimal(failure=[{"exit_code": 0}])),
    ("empty failure", "failure", minimal(failure=[])),
    ("no failure", "failure", {k: v for k, v in MINIMAL.items() if k != "failure"}),
    ("check without condition", "failure", minimal(failure=[{"step": "go"}])),
    ("bad pattern", "log_matches: '(' is not", minimal(failure=[{"log_matches": "("}])),
    ("empty command", "run", minimal(steps=[{"id": "go", "run": []}])),
    ("file not in the package", "files", minimal(files=["seed.json"])),
    (
        "date in json",
        "json",
        with_app({"path": "/", "json": {"day": yaml.safe_load("2026-01-02")}}),
    ),
    *(
        (f"{number} in {place}", "json", spec)
        for number in ("nan", "inf", "-inf")
        for place, spec in [
            ("request json", with_app({"path": "/", "json": {"x": [float(number)]}})),
            ("mock json", minimal(mocks={"m": [{"path": "/", "json": float(number)}]})),
        ]
    ),
    (
        "endless timeout",
        "timeout",
        minimal(steps=[{"id": "go", "run": ["tool"], "timeout": float("inf")}]),
    ),
    ("nan in source", "source", minimal(source={"x": float("nan")})),
]


@pytest.mark.parametrize(
    ("message", "spec"), [case[1:] for case in REJECTED], ids=[case[0] for case in REJECTED]
)
def test_rejected_packages(message: str, spec: dict[str, Any], tmp_path: Path) -> None:
    with pytest.raises(PackageError) as caught:
        load_bundle(write(tmp_path / "p", spec))

    assert message in str(caught.value).removeprefix(str(tmp_path))


@pytest.mark.parametrize(
    "name",
    [
        "../x",
        "seed/../../x",
        "/x",
        "C:/x",
        "C:x",
        "..\\x",
        "\\x",
        "seed\\x",
        "",
        ".",
        "./x",
        "seed/",
    ],
)
def test_file_paths_must_stay_inside_the_package(name: str, tmp_path: Path) -> None:
    (tmp_path / "x").write_bytes(b"outside")
    with pytest.raises(PackageError, match="files"):
        load_bundle(write(tmp_path / "p", minimal(files=[name]), {"x": b"", "seed/x": b""}))


@pytest.mark.parametrize(
    "name",
    [
        "repro.yaml.",
        "repro.yaml ",
        "seed./x",
        "NUL",
        "seed/CON.json",
        "com1.tar.gz",
        "aux .txt",
        "LPT\u00b9",
        "a?.json",
        "seed/x:y",
        "a\tb",
    ],
)
def test_file_names_must_work_on_windows(name: str, tmp_path: Path) -> None:
    # The file is not created: the name alone must be the reason, also where it cannot exist.
    with pytest.raises(PackageError, match=r"files.*not a valid file name on Windows"):
        load_bundle(write(tmp_path / "p", minimal(files=[name])))


@pytest.mark.parametrize("name", [".env", "console.json", "com10", "a b.json", "seed/v1.2/x"])
def test_ordinary_file_names_are_accepted(name: str, tmp_path: Path) -> None:
    package = write(tmp_path / "p", minimal(files=[name]), {name: b"1"})
    assert load_bundle(package).files == {name: b"1"}


@pytest.mark.parametrize(
    "names",
    [
        ["a.json", "A.json"],
        ["seed/a", "Seed/A"],
        ["\u00fc", "u\u0308"],
        ["a", "A/b"],
        ["A/b", "a"],
    ],
    ids=["case", "folder case", "unicode form", "file then folder", "folder then file"],
)
def test_files_must_not_overwrite_each_other(names: list[str], tmp_path: Path) -> None:
    with pytest.raises(PackageError, match=r"files.*same path"):
        load_bundle(write(tmp_path / "p", minimal(files=names)))


@pytest.mark.parametrize("name", ["repro.yaml", "Repro.YAML"])
def test_the_definition_is_not_a_data_file(name: str, tmp_path: Path) -> None:
    with pytest.raises(PackageError, match=r"files.*reserved"):
        load_bundle(write(tmp_path / "p", minimal(files=[name])))


def test_a_link_must_not_bring_in_a_file_from_outside(tmp_path: Path) -> None:
    (tmp_path / "secret").write_bytes(b"token")
    package = write(tmp_path / "p", minimal(files=["data"]))
    try:
        (package / "data").symlink_to(tmp_path / "secret")
    except OSError:
        pytest.skip("this account may not create links")

    with pytest.raises(PackageError, match=r"files.*data"):
        load_bundle(package)


@pytest.mark.parametrize(
    "content",
    [b"name: [", b"name: \xff\xfe", b"- a list", b"", b"name: 2026-13-45"],
    ids=["broken yaml", "not utf-8", "not a mapping", "empty", "impossible date"],
)
def test_unreadable_definitions(content: bytes, tmp_path: Path) -> None:
    (tmp_path / "repro.yaml").write_bytes(content)
    with pytest.raises(PackageError, match=r"repro\.yaml"):
        load_bundle(tmp_path)


def test_deeply_nested_definitions(tmp_path: Path) -> None:
    nested = "[" * 3000 + "]" * 3000
    text = yaml.safe_dump(MINIMAL) + f"source: {{x: {nested}}}\n"
    with pytest.raises(PackageError, match=r"repro\.yaml.*nested too deeply"):
        load_bundle(write(tmp_path / "p", text))


def test_a_folder_without_a_definition(tmp_path: Path) -> None:
    with pytest.raises(PackageError, match=r"repro\.yaml"):
        load_bundle(tmp_path / "missing")


def test_yaml_cannot_create_python_objects(tmp_path: Path) -> None:
    (tmp_path / "repro.yaml").write_text("name: !!python/object/apply:os.getcwd []", "utf-8")
    with pytest.raises(PackageError):
        load_bundle(tmp_path)


def test_null_json_is_kept_and_differs_from_no_json(tmp_path: Path) -> None:
    null = load_bundle(write(tmp_path / "null", with_app({"path": "/", "json": None})))
    absent = load_bundle(write(tmp_path / "absent", with_app({"path": "/"})))
    save_bundle(null, tmp_path / "null copy")
    save_bundle(absent, tmp_path / "absent copy")

    for folder, given in [("null", True), ("absent", False)]:
        for path in (tmp_path / folder, tmp_path / f"{folder} copy"):
            http = load_bundle(path).spec.steps[0].http
            assert http is not None
            assert http.json_ is None
            assert ("json_" in http.model_fields_set) is given
    assert digest(null) != digest(absent)


def test_null_json_in_a_mock_is_kept(tmp_path: Path) -> None:
    routes = [{"path": "/a", "json": None}, {"path": "/b"}]
    save_bundle(load_bundle(write(tmp_path / "p", minimal(mocks={"m": routes}))), tmp_path / "q")

    null, absent = load_bundle(tmp_path / "q").spec.mocks["m"]
    assert "json_" in null.model_fields_set
    assert "json_" not in absent.model_fields_set


def test_turkish_names_and_contents_survive(tmp_path: Path) -> None:
    name, content = "ürün listesi.json", "ğüşİ\r\n".encode()
    spec = minimal(name="Sipariş ğüşİ", files=[name])
    bundle = load_bundle(write(tmp_path / "Masaüstü klasörü", spec, {name: content}))
    save_bundle(bundle, tmp_path / "yeni klasör" / "çıktı")

    copied = tmp_path / "yeni klasör" / "çıktı"
    assert load_bundle(copied) == bundle
    assert (copied / name).read_bytes() == content
    assert "name: Sipariş ğüşİ\n" in (copied / "repro.yaml").read_text("utf-8")


@pytest.mark.parametrize(
    "text",
    [
        "a\x85b",
        "\x85",
        "a \x85 b",
        "a\x85\n\nb\x85",
        "ğ\x85ü",
        "a\u2028b\u2029c",
        "a\r\nb\rc",
        "\ufeffa",
        "a\ud800b",
    ],
    ids=ascii,
)
def test_line_breaks_and_special_characters_survive(text: str, tmp_path: Path) -> None:
    spec = with_app({"path": "/", "body": text, "headers": {text: text}, "json": {text: [text]}})
    bundle = load_bundle(write(tmp_path / "p", json.dumps(spec)))
    save_bundle(bundle, tmp_path / "copy")

    loaded = load_bundle(tmp_path / "copy")
    http = loaded.spec.steps[0].http
    assert http is not None
    assert (http.body, http.headers, http.json_) == (text, {text: text}, {text: [text]})
    assert digest(loaded) == digest(bundle)


@pytest.mark.parametrize("kind", ["folder", "file"])
def test_save_does_not_write_to_an_existing_path(kind: str, tmp_path: Path) -> None:
    bundle = load_bundle(write(tmp_path / "p", MINIMAL))
    target = tmp_path / "taken"
    if kind == "folder":
        target.mkdir()
    else:
        target.write_text("mine", "utf-8")

    with pytest.raises(PackageError, match="taken"):
        save_bundle(bundle, target)

    assert list(target.iterdir()) == [] if kind == "folder" else target.read_text() == "mine"


def reordered(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: reordered(value[key]) for key in reversed(value)}
    return [reordered(item) for item in value] if isinstance(value, list) else value


def test_digest_does_not_depend_on_field_order(tmp_path: Path) -> None:
    files = {"seed/orders.json": b"[]"}
    spec = reordered(yaml.safe_load(EXAMPLE))
    first = load_bundle(write(tmp_path / "a", EXAMPLE, files))
    text = yaml.safe_dump(spec, sort_keys=False)
    assert text.startswith("expect:")
    second = load_bundle(write(tmp_path / "b", text, files))

    assert digest(first) == digest(second)
    assert len(digest(first)) == 64


CHANGES: list[Callable[[dict[str, Any]], Any]] = [
    lambda spec: spec.update(setup=[["rm", "x"]]),
    lambda spec: spec["steps"][0].update(run=["other"]),
    lambda spec: spec["steps"].insert(0, {"id": "first", "run": ["tool"]}),
]


@pytest.mark.parametrize("change", CHANGES, ids=["setup", "command", "step"])
def test_digest_changes_with_the_definition(
    change: Callable[[dict[str, Any]], Any], tmp_path: Path
) -> None:
    changed = minimal()
    change(changed)
    before = load_bundle(write(tmp_path / "a", MINIMAL))
    after = load_bundle(write(tmp_path / "b", changed))
    assert digest(before) != digest(after)


def test_digest_changes_with_file_contents(tmp_path: Path) -> None:
    bundle = load_bundle(write(tmp_path / "p", minimal(files=["a"]), {"a": b"1"}))
    assert digest(bundle) != digest(replace(bundle, files={"a": b"2"}))
