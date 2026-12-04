"""Lets Claude make real files (pptx, docx, xlsx, pdf, csv, charts ...) by writing a short Python script.

How it stays contained (best effort - this is NOT a security sandbox, see docs):
  * the script is checked first (AST): no network, subprocess, ctypes, eval/exec, os.environ, or paths outside its own folder;
  * it runs in a fresh empty folder with a scrubbed environment (no tokens, no secrets), a time limit and an output size limit;
  * missing libraries are installed by THIS module (pip, binary wheels only, validated names, into a private library folder),
    never by the script, so the script itself needs no network;
  * files are stored under a random id and only the person who made them can download them; they are deleted after a day.
"""
from __future__ import annotations

import ast
import hashlib
import logging
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger("pr_assistant.file_maker")

RUN_TIMEOUT = 120
INSTALL_TIMEOUT = 240
MAX_OUT_BYTES = 40_000_000
MAX_FILES = 10
MAX_CODE_CHARS = 60_000
KEEP_SECONDS = 24 * 3600
MAX_INSTALL_ROUNDS = 5
PKG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,60}(==[0-9][A-Za-z0-9.]{0,20})?$")
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._()-]{0,100}$")
# import name -> PyPI name, where they differ
PYPI_NAMES = {"pptx": "python-pptx", "docx": "python-docx", "PIL": "pillow", "yaml": "pyyaml", "cv2": "opencv-python-headless",
              "bs4": "beautifulsoup4", "fitz": "pymupdf", "sklearn": "scikit-learn", "dateutil": "python-dateutil",
              "xlsxwriter": "XlsxWriter", "docx2pdf": "docx2pdf", "markdown_it": "markdown-it-py"}
BAD_IMPORTS = {"subprocess", "socket", "ctypes", "multiprocessing", "http", "urllib", "urllib3", "requests", "httpx", "aiohttp",
               "ftplib", "smtplib", "telnetlib", "ssl", "pty", "signal", "importlib", "runpy", "pip", "setuptools", "webbrowser",
               "paramiko", "pexpect", "asyncio", "threading", "resource", "sys", "builtins", "gc", "inspect"}
BAD_CALLS = {"eval", "exec", "compile", "__import__", "breakpoint", "input", "globals", "locals", "vars", "getattr", "setattr", "delattr"}
BAD_ATTRS = {"environ", "environb", "getenv", "putenv", "system", "popen", "spawn", "fork", "execv", "kill", "chmod", "chown",
             "rmtree", "remove", "unlink", "rmdir", "removedirs", "rename", "replace", "symlink", "link", "walk", "scandir",
             "listdir", "chdir", "startfile", "home", "expanduser", "__subclasses__", "__globals__", "__builtins__", "__class__", "__dict__", "__mro__"}
BAD_PATH = re.compile(r"^(/|~|[A-Za-z]:|\\)|\.\.[/\\]|^\.\.$|/(proc|home|etc|root|app|opt|var|sys|dev|tmp|sessions)\b", re.IGNORECASE)


class FileMakerError(Exception):
    pass


@dataclass
class MadeFile:
    id: str
    name: str
    size: int


def files_root() -> Path:
    root = Path(os.getenv("FILES_DIR") or Path(tempfile.gettempdir()) / "teampulse-files")
    root.mkdir(parents=True, exist_ok=True)
    return root


def _owner_dir(owner: str) -> Path:
    return files_root() / hashlib.sha256(owner.lower().encode()).hexdigest()[:24]


def check_code(code: str) -> None:
    """Rejects scripts that try to leave their folder, reach the network, run programs or read the environment."""
    if len(code) > MAX_CODE_CHARS:
        raise FileMakerError("The script is too long.")
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        raise FileMakerError(f"The script has a syntax error: {exc}") from None
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            mods = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            mods = [node.module or ""]
        else:
            mods = []
        for mod in mods:
            if mod.split(".")[0] in BAD_IMPORTS:
                raise FileMakerError(f"`import {mod}` is not allowed (scripts only build files; no network, processes or system access).")
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in BAD_CALLS:
            raise FileMakerError(f"`{node.func.id}()` is not allowed.")
        if isinstance(node, ast.Attribute) and node.attr in BAD_ATTRS:
            raise FileMakerError(f"`.{node.attr}` is not allowed.")
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            v = node.value
            if len(v) < 300 and " " not in v.strip() and BAD_PATH.search(v):   # sentences are report text; only path-like words matter
                raise FileMakerError(f"The text {v[:40]!r} looks like a path outside the working folder. Use plain file names only.")


def _clean_env(work: Path, libs: Path) -> dict[str, str]:
    return {"PATH": "/usr/bin:/bin", "HOME": str(work), "TMPDIR": str(work), "PYTHONPATH": str(libs), "PYTHONNOUSERSITE": "1",
            "PYTHONDONTWRITEBYTECODE": "1", "LANG": "C.UTF-8", "MPLBACKEND": "Agg", "MPLCONFIGDIR": str(work / ".mpl")}


def _pip_install(packages: list[str], libs: Path) -> None:
    for p in packages:
        if not PKG_RE.match(p):
            raise FileMakerError(f"`{p}` is not a valid package name.")
    cmd = [sys.executable, "-m", "pip", "install", "--target", str(libs), "--only-binary=:all:", "--no-input",
           "--disable-pip-version-check", "--no-warn-script-location", *packages]
    log.info("installing for the file maker: %s", " ".join(packages))
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=INSTALL_TIMEOUT, env={"PATH": os.environ.get("PATH", ""), "HOME": str(libs.parent)})
    except subprocess.TimeoutExpired:
        raise FileMakerError("Installing the library took too long.") from None
    if r.returncode != 0:
        raise FileMakerError("Could not install " + ", ".join(packages) + ": " + (r.stderr.strip().splitlines() or ["pip failed"])[-1][:200])


def _missing_module(stderr: str) -> str | None:
    m = re.search(r"No module named '([A-Za-z0-9_.]+)'", stderr)
    if not m:
        return None
    top = m.group(1).split(".")[0]
    return PYPI_NAMES.get(top, top.replace("_", "-"))


def purge_old() -> None:
    cutoff = time.time() - KEEP_SECONDS
    for owner in files_root().glob("*"):
        if owner.name == "_libs" or not owner.is_dir():
            continue
        for job in owner.glob("*"):
            if job.name == "_uploads":
                for up in job.glob("*"):
                    if up.stat().st_mtime < cutoff:
                        shutil.rmtree(up, ignore_errors=True)
            elif job.stat().st_mtime < cutoff:
                shutil.rmtree(job, ignore_errors=True)


def make_files(owner: str, code: str, packages: list[str] | None = None,
               inputs: dict[str, Path] | None = None) -> tuple[list[MadeFile], list[str]]:
    """Runs `code` and returns the files it wrote to its current folder, plus a log of what was installed."""
    check_code(code)
    purge_old()
    libs = files_root() / "_libs"
    libs.mkdir(exist_ok=True)
    installed: list[str] = []
    wanted = [p for p in (packages or []) if p]
    if wanted:
        _pip_install(wanted, libs)
        installed += wanted
    job_id = secrets.token_urlsafe(16)
    job = _owner_dir(owner) / job_id
    work = job / "out"
    work.mkdir(parents=True)
    before: dict[str, str] = {}
    for name, src in (inputs or {}).items():      # the person's uploaded files, available to the script by their own names
        shutil.copyfile(src, work / name)
        before[name] = hashlib.sha256((work / name).read_bytes()).hexdigest()
    script = job / "make.py"
    script.write_text(code, encoding="utf-8")
    err = ""
    for _ in range(MAX_INSTALL_ROUNDS):
        try:
            r = subprocess.run([sys.executable, str(script)], cwd=work, env=_clean_env(work, libs), capture_output=True, text=True,
                               timeout=RUN_TIMEOUT)
        except subprocess.TimeoutExpired:
            shutil.rmtree(job, ignore_errors=True)
            raise FileMakerError(f"The script ran longer than {RUN_TIMEOUT} seconds and was stopped.") from None
        if r.returncode == 0:
            break
        err = (r.stderr or r.stdout or "failed").strip()
        missing = _missing_module(err)
        if missing and missing not in installed:      # install what is missing by itself, then run again
            _pip_install([missing], libs)
            installed.append(missing)
            continue
        shutil.rmtree(job, ignore_errors=True)
        raise FileMakerError("The script failed: " + "\n".join(err.splitlines()[-8:])[:1500])
    else:
        shutil.rmtree(job, ignore_errors=True)
        raise FileMakerError("Could not finish installing what the script needs: " + err[-300:])
    made: list[MadeFile] = []
    total = 0
    for f in sorted(work.rglob("*")):
        if f.is_file() and not f.is_symlink() and not f.name.startswith("."):
            if f.name in before and hashlib.sha256(f.read_bytes()).hexdigest() == before[f.name]:
                continue                                   # an unchanged input is not a result
            total += f.stat().st_size
            if total > MAX_OUT_BYTES or len(made) >= MAX_FILES:
                break
            made.append(MadeFile(id=f"{job_id}/{f.relative_to(work).as_posix()}", name=f.name, size=f.stat().st_size))
    if not made:
        shutil.rmtree(job, ignore_errors=True)
        raise FileMakerError("The script ran but wrote no file. Save the result into the current folder, e.g. prs.save('report.pptx').")
    return made, installed


def find_file(owner: str, file_id: str) -> Path | None:
    """Only the person who made a file can get it back."""
    parts = file_id.split("/")
    if len(parts) < 2 or any(p in ("", ".", "..") or "\\" in p for p in parts):
        return None
    base = (_owner_dir(owner) / parts[0] / "out").resolve()
    path = (base.joinpath(*parts[1:])).resolve()
    return path if base in path.parents and path.is_file() else None
