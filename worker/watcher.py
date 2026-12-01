"""Board watcher: you add a sub-task on the board by hand and Claude does it.

A PBI you add by hand is picked up too: if it still has no sub-tasks two minutes after Claude first saw it (so you have time to add your own),
Claude plans the sub-tasks itself and does them.

Every cycle it looks at the unfinished sub-tasks of the current sprint that the signed-in person created. The first time a project is watched,
the sub-tasks already there are only remembered (never built). After that, every NEW sub-task is picked up: the new sub-tasks of one PBI become
one job (so one branch and one pull request), and Claude's own sub-tasks (tag claude-auto) and picked ones (claude-picked) are never taken again.
"""
from __future__ import annotations

import os
from typing import Any, Callable

from azdo import Azdo, AzdoError


MAX_NEW_AT_ONCE = 3  # more than this many new jobs in one look is treated as a mistake, not as work
# Old projects are voice-only: Claude does exactly what is said to the orb there and never picks anything up from the board by itself.
VOICE_ONLY = {x.strip().lower() for x in os.getenv("VOICE_ONLY_PROJECTS", "Lawyer AI,WeCare4U").split(",") if x.strip()}
GRACE = 120.0  # seconds a new PBI may stay without sub-tasks before Claude plans them


def watch_pbis(az: Azdo, project: str, me: str, queue: Callable[..., dict[str, Any]], log: Callable[[str], None], seen: dict[str, Any], now: float) -> int:
    key, waiting = f"{project}#pbi", f"{project}#wait"
    try:
        pbis = az.new_pbis(project)
    except AzdoError as exc:
        log(f"watcher: {project}: {exc}")
        return 0
    if key not in seen:
        seen[key] = [p["id"] for p in pbis]
        seen[waiting] = {}
        log(f"watcher: {project}: {len(pbis)} PBIs already on the board are left alone; a new PBI is picked up too")
        return 0
    queued = 0
    for p in pbis:
        if p["id"] in seen[key]:
            continue
        tags = p["tags"].lower()
        if "claude-auto" in tags or "claude-picked" in tags or p["children"]:
            seen[key].append(p["id"])  # Claude's own, already taken, or it has sub-tasks (those are picked up as sub-tasks)
            seen[waiting].pop(str(p["id"]), None)
            continue
        first = seen[waiting].setdefault(str(p["id"]), now)
        if now - first < GRACE:
            continue
        res = queue("pbi", f"{p['id']} {p['title']}", project, me, {"pbi": str(p["id"]), "key": f"{project}:{p['id']}:plan"})
        seen[key].append(p["id"])
        seen[waiting].pop(str(p["id"]), None)
        az.add_tag(p["id"], "claude-picked")
        if not res.get("duplicate"):
            queued += 1
            log(f"watcher: queued new PBI #{p['id']} in {project} (Claude plans its sub-tasks)")
    return queued


def watch(az: Azdo, projects: list[str], me: str, queue: Callable[..., dict[str, Any]], log: Callable[[str], None], seen: dict[str, Any], now: float | None = None) -> int:
    import time as _t

    now = _t.time() if now is None else now
    queued = 0
    for project in [p for p in projects if p.lower() not in VOICE_ONLY]:   # a voice-only project is never watched, even if it is listed
        queued += watch_pbis(az, project, me, queue, log, seen, now)
        try:
            tasks = az.new_tasks(project, me)
        except AzdoError as exc:
            log(f"watcher: {project}: {exc}")
            continue
        tk = f"{project}#task"
        if tk not in seen:
            seen[tk] = [t["id"] for t in tasks]
            log(f"watcher: {project}: {len(tasks)} sub-tasks already on the board are left alone; new ones will be picked up")
            continue
        fresh: dict[int, list[dict[str, Any]]] = {}
        for t in tasks:
            if t["id"] in seen[tk]:
                continue
            tags = t["tags"].lower()
            if "claude-auto" in tags or "claude-picked" in tags:
                seen[tk].append(t["id"])
                continue
            if t["parent"] is None:
                continue  # looked at again next time: the person may still be linking it to a PBI
            fresh.setdefault(t["parent"], []).append(t)
        if len(fresh) > MAX_NEW_AT_ONCE:
            log(f"watcher: {project}: {len(fresh)} PBIs with new sub-tasks at once is not normal, so nothing was started. They are now remembered and left alone.")
            for items in fresh.values():
                seen[tk].extend(t["id"] for t in items)
            continue
        for parent, items in fresh.items():
            ids = ",".join(str(t["id"]) for t in items)
            titles = "; ".join(t["title"] for t in items)[:200]
            res = queue("pbi", f"{parent} {titles}", project, me, {"pbi": str(parent), "tasks": ids, "key": f"{project}:{parent}:{ids}"})
            for t in items:
                seen[tk].append(t["id"])
                az.add_tag(t["id"], "claude-picked")
            if not res.get("duplicate"):
                queued += 1
                log(f"watcher: queued {len(items)} new sub-task(s) of PBI #{parent} in {project}")
    return queued
