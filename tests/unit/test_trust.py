import json
from pathlib import Path

import pytest

from reprobox.trust import add_trust, is_trusted


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "ev klasörü" / "reprobox"
    monkeypatch.setenv("REPROBOX_HOME", str(folder))
    return folder


def test_only_what_was_added_is_trusted(home: Path) -> None:
    assert not is_trusted("a1")
    add_trust("a1")
    add_trust("b2")
    add_trust("a1")
    assert is_trusted("a1")
    assert is_trusted("b2")
    assert not is_trusted("a")
    assert [path.name for path in home.iterdir()] == ["trusted.json"]


@pytest.mark.parametrize(
    "content",
    [b"", b"{", b"\xff\xfe", b"null", b'"a1"', b'{"a1": true}', b'["a1", 5]', b"[" * 200_000],
    ids=["empty", "cut", "not utf-8", "null", "text", "mapping", "number", "deep"],
)
def test_a_broken_file_means_no_trust_and_can_be_replaced(home: Path, content: bytes) -> None:
    home.mkdir(parents=True)
    (home / "trusted.json").write_bytes(content)
    assert not is_trusted("a1")
    add_trust("b2")
    assert is_trusted("b2")
    assert not is_trusted("a1")


def test_without_the_variable_the_file_is_in_the_home_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("REPROBOX_HOME", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    add_trust("a1")
    assert "a1" in json.loads((tmp_path / ".reprobox" / "trusted.json").read_text("utf-8"))
