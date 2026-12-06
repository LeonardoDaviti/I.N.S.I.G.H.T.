"""BrowserClient: INSIGHT's one way to the browser service (0293), next to KindHttp and with its text-fetch shape.

The service (browser/, an opt-in container) reads what plain HTTP cannot: a page built by a script or behind a bot
wall (Lightpanda), and the owner's own sessions (real Chromium, a persistent profile per site). It owns the reader's
pace; this client turns its answers into what INSIGHT's fetchers already understand:

  - get_text(url) -> (html, headers) as KindHttp.get_text, the page rendered; a page answering 400+ is an HttpError
    with its status, a challenge is Challenged (an HttpError, status 403), and a limited answer (the site paused
    after a 429, 403 or challenge, or its day's actions spent) is an HttpError with status 429 and Retry-After set,
    so gates.HostLimiter's pacing and backoff apply unchanged.
  - session_status(site), listing(site, url, known_ids, max_scrolls), login_open(site, address): the session calls,
    as the service answers them ({state, requests, actions, ...}).

Every address passes INSIGHT's public-address rule (AddressGuard) before the service is asked. Configured by
INSIGHT_BROWSER_URL (e.g. http://browser:8790); without it configured() is None and nothing changes: self-hosters
without the browser lose nothing. Tests replace the whole client with a fake of the same shape.
"""
from __future__ import annotations

import os
import time
import urllib.parse
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from insight_core.ingestion.http import AddressGuard, HttpError, KindHttp

ENV = "INSIGHT_BROWSER_URL"
TIMEOUT_S = 300          # a listing scrolls at a reader's pace: minutes, not seconds
FINAL_URL_HEADER = "x-browser-final-url"
VNC_PORT = 6080          # the service's noVNC (websockify), only while a login window is open


class Challenged(HttpError):
    """The browser met a bot challenge too: the page is the challenge, never the article."""


class BrowserBusy(Exception):
    """The session's login window is open: its profile is the owner's for now. Nothing failed: the call is skipped
    (a round is unavailable, a discussion stays due), never counted as a failure or backoff."""


class BrowserLimited(HttpError):
    """The service will not act on the site until `until` (epoch seconds): `reason` 429, 403, challenge, budget,
    window or hour.
    A limiting HttpError (status 429, retry_after the seconds left)."""

    def __init__(self, message: str, *, until: float, reason: str, now: float) -> None:
        super().__init__(message, status=429, retry_after=max(0, int(until - now)))
        self.until = until
        self.reason = reason


class BrowserClient:
    def __init__(self, base_url: str, *, http: Optional[KindHttp] = None, guard: Optional[AddressGuard] = None,
                 clock=time.time) -> None:
        self.base_url = base_url.rstrip("/")
        host = (urllib.parse.urlsplit(self.base_url).hostname or "").lower()
        # the service lives on the compose network (a private address): it is this client's one bridge
        self._http = http or KindHttp(timeout=TIMEOUT_S, guard=AddressGuard(bridges=[host]))
        self.guard = guard or AddressGuard()   # the pages' rule: public hosts only (and the owner's LAN bridges)
        self.clock = clock

    # ------------------------------------------------------------------ the shared rules

    def check(self, url: str) -> None:
        """INSIGHT's rule before the browser is asked: http(s) on a public host. Raises AddressNotAllowed or
        HttpError (no resolve, not a web address)."""
        parts = urllib.parse.urlsplit(url)
        if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
            raise HttpError(f"Not a web address: {url}")
        self.guard.addresses(parts.hostname, parts.port or (443 if parts.scheme.lower() == "https" else 80))

    def raise_for(self, answer: Mapping[str, Any], url: str) -> None:
        """The answer's trouble as the HTTP client's errors: limited, challenged, refused, a status of 400+."""
        state = answer.get("state")
        if state == "busy":
            raise BrowserBusy(f"The browser's login window is open ({url})")
        if state == "limited":
            raise BrowserLimited(f"Browser limited on {url} ({answer.get('reason')})",
                                 until=float(answer.get("until") or self.clock()), reason=str(answer.get("reason")),
                                 now=self.clock())
        if state == "challenged" or answer.get("challenged"):
            raise Challenged(f"Challenge while rendering {url}: {answer.get('marker')}", status=403)
        if state == "refused":
            raise HttpError(f"Browser refused {url}: {answer.get('error')}")
        if state == "error":
            raise HttpError(f"Browser failed on {url}: {answer.get('error')}")
        status = int(answer.get("status") or 0)
        if status >= 400:
            raise HttpError(f"HTTP {status} while rendering {url}", status=status)

    async def _call(self, path: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        return await self._http.post_json(f"{self.base_url}{path}", payload)

    # ------------------------------------------------------------------ public pages

    async def render(self, url: str) -> Dict[str, Any]:
        """The service's render answer as it is (after the address rule)."""
        self.check(url)
        return await self._call("/render", {"url": url})

    async def get_text(self, url: str, **_: Any) -> Tuple[str, Dict[str, str]]:
        """The page as the browser shows it: (html, {x-browser-final-url, x-browser-requests})."""
        answer = await self.render(url)
        self.raise_for(answer, url)
        return str(answer.get("html") or ""), {FINAL_URL_HEADER: str(answer.get("final_url") or url),
                                              "x-browser-requests": str(answer.get("requests") or 0)}

    # ------------------------------------------------------------------ sessions

    async def session_status(self, site: str) -> Dict[str, Any]:
        return await self._call("/session/status", {"site": site})

    async def listing(self, site: str, url: str, known_ids: Sequence[str], max_scrolls: int) -> Dict[str, Any]:
        self.check(url)
        return await self._call("/session/listing", {"site": site, "url": url, "known_ids": list(known_ids),
                                                     "max_scrolls": max_scrolls})

    async def login_open(self, site: str, address: str) -> Dict[str, Any]:
        self.check(address)
        return await self._call("/session/login_open", {"site": site, "address": address})

    async def login_start(self, site: str) -> Dict[str, Any]:
        return await self._call("/session/login_start", {"site": site})

    async def login_end(self, site: str) -> Dict[str, Any]:
        return await self._call("/session/login_end", {"site": site})

    async def logout(self, site: str) -> Dict[str, Any]:
        return await self._call("/session/logout", {"site": site})

    async def thread(self, site: str, url: str, max_clicks: int, cap: int, top_level: int) -> Dict[str, Any]:
        self.check(url)
        return await self._call("/session/thread", {"site": site, "url": url, "max_clicks": max_clicks, "cap": cap,
                                                    "top_level": top_level})

    async def subscriptions(self, site: str) -> Dict[str, Any]:
        return await self._call("/session/subscriptions", {"site": site})

    async def pace(self, settings: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
        """The service's pace in force; with `settings` ({gap_min, gap_max, budget}) set first (bounded there)."""
        if settings:
            return await self._call("/pace", dict(settings))
        return await self._http.get_json(f"{self.base_url}/pace")

    async def stats(self) -> Dict[str, Any]:
        """The service's counters today ({today: {actions, requests, renders, limited, challenges, logouts, refused}})."""
        return await self._http.get_json(f"{self.base_url}/stats")

    def vnc_url(self, path: str) -> str:
        """The login window's (noVNC) address on the service, only open while logging in."""
        host = urllib.parse.urlsplit(self.base_url).hostname
        return f"http://{host}:{VNC_PORT}/{path.lstrip('/')}"

    async def vnc_get(self, path: str) -> Tuple[int, Dict[str, str], bytes]:
        return await self._http.get_bytes(self.vnc_url(path))



_DEFAULT: Dict[str, Optional[BrowserClient]] = {}


def configured(env: Optional[Mapping[str, str]] = None) -> Optional[BrowserClient]:
    """The browser service's client when INSIGHT_BROWSER_URL is set, else None (one per address, per process)."""
    url = ((os.environ if env is None else env).get(ENV) or "").strip()
    if not url:
        return None
    if url not in _DEFAULT:
        _DEFAULT[url] = BrowserClient(url)
    return _DEFAULT[url]


# What the fallback answers with when told to use the configured client (full_text.read_page's default).
CONFIGURED: Any = object()


def resolve(browser: Any) -> Optional[BrowserClient]:
    return configured() if browser is CONFIGURED else browser


__all__: List[str] = ["BrowserClient", "BrowserLimited", "Challenged", "CONFIGURED", "configured", "resolve"]
