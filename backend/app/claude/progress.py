"""Live, honest progress for a running question: the real tool calls Claude makes, in plain words.

The chat asks for it every second while it waits. Nothing here is invented: a step exists only because Claude really started
that tool, and it turns into a tick only when the tool really returned. Steps never contain tokens (az commands are shortened
and the organization URL is removed).
"""
from __future__ import annotations

import re
import time
from typing import Any

MAX_STEPS = 60
KEEP_SECONDS = 900
MAX_RUNS = 300
_URL = re.compile(r"https?://\S+")
_SECRET = re.compile(r"(token|secret|password|authorization|bearer)\S*", re.IGNORECASE)


def _s(value: Any, n: int = 60) -> str:
    text = _SECRET.sub("***", _URL.sub("", str(value or ""))).strip().replace("\n", " ")
    return text if len(text) <= n else text[: n - 1] + "…"


def describe_tool(name: str, args: dict[str, Any] | None) -> str:
    """One plain sentence for what this tool call is doing right now."""
    a = args or {}
    short = name.split("__")[-1]
    proj = f" in {_s(a['project'], 30)}" if a.get("project") else ""
    if short == "search_work_items":
        bits = [b for b in (_s(a.get("assigned_to"), 24), _s(a.get("iteration"), 30), _s(a.get("state"), 12), _s(a.get("text"), 30)) if b]
        return "Searching work items" + proj + (f" ({', '.join(bits)})" if bits else "")
    if short == "get_work_item":
        return f"Opening work item #{_s(a.get('work_item_id'), 12)}"
    if short == "list_projects":
        return "Listing your Azure DevOps projects"
    if short == "list_repositories":
        return "Listing repositories" + proj
    if short == "list_branches":
        return f"Listing branches of {_s(a.get('repository'), 40) or 'the repository'}"
    if short == "list_files":
        return f"Browsing {_s(a.get('path') or '/', 50)}" + (f" in {_s(a['repository'], 30)}" if a.get("repository") else "")
    if short == "get_file":
        return f"Reading {_s(a.get('path'), 60)}"
    if short == "list_pull_requests":
        return "Listing pull requests" + (f" of {_s(a['repository'], 30)}" if a.get("repository") else "")
    if short == "get_pull_request":
        return f"Opening pull request #{_s(a.get('pull_request_id'), 12)}"
    if short == "get_pr_file_diff":
        return f"Reading the code changes of pull request #{_s(a.get('pull_request_id'), 12)}"
    if short in ("get_pr_attachment", "get_attachment"):
        return "Opening an attachment or screenshot"
    if short == "make_file":
        return "Building your file (running the script, installing anything missing)"
    if name == "Bash":
        raw = str(a.get("command") or "")
        raw = re.sub(r"\s--(org|organization)(=|\s+)\S+", "", raw)
        raw = re.sub(r"\s--\S*(token|password|secret|pat|key|auth)\S*(=|\s+)\S+", " --***", raw, flags=re.IGNORECASE)
        cmd = _s(raw, 90)
        return f"Running {cmd}" if cmd else "Running a command"
    if name in ("Read", "Grep", "Glob"):
        return "Looking through the code"
    return f"Using {short.replace('_', ' ')}"


class ProgressStore:
    def __init__(self) -> None:
        self._runs: dict[tuple[str, str], dict[str, Any]] = {}

    def _gc(self) -> None:
        cutoff = time.time() - KEEP_SECONDS
        for k in [k for k, v in self._runs.items() if v["at"] < cutoff]:
            del self._runs[k]
        while len(self._runs) > MAX_RUNS:
            del self._runs[min(self._runs, key=lambda k: self._runs[k]["at"])]

    def begin(self, owner: str, pid: str) -> Any:
        """Returns the callback the Claude service calls with ('start'|'done'|'writing', ...)."""
        self._gc()
        run = {"at": time.time(), "steps": [], "writing": False, "finished": False}
        self._runs[(owner, pid)] = run

        def cb(kind: str, *info: Any) -> None:
            run["at"] = time.time()
            if kind == "start" and len(run["steps"]) < MAX_STEPS:
                tool_id, name, args = info
                run["steps"].append({"id": str(tool_id), "label": describe_tool(name, args), "state": "running"})
            elif kind == "done":
                tool_id, is_error = info
                for st in run["steps"]:
                    if st["id"] == str(tool_id):
                        st["state"] = "failed" if is_error else "done"
            elif kind == "writing":
                run["writing"] = True
            elif kind == "finished":
                run["finished"] = True
        return cb

    def get(self, owner: str, pid: str) -> dict[str, Any] | None:
        run = self._runs.get((owner, pid))          # only the person who asked can see it
        return None if run is None else {"steps": run["steps"], "writing": run["writing"], "finished": run["finished"]}
