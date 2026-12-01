"""Runs a finished piece of work on this PC so the team can open it on localhost.

For every finished job the code of its feature branch is copied into its own folder (a git worktree, so the main project folder is not disturbed), the
dependencies are installed there, and the app is started on a free port (7101-7199). The result is a link like http://localhost:7103. Only the worker PC
can open that link. At most MAX_RUNNING previews run at once; the oldest is stopped first.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

import gitops

MAX_RUNNING = 5
PORTS = range(7101, 7200)
INSTALL_TIMEOUT = 600
READY_TIMEOUT = 90
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)


def free_port(taken: set[int]) -> int:
    for p in PORTS:
        if p in taken:
            continue
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", p)) != 0:  # nothing listens there
                return p
    raise RuntimeError("No free port between 7101 and 7199.")


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return ""


def detect(d: Path) -> tuple[str, Path, list[str]] | None:
    """(kind, folder, args) for the first thing in the project that can be run, or None. `args` holds the placeholder {port}."""
    for sub in ("", "frontend", "backend", "web", "client", "app"):
        root = d / sub if sub else d
        if not root.is_dir():
            continue
        pkg = root / "package.json"
        if pkg.is_file():
            try:
                scripts = json.loads(_read(pkg)).get("scripts", {})
            except ValueError:
                scripts = {}
            name = "dev" if "dev" in scripts else "start" if "start" in scripts else ""
            if name:
                extra = ["--", "--port", "{port}", "--host", "127.0.0.1"] if "vite" in scripts[name] else []
                return "node", root, ["npm", "run", name, *extra]
        for cand in ("app/main.py", "main.py", "app.py", "src/main.py", "api/main.py"):
            text = _read(root / cand)
            mod = cand[:-3].replace("/", ".")
            if "FastAPI(" in text:
                return "python", root, ["-m", "uvicorn", f"{mod}:app", "--host", "127.0.0.1", "--port", "{port}"]
            if "Flask(" in text:
                return "python", root, ["-m", "flask", "--app", mod, "run", "--host", "127.0.0.1", "--port", "{port}"]
        if (root / "manage.py").is_file():
            return "python", root, ["manage.py", "runserver", "127.0.0.1:{port}"]
        if (root / "index.html").is_file():
            return "python-static", root, ["-m", "http.server", "{port}", "--bind", "127.0.0.1"]
    return None


class PreviewManager:
    def __init__(self, home: Path, run: Callable[..., Any] | None = None) -> None:
        self.home = home
        self.procs: dict[str, tuple[subprocess.Popen[Any], int, Path]] = {}
        self._run = run or subprocess.run

    # ---- helpers ----
    def _stop_oldest(self) -> None:
        while len(self.procs) >= MAX_RUNNING:
            jid = next(iter(self.procs))
            self.stop(jid)

    def stop(self, job_id: str) -> None:
        item = self.procs.pop(job_id, None)
        if not item:
            return
        proc = item[0]
        try:
            if sys.platform == "win32":
                subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True, timeout=30)
            else:
                proc.terminate()
        except Exception:  # noqa: BLE001 - it may be gone already
            pass

    def stop_all(self) -> None:
        for jid in list(self.procs):
            self.stop(jid)

    def _setup(self, kind: str, root: Path, rep_step: Callable[[str], None]) -> str:
        """Installs what the project needs; returns the python to run with (the project's own virtual environment for python projects)."""
        if kind == "node":
            if not (root / "node_modules").is_dir():
                rep_step("Installing the project's packages (npm install)")
                r = self._run([shutil.which("npm") or "npm", "install", "--no-audit", "--no-fund"], cwd=str(root), capture_output=True, text=True, timeout=INSTALL_TIMEOUT)
                if r.returncode:
                    raise RuntimeError("npm install failed: " + (r.stderr or r.stdout)[-200:])
            return ""
        py = sys.executable
        if kind == "python":
            venv = root / ".venv"
            vpy = venv / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
            if not vpy.is_file():
                rep_step("Creating a virtual environment for the project")
                self._run([sys.executable, "-m", "venv", str(venv)], capture_output=True, timeout=300)
                req = root / "requirements.txt"
                if req.is_file():
                    rep_step("Installing the project's requirements")
                    r = self._run([str(vpy), "-m", "pip", "install", "-q", "-r", str(req)], cwd=str(root), capture_output=True, text=True, timeout=INSTALL_TIMEOUT)
                    if r.returncode:
                        raise RuntimeError("pip install failed: " + (r.stderr or r.stdout)[-200:])
            py = str(vpy) if vpy.is_file() else sys.executable
        return py

    # ---- the one call the engine uses ----
    def start(self, job_id: str, project: str, repo: str, branch: str, source: Path, rep_step: Callable[[str], None]) -> str | None:
        """Runs the work of `branch` and returns its localhost link, or None when the project has nothing that can be run."""
        self._stop_oldest()
        folder = self.home / gitops.slug(project) / "_previews" / f"{job_id}-{gitops.slug(repo, 20)}"
        if folder.exists():
            gitops.run(["worktree", "remove", "--force", str(folder)], source, check=False)
            shutil.rmtree(folder, ignore_errors=True)
        folder.parent.mkdir(parents=True, exist_ok=True)
        gitops.run(["worktree", "add", "--detach", str(folder), branch], source)
        found = detect(folder)
        if not found:
            rep_step("This project has nothing to run on localhost (no web app found), so there is no link.")
            return None
        kind, root, args = found
        py = self._setup(kind, root, rep_step)
        port = free_port({p for _, p, _ in self.procs.values()})
        argv = [a.replace("{port}", str(port)) for a in args]
        if kind in ("python", "python-static"):
            argv = [py or sys.executable, *argv]
        elif argv[0] == "npm":
            argv[0] = shutil.which("npm") or "npm"
        log = open(folder / ".preview.log", "wb")  # noqa: SIM115 - lives as long as the process
        env = {**os.environ, "PORT": str(port), "BROWSER": "none"}
        proc = subprocess.Popen(argv, cwd=str(root), stdout=log, stderr=subprocess.STDOUT, env=env, creationflags=NO_WINDOW)
        self.procs[job_id] = (proc, port, folder)
        rep_step(f"Starting it on port {port}")
        end = time.time() + READY_TIMEOUT
        while time.time() < end:
            if proc.poll() is not None:
                self.procs.pop(job_id, None)
                tail = _read(folder / ".preview.log")[-300:].strip()
                raise RuntimeError("The app stopped right after starting. " + tail)
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=3).close()
                return f"http://localhost:{port}"
            except urllib.error.HTTPError:
                return f"http://localhost:{port}"  # it answered (even a 404 means it is up)
            except (urllib.error.URLError, OSError):
                time.sleep(2)
        self.stop(job_id)
        raise RuntimeError(f"The app did not answer within {READY_TIMEOUT} seconds.")
