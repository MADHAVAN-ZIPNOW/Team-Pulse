"""New projects on GitHub, and "deploy" to Render.

- A new project that does not say "Azure" is created as a new GitHub repository, built by Claude and pushed to its main branch (it is brand new and Claude's own).
- "Deploy" publishes a project on Render: a project that already has a Render service is just redeployed with that service; a new project gets a new service.
Needs GITHUB_TOKEN (a token that may create repositories) and RENDER_API_KEY (worker/.env or the Team-Pulse .env). Nothing secret is ever printed or put in a URL or a message.
"""
from __future__ import annotations

import base64
import json
import os
import re
import shutil
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import gitops


class ShipError(Exception):
    """Message is safe to show."""


def _env_file(path: Path, key: str) -> str:
    found = ""
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.lstrip().startswith("#") and line.split("=", 1)[0].strip() == key:   # a space around the name or the = does not matter
                found = line.split("=", 1)[1].strip().strip('"')   # the LAST line wins: a new value pasted at the end of the file replaces the old one
    except OSError:
        pass
    return found


def _http(method: str, url: str, headers: dict[str, str], body: dict | None = None) -> Any:
    req = urllib.request.Request(url, method=method, headers={"Accept": "application/json", "Content-Type": "application/json", **headers},
                                 data=json.dumps(body).encode() if body is not None else None)
    try:
        with urllib.request.urlopen(req, timeout=60) as res:
            raw = res.read()
            return json.loads(raw) if raw else None
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = str(json.loads(exc.read() or b"{}").get("message", ""))[:200]
        except ValueError:
            pass
        raise ShipError(f"{url.split('/')[2]} said {exc.code}. {detail}".strip()) from None
    except (urllib.error.URLError, OSError) as exc:
        raise ShipError(f"Could not reach {url.split('/')[2]}: {exc}") from None


class Github:
    def __init__(self, token: str | None = None) -> None:
        here = Path(__file__).resolve().parent
        self.token = token if token is not None else (os.getenv("GITHUB_TOKEN") or _env_file(here / ".env", "GITHUB_TOKEN") or _env_file(here.parent / ".env", "GIT_TOKEN"))
        self.owner = os.getenv("GITHUB_OWNER", "MADHAVAN-ZIPNOW")   # the team GitHub account

    def _h(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}", "X-GitHub-Api-Version": "2022-11-28"}

    def login(self) -> str:
        if not self.owner:
            self.owner = str(_http("GET", "https://api.github.com/user", self._h())["login"])
        return self.owner

    def exists(self, name: str) -> bool:
        try:
            _http("GET", f"https://api.github.com/repos/{self.login()}/{name}", self._h())
            return True
        except ShipError as exc:
            if " 404" in str(exc):
                return False
            raise

    def create_repo(self, name: str, private: bool = True) -> dict[str, str]:
        owner = self.login()
        me = str(_http("GET", "https://api.github.com/user", self._h())["login"])
        url = "https://api.github.com/user/repos" if owner.lower() == me.lower() else f"https://api.github.com/orgs/{owner}/repos"
        r = _http("POST", url, self._h(), {"name": name, "private": private, "auto_init": False, "description": "Built by Claude (DTEK Automation)"})
        return {"url": r["html_url"], "clone": r["clone_url"], "full": r["full_name"]}

    def release_with_file(self, full: str, tag: str, path: Path) -> str:
        """A GitHub release (free) with one file attached, for example the Android APK. Returns the release page."""
        rel = _http("POST", f"https://api.github.com/repos/{full}/releases", self._h(), {"tag_name": tag, "name": tag, "body": "Built by Claude (DTEK Automation)", "target_commitish": "main"})
        req = urllib.request.Request(f"https://uploads.github.com/repos/{full}/releases/{rel['id']}/assets?name={path.name}", method="POST", data=path.read_bytes(),
                                     headers={**self._h(), "Content-Type": "application/vnd.android.package-archive"})
        try:
            with urllib.request.urlopen(req, timeout=600):
                pass
        except (urllib.error.URLError, OSError) as exc:
            raise ShipError(f"The APK could not be uploaded to GitHub: {exc}") from None
        return str(rel.get("html_url", ""))

    def git_env(self) -> dict[str, str]:
        """Pushes with the token in a header, never in the remote URL (so it cannot end up in a config file or a message)."""
        basic = base64.b64encode(f"x-access-token:{self.token}".encode()).decode()
        return {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "http.https://github.com/.extraheader", "GIT_CONFIG_VALUE_0": f"Authorization: Basic {basic}", "GIT_TERMINAL_PROMPT": "0"}


class Render:
    def __init__(self, key: str | None = None) -> None:
        here = Path(__file__).resolve().parent
        self.key = key if key is not None else (os.getenv("RENDER_API_KEY") or _env_file(here / ".env", "RENDER_API_KEY") or _env_file(here.parent / ".env", "RENDER_API_KEY"))

    def _call(self, method: str, path: str, body: dict | None = None) -> Any:
        return _http(method, "https://api.render.com/v1" + path, {"Authorization": f"Bearer {self.key}"}, body)

    def find_by_repo(self, repo_url: str) -> dict[str, Any] | None:
        want = repo_url.lower().removesuffix(".git").rstrip("/")
        for s in self._call("GET", "/services?limit=100") or []:
            s = s["service"]
            if str(s.get("repo", "")).lower().removesuffix(".git").rstrip("/") == want:
                return {"id": s["id"], "name": s["name"], "url": (s.get("serviceDetails") or {}).get("url", "")}
        return None

    def set_env(self, service_id: str, env: dict[str, str]) -> None:
        """Replaces the service's environment variables with these (Render keeps them private)."""
        if env:
            self._call("PUT", f"/services/{service_id}/env-vars", [{"key": k, "value": v} for k, v in env.items()])

    def create(self, name: str, repo_url: str, branch: str = "main", env: dict[str, str] | None = None) -> dict[str, Any]:
        owner = self._call("GET", "/owners?limit=1")[0]["owner"]["id"]
        # always the free plan: Claude never creates anything that costs money
        r = self._call("POST", "/services", {
            "type": "web_service", "name": name, "ownerId": owner, "repo": repo_url, "branch": branch, "autoDeploy": "yes",
            "envVars": [{"key": k, "value": v} for k, v in (env or {}).items()],
            "serviceDetails": {"runtime": "docker", "plan": "free", "region": os.getenv("RENDER_REGION", "oregon"),
                               "envSpecificDetails": {"dockerfilePath": "./Dockerfile", "dockerContext": "."}},
        })
        s = r["service"]
        return {"id": s["id"], "name": s["name"], "url": (s.get("serviceDetails") or {}).get("url", "")}

    def deploy(self, service_id: str) -> str:
        got = self._call("POST", f"/services/{service_id}/deploys", {}) or {}   # Render answers with no body when a deploy is already starting (a changed environment starts one)
        return str(got.get("id", ""))

    def latest(self, service_id: str) -> tuple[str, str]:
        """(deploy id, status) of the newest deploy."""
        rows = self._call("GET", f"/services/{service_id}/deploys?limit=1") or []
        return (str(rows[0]["deploy"]["id"]), str(rows[0]["deploy"]["status"])) if rows else ("", "")

    def service_url(self, service_id: str) -> str:
        return str((self._call("GET", f"/services/{service_id}").get("serviceDetails") or {}).get("url", ""))


class ShipMixin:
    """Used by the Engine. Needs: self.cfg, self.confirm, self._code_run, self.state/save, self._stopped."""

    github: Github | None = None
    render: Render | None = None
    ship_wait = float(os.getenv("WORKER_DEPLOY_WAIT", "900"))
    ship_poll = 10.0

    def _gh(self) -> Github:
        gh = self.github or Github()
        if not gh.token:
            raise ShipError("There is no GITHUB_TOKEN in worker/.env, so Claude cannot create a GitHub repository. Add one (it must be allowed to create repositories) and say it again.")
        return gh

    def _rn(self) -> Render:
        rn = self.render or Render()
        if not rn.key:
            raise ShipError("There is no RENDER_API_KEY, so Claude cannot deploy to Render.")
        return rn

    def ship_new(self, raw_name: str, job: dict[str, Any], rep: Any) -> None:
        name = gitops.slug(raw_name, 40)
        if len(name) < 2:
            rep.finish(False, "I did not catch the name of the new project. Say it again, for example: create a new project called Shop App.")
            return
        gh = self._gh()
        owner = gh.login()
        if gh.exists(name):
            rep.finish(False, f"The GitHub repository {owner}/{name} already exists, so Claude did not touch it. Choose another name.")
            return
        self.confirm("GitHub", f"I will create a new private GitHub repository {owner}/{name}, build the project in it, and push it to its main branch (it is brand new, so main is its first commit). "
                               f"Nothing is created until you approve.", rep)
        repo = gh.create_repo(name, private=os.getenv("GITHUB_PRIVATE", "1") != "0")
        rep.event("step", f"Created the GitHub repository {repo['full']}", url=repo["url"])
        d = self.cfg.home / "github" / name
        d.mkdir(parents=True, exist_ok=True)
        gitops.run(["init", "-q", "-b", "main"], d)
        gitops.run(["remote", "add", "origin", repo["clone"]], d)
        rep.event("step", "Claude is building the project.")
        self._code_run(f"Build this as a complete, working project in the current folder (it is empty). Request: {job['text'][:1500]}\n{self._rules()}"
                       "Add a README.md with how to run it, and a Dockerfile that starts the app listening on the PORT environment variable (default 8000). When finished, reply with two short lines: what you built and how to run it.", d, rep)
        if not gitops.run(["status", "--porcelain"], d):
            raise ShipError("Claude did not create any files, so there is nothing to push.")
        gitops.run(["add", "-A"], d)
        gitops.run(["-c", "user.name=Claude (DTEK Automation)", "-c", "user.email=noreply@anthropic.com", "commit", "-q", "-m", f"Initial version: {name}\n\nCo-Authored-By: Claude <noreply@anthropic.com>"], d)
        gitops.run(["push", "-u", "origin", "main"], d, gh.git_env())
        rep.event("push", f"Pushed the first version to {repo['url']}", url=repo["url"])
        st = self.state()
        st.setdefault("_github", {})[name] = {"url": repo["url"], "clone": repo["clone"], "dir": str(d), "t": time.time()}
        st["_github_last"] = name
        self.save(st)
        rep.finish(True, f"Created {repo['url']} and pushed the first version. Say \"deploy {name}\" to put it on Render.")

    def ship_mirror(self, project: str, repo_name: str, raw_name: str, rep: Any) -> None:
        """TeamPulse's Claude projects live in Azure Repos. When every task is merged to main, copy main to a GitHub repository and deploy it (free Render plan)."""
        name = gitops.slug(raw_name or repo_name, 40)
        for pair in os.getenv("GITHUB_REPOS", "").split(","):   # worker/.env: GITHUB_REPOS=farmerapp:farmer  (project name : the GitHub repository the admin chose for it)
            if ":" in pair and pair.split(":", 1)[0].strip().lower() == name:
                name = gitops.slug(pair.split(":", 1)[1].strip(), 40)
        gh = self._gh()
        repos = {r["name"].lower(): r for r in self.az.repos(project)}
        az_repo = repos.get(repo_name.lower())
        if not az_repo:
            raise ShipError(f"The Azure repository {repo_name} was not found in {project}.")
        d = self.cfg.home / "github" / name
        if d.exists():
            def _writable(func: Any, path: str, _exc: Any) -> None:   # git keeps its pack files read-only on Windows: make them writable, then delete
                os.chmod(path, 0o700)
                func(path)
            shutil.rmtree(d, onerror=_writable)
            if d.exists():
                raise ShipError(f"The old copy in {d} could not be removed.")
        d.parent.mkdir(parents=True, exist_ok=True)
        gitops.run(["clone", "-q", "--depth", "1", "--single-branch", "--branch", "main", az_repo["remoteUrl"], str(d)], d.parent, self.az.git_env())   # only the current main: the full history of the working branches is hundreds of MB and timed out
        rep.event("step", f"Copied main of {repo_name} from Azure Repos")
        rec = self.state().get("_github", {}).get(name)
        if rec and rec.get("clone"):
            repo = {"url": rec["url"], "clone": rec["clone"], "full": rec["url"].split("github.com/")[-1].strip("/")}
        elif gh.exists(name):
            owner = gh.login()
            repo = {"url": f"https://github.com/{owner}/{name}", "clone": f"https://github.com/{owner}/{name}.git", "full": f"{owner}/{name}"}
        else:
            repo = gh.create_repo(name, private=os.getenv("GITHUB_PRIVATE", "1") != "0")
            rep.event("step", f"Created the GitHub repository {repo['full']}", url=repo["url"])
        gitops.run(["remote", "set-url", "origin", repo["clone"]], d)
        gitops.run(["checkout", "-q", "--orphan", "release"], d)   # the shallow copy cannot be pushed as it is: the current main goes up as one clean commit
        wf = d / ".github" / "workflows"
        if wf.is_dir() and os.getenv("GITHUB_WORKFLOWS", "0") != "1":   # GitHub refuses a token without the `workflow` permission to push CI files: the copy leaves them out (they stay in Azure Repos)
            shutil.rmtree(wf, ignore_errors=True)
            rep.event("note", "The GitHub copy leaves out .github/workflows (the token has no Workflows permission); the CI file stays in Azure Repos.")
        gitops.run(["add", "-A"], d)
        gitops.run(["-c", "user.name=Claude (DTEK Automation)", "-c", "user.email=noreply@anthropic.com", "commit", "-q", "-m", f"{name}: main from Azure Repos", "--allow-empty"], d)
        gitops.run(["push", "-f", "origin", "release:main"], d, gh.git_env())
        gitops.run(["branch", "-f", "main", "release"], d)   # from here on main is the clean commit that is on GitHub, so later commits (the Dockerfile) push as a normal update
        gitops.run(["checkout", "-q", "main"], d)
        rep.event("push", f"Copied main to {repo['url']}", url=repo["url"])
        st = self.state()
        st.setdefault("_github", {})[name] = {**(rec or {}), "url": repo["url"], "clone": repo["clone"], "dir": str(d), "t": time.time()}
        st["_github_last"] = name
        self.save(st)
        fdir = next((c.parent for c in [d / "pubspec.yaml", *sorted(d.glob("*/pubspec.yaml"))] if c.is_file()), None)   # the Flutter app may sit in a sub-folder such as mobile/
        url = self.ship_deploy(name, {"text": ""}, rep, finish=False)   # the live link first: the APK build takes 20+ minutes and must not hold it back
        if fdir is not None:   # a Flutter project: also a signed-with-debug-key release APK for phones, attached to a GitHub release
            self._apk(fdir, repo, name, gh, rep)
        rep.finish(True, f"Deployed. {name} is live at {url}" if url else f"Deployed {name}.")   # the job ends only now, so its mail carries the GitHub, live and APK links together

    def _apk(self, d: Path, repo: dict[str, str], name: str, gh: Github, rep: Any) -> None:
        import shutil as _sh
        import subprocess
        flutter = _sh.which("flutter") or os.getenv("FLUTTER_BIN") or "D:/flutter/bin/flutter.bat"
        rep.event("step", "Building the Android APK (flutter build apk --release).")
        try:
            out = subprocess.run([flutter, "build", "apk", "--release"], cwd=str(d), capture_output=True, text=True, timeout=1500, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except (OSError, subprocess.TimeoutExpired) as exc:
            rep.event("note", f"The APK was not built: {type(exc).__name__}. The web app is still deployed.")
            return
        apk = d / "build" / "app" / "outputs" / "flutter-apk" / "app-release.apk"
        if out.returncode != 0 or not apk.is_file():
            rep.event("note", "The APK did not build: " + (out.stdout + out.stderr)[-300:].strip() + " The web app is still deployed.")
            return
        named = apk.with_name(f"{name}.apk")
        apk.replace(named)
        url = gh.release_with_file(repo["full"], time.strftime("v%Y.%m.%d-%H%M"), named)
        rep.event("step", f"Android APK published: {url}", url=url)

    def ship_deploy(self, target: str, job: dict[str, Any], rep: Any, finish: bool = True) -> str:
        st = self.state()
        projects: dict[str, Any] = st.get("_github", {})
        want = gitops.slug(target, 40) if target else ""
        name = next((k for k in projects if k == want or (want and want in k)), "") or str(st.get("_github_last", ""))
        if not name or name not in projects:
            rep.finish(False, "I do not know which project to deploy. Say its name, for example: deploy shop app. (Claude deploys the projects it created on GitHub.)")
            return
        rec = projects[name]
        gh, rn = self._gh(), self._rn()
        d = Path(rec["dir"])
        if not (d / "Dockerfile").is_file():
            rep.event("step", "The project has no Dockerfile, so Claude is adding one for Render.")
            self._code_run("Add a Dockerfile (and a .dockerignore) at the root of this repository so this project runs on Render: it must start the web server listening on the PORT environment variable (if the server lives in a sub-folder such as backend/, build and run that one; a Flutter mobile app is not part of the Docker image). Change nothing else. Free only: nothing that costs money.", d, rep)
            if gitops.run(["status", "--porcelain"], d):
                gitops.run(["add", "-A"], d)
                gitops.run(["-c", "user.name=Claude (DTEK Automation)", "-c", "user.email=noreply@anthropic.com", "commit", "-q", "-m", "Add Dockerfile for Render\n\nCo-Authored-By: Claude <noreply@anthropic.com>"], d)
                gitops.run(["push", "origin", "main"], d, gh.git_env())
        env = rec.get("env") or self._render_env(d)   # the app's own settings from .env.example: random secrets, production mode, placeholders for third-party keys (kept, so the secrets stay the same on every deploy)
        rec["env"] = env
        svc = rn.find_by_repo(rec["clone"]) if not rec.get("render_id") else {"id": rec["render_id"], "name": name, "url": rec.get("render_url", "")}
        if svc:
            rep.event("step", f"{name} already has the Render service {svc['name']}, so Claude redeploys that one.")
            rn.set_env(svc["id"], env)
            rn.deploy(svc["id"])
        else:
            self.confirm("Render", f"I will create a new Render web service named {name} from {rec['url']} and deploy it. It runs on Render's FREE plan, so it costs nothing (it sleeps when nobody uses it and wakes in about a minute). Nothing is created until you approve.", rep)
            svc = rn.create(name, rec["clone"], env=env)
            rep.event("step", f"Created the Render service {svc['name']}. Render is building it now.")
        rec["render_id"], rec["render_url"] = svc["id"], svc.get("url", "")
        self.save({**self.state(), "_github": {**self.state().get("_github", {}), name: rec}})
        waited = 0.0
        status = ""
        while waited <= self.ship_wait:
            if self._stopped():
                raise ShipError("Stopped. The deploy keeps going on Render.")
            _id, status = rn.latest(svc["id"])
            if status == "live":
                url = rn.service_url(svc["id"]) or svc.get("url", "")
                rep.event("done", f"{name} is live on Render: {url}", url=url)
                if finish:
                    rep.finish(True, f"Deployed. {name} is live at {url}")
                return url
            if status in ("build_failed", "update_failed", "canceled", "deactivated"):
                raise ShipError(f"The Render deploy did not work ({status}). Open the service on Render to see the build log.")
            time.sleep(self.ship_poll)
            waited += self.ship_poll
        raise ShipError(f"The Render deploy is still {status or 'starting'} after {round(self.ship_wait / 60)} minutes. It keeps going on Render; check the service there.")

    @staticmethod
    def _render_env(d: Path) -> dict[str, str]:
        """The environment a project needs on Render, read from its .env.example (backend/ or the root): a secret gets a random value, NODE_ENV is production, a value that is
        already filled in (a token lifetime, for example) is kept, and a key from a third-party service the admin has not given gets a clearly marked placeholder."""
        import secrets as _secrets
        out: dict[str, str] = {}
        for f in (d / "backend" / ".env.example", d / ".env.example"):
            if not f.is_file():
                continue
            for line in f.read_text(encoding="utf-8", errors="replace").splitlines():
                if "=" not in line or line.lstrip().startswith("#"):
                    continue
                k, v = line.split("=", 1)
                k, v = k.strip(), v.strip().strip('"')
                if not re.fullmatch(r"[A-Z][A-Z0-9_]*", k) or k == "PORT" or k in out:
                    continue
                if k == "NODE_ENV":
                    out[k] = "production"
                elif v:
                    out[k] = v
                elif any(w in k for w in ("SECRET", "PASSWORD", "SALT")):
                    out[k] = _secrets.token_hex(32)
                else:
                    out[k] = "not-configured"
            break
        return out

    def _rules(self) -> str:
        from engine import RULES  # noqa: PLC0415 - engine imports this module
        return RULES
