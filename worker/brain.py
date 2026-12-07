"""Claude Code on this PC (the `claude` command, signed in as the person who runs the worker): planning and coding."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Callable

TIMEOUT = int(os.getenv("WORKER_CLAUDE_TIMEOUT", "1500"))
MODEL = os.getenv("WORKER_MODEL", "").strip()
CODE_TOOLS = ["Read", "Edit", "Write", "Glob", "Grep", "Bash(git status:*)", "Bash(git diff:*)", "Bash(git log:*)", "Bash(python:*)", "Bash(python3:*)", "Bash(pytest:*)",
              "Bash(pip install:*)", "Bash(npm:*)", "Bash(npx:*)", "Bash(node:*)", "Bash(dotnet:*)", "Bash(ls:*)", "Bash(mkdir:*)"]
NEVER = ["Bash(git push:*)", "Bash(git commit:*)", "Bash(git checkout:*)", "Bash(git switch:*)", "Bash(git branch:*)", "Bash(git reset:*)", "Bash(git merge:*)", "Bash(git rebase:*)",
         "Bash(rm -rf:*)", "Bash(az:*)", "WebFetch", "WebSearch"]


# Production mode: the project belongs to TeamPulse's Claude developer (TeamPulse says so in the job). Claude may then search the web (images, docs, libraries),
# download free-licence assets, and build Flutter / Android apps. It is switched on only for the length of that job.
PRO = False
PRO_TOOLS = ["WebSearch", "WebFetch", "Bash(flutter:*)", "Bash(dart:*)", "Bash(curl:*)", "Bash(cp:*)", "Bash(mv:*)", "Bash(cd:*)"]


class BrainError(Exception):
    pass


# The shared account: set by the worker. `account()` returns (name, token) of the account to use now ("" token = this PC's own login);
# `on_limit(name)` reports that this account is full and returns the account to use instead.
account: "Callable[[], tuple[str, str]] | None" = None
on_limit: "Callable[[str], tuple[str, str]] | None" = None
_cached: dict = {"label": "", "token": "", "at": 0.0}


def _current() -> tuple[str, str]:
    if account is None:
        return "", ""
    if time.time() - _cached["at"] > 60:                 # asked at most once a minute
        _cached.update(zip(("label", "token"), account()), at=time.time())
    return _cached["label"], _cached["token"]


class StoppedByUser(BrainError):
    """The person pressed Stop while Claude was working."""


def _kill_tree(proc: "subprocess.Popen[str]") -> None:
    try:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True, timeout=30)
        else:
            proc.kill()
    except Exception:  # noqa: BLE001 - it may already be gone
        pass


def claude_path() -> str:
    found = os.getenv("CLAUDE_CLI_PATH", "").strip() or shutil.which("claude") or (shutil.which("claude.cmd") if sys.platform == "win32" else None)
    if not found:
        raise BrainError("The `claude` command was not found on this PC.")
    return found


def ask(prompt: str, cwd: str | None = None, code: bool = False, stop: Callable[[], bool] | None = None) -> str:
    """One Claude run, on the shared account the app is using. If that account is full, the app switches to another and the run is tried once more."""
    label, token = _current()
    try:
        return _ask(prompt, cwd, code, stop, token)
    except BrainError as exc:
        if "usage limit" not in str(exc) or on_limit is None or not label:
            raise
        new_label, new_token = on_limit(label)
        _cached.update(label=new_label, token=new_token, at=time.time())
        if not new_token or new_token == token:
            raise
        return _ask(prompt, cwd, code, stop, new_token)


def _ask(prompt: str, cwd: str | None, code: bool, stop: Callable[[], bool] | None, token: str = "") -> str:
    """One Claude run. `code=True` lets it read and edit files in `cwd` (never commit, push or change branches: the worker does that)."""
    cmd = [claude_path(), "-p", "--output-format", "text"]
    if MODEL:
        cmd += ["--model", MODEL]
    if code:
        never = [x for x in NEVER if not (PRO and x in ("WebFetch", "WebSearch"))]
        cmd += ["--permission-mode", "acceptEdits", "--allowedTools", *CODE_TOOLS, *(PRO_TOOLS if PRO else []), "--disallowedTools", *never]
    else:
        cmd += ["--permission-mode", "plan"]
    work = cwd or tempfile.mkdtemp(prefix="tp-plan-")
    # no console window for Claude: started from the background worker (which has no console) it otherwise sometimes gets a "console closed" signal and
    # exits with nothing (exit code 0xC000013A, the old "no answer")
    env = {**os.environ, "CLAUDE_CODE_OAUTH_TOKEN": token} if token else None      # the token goes only into this one process, never into a file or a log
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=work, text=True, encoding="utf-8", env=env,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    try:
        # wait in short turns so that Stop can cut Claude off at once instead of after the task
        deadline = time.time() + TIMEOUT
        data: tuple[str, str] | None = None
        first = True
        while data is None:
            try:
                data = proc.communicate(input=prompt if first else None, timeout=3)
            except subprocess.TimeoutExpired:
                first = False
                if stop and stop():
                    _kill_tree(proc)
                    proc.communicate()
                    raise StoppedByUser("Stopped by you.") from None
                if time.time() > deadline:
                    _kill_tree(proc)
                    proc.communicate()
                    raise BrainError(f"Claude took longer than {TIMEOUT // 60} minutes and was stopped.") from None
    finally:
        if cwd is None:
            shutil.rmtree(work, ignore_errors=True)
    stdout, stderr = data
    out = (stdout or "").strip()
    if code and proc.returncode == 0 and not out:   # the work was done in the files; Claude just wrote no closing sentence
        out = "(finished without a written summary)"
    if proc.returncode or not out:
        why = (stderr or out or "no answer").strip()[-400:]
        if re.search(r"limit|quota|429", why, re.I):
            raise BrainError("Claude has reached its usage limit on this PC's account.")
        raise BrainError(f"Claude failed: {why}")
    return out


def ask_json(prompt: str) -> dict:
    out = ask(prompt + "\n\nAnswer with ONE JSON object only, no other text.")
    m = re.search(r"\{.*\}", out, re.S)
    try:
        return json.loads(m.group(0)) if m else {}
    except ValueError:
        raise BrainError("Claude's plan was not valid JSON.") from None
