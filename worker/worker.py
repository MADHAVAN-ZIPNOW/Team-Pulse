"""Team Pulse Automation worker. It runs by itself on a team PC (see install_worker.ps1) and needs nobody to start or press anything.

Every ~15 seconds it:
  1. tells Team Pulse it is online,
  2. picks up the jobs that its own person asked for on the Automation page and builds them,
  3. watches the current sprint of the watched projects: a new PBI that has sub-tasks becomes a job,
  4. follows its pull requests: answers review comments, and when feature -> development is merged it raises development -> main.

Settings come from worker/.env (never committed): TEAMPULSE_URL, WORKER_TOKEN, optional AZDO_ORG, AZDO_PROJECT, WATCH_PROJECTS, WORKER_REVIEWERS.
The token is never printed. Sign in once with `az login`; everything Claude does in Azure DevOps is done with that person's own access.
"""
from __future__ import annotations

import os
import socket
import sys
import threading
import time
import urllib.error
from pathlib import Path


# More than one agent on this PC: `python worker.py 2` is agent 2 (its own name, work folder, state file and log). Agent 1 (no number) also watches the board and keeps TeamPulse's Azure access alive.
AGENT = sys.argv[1] if len(sys.argv) > 1 and sys.argv[1].isdigit() else ""
if AGENT:
    _here = Path(__file__).resolve().parent
    os.environ.setdefault("WORKER_NAME", f"{socket.gethostname()}-agent{AGENT}"[:60])
    os.environ.setdefault("WORKER_HOME", str(_here.parents[1] / f"Generated-agent{AGENT}"))
    os.environ.setdefault("WORKER_STATE", str(_here / f"state-agent{AGENT}.json"))

if sys.stdout is None or sys.stderr is None:   # started with pythonw (no console): write the log to a file instead
    _log = open(Path(__file__).resolve().parent / (f"worker-agent{AGENT}.log" if AGENT else "worker.log"), "a", encoding="utf-8", buffering=1)
    sys.stdout = sys.stderr = _log


if sys.platform == "win32":   # every program the worker starts (git, az, npm, claude) runs without a console window of its own
    import subprocess as _sp
    _popen_init = _sp.Popen.__init__

    def _no_window(self, *args, **kwargs):  # type: ignore[no-untyped-def]
        kwargs["creationflags"] = kwargs.get("creationflags", 0) | _sp.CREATE_NO_WINDOW
        _popen_init(self, *args, **kwargs)
    _sp.Popen.__init__ = _no_window  # type: ignore[method-assign]


def load_env() -> None:
    f = Path(__file__).resolve().parent / ".env"
    if f.is_file():
        for line in f.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                if k.strip() == "TEAMPULSE_URL":      # the file decides which server this PC works for, whatever the Windows environment says
                    os.environ[k.strip()] = v.strip().strip('"')
                else:
                    os.environ.setdefault(k.strip(), v.strip().strip('"'))


load_env()

import server  # noqa: E402  (needs the environment above)
from azdo import Azdo, AzdoError  # noqa: E402
from engine import Config, Engine  # noqa: E402
from watcher import VOICE_ONLY, watch  # noqa: E402

NAME = os.getenv("WORKER_NAME", socket.gethostname())[:60]
EVERY = int(os.getenv("WORKER_POLL_SECONDS", "15"))
WATCH_EVERY = int(os.getenv("WORKER_WATCH_SECONDS", "30"))


HERE = Path(__file__).resolve().parent


def _code_stamp() -> dict[str, float]:
    return {f.name: f.stat().st_mtime for f in HERE.glob("*.py")}


def _compiles() -> bool:
    try:
        for f in HERE.glob("*.py"):
            compile(f.read_text(encoding="utf-8"), str(f), "exec")
        return True
    except (SyntaxError, ValueError, OSError):
        return False


def main() -> int:
    if not server.TOKEN:
        print("WORKER_TOKEN is not set (worker/.env).", file=sys.stderr)
        return 2
    if os.getenv("WORKER_USE_POOL", "1") != "0":   # Claude runs on the same shared account, with the same automatic switching, as the rest of Team Pulse
        import brain
        brain.account, brain.on_limit = server.claude_account, server.claude_limit
    cfg = Config()
    az = Azdo(cfg.org)

    def _relay_token() -> None:   # its own thread: TeamPulse on Render needs this PC's Azure token also while a long job runs (the loop below is busy then)
        while True:
            try:
                server.call("ado-token", {"token": az.token()})
            except Exception:  # noqa: BLE001 - the server is restarting or the sign-in blinked: the next minute tries again
                pass
            time.sleep(60)
    if not AGENT:
        threading.Thread(target=_relay_token, daemon=True, name="ado-token-relay").start()
    serving = [""]                                # the person whose job is running now: only their Stop button stops it
    engine = Engine(az, cfg, stop_check=lambda: not server.ping(NAME, serving[0] or me), queue_job=server.queue, job_cancelled=lambda jid: server.job_state(jid) == "cancelled", job_approval=server.job_approval, job_answer=server.job_answer)
    me = ""
    while not me:                                  # `az` can be slow or signed out for a moment: wait, never run as nobody
        me = az.me()
        if not me:
            print("Waiting for the Azure sign-in (az login) ...", file=sys.stderr)
            time.sleep(30)
    people = [me] + [u.strip().lower() for u in os.getenv("WORKER_ALSO", "").split(",") if u.strip() and u.strip().lower() != me.lower()]   # other people this PC also works for (WORKER_ALSO in worker/.env)
    extra = [p.strip() for p in os.getenv("WATCH_PROJECTS", "").split(",") if p.strip()]   # normally empty: only projects Claude created are watched
    print(f"Worker {NAME} for {me} -> {server.URL}; projects Claude created are watched, old projects ({', '.join(sorted(VOICE_ONLY))}) are voice-only; project folders in {cfg.home}")
    last_watch = 0.0
    last_token = 0.0
    stamp, changed = _code_stamp(), None
    while True:
        # A newer worker.py, engine.py, ... on disk: this is the idle point between jobs, so restart onto the new code (Windows starts the worker again within a minute).
        now = _code_stamp()
        if now != stamp:
            if now == changed and _compiles():   # unchanged for one more round (the file is fully written) and it compiles
                print("the worker's code changed: restarting onto the new code", flush=True)
                return 3                          # a non-zero exit: the scheduled task restarts it
            changed = now
        try:
            if not AGENT and time.time() - last_token > 60:   # TeamPulse on Render has no Azure sign-in of its own: it uses this PC's, so it works while nobody has the page open
                try:
                    server.call("ado-token", {"token": az.token()})
                    last_token = time.time()
                except (urllib.error.URLError, OSError, AzdoError):
                    pass
            on = [u for u in people if server.ping(NAME, u)]   # people who pressed Start (each is shown "Claude online" while this PC runs)
            if not on:                     # nobody has pressed Start (or all pressed Stop): do nothing at all
                time.sleep(EVERY)
                continue
            job = None
            for u in on:
                job = server.claim(NAME, u)
                if job:
                    serving[0] = u
                    break
            if job:
                print("job", job["id"], job["kind"])
                engine.handle(job, server.reporter(job["id"]))
                serving[0] = ""
                continue
            engine.follow(server.reporter)
            watched = [p for p in dict.fromkeys(engine.owned() + extra) if p.lower() not in VOICE_ONLY]
            if watched and not AGENT and time.time() - last_watch > WATCH_EVERY:   # only agent 1 watches the board
                last_watch = time.time()
                st = engine.state()
                seen = st.setdefault("_watch", {})
                watch(az, watched, me, server.queue, lambda m: print(m), seen)
                engine.save(st)
        except urllib.error.HTTPError as exc:
            print("server said", exc.code, "(is WORKER_TOKEN the same on the server?)", file=sys.stderr)
        except (urllib.error.URLError, OSError) as exc:
            print("cannot reach the server:", exc, file=sys.stderr)
        except AzdoError as exc:
            print("Azure DevOps:", exc, file=sys.stderr)
        except Exception as exc:  # noqa: BLE001 - the worker must keep running
            import traceback
            where = traceback.extract_tb(exc.__traceback__)[-3:]   # where it happened (file:line), so a repeated problem can be found
            print("problem:", type(exc).__name__, str(exc)[:200], "at", " <- ".join(f"{Path(f.filename).name}:{f.lineno}" for f in reversed(where)), file=sys.stderr)
        time.sleep(EVERY)


if __name__ == "__main__":
    raise SystemExit(main())
