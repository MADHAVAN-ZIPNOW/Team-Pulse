"""git on this PC. Hard rule: Claude's work only ever lands on a feature branch; main and development change only by an approved pull request."""
from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

PROTECTED = ("main", "master", "development", "dev", "release", "production")


class GitError(Exception):
    """Message is safe to show: it never contains a token."""


def run(args: list[str], cwd: str | Path, env: dict[str, str] | None = None, check: bool = True) -> str:
    full = {**os.environ, **(env or {})}
    res = subprocess.run(["git", *args], cwd=str(cwd), env=full, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=900)
    if check and res.returncode:
        raise GitError(f"git {args[0]} failed: {(res.stderr or res.stdout).strip()[-300:]}")
    return (res.stdout or "").strip()


def slug(text: str, limit: int = 40) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    if len(s) > limit:  # cut at a word, not in the middle of one
        cut = s[:limit + 1]
        s = (cut.rsplit("-", 1)[0] if "-" in cut[limit // 2:] else cut[:limit]).strip("-")
    return s or "work"


def is_feature(branch: str) -> bool:
    return branch.startswith("feature/") and branch not in PROTECTED


def current(repo: str | Path) -> str:
    return run(["rev-parse", "--abbrev-ref", "HEAD"], repo)


def guard(repo: str | Path) -> str:
    """Refuses to go on when the checked-out branch is not a feature branch."""
    b = current(repo)
    if not is_feature(b):
        raise GitError(f"Refusing to commit or push on '{b}'. Claude works only on feature/ branches.")
    return b


def changed_lines(repo: str | Path, base: str) -> int:
    """Lines added plus removed on this branch compared with `base` (the size of the pull request)."""
    out = run(["diff", "--shortstat", f"origin/{base}...HEAD"], repo, check=False)
    return sum(int(n) for n in re.findall(r"(\d+) (?:insertion|deletion)", out))


GENERATED = ("**/node_modules/", "**/coverage/", "**/.dart_tool/", "**/.gradle/", "**/__pycache__/", "*.log", ".env", ".env.*", "!.env.example")   # never part of a commit: they are rebuilt from the lock files


def keep_out(repo: str | Path) -> None:
    """A good developer never commits installed packages or generated output: make sure the root .gitignore names them, and take out of the index what an earlier commit let in."""
    gi = Path(repo) / ".gitignore"
    have = gi.read_text(encoding="utf-8").splitlines() if gi.is_file() else []
    missing = [g for g in GENERATED if g not in have and g.removeprefix("**/") not in have]
    if missing:
        gi.write_text(chr(10).join([*have, *missing]) + chr(10), encoding="utf-8")
    tracked = run(["ls-files", "--", "*node_modules/*", "*/coverage/*", "coverage/*", "*/.dart_tool/*", "*/.gradle/*", ".env", "*/.env", ".env.local", "*/.env.local"], repo, check=False)
    paths = [t.strip('"') for t in tracked.splitlines() if t.strip()]
    batch: list[str] = []
    size = 0
    for p in [*paths, None]:   # Windows refuses a command line over ~32,000 characters (WinError 206): send the paths in small batches
        if p is None or size + len(p) + 3 > 12000:
            if batch:
                run(["rm", "-r", "-q", "--cached", "--ignore-unmatch", "--", *batch], repo, check=False)
            batch, size = [], 0
        if p is not None:
            batch.append(p)
            size += len(p) + 3


def commit_all(repo: str | Path, message: str) -> str | None:
    """Commits everything changed and returns the short sha (None when nothing changed). Only on a feature branch."""
    guard(repo)
    if not run(["status", "--porcelain"], repo):   # nothing changed: nothing to commit (the ignore file is only added together with real work)
        return None
    keep_out(repo)
    run(["add", "-A"], repo)
    if not run(["status", "--porcelain"], repo):
        return None
    run(["-c", "user.name=Claude (DTEK Automation)", "-c", "user.email=noreply@anthropic.com", "commit", "-q", "-m", message + "\n\nCo-Authored-By: Claude <noreply@anthropic.com>"], repo)
    return run(["rev-parse", "--short", "HEAD"], repo)


def push(repo: str | Path, env: dict[str, str]) -> str:
    b = guard(repo)
    run(["push", "-u", "origin", b], repo, env)  # never --force
    return b


def merge_in(repo: str | Path, target: str) -> list[str]:
    """Merges origin/<target> into the current feature branch. Returns the files with conflicts ([] = merged cleanly or nothing to do)."""
    guard(repo)
    res = subprocess.run(["git", "-c", "user.name=Claude (DTEK Automation)", "-c", "user.email=noreply@anthropic.com", "merge", "--no-edit", f"origin/{target}"],
                         cwd=str(repo), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
    if res.returncode == 0:
        return []
    files = run(["diff", "--name-only", "--diff-filter=U"], repo, check=False).splitlines()
    if not files:  # failed for another reason
        run(["merge", "--abort"], repo, check=False)
        raise GitError("git merge failed: " + (res.stderr or res.stdout).strip()[-300:])
    return files


def markers_left(repo: str | Path, files: list[str]) -> list[str]:
    """Conflict files that still contain <<<<<<< / >>>>>>> lines."""
    bad = []
    for f in files:
        try:
            text = (Path(repo) / f).read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        if re.search(r"^(<<<<<<< |>>>>>>> )", text, re.M):
            bad.append(f)
    return bad


def abort_merge(repo: str | Path) -> None:
    run(["merge", "--abort"], repo, check=False)
