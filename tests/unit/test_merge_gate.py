import unicodedata
from dataclasses import replace
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import pytest
import yaml

import merge_gate
from merge_gate import PullRequest, decide, review_state

ROOT = Path(__file__).parents[2]
HEAD = "a" * 40
OLDER = "b" * 40

CLEAN = PullRequest(
    author="mahmutsyilmz",
    head_ref="claude/gorev-05",
    base_ref="main",
    behind_by=0,
    files=("src/reprobox/process.py", "tests/unit/test_process.py", "docs/durum.md"),
    ci="success",
    review="clean",
    labelled=True,
)


def verdict(pr: PullRequest, stop_requested: bool = False) -> str:
    return decide(pr, stop_requested)[0]


def test_clean_pull_request_is_merged() -> None:
    assert verdict(CLEAN) == "merge"


@pytest.mark.parametrize(
    "change",
    [
        {"ci": "missing"},
        {"ci": "pending"},
        {"ci": "failure"},
        {"review": "missing"},
        {"review": "not clean"},
        {"labelled": False},
    ],
)
def test_ci_review_and_label_are_all_required(change: dict[str, Any]) -> None:
    assert verdict(replace(CLEAN, **change)) == "skip"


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
    broken = replace(CLEAN, files=("CLAUDE.md",), ci="failure")
    assert verdict(broken) == "skip"


def test_empty_file_list_waits_for_the_owner() -> None:
    assert verdict(replace(CLEAN, files=())) == "ask"


def comment(first_line: str, author: str | None = "mahmutsyilmz") -> dict[str, Any]:
    user = None if author is None else {"login": author}
    return {"user": user, "body": f"{first_line}\n\nAyrıntılar."}


PASSED = comment(f"[ajan] İncelenen commit {HEAD}: geçti")
FAILED = comment(f"[ajan] İncelenen commit {HEAD}: düzeltme gerekiyor")
PASSED_OLDER = comment(f"[ajan] İncelenen commit {OLDER}: geçti")
OTHER = comment("[ajan] @mahmutsyilmz bu PR senin kararını bekliyor")


@pytest.mark.parametrize(
    ("oldest_first", "state"),
    [
        ([], "missing"),
        ([OTHER], "missing"),
        ([PASSED], "clean"),
        ([PASSED, OTHER], "clean"),
        ([FAILED, PASSED], "clean"),
        ([PASSED, FAILED], "not clean"),
        # The reviewer finished an older commit after a new one was pushed.
        ([PASSED_OLDER], "not clean"),
        ([PASSED, PASSED_OLDER], "not clean"),
    ],
)
def test_only_the_newest_review_of_the_current_commit_counts(
    oldest_first: list[dict[str, Any]], state: str
) -> None:
    assert review_state(oldest_first, HEAD) == state


@pytest.mark.parametrize("author", ["someone-else", "mahmutsyilmz-x", "github-actions[bot]", None])
def test_review_comments_by_others_do_not_count(author: str | None) -> None:
    passed = comment(f"[ajan] İncelenen commit {HEAD}: geçti", author)
    failed = comment(f"[ajan] İncelenen commit {HEAD}: düzeltme gerekiyor", author)
    assert review_state([passed], HEAD) == "missing"
    assert review_state([PASSED, failed], HEAD) == "clean"


@pytest.mark.parametrize(
    "first_line",
    [
        f"[ajan] İncelenen commit {HEAD[:7]}: geçti",
        f"[ajan] İncelenen commit `{HEAD}`: geçti",
        f"[ajan] İncelenen commit {HEAD}: **geçti**",
        f"[ajan] İncelenen commit {HEAD}: geçti ama düzeltme gerekiyor",
        f"[ajan] İncelenen commit {HEAD}:\ngeçti",
        f"\n [ajan] İncelenen commit {HEAD}: düzeltme gerekiyor",
        "[ajan] İncelenen commit",
    ],
)
def test_a_review_in_any_other_wording_is_not_clean(first_line: str) -> None:
    assert review_state([PASSED, comment(first_line)], HEAD) == "not clean"


def test_letters_with_separate_accents_are_the_same_text() -> None:
    failed = {**FAILED, "body": unicodedata.normalize("NFD", FAILED["body"])}
    assert failed != FAILED
    assert review_state([PASSED, failed], HEAD) == "not clean"


def test_reviewer_is_told_to_write_what_the_gate_reads() -> None:
    prompt = (ROOT / "prompts" / "inceleme.md").read_text("utf-8")
    lines = [line.strip() for line in prompt.splitlines()]
    assert merge_gate.CLEAN_REVIEW.format(sha="<SHA>") in lines
    assert merge_gate.REVIEW_START in merge_gate.CLEAN_REVIEW
    assert f"labels[]={merge_gate.CLEAN_LABEL}" in prompt


def test_workflow_never_runs_pull_request_code() -> None:
    text = (ROOT / ".github" / "workflows" / "merge.yml").read_text("utf-8")
    workflow = yaml.safe_load(text)
    triggers = workflow[True]  # YAML 1.1 reads the key `on` as true
    # Unlike `pull_request`, all of these run the workflow file that is on `main`.
    assert set(triggers) == {
        "workflow_run",
        "pull_request_target",
        "issues",
        "workflow_dispatch",
    }
    assert set(triggers["pull_request_target"]["types"]) == {"labeled", "synchronize"}
    checkouts = [
        step
        for job in workflow["jobs"].values()
        for step in job["steps"]
        if step.get("uses", "").startswith("actions/checkout@")
    ]
    assert [step["with"]["ref"] for step in checkouts] == ["main"]
    assert "github.event" not in text
    assert "github.head_ref" not in text


class FakeGitHub:
    """Answers like the REST API for one open pull request and records the writes."""

    def __init__(self, files: list[dict[str, Any]], **overrides: Any) -> None:
        self.files = files
        self.labels: list[str] = overrides.pop("labels", ["inceleme-temiz"])
        self.comments: list[dict[str, Any]] = overrides.pop("comments", [PASSED])
        self.stop_issues: list[dict[str, Any]] = overrides.pop("stop_issues", [])
        self.check_app: str = overrides.pop("check_app", "github-actions")
        self.pull = {
            "number": 7,
            "draft": False,
            "user": {"login": "mahmutsyilmz"},
            "head": {"ref": "claude/gorev-05", "sha": HEAD},
            "base": {"ref": "main"},
            "changed_files": len(files),
            **overrides,
        }
        self.writes: list[tuple[str, str, dict[str, Any]]] = []

    def __call__(self, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
        if method != "GET":
            self.writes.append((method, path, body or {}))
            return {}
        route, _, query = path.partition("?")
        if route.endswith("/issues"):
            return self.stop_issues
        if route.endswith("/pulls"):
            return [{"number": 7}]
        if route.endswith("/pulls/7"):
            return {**self.pull, "labels": [{"name": name} for name in self.labels]}
        if route.endswith("/pulls/7/files"):
            return self.files
        if route.endswith("/issues/7/comments"):
            asked = parse_qs(query)
            size, page = int(asked["per_page"][0]), int(asked["page"][0])
            return self.comments[size * (page - 1) : size * page]
        if route.endswith(f"/compare/main...{HEAD}"):
            return {"behind_by": 0}
        if route.endswith(f"/commits/{HEAD}/check-runs"):
            run = {"name": "ci", "conclusion": "success", "app": {"slug": self.check_app}}
            return {"check_runs": [run]}
        raise AssertionError(f"unexpected request: {method} {path}")


SOURCE = {"filename": "src/reprobox/process.py"}


def test_merge_is_pinned_to_the_reviewed_commit() -> None:
    github = FakeGitHub([SOURCE])
    merge_gate.run("o/r", github)
    assert github.writes == [
        ("PUT", "repos/o/r/pulls/7/merge", {"sha": HEAD, "merge_method": "squash"})
    ]


def test_owner_is_mentioned_and_label_is_added() -> None:
    github = FakeGitHub([{"filename": "CLAUDE.md"}])
    merge_gate.run("o/r", github)
    request, label = github.writes
    assert request[:2] == ("POST", "repos/o/r/issues/7/comments")
    assert "@mahmutsyilmz" in request[2]["body"]
    assert "CLAUDE.md" in request[2]["body"]
    assert label == ("POST", "repos/o/r/issues/7/labels", {"labels": ["mahmut-bekliyor"]})


def test_owner_is_mentioned_only_once() -> None:
    github = FakeGitHub([{"filename": "CLAUDE.md"}], labels=["inceleme-temiz", "mahmut-bekliyor"])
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
        {"labels": []},
        {"check_app": "another-app"},
    ],
)
def test_nothing_is_written_when_the_pull_request_is_skipped(state: dict[str, Any]) -> None:
    github = FakeGitHub([SOURCE], **state)
    merge_gate.run("o/r", github)
    assert github.writes == []


def test_newest_review_is_found_behind_many_comments() -> None:
    github = FakeGitHub([SOURCE], comments=[PASSED, *[OTHER] * 100, FAILED])
    merge_gate.run("o/r", github)
    assert not any(write[0] == "PUT" for write in github.writes)


@pytest.mark.parametrize("comments", [[], [FAILED], [PASSED_OLDER]])
def test_label_without_a_clean_review_of_this_commit_is_removed(
    comments: list[dict[str, Any]],
) -> None:
    # Adding a label that is already there raises no event, so the next clean review would
    # go unnoticed if a stale one stayed.
    github = FakeGitHub([SOURCE], comments=comments)
    merge_gate.run("o/r", github)
    assert github.writes == [("DELETE", "repos/o/r/issues/7/labels/inceleme-temiz", {})]
