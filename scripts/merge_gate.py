"""Decide whether an open pull request may be merged without the owner.

Runs from `main` in the `merge` workflow and never checks out pull request code. It is a
quality gate, not a security boundary: the agents and the owner share one GitHub account.
"""

import json
import os
import re
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from fnmatch import fnmatchcase
from typing import Any, Literal

OWNER = "mahmutsyilmz"
BASE = "main"
CI_CHECK = "ci"
REVIEW_CHECK = "ajan-inceleme"
STOP_LABEL = "dur"
WAITING_LABEL = "mahmut-bekliyor"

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
    statuses: Mapping[str, str]


def decide(pr: PullRequest, stop_requested: bool) -> tuple[Decision, str]:
    # Skips come first: the owner is only called for work that is otherwise ready.
    if stop_requested:
        return "skip", f"an open `{STOP_LABEL}` issue stops all merging"
    if pr.author != OWNER or pr.base_ref != BASE:
        return "skip", f"not a pull request by {OWNER} into {BASE}"
    for check in (CI_CHECK, REVIEW_CHECK):
        state = pr.statuses.get(check, "missing")
        if state != "success":
            return "skip", f"`{check}` is {state}"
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


def review_state(newest_first: Sequence[Mapping[str, Any]]) -> str:
    for status in newest_first:
        if status["context"] == REVIEW_CHECK and (status["creator"] or {}).get("login") == OWNER:
            return str(status["state"])
    return "missing"


def _ci_state(check_runs: Sequence[Mapping[str, Any]]) -> str:
    states = {
        str(run["conclusion"] or "pending")
        for run in check_runs
        if run["name"] == CI_CHECK and run["app"]["slug"] == "github-actions"
    }
    return states.pop() if len(states) == 1 else "missing" if not states else "mixed"


def _changed_files(repo: str, pull: Mapping[str, Any], api: Api) -> tuple[str, ...]:
    entries: list[Mapping[str, Any]] = []
    for page in range(1, 32):
        found = api("GET", f"repos/{repo}/pulls/{pull['number']}/files?per_page=100&page={page}")
        entries += found
        if len(found) < 100:
            break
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
    reviews = api("GET", f"repos/{repo}/commits/{sha}/statuses?per_page=100")
    return PullRequest(
        author=pull["user"]["login"],
        head_ref=pull["head"]["ref"],
        base_ref=base,
        behind_by=api("GET", f"repos/{repo}/compare/{base}...{sha}")["behind_by"],
        files=_changed_files(repo, pull, api),
        statuses={
            CI_CHECK: _ci_state(checks["check_runs"]),
            REVIEW_CHECK: review_state(reviews),
        },
    )


def _ask_owner(repo: str, pull: Mapping[str, Any], reason: str, api: Api) -> None:
    if WAITING_LABEL in {label["name"] for label in pull["labels"]}:
        return
    issue = f"repos/{repo}/issues/{pull['number']}"
    text = f"[ajan] @{OWNER} bu PR senin kararını bekliyor: {reason}. Uygunsa merge edebilirsin."
    api("POST", f"{issue}/comments", {"body": text})
    api("POST", f"{issue}/labels", {"labels": [WAITING_LABEL]})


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
