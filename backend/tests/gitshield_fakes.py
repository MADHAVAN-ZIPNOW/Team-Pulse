"""A fake GitHub REST API (httpx MockTransport) so GIT SHIELD tests never touch the network."""
from __future__ import annotations

import httpx

from app.gitshield.client import GitHubClient

TOKEN = "github_pat_11ABCDEFG0123456789abcdefghijklmnopqrstuv"
ME = {"id": 1, "login": "me"}
ORG = {"id": 100, "login": "acme"}
FRIEND = {"id": 7, "login": "friend"}


def repo(id_: int, owner: dict, name: str, visibility: str = "private", **extra) -> dict:
    return {
        "id": id_, "name": name, "full_name": f"{owner['login']}/{name}", "private": visibility != "public",
        "visibility": visibility, "description": extra.pop("description", f"{name} description"),
        "default_branch": "main", "archived": False, "fork": False, "stargazers_count": 3, "forks_count": 1,
        "open_issues_count": 2, "pushed_at": "2026-11-30T10:00:00Z", "updated_at": "2026-12-01T09:00:00Z",
        "owner": {**owner, "type": "Organization" if owner is ORG else "User"},
        "permissions": extra.pop("permissions", {"admin": True, "push": True, "pull": True}), **extra,
    }


def default_state() -> dict:
    return {
        "repos": [repo(10, ME, "private-app"), repo(11, ME, "public-site", "public"),
                  repo(12, ORG, "api"),
                  repo(13, FRIEND, "shared", permissions={"admin": False, "push": True, "pull": True})],
        "memberships": [{"role": "admin", "organization": ORG}],
        "page_size": 2,
        "fail_status": None,          # e.g. 401 to simulate a revoked token
        "memberships_status": 200,
        "headers": {"x-ratelimit-limit": "5000", "x-ratelimit-remaining": "4990", "x-ratelimit-reset": "1893456000",
                    "github-authentication-token-expiration": "2099-01-01 00:00:00 UTC"},
        "seen_auth": [],
        "api": {},                    # "/repos/me/private-app/events" -> json  |  (status, json)
    }


def make_transport(state: dict) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        state["seen_auth"].append(request.headers.get("authorization"))
        h = dict(state["headers"])
        if state["fail_status"]:
            return httpx.Response(state["fail_status"], json={"message": "Bad credentials"}, headers=h)
        path = request.url.path
        if path == "/user":
            return httpx.Response(200, json=ME, headers=h)
        if path == "/user/memberships/orgs":
            if state["memberships_status"] != 200:
                return httpx.Response(state["memberships_status"], json={"message": "Resource not accessible"}, headers=h)
            return httpx.Response(200, json=state["memberships"], headers=h)
        if path == "/user/repos":
            page = int(request.url.params.get("page", 1))
            size = state["page_size"]
            items = state["repos"][(page - 1) * size: page * size]
            if page * size < len(state["repos"]):
                h["link"] = f'<https://api.github.com/user/repos?page={page + 1}>; rel="next"'
            return httpx.Response(200, json=items, headers=h)
        hit = state["api"].get(path)
        if hit is not None:
            status, body = hit if isinstance(hit, tuple) else (200, hit)
            return httpx.Response(status, json=body, headers=h)
        return httpx.Response(404, json={"message": "Not Found"}, headers=h)

    return httpx.MockTransport(handler)


def factory_for(state: dict, sleeps: list | None = None):
    transport = make_transport(state)
    return lambda token: GitHubClient(token, transport=transport,
                                      sleep=(sleeps.append if sleeps is not None else (lambda s: None)))
