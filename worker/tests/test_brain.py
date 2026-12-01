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
