"""The owner's sessions: real Chromium with a window on a virtual display, one persistent profile per site, opened
for a call and closed after it (0293). Never headless (bot-walled), never stealth tools, never another engine with the
session's cookies. Fixed, rule-based reading only: no agent ever drives a logged-in session.

The display (Xvfb) runs only while Chromium is open, so the idle service holds no browser at all. Chromium's profile
lock and the display's lock are cleared before each start (a killed container left both behind in the lab).
"""
from __future__ import annotations

import asyncio
import contextlib
import os
import subprocess
import time
import urllib.parse
from pathlib import Path
from typing import Any, AsyncIterator, Dict, List, Optional

from . import guard
from .sites import Site

PROFILES = Path(os.getenv("BROWSER_PROFILES", "/profiles"))
DISPLAY = os.getenv("BROWSER_DISPLAY", ":99")
PROFILE_LOCKS = ("SingletonLock", "SingletonSocket", "SingletonCookie")
PAGE_TIMEOUT_MS = 30000


def display_locks(display: str = DISPLAY) -> List[Path]:
    n = display.lstrip(":")
    return [Path(f"/tmp/.X{n}-lock"), Path(f"/tmp/.X11-unix/X{n}")]


def clear_locks(profile: Optional[Path] = None) -> List[str]:
    """Remove a dead Chromium's profile locks (all profiles, or one) and a dead display's lock. Returns what went."""
    gone: List[str] = []
    folders = [profile] if profile else ([p for p in PROFILES.iterdir() if p.is_dir()] if PROFILES.exists() else [])
    for folder in folders:
        for name in PROFILE_LOCKS:
            path = folder / name
            if path.is_symlink() or path.exists():
                path.unlink()
                gone.append(str(path))
    for path in display_locks():
        if path.is_symlink() or path.exists():
            path.unlink()
            gone.append(str(path))
    return gone


class Counter:
    """Requests a page makes to its site (documents, XHR, fetch) and the limiting answers among them."""

    def __init__(self, site: Site) -> None:
        self.site = site
        self.requests = 0
        self.limited = False       # a 429 on the site
        self.blocked = False       # a 403 on a document of the site

    def _ours(self, url: str) -> bool:
        host = (urllib.parse.urlsplit(url).hostname or "").lower()
        return self.site.owns(host) or any(host.endswith("." + h) for h in self.site.hosts)

    def request(self, request: Any) -> None:
        if request.resource_type in ("document", "xhr", "fetch") and self._ours(request.url):
            self.requests += 1

    def response(self, response: Any) -> None:
        if response.request.resource_type not in ("document", "xhr", "fetch") or not self._ours(response.url):
            return
        if response.status == 429:
            self.limited = True
        elif response.status == 403 and response.request.resource_type == "document":
            self.blocked = True


class PrivateGuard:
    """Every request a session page makes passes INSIGHT's public-address rule (guard.check), as Lightpanda's
    --block-private-networks does for renders: a page can never reach the compose network, the host or the LAN. Each
    host is resolved once per opened session (a dict; a session lasts one call)."""

    def __init__(self) -> None:
        self.verdicts: Dict[str, bool] = {}
        self.blocked = 0

    def allowed(self, url: str) -> bool:
        scheme = urllib.parse.urlsplit(url).scheme.lower()
        if scheme not in ("http", "https", "ws", "wss"):
            return True    # data:, blob:, about: never leave the browser
        host = guard.host_of(url)
        if host not in self.verdicts:
            try:
                guard.check(url.replace("ws", "http", 1) if scheme.startswith("ws") else url)
                self.verdicts[host] = True
            except guard.Refused:
                self.verdicts[host] = False
        return self.verdicts[host]

    async def route(self, route: Any) -> None:
        if await asyncio.to_thread(self.allowed, route.request.url):
            await route.continue_()
        else:
            self.blocked += 1
            await route.abort("blockedbyclient")


class Sessions:
    def __init__(self) -> None:
        self._pw: Any = None
        self._xvfb: Optional[subprocess.Popen] = None
        self._lock = asyncio.Lock()
        self.kept_open: Dict[str, Any] = {}     # site -> context kept open for a login window
        self.private = PrivateGuard()

    def _start_display(self) -> None:
        if self._xvfb is not None and self._xvfb.poll() is None:
            return
        for path in display_locks():
            if path.is_symlink() or path.exists():
                path.unlink()
        self._xvfb = subprocess.Popen(["Xvfb", DISPLAY, "-screen", "0", "1280x900x24", "-nolisten", "tcp"],
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not display_locks()[1].exists():
            time.sleep(0.05)
        os.environ["DISPLAY"] = DISPLAY

    def _stop_display(self) -> None:
        if self._xvfb is not None and not self.kept_open:
            self._xvfb.terminate()
            try:
                self._xvfb.wait(5)
            except subprocess.TimeoutExpired:
                self._xvfb.kill()
            self._xvfb = None

    @contextlib.asynccontextmanager
    async def opened(self, site: Site, *, keep: bool = False) -> AsyncIterator[Any]:
        """The site's persistent context, opened for this call (one call at a time) and closed after, unless kept
        open for a login window."""
        async with self._lock:
            context = self.kept_open.get(site.name)
            if context is None:
                from playwright.async_api import async_playwright   # imported only when a session opens

                self._start_display()
                profile = PROFILES / site.name
                profile.mkdir(parents=True, exist_ok=True)
                clear_locks(profile)
                self._pw = self._pw or await async_playwright().start()
                context = await self._pw.chromium.launch_persistent_context(
                    str(profile), headless=False, viewport={"width": 1260, "height": 860},
                    ignore_default_args=["--enable-automation"],
                    args=["--disable-blink-features=AutomationControlled", "--no-first-run",
                          "--disable-dev-shm-usage"])
                self.private = PrivateGuard()
                await context.route("**/*", self.private.route)
            try:
                yield context
            finally:
                if keep:
                    self.kept_open[site.name] = context
                else:
                    self.kept_open.pop(site.name, None)
                    with contextlib.suppress(Exception):
                        await context.close()
                    if not self.kept_open and self._pw is not None:
                        with contextlib.suppress(Exception):
                            await self._pw.stop()
                        self._pw = None
                    self._stop_display()

    async def close(self, site: Site) -> None:
        context = self.kept_open.pop(site.name, None)
        if context is not None:
            async with self.opened(site):   # closes it
                pass


async def session_cookie(context: Any, site: Site) -> Optional[Dict[str, Any]]:
    """The site's login cookie when present and unexpired (a session-only cookie counts while the profile is open)."""
    now = time.time()
    for host in sorted(site.hosts):
        for cookie in await context.cookies(f"https://{host}"):
            if cookie["name"] == site.session_cookie and (cookie.get("expires", -1) <= 0 or cookie["expires"] > now):
                return cookie
    return None


def page_of(context: Any) -> Any:
    return context.pages[0] if context.pages else None
