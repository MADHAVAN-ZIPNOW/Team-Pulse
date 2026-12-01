import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import brain  # noqa: E402


def fake_claude(tmp_path: Path, seconds: int) -> str:
    if sys.platform == "win32":
        f = tmp_path / "fakeclaude.cmd"
        f.write_text(f'@echo off\r\n"{sys.executable}" -c "import time,sys; sys.stdin.read(); time.sleep({seconds}); print(\'done\')"\r\n')
    else:
        f = tmp_path / "fakeclaude.sh"
        f.write_text(f'#!/bin/sh\ncat >/dev/null\nsleep {seconds}\necho done\n')
        f.chmod(0o755)
    return str(f)


def test_stop_cuts_a_running_claude_off_within_seconds(tmp_path, monkeypatch):
    monkeypatch.setattr(brain, "claude_path", lambda: fake_claude(tmp_path, 120))
    t = time.time()
    with pytest.raises(brain.StoppedByUser):
        brain.ask("do a long task", cwd=str(tmp_path), code=True, stop=lambda: time.time() - t > 1)
    assert time.time() - t < 15                      # not the 120 seconds the task would have taken


def test_a_finished_claude_returns_its_answer(tmp_path, monkeypatch):
    monkeypatch.setattr(brain, "claude_path", lambda: fake_claude(tmp_path, 0))
    assert brain.ask("hi", cwd=str(tmp_path), stop=lambda: False) == "done"


def test_claude_is_started_without_a_console_window_of_its_own(tmp_path, monkeypatch):
    import subprocess

    seen = {}
    real = subprocess.Popen

    class Spy(real):
        def __init__(self, *a, **k):
            seen.update(k)
            super().__init__(*a, **k)
    monkeypatch.setattr(brain.subprocess, "Popen", Spy)
    monkeypatch.setattr(brain, "claude_path", lambda: fake_claude(tmp_path, 0))
    assert brain.ask("hi", cwd=str(tmp_path)) == "done"
    # the background worker has no console: without this flag Claude can be told "console closed" and exit with no answer (0xC000013A)
    assert seen.get("creationflags", 0) == getattr(subprocess, "CREATE_NO_WINDOW", 0)


def test_the_worker_uses_the_shared_account_and_switches_when_it_is_full(tmp_path, monkeypatch):
    import subprocess

    tokens_used = []
    real = subprocess.Popen

    class Spy(real):
        def __init__(self, *a, **k):
            tokens_used.append((k.get("env") or {}).get("CLAUDE_CODE_OAUTH_TOKEN", ""))
            super().__init__(*a, **k)
    monkeypatch.setattr(brain.subprocess, "Popen", Spy)
    calls = {"n": 0}

    def fake(prompt, cwd, code, stop, token=""):
        calls["n"] += 1
        if token == "tok-full":
            raise brain.BrainError("Claude has reached its usage limit on this PC's account.")
        return "answer from " + token
    monkeypatch.setattr(brain, "_ask", fake)
    monkeypatch.setattr(brain, "account", lambda: ("Madhavan", "tok-full"))
    switched = []
    monkeypatch.setattr(brain, "on_limit", lambda label: (switched.append(label), ("Dhamu", "tok-dhamu"))[1])
    brain._cached.update(label="", token="", at=0.0)
    assert brain.ask("hi") == "answer from tok-dhamu"                       # the full account is reported, the call is repeated on the next one
    assert switched == ["Madhavan"] and calls["n"] == 2
    assert brain.ask("again") == "answer from tok-dhamu" and calls["n"] == 3    # and the next calls go straight to the new account
    # without a shared account the worker uses its own login (no token is forced)
    monkeypatch.setattr(brain, "account", None)
    brain._cached.update(label="", token="", at=0.0)
    assert brain.ask("hi") == "answer from "
