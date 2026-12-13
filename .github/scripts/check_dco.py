"""Reject new commits that lack a DCO sign-off or add extra trailers.

The check starts at the commit that introduced this file. Older history is
not rewritten and is not enumerated here.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

_SCRIPT = Path(".github/scripts/check_dco.py")
_BANNED_PHRASES = (
    "co-authored-by:",
    "generated with",
    "claude",
    "codex",
    "grok",
    "cursor",
    "ai agent",
)


def has_signoff(message: str) -> bool:
    for line in message.splitlines():
        if not line.startswith("Signed-off-by: "):
            continue
        if line[len("Signed-off-by: ") :].strip():
            return True
    return False


def message_problems(message: str) -> list[str]:
    problems: list[str] = []
    if not has_signoff(message):
        problems.append("missing Signed-off-by")
    lowered = message.lower()
    for phrase in _BANNED_PHRASES:
        if phrase in lowered:
            problems.append(f"contains {phrase}")
    return problems


def parse_log(text: str) -> list[tuple[str, str]]:
    parts = text.split("\x1e")
    commits: list[tuple[str, str]] = []
    index = 0
    while index + 1 < len(parts):
        sha = parts[index].strip()
        body = parts[index + 1].strip("\n")
        if sha:
            commits.append((sha, body))
        index += 2
    return commits


def commits_under_policy(repo: Path) -> list[tuple[str, str]]:
    added = subprocess.run(
        [
            "git",
            "log",
            "--diff-filter=A",
            "--format=%H",
            "--",
            _SCRIPT.as_posix(),
        ],
        cwd=repo,
        check=False,
        capture_output=True,
        text=True,
    )
    shas = [line.strip() for line in added.stdout.splitlines() if line.strip()]
    if not shas:
        return []
    first = shas[-1]
    log = subprocess.run(
        ["git", "log", f"--format=%H%x1e%B%x1e", f"{first}^..HEAD"],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    )
    return parse_log(log.stdout)


def main() -> int:
    repo = Path(__file__).resolve().parents[2]
    try:
        commits = commits_under_policy(repo)
    except (OSError, subprocess.CalledProcessError) as exc:
        print(f"dco check failed: {exc}", file=sys.stderr)
        return 1
    failed = False
    for sha, body in commits:
        problems = message_problems(body)
        if not problems:
            continue
        failed = True
        print(f"{sha}: {', '.join(problems)}", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
