"""TeamPulse chat: full Azure DevOps access for the admin. The admin says what to do in plain words (create a sprint, add PBIs and sub-tasks, assign, set hours,
move to a sprint, delete, read totals ...); Claude plans the Azure DevOps REST calls, this module runs them with the admin's own Azure access, shows Claude each
answer, and repeats until the job is done. Every write is logged. Deleting a work item sends it to the Azure recycle bin; a few catastrophic endpoints stay blocked."""
from __future__ import annotations

import json
import logging
import re
import time
from typing import Any, Awaitable, Callable
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode

log = logging.getLogger("pr_assistant.azure_ops")

ORG_URL = "https://dev.azure.com/dteksoftware"
MAX_ROUNDS = 10
MAX_CALLS = 14
# Never through chat: permanent destruction, whole projects / repositories / teams, permissions and identities.
BLOCKED = re.compile(r"/_apis/(projects/[^/?]+|git/repositories/[^/?]+|graph|security|accesscontrol|permissions|memberentitlements|userentitlements|serviceendpoint|distributedtask/pools)", re.I)
INTENT = re.compile(
    r"(?is)\b(create|add|make|new|delete|remove|move|assign|update|set|change|rename|close|reopen|list|show|give|how many|how much|total|what|which|find|count|copy|put)\b"
    r".{0,160}\b(sprint|sprints|iteration|pbi|pbis|sub-?tasks?|work ?items?|backlog|remaining|hrs?|hours?|story|stories|epic|bug|bugs|azure|devops|board|taskboard|capacity)\b")


def wants_azure(text: str) -> bool:
    return bool(INTENT.search(text))


def _clean_url(url: str) -> str | None:
    url = (url or "").strip()
    if url.startswith("/"):
        url = ORG_URL + url
    elif not url.startswith("http"):
        url = ORG_URL + "/" + url.lstrip("/")
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.netloc.lower() != "dev.azure.com" or not parts.path.lower().startswith("/dteksoftware/"):
        return None
    q = dict(parse_qsl(parts.query, keep_blank_values=True))
    q.setdefault("api-version", "7.1")
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(q), ""))


class AzureOps:
    def __init__(self, http: Any, token_provider: Callable[[], Awaitable[str]], ask: Callable[[str], Awaitable[dict[str, Any]]], people: dict[str, str], store: Any = None) -> None:
        self.http, self.token, self.ask, self.people, self.store = http, token_provider, ask, people, store

    async def call(self, method: str, url: str, body: Any = None, ctype: str = "") -> tuple[int, str]:
        method = (method or "GET").upper()
        full = _clean_url(url)
        if not full:
            return 0, "Blocked: only https://dev.azure.com/dteksoftware/... is allowed."
        if method not in ("GET", "POST", "PATCH", "PUT", "DELETE"):
            return 0, "Blocked: unknown method."
        if method != "GET" and (BLOCKED.search(full.split("?")[0]) and not re.search(r"/_apis/git/repositories/[^/]+/(pullrequests|refs|pushes|items|commits|diffs|stats)", full, re.I)):
            return 0, "Blocked: this changes projects, repositories, permissions or people, which is not allowed from chat."
        if method == "DELETE" and re.search(r"[?&]destroy=true", full, re.I):
            return 0, "Blocked: permanent destroy is not allowed; a normal delete goes to the Azure recycle bin and can be restored."
        ct = ctype or ("application/json-patch+json" if isinstance(body, list) else "application/json")
        headers = {"Authorization": f"Bearer {await self.token()}", "Accept": "application/json", "Content-Type": ct}
        try:
            resp = await self.http.request(method, full, headers=headers, json=body if method != "GET" else None, follow_redirects=False, timeout=60)
        except Exception as exc:  # noqa: BLE001
            return 0, f"Network error: {type(exc).__name__}"
        if resp.status_code in (203, 302):
            return resp.status_code, "Azure DevOps rejected the sign-in (the PC's Azure sign-in is needed)."
        if method != "GET":
            self._log(method, full, resp.status_code)
        return resp.status_code, resp.text

    def _log(self, method: str, url: str, status: int) -> None:
        if self.store is None:
            return
        try:
            rows = list(self.store.get("azlog") or [])
            rows.append({"ts": time.time(), "m": method, "u": url.split("?")[0][-160:], "s": status})
            self.store.put("azlog", rows[-300:])
        except Exception:  # noqa: BLE001 - the log must never stop the work
            pass

    async def run(self, request: str) -> str:
        names = "; ".join(f"{k} = {v}" for k, v in self.people.items())
        known = (f"Organization: dteksoftware ({ORG_URL}). Projects: Lawyer AI (default; the team's main project), HRMS Portal, DTEK, and others (list them with GET {ORG_URL}/_apis/projects). "
                 f"People (assign with the e-mail): {names}. Today is {time.strftime('%Y-%m-%d')}. The current sprint is Sprint 5 of Lawyer AI (iteration path 'Lawyer AI\\\\Sprint5', 9-22 Dec 2026).")
        protocol = ("You operate Azure DevOps for the admin through its REST API (api-version 7.1). Answer JSON only: "
                    '{"calls":[{"method":"GET|POST|PATCH|PUT|DELETE","url":"full https://dev.azure.com/dteksoftware/... URL","body":null,"ctype":""}],"say":"","done":false}. '
                    "Work item create is POST .../{project}/_apis/wit/workitems/$Task (or $Product%20Backlog%20Item) with a JSON-Patch array body [{op:add,path:/fields/System.Title,value:..}] and ctype application/json-patch+json; "
                    "parent link: relation System.LinkTypes.Hierarchy-Reverse to the parent's URL; assignee System.AssignedTo (e-mail); hours Microsoft.VSTS.Scheduling.RemainingWork and OriginalEstimate; sprint System.IterationPath. "
                    "Update is PATCH .../_apis/wit/workitems/{id}; delete is DELETE .../_apis/wit/workitems/{id} (goes to the recycle bin). WIQL: POST .../{project}/_apis/wit/wiql with {query:..}, then read items with GET .../_apis/wit/workitems?ids=..&fields=... "
                    "Sprints: POST .../{project}/_apis/wit/classificationnodes/iterations {name,attributes:{startDate,finishDate}}, then add it to the team with POST .../{project}/{team}/_apis/work/teamsettings/iterations {id}. "
                    "Capacity and day-offs, team members, boards and queries all have REST endpoints too: use them. "
                    "You get the answers of your calls back and may call again (at most MAXR rounds, MAXC calls per round). Do the whole job, check by reading it back, then set done=true and write 'say': what you did (ids, names, totals) in short plain words; for questions, the answer. "
                    "Never ask the admin to run anything. If something cannot be done, say exactly why.").replace("MAXR", str(MAX_ROUNDS)).replace("MAXC", str(MAX_CALLS))
        history = f"ADMIN REQUEST:\n{request}\n"
        did: list[str] = []
        for rnd in range(MAX_ROUNDS):
            plan = await self.ask(f"{protocol}\n\n{known}\n\n{history}")
            calls = [c for c in (plan.get("calls") or []) if isinstance(c, dict)][:MAX_CALLS]
            if plan.get("done") and not calls:
                return str(plan.get("say") or "Done.")
            if not calls:
                return str(plan.get("say") or "I could not decide what to call.")
            results = []
            for c in calls:
                status, text = await self.call(str(c.get("method") or "GET"), str(c.get("url") or ""), c.get("body"), str(c.get("ctype") or ""))
                if str(c.get("method") or "GET").upper() != "GET":
                    did.append(f"{str(c.get('method')).upper()} {str(c.get('url'))[-90:]} -> {status}")
                results.append({"method": c.get("method"), "url": str(c.get("url"))[-140:], "status": status, "answer": text[:6000 if str(c.get("method") or "GET").upper() == "GET" else 1500]})
            history += f"\nROUND {rnd + 1} RESULTS:\n{json.dumps(results)[:24000]}\n"
            if plan.get("done"):
                return str(plan.get("say") or "Done.")
        return "I did as much as I could in one go (" + str(len(did)) + " changes). Say 'continue' to carry on.\n" + "\n".join(did[-8:])


# ---- calendar / Teams meetings (Microsoft Graph), same idea: the admin says it, Claude plans the calls, they run with the admin's own Microsoft sign-in -------------
GRAPH_URL = "https://graph.microsoft.com/v1.0"
CAL_INTENT = re.compile(
    r"(?is)\b(reschedule|re-schedule|postpone|move|shift|cancel|delete|remove|create|add|schedule|set ?up|book|invite|rename|change|update|list|show|what|how many|total|find)\b"
    r".{0,160}\b(meetings?|calls?|calendar|invite|standup|stand-up|retro|retrospective|sprint (?:review|planning)|review call|demo|teams call)\b")
GRAPH_ALLOWED = re.compile(r"^/v1\.0/me/(events|calendar|calendars|calendarView|findMeetingTimes|onlineMeetings)(/|\?|$)", re.I)


def wants_calendar(text: str) -> bool:
    return bool(CAL_INTENT.search(text)) and not wants_azure_only(text)


def wants_azure_only(text: str) -> bool:
    return bool(re.search(r"(?i)\b(pbi|sub-?task|work ?item|backlog|iteration|devops)\b", text)) and not re.search(r"(?i)\b(call|meeting|calendar|invite)\b", text)


class GraphOps:
    def __init__(self, http: Any, token_provider: Callable[[], Awaitable[str]], ask: Callable[[str], Awaitable[dict[str, Any]]]) -> None:
        self.http, self.token, self.ask = http, token_provider, ask

    async def call(self, method: str, url: str, body: Any = None) -> tuple[int, str]:
        method = (method or "GET").upper()
        url = (url or "").strip()
        if url.startswith("/"):
            url = "https://graph.microsoft.com" + (url if url.startswith("/v1.0") else "/v1.0" + url)
        parts = urlsplit(url)
        if parts.scheme != "https" or parts.netloc.lower() != "graph.microsoft.com" or not GRAPH_ALLOWED.match(parts.path + ("?" + parts.query if parts.query else "")):
            return 0, "Blocked: chat may only use the calendar (/me/events, /me/calendarView, /me/findMeetingTimes)."
        if method not in ("GET", "POST", "PATCH", "DELETE"):
            return 0, "Blocked: unknown method."
        headers = {"Authorization": f"Bearer {await self.token()}", "Accept": "application/json", "Content-Type": "application/json", "Prefer": 'outlook.timezone="India Standard Time"'}
        try:
            resp = await self.http.request(method, url, headers=headers, json=body if method in ("POST", "PATCH") else None, follow_redirects=False, timeout=60)
        except Exception as exc:  # noqa: BLE001
            return 0, f"Network error: {type(exc).__name__}"
        return resp.status_code, resp.text

    async def run(self, request: str) -> str:
        protocol = ("You manage the admin's Outlook / Teams calendar through Microsoft Graph (v1.0, only /me/events, /me/calendarView, /me/findMeetingTimes). Answer JSON only: "
                    '{"calls":[{"method":"GET|POST|PATCH|DELETE","url":"/me/...","body":null}],"say":"","done":false}. '
                    "Times are India Standard Time (IST, +05:30); write dateTime without offset and timeZone 'India Standard Time'. To find a meeting use GET /me/calendarView?startDateTime=..&endDateTime=..&$select=id,subject,start,end,attendees,isOnlineMeeting "
                    "over the right day(s). Move/rename: PATCH /me/events/{id} with {start:{dateTime,timeZone},end:{...}} (keep the length unless told). Create: POST /me/events with subject, start, end, attendees [{emailAddress:{address},type:'required'}], "
                    "isOnlineMeeting true and onlineMeetingProvider 'teamsForBusiness' for a Teams call; a daily meeting for several days is one POST per day. Delete: DELETE /me/events/{id}. "
                    "You get the answers back and may call again (at most 8 rounds). Check by reading it back, then set done=true and say in short plain words what you did (meeting names, new times) or the answer. "
                    "Never ask the admin to do anything in Outlook. If something cannot be done, say exactly why.")
        history = f"Today is {time.strftime('%Y-%m-%d (%A)')}. ADMIN REQUEST:\n{request}\n"
        did = 0
        for rnd in range(8):
            plan = await self.ask(f"{protocol}\n\n{history}")
            calls = [c for c in (plan.get("calls") or []) if isinstance(c, dict)][:12]
            if not calls:
                return str(plan.get("say") or "I could not decide what to do.")
            results = []
            for c in calls:
                status, text = await self.call(str(c.get("method") or "GET"), str(c.get("url") or ""), c.get("body"))
                did += 1 if str(c.get("method") or "GET").upper() != "GET" else 0
                results.append({"method": c.get("method"), "url": str(c.get("url"))[:140], "status": status, "answer": text[:5000]})
            history += f"\nROUND {rnd + 1} RESULTS:\n{json.dumps(results)[:20000]}\n"
            if plan.get("done"):
                return str(plan.get("say") or "Done.")
        return f"I did as much as I could ({did} changes). Say 'continue' to carry on."
