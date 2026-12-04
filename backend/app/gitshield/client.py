"""Minimal GitHub REST client: auth, pagination (Link header), rate-limit handling, token expiry.

The token is held only in the Authorization header. It is never put in exception messages, log
lines or return values.
"""
import logging
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import httpx

log = logging.getLogger(__name__)

API = "https://api.github.com"
MAX_PAGES = 1000


class GitHubError(Exception):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class GitHubAuthError(GitHubError):
    """401: token invalid, expired or revoked."""


class GitHubPermissionError(GitHubError):
    """403/404-for-permission: token lacks access or the plan does not expose this data."""


class GitHubNotFound(GitHubError):
    pass


class RateLimitExceeded(GitHubError):
    def __init__(self, reset_at: datetime | None, message: str = "GitHub rate limit exhausted"):
        super().__init__(message, 429)
        self.reset_at = reset_at


@dataclass
class RateLimit:
    limit: int | None = None
    remaining: int | None = None
    reset_at: datetime | None = None


def parse_expiry(value: str | None) -> datetime | None:
    """`github-authentication-token-expiration: 2026-03-01 00:00:00 UTC`"""
    if not value:
        return None
    try:
        return datetime.strptime(value.replace(" UTC", "").strip(), "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC)
    except ValueError:
        return None


def parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


class GitHubClient:
    def __init__(self, token: str, *, base_url: str = API, transport: httpx.BaseTransport | None = None,
                 max_wait: float = 60, max_retries: int = 3,
                 sleep: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.time):
        self._http = httpx.Client(
            base_url=base_url, transport=transport, timeout=30.0,
            headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                     "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "git-shield-ai"},
        )
        self.max_wait, self.max_retries, self._sleep, self._clock = max_wait, max_retries, sleep, clock
        self.rate = RateLimit()
        self.token_expires_at: datetime | None = None

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> "GitHubClient":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def __repr__(self) -> str:  # never reveal the token
        return "<GitHubClient token=[REDACTED]>"

    # -- internals ---------------------------------------------------------------------------
    def _record(self, r: httpx.Response) -> None:
        h = r.headers
        if "x-ratelimit-remaining" in h:
            try:
                reset_at = datetime.fromtimestamp(int(h["x-ratelimit-reset"]), UTC) if h.get("x-ratelimit-reset") else None
            except (ValueError, OverflowError, OSError):   # a nonsense header must never crash a sync
                reset_at = None
            try:
                limit = int(h["x-ratelimit-limit"]) if "x-ratelimit-limit" in h else None
                remaining: int | None = int(h["x-ratelimit-remaining"])
            except ValueError:
                limit, remaining = None, None
            self.rate = RateLimit(limit=limit, remaining=remaining, reset_at=reset_at)
        exp = parse_expiry(h.get("github-authentication-token-expiration"))
        if exp:
            self.token_expires_at = exp

    def _wait_for(self, r: httpx.Response) -> float | None:
        """Seconds to wait if this 403/429 is a rate limit, else None."""
        h = r.headers
        if "retry-after" in h:
            return float(h["retry-after"])
        if h.get("x-ratelimit-remaining") == "0" and "x-ratelimit-reset" in h:
            return max(0.0, int(h["x-ratelimit-reset"]) - self._clock()) + 1
        if r.status_code in (403, 429) and "secondary rate limit" in r.text.lower():
            return 60.0
        return None

    def request(self, method: str, url: str, **kw: Any) -> httpx.Response:
        for attempt in range(self.max_retries + 1):
            try:
                r = self._http.request(method, url, **kw)
            except httpx.TransportError as exc:
                if attempt == self.max_retries:
                    raise GitHubError(f"network error: {type(exc).__name__}") from None
                self._sleep(2 ** attempt)
                continue
            self._record(r)
            if r.status_code < 400:
                return r
            if r.status_code == 401:
                raise GitHubAuthError("GitHub rejected the token (invalid, expired or revoked)", 401)
            if r.status_code in (403, 429):
                wait = self._wait_for(r)
                if wait is not None:
                    if wait > self.max_wait or attempt == self.max_retries:
                        raise RateLimitExceeded(self.rate.reset_at)
                    log.warning("GitHub rate limit; sleeping %.0fs", wait)
                    self._sleep(wait)
                    continue
                raise GitHubPermissionError(_msg(r), r.status_code)
            if r.status_code == 404:
                raise GitHubNotFound(_msg(r), 404)
            if r.status_code >= 500 and attempt < self.max_retries:
                self._sleep(2 ** attempt)
                continue
            raise GitHubError(_msg(r), r.status_code)
        raise GitHubError("retries exhausted")  # pragma: no cover

    def get(self, path: str, **params: Any) -> Any:
        r = self.request("GET", path, params=params or None)
        return r.json() if r.content else None

    def paginate(self, path: str, **params: Any) -> Iterator[Any]:
        """Yield every item across all pages (follows Link rel=next)."""
        params.setdefault("per_page", 100)
        url: str | None = path
        for _ in range(MAX_PAGES):
            r = self.request("GET", url, params=params if url == path else None)
            data = r.json() if r.content else []
            yield from (data if isinstance(data, list) else data.get("items", []))
            nxt = r.links.get("next")
            if not nxt:
                return
            url = nxt["url"]
        raise GitHubError("pagination safety limit reached")


def _msg(r: httpx.Response) -> str:
    try:
        return f"GitHub {r.status_code}: {r.json().get('message', 'error')}"
    except Exception:
        return f"GitHub {r.status_code}"
