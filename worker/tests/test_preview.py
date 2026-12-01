import subprocess
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import preview  # noqa: E402


def test_detect_finds_what_can_be_run(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "package.json").write_text('{"scripts": {"dev": "vite"}}')
    kind, root, args = preview.detect(tmp_path / "a")
    assert kind == "node" and args[:3] == ["npm", "run", "dev"] and "{port}" in args

    (tmp_path / "b" / "app").mkdir(parents=True)
    (tmp_path / "b" / "app" / "main.py").write_text("from fastapi import FastAPI\napp = FastAPI()\n")
    kind, root, args = preview.detect(tmp_path / "b")
    assert kind == "python" and "app.main:app" in args

    (tmp_path / "c").mkdir()
    (tmp_path / "c" / "index.html").write_text("<h1>hi</h1>")
    assert preview.detect(tmp_path / "c")[0] == "python-static"

    (tmp_path / "d").mkdir()
    (tmp_path / "d" / "notes.txt").write_text("nothing to run")
    assert preview.detect(tmp_path / "d") is None


def test_a_finished_static_project_really_runs_on_localhost_and_is_stopped_again(tmp_path):
    src = tmp_path / "proj"
    src.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "feature/1-x"], cwd=src, check=True)
    (src / "index.html").write_text("<h1>Hello from Claude</h1>")
    subprocess.run(["git", "add", "-A"], cwd=src, check=True)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "init"], cwd=src, check=True)
    mgr = preview.PreviewManager(tmp_path / "home")
    steps = []
    url = mgr.start("job1", "P", "proj", "feature/1-x", src, steps.append)
    try:
        assert url and url.startswith("http://localhost:71")
        assert b"Hello from Claude" in urllib.request.urlopen(url, timeout=10).read()
    finally:
        mgr.stop_all()
    assert not mgr.procs


def test_a_project_with_nothing_to_run_gives_no_link(tmp_path):
    src = tmp_path / "lib"
    src.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "feature/1-x"], cwd=src, check=True)
    (src / "util.py").write_text("x = 1\n")
    subprocess.run(["git", "add", "-A"], cwd=src, check=True)
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "init"], cwd=src, check=True)
    steps = []
    assert preview.PreviewManager(tmp_path / "home").start("job2", "P", "lib", "feature/1-x", src, steps.append) is None
    assert any("nothing to run" in s for s in steps)
