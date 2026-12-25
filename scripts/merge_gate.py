"""Decide whether an open pull request may be merged without the owner.

Runs from `main` in the `merge` workflow and never checks out pull request code. It is a
quality gate, not a security boundary: the agents and the owner share one GitHub account.
"""

import json
import os
import re
import subprocess
import sys
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from fnmatch import fnmatchcase
from itertools import count
from typing import Any, Literal

OWNER = "mahmutsyilmz"
BASE = "main"
CI_CHECK = "ci"
CLEAN_LABEL = "inceleme-temiz"
STOP_LABEL = "dur"
WAITING_LABEL = "mahmut-bekliyor"

# Cloud sessions may not write commit statuses, so the reviewer adds a label. A label belongs
# to the pull request and not to a commit; the first line of the review comment names the commit.
# A label left from an older commit is harmless for that reason. It is never removed here: the
# reviewer adds it before the comment, and a run in between would take the new label away.
REVIEW_START = "[ajan] İncelenen commit"
CLEAN_REVIEW = "[ajan] İncelenen commit {sha}: geçti"

# Both come from the approved plan. A new plan has to extend them.
PLANNED_TASKS = range(1, 16)
PHASE_ENDS = frozenset({3, 9, 14, 15})

# `*` also matches `/` here, so `prompts/*` covers every depth.
PROTECTED = (
    "CLAUDE.md",
    "*/CLAUDE.md",
    ".mcp.json",
    "pyproject.toml",
    "uv.lock",
    ".github/*",
    ".claude/*",
    "prompts/*",
    "scripts/*",
    "docs/adr/*",
    "docs/superpowers/*",
    "tests/acceptance/*",
)

Decision = Literal["merge", "ask", "skip"]
Api = Callable[..., Any]


@dataclass(frozen=True)
class PullRequest:
    author: str
    head_ref: str
    base_ref: str
    behind_by: int
    files: tuple[str, ...]
    ci: str
    review: str
    labelled: bool


def decide(pr: PullRequest, stop_requested: bool) -> tuple[Decision, str]:
    # Skips come first: the owner is only called for work that is otherwise ready.
    if stop_requested:
        return "skip", f"an open `{STOP_LABEL}` issue stops all merging"
    if pr.author != OWNER or pr.base_ref != BASE:
        return "skip", f"not a pull request by {OWNER} into {BASE}"
    if pr.ci != "success":
        return "skip", f"`{CI_CHECK}` is {pr.ci}"
    if pr.review != "clean":
        return "skip", f"review of the newest commit is {pr.review}"
    if not pr.labelled:
        return "skip", f"label `{CLEAN_LABEL}` is missing"
    if pr.behind_by:
        return "skip", f"branch is {pr.behind_by} commit(s) behind {BASE}"

    branch = re.fullmatch(r"claude/gorev-([0-9]{2})", pr.head_ref)
    if branch is None:
        return "ask", "`" + pr.head_ref + "` bir görev dalı değil"
    task = int(branch[1])
    if task not in PLANNED_TASKS:
        return "ask", f"Görev {task} onaylı planda yok"
    if task in PHASE_ENDS:
        return "ask", f"Görev {task} bir faz sonu"
    if not pr.files:
        return "ask", "dosya listesi okunamadı"
    touched = [f for f in pr.files if any(fnmatchcase(f, rule) for rule in PROTECTED)]
    if touched:
        return "ask", "korunan dosya değişiyor: " + ", ".join(f"`{f}`" for f in touched[:10])
    return "merge", "checks passed and nothing needs the owner"


def review_state(oldest_first: Sequence[Mapping[str, Any]], sha: str) -> str:
    for comment in reversed(oldest_first):
        text = unicodedata.normalize("NFC", comment["body"]).lstrip()
        if (comment["user"] or {}).get("login") == OWNER and text.startswith(REVIEW_START):
            first_line = text.splitlines()[0].rstrip()
            return "clean" if first_line == CLEAN_REVIEW.format(sha=sha) else "not clean"
    return "missing"


def _ci_state(check_runs: Sequence[Mapping[str, Any]]) -> str:
    states = {
        str(run["conclusion"] or "pending")
        for run in check_runs
        if run["name"] == CI_CHECK and run["app"]["slug"] == "github-actions"
    }
    return states.pop() if len(states) == 1 else "missing" if not states else "mixed"


def _all_pages(path: str, api: Api) -> list[Mapping[str, Any]]:
    entries: list[Mapping[str, Any]] = []
    for page in count(1):
        found = api("GET", f"{path}?per_page=100&page={page}")
        entries += found
        if len(found) < 100:
            break
    return entries


def _changed_files(repo: str, pull: Mapping[str, Any], api: Api) -> tuple[str, ...]:
    entries = _all_pages(f"repos/{repo}/pulls/{pull['number']}/files", api)
    if len(entries) != pull["changed_files"]:
        return ()  # GitHub truncates very large lists; `decide` sends these to the owner.
    names = [
        entry[key] for entry in entries for key in ("filename", "previous_filename") if key in entry
    ]
    return tuple(names)


def _load(repo: str, pull: Mapping[str, Any], api: Api) -> PullRequest:
    sha = pull["head"]["sha"]
    base = pull["base"]["ref"]
    checks = api("GET", f"repos/{repo}/commits/{sha}/check-runs?check_name={CI_CHECK}")
    comments = _all_pages(f"repos/{repo}/issues/{pull['number']}/comments", api)
    return PullRequest(
        author=pull["user"]["login"],
        head_ref=pull["head"]["ref"],
        base_ref=base,
        behind_by=api("GET", f"repos/{repo}/compare/{base}...{sha}")["behind_by"],
        files=_changed_files(repo, pull, api),
        ci=_ci_state(checks["check_runs"]),
        review=review_state(comments, sha),
        labelled=CLEAN_LABEL in {label["name"] for label in pull["labels"]},
    )


def _ask_owner(repo: str, pull: Mapping[str, Any], reason: str, api: Api) -> None:
    if WAITING_LABEL in {label["name"] for label in pull["labels"]}:
        return
    issue = f"repos/{repo}/issues/{pull['number']}"
    text = f"[ajan] @{OWNER} bu PR senin kararını bekliyor: {reason}. Uygunsa merge edebilirsin."
    api("POST", f"{issue}/comments", {"body": text})
    api("POST", f"{issue}/labels", {"labels": [WAITING_LABEL]})


def _delete_branch(repo: str, branch: str, api: Api) -> None:
    # GitHub's own "delete branch on merge" did not act on a merge by this workflow (#4).
    try:
        api("DELETE", f"repos/{repo}/git/refs/heads/{branch}")
    except RuntimeError as error:
        print(f"branch `{branch}` was not deleted: {error}")


def run(repo: str, api: Api) -> None:
    stops = api("GET", f"repos/{repo}/issues?state=open&labels={STOP_LABEL}&creator={OWNER}")
    for listed in api("GET", f"repos/{repo}/pulls?state=open&base={BASE}&per_page=100"):
        pull = api("GET", f"repos/{repo}/pulls/{listed['number']}")
        # Anyone can open a pull request here; do not spend API calls on strangers.
        if pull["draft"] or pull["user"]["login"] != OWNER:
            continue
        decision, reason = decide(_load(repo, pull, api), stop_requested=bool(stops))
        print(f"#{pull['number']}: {decision} ({reason})")
        if decision == "merge":
            body = {"sha": pull["head"]["sha"], "merge_method": "squash"}
            api("PUT", f"repos/{repo}/pulls/{pull['number']}/merge", body)
            # `decide` merges nothing but `claude/gorev-NN`, so no other branch gets here.
            _delete_branch(repo, pull["head"]["ref"], api)
        elif decision == "ask":
            _ask_owner(repo, pull, reason, api)


def github_api(method: str, path: str, body: Mapping[str, Any] | None = None) -> Any:
    command = ["gh", "api", "--method", method, path]
    if body is not None:
        command += ["--input", "-"]
    done = subprocess.run(  # noqa: S603
        command,
        input=None if body is None else json.dumps(body),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    if done.returncode:
        raise RuntimeError(f"{method} {path}: {done.stderr.strip()} {done.stdout.strip()}")
    return json.loads(done.stdout) if done.stdout.strip() else None


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    run(os.environ["GITHUB_REPOSITORY"], github_api)
