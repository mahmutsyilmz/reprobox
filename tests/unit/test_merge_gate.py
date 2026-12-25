from dataclasses import replace
from typing import Any

import pytest

import merge_gate
from merge_gate import PullRequest, decide

CLEAN = PullRequest(
    author="mahmutsyilmz",
    head_ref="claude/gorev-05",
    base_ref="main",
    behind_by=0,
    files=("src/reprobox/process.py", "tests/unit/test_process.py", "docs/durum.md"),
    statuses={"ci": "success", "ajan-inceleme": "success"},
)


def verdict(pr: PullRequest, stop_requested: bool = False) -> str:
    return decide(pr, stop_requested)[0]


def test_clean_pull_request_is_merged() -> None:
    assert verdict(CLEAN) == "merge"


@pytest.mark.parametrize("check", ["ci", "ajan-inceleme"])
@pytest.mark.parametrize("state", [None, "pending", "failure"])
def test_every_check_must_have_succeeded(check: str, state: str | None) -> None:
    statuses = {**CLEAN.statuses, check: state}
    present = {name: value for name, value in statuses.items() if value is not None}
    assert verdict(replace(CLEAN, statuses=present)) == "skip"


def test_stop_request_blocks_merging() -> None:
    assert verdict(CLEAN, stop_requested=True) == "skip"


@pytest.mark.parametrize(
    "change", [{"author": "someone-else"}, {"base_ref": "release"}, {"behind_by": 1}]
)
def test_foreign_or_outdated_pull_requests_are_skipped(change: dict[str, Any]) -> None:
    assert verdict(replace(CLEAN, **change)) == "skip"


@pytest.mark.parametrize(
    "branch",
    ["feature/x", "claude/gorev-5", "claude/gorev-05-b", "claude/gorev-05\n", "x/claude/gorev-05"],
)
def test_other_branch_names_wait_for_the_owner(branch: str) -> None:
    assert verdict(replace(CLEAN, head_ref=branch)) == "ask"


@pytest.mark.parametrize("task", ["03", "09", "14", "15"])
def test_phase_ends_wait_for_the_owner(task: str) -> None:
    assert verdict(replace(CLEAN, head_ref=f"claude/gorev-{task}")) == "ask"


@pytest.mark.parametrize("task", ["00", "16", "99"])
def test_tasks_outside_the_approved_plan_wait_for_the_owner(task: str) -> None:
    assert verdict(replace(CLEAN, head_ref=f"claude/gorev-{task}")) == "ask"


@pytest.mark.parametrize(
    "path",
    [
        "CLAUDE.md",
        ".mcp.json",
        "src/reprobox/CLAUDE.md",
        "pyproject.toml",
        "uv.lock",
        ".github/workflows/ci.yml",
        ".claude/settings.json",
        "prompts/gece.md",
        "scripts/merge_gate.py",
        "docs/adr/0001-x.md",
        "docs/superpowers/plans/x.md",
        "tests/acceptance/test_phase1.py",
    ],
)
def test_protected_files_wait_for_the_owner(path: str) -> None:
    assert verdict(replace(CLEAN, files=(*CLEAN.files, path))) == "ask"


def test_owner_is_not_called_for_a_broken_pull_request() -> None:
    broken = replace(CLEAN, files=("CLAUDE.md",), statuses={"ci": "failure"})
    assert verdict(broken) == "skip"


def test_empty_file_list_waits_for_the_owner() -> None:
    assert verdict(replace(CLEAN, files=())) == "ask"


class FakeGitHub:
    """Answers like the REST API for one open pull request and records the writes."""

    def __init__(self, files: list[dict[str, Any]], **overrides: Any) -> None:
        self.files = files
        self.labels: list[str] = overrides.pop("labels", [])
        self.stop_issues: list[dict[str, Any]] = overrides.pop("stop_issues", [])
        self.review_author: str = overrides.pop("review_author", "mahmutsyilmz")
        self.check_app: str = overrides.pop("check_app", "github-actions")
        self.pull = {
            "number": 7,
            "draft": False,
            "user": {"login": "mahmutsyilmz"},
            "head": {"ref": "claude/gorev-05", "sha": "abc"},
            "base": {"ref": "main"},
            "changed_files": len(files),
            **overrides,
        }
        self.writes: list[tuple[str, str, dict[str, Any]]] = []

    def __call__(self, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
        if method != "GET":
            self.writes.append((method, path, body or {}))
            return {}
        route = path.split("?")[0]
        if route.endswith("/issues"):
            return self.stop_issues
        if route.endswith("/pulls"):
            return [{"number": 7}]
        if route.endswith("/pulls/7"):
            return {**self.pull, "labels": [{"name": name} for name in self.labels]}
        if route.endswith("/pulls/7/files"):
            return self.files
        if route.endswith("/compare/main...abc"):
            return {"behind_by": 0}
        if route.endswith("/commits/abc/check-runs"):
            run = {"name": "ci", "conclusion": "success", "app": {"slug": self.check_app}}
            return {"check_runs": [run]}
        if route.endswith("/commits/abc/statuses"):
            creator = {"login": self.review_author}
            status = {"context": "ajan-inceleme", "state": "success", "creator": creator}
            return [status]
        raise AssertionError(f"unexpected request: {method} {path}")


SOURCE = {"filename": "src/reprobox/process.py"}


def test_merge_is_pinned_to_the_reviewed_commit() -> None:
    github = FakeGitHub([SOURCE])
    merge_gate.run("o/r", github)
    assert github.writes == [
        ("PUT", "repos/o/r/pulls/7/merge", {"sha": "abc", "merge_method": "squash"})
    ]


def test_owner_is_mentioned_and_label_is_added() -> None:
    github = FakeGitHub([{"filename": "CLAUDE.md"}])
    merge_gate.run("o/r", github)
    comment, label = github.writes
    assert comment[:2] == ("POST", "repos/o/r/issues/7/comments")
    assert "@mahmutsyilmz" in comment[2]["body"]
    assert "CLAUDE.md" in comment[2]["body"]
    assert label == ("POST", "repos/o/r/issues/7/labels", {"labels": ["mahmut-bekliyor"]})


def test_owner_is_mentioned_only_once() -> None:
    github = FakeGitHub([{"filename": "CLAUDE.md"}], labels=["mahmut-bekliyor"])
    merge_gate.run("o/r", github)
    assert github.writes == []


def test_moving_a_protected_file_away_still_waits_for_the_owner() -> None:
    moved = {"filename": "docs/old.md", "previous_filename": "prompts/gece.md"}
    github = FakeGitHub([moved])
    merge_gate.run("o/r", github)
    assert [write[0] for write in github.writes] == ["POST", "POST"]


def test_incomplete_file_list_is_never_merged() -> None:
    github = FakeGitHub([SOURCE], changed_files=4000)
    merge_gate.run("o/r", github)
    assert not any(write[0] == "PUT" for write in github.writes)


@pytest.mark.parametrize(
    "state",
    [
        {"draft": True},
        {"stop_issues": [{"number": 3}]},
        {"review_author": "someone-else"},
        {"check_app": "another-app"},
    ],
)
def test_nothing_is_written_when_the_pull_request_is_skipped(state: dict[str, Any]) -> None:
    github = FakeGitHub([SOURCE], **state)
    merge_gate.run("o/r", github)
    assert github.writes == []


def test_only_the_newest_review_result_counts() -> None:
    newest_first = [
        {"context": "ajan-inceleme", "state": "failure", "creator": {"login": "mahmutsyilmz"}},
        {"context": "ajan-inceleme", "state": "success", "creator": {"login": "mahmutsyilmz"}},
    ]
    assert merge_gate.review_state(newest_first) == "failure"
