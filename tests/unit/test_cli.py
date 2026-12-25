import pytest

from reprobox.cli import main


def test_version_is_printed(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--version"]) == 0
    assert capsys.readouterr().out == "repro 0.1.0.dev0\n"


def test_unknown_command_exits_with_3_not_argparse_default_2(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main(["nope"]) == 3
    assert "nope" in capsys.readouterr().err


def test_no_arguments_shows_help_and_counts_as_wrong_usage(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main([]) == 3
    assert "usage: repro" in capsys.readouterr().err
