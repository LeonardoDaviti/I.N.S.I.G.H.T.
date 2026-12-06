"""INSIGHT's browser service (0293): reads what plain HTTP cannot, at a reader's pace, with no database access.

A small JSON API on the compose network (no published port). Every answer carries `requests` (what the pages made)
and `actions` (what the reader did) for this call, and `state`: ok, limited (with `until`, epoch seconds, and
`reason`: 429, 403, challenge, budget, window or hour), challenged, logged_out, busy (the site's login window is open:
the reading calls never touch it), refused or error (with the exception's class and message; its traceback logged).

  GET  /health                                   -> {ok, today}
  GET  /stats                                    -> {today, sites}
  POST /render {url}                             -> {status, final_url, html, challenged, marker, ...}   Lightpanda
  POST /session/status {site}                    -> {logged_in, as, checked_at, cookie_days_left, ...}
  POST /session/listing {site, url, known_ids, max_scrolls} -> {records, stopped_at_known, scrolls, ...}
  POST /session/login_open {site, address}       -> {logged_in, now_at, title, ...}  (a pasted magic link)
  POST /session/thread {site, url, max_clicks, cap, top_level} -> {post, comments, clicks, ...}
  POST /session/subscriptions {site}             -> {names, pages}  (the account's subscriptions page)
  POST /session/login_start {site} / login_end {site}: the login window over noVNC (port 6080, only while logging in)
  POST /session/logout {site}                    -> the profile's cookies cleared
  GET  /pace / POST /pace {gap_min, gap_max, budget} -> the pace in force (INSIGHT's settings, bounded)

Stdlib only until a session opens (Playwright is imported then), so the idle service is one small Python process.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import subprocess
import time
import urllib.parse
from typing import Any, Awaitable, Callable, Dict, List, Optional

from . import challenge, guard, pace as pace_mod, render as render_mod, session, sites

logger = logging.getLogger("browser")
PORT = int(os.getenv("BROWSER_PORT", "8790"))
STATE = os.getenv("BROWSER_STATE", "/state/pace.json")
MAX_BODY = 1024 * 1024
MAX_SCROLLS = 20
SETTLE_MS = 1500
# A listing's next batch comes late and not on every scroll: on live Reddit (lab probe P1, 2026-11-29) about 25 posts
# appeared every 3-4 scrolls, with 0 on the scrolls between. So a scroll goes to the page's bottom (where the loader
# waits), its new records are waited for (at most GROW_WAIT_MS), and the listing ends only after EMPTY_SCROLLS_END
# scrolls in a row brought nothing (or at max_scrolls, or at a known post).
GROW_WAIT_MS = 4000
EMPTY_SCROLLS_END = 4
_COUNT_JS = "(selector) => document.querySelectorAll(selector).length"
_TO_BOTTOM_JS = "() => Math.max(600, document.documentElement.scrollHeight - window.scrollY - window.innerHeight)"

pace = pace_mod.Pace(STATE if os.path.isdir(os.path.dirname(STATE) or ".") else None)
sessions = session.Sessions()
_vnc: List[subprocess.Popen] = []
LOGIN_WINDOW_S = int(os.getenv("BROWSER_LOGIN_WINDOW_S", "900"))   # a login window closes itself after this
_login_closer: Optional[asyncio.TimerHandle] = None


class Call:
    """What one call cost: the reader's actions and the requests its pages made."""

    def __init__(self, kind: Optional[str] = None) -> None:
        self.kind = kind   # the part of the hour its actions count in (pace, 0303)
        self.actions = 0
        self.requests = 0

    async def act(self, site: str) -> None:
        await pace.act(site, self.kind)
        self.actions += 1

    def answer(self, state: str, **fields: Any) -> Dict[str, Any]:
        if self.requests:
            pace.count("requests", self.requests)
        return {"state": state, "actions": self.actions, "requests": self.requests, **fields}


def _limited(call: Call, exc: pace_mod.Limited, **fields: Any) -> Dict[str, Any]:
    return call.answer("limited", until=exc.until, reason=exc.reason, **fields)


def _site_of_host(host: str) -> str:
    return host[4:] if host.startswith("www.") else host


# --------------------------------------------------------------------------- public pages

async def do_render(body: Dict[str, Any]) -> Dict[str, Any]:
    call, url = Call(), str(body.get("url") or "")
    try:
        host = guard.check(url)
    except guard.Refused as exc:
        pace.count("refused")
        return call.answer("refused", error=str(exc), status=0, final_url=url, html="", challenged=False)
    site = _site_of_host(host)
    try:
        await call.act(site)
    except pace_mod.Limited as exc:
        return _limited(call, exc, status=0, final_url=url, html="", challenged=False)
    got = await render_mod.render(url)
    pace.count("renders")
    call.requests += got["requests"]
    fields = {k: got[k] for k in ("status", "final_url", "html", "challenged", "marker")}
    if got["status"] == 429:
        until = pace.limit(site, "429")
        return call.answer("limited", until=until, reason="429", **{**fields, "html": ""})
    if got["challenged"] or got["status"] == 403:
        until = pace.limit(site, "challenge" if got["challenged"] else "403")
        return call.answer("challenged" if got["challenged"] else "ok", until=until, **fields)
    if got.get("error") and not got["html"]:
        return call.answer("error", error=got["error"], **fields)
    return call.answer("ok", **fields)


# --------------------------------------------------------------------------- sessions

def _site(body: Dict[str, Any]) -> sites.Site:
    found = sites.site(str(body.get("site") or ""))
    if found is None:
        raise guard.Refused(f"no session site {body.get('site')!r}")
    return found


def _own_address(site: sites.Site, url: str) -> None:
    """A session's cookies go only to its own site: any other host is refused."""
    if not site.owns(guard.host_of(url)):
        raise guard.Refused(f"{guard.host_of(url)} is not {site.name}")
    guard.check(url)


def _busy(call: Call, site: sites.Site, **fields: Any) -> Optional[Dict[str, Any]]:
    """The site's login window is open: its profile is the owner's until the login ends. A reading call answers
    "busy" (INSIGHT skips it: no failure, no backoff) and never touches the window."""
    if site.name in sessions.kept_open:
        return call.answer("busy", reason="login open", **fields)
    return None


def _logged_out(call: Call, **fields: Any) -> Dict[str, Any]:
    pace.count("logouts")
    return call.answer("logged_out", logged_in=False, **fields)


def _days_left(cookie: Optional[Dict[str, Any]]) -> Optional[float]:
    expires = (cookie or {}).get("expires", -1)
    return round((expires - time.time()) / 86400, 1) if expires and expires > 0 else None


async def do_status(body: Dict[str, Any]) -> Dict[str, Any]:
    call = Call("listing")
    try:
        site = _site(body)
        pace.check(site.name, kind="listing")   # the round's first action: a listing's
    except guard.Refused as exc:
        return call.answer("refused", error=str(exc), logged_in=False)
    except pace_mod.Limited as exc:
        return _limited(call, exc, logged_in=None)
    checked = time.time()
    async with sessions.opened(site, keep=site.name in sessions.kept_open) as context:
        cookie = await session.session_cookie(context, site)
        if cookie is None:
            return _logged_out(call, **{"as": None, "checked_at": checked, "cookie_days_left": None})
        try:
            await call.act(site.name)
        except pace_mod.Limited as exc:
            return _limited(call, exc, logged_in=None)
        try:
            answer = await context.request.get(site.whoami, timeout=session.PAGE_TIMEOUT_MS)
            call.requests += 1
            status, text = answer.status, await answer.text()
        except Exception as exc:  # noqa: BLE001 - the site did not answer
            return call.answer("error", error=type(exc).__name__, logged_in=None)
        if status == 429:
            until = pace.limit(site.name, "429")
            return call.answer("limited", until=until, reason="429", logged_in=None)
        try:
            name = ((json.loads(text) or {}).get("data") or {}).get("name")
        except (ValueError, AttributeError):
            name = None
        days = _days_left(cookie)
        if not name:
            return _logged_out(call, **{"as": None, "checked_at": checked, "cookie_days_left": days})
        return call.answer("ok", logged_in=True, **{"as": name, "checked_at": checked, "cookie_days_left": days})


def _merge(records: List[Dict[str, Any]], seen: Dict[str, Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The records not seen before, in page order (a scroll re-reads the whole page)."""
    new = []
    for record in records:
        if record.get("id") and record["id"] not in seen:
            seen[record["id"]] = record
            new.append(record)
    return new


async def do_listing(body: Dict[str, Any]) -> Dict[str, Any]:
    call = Call("listing")
    url = str(body.get("url") or "")
    known = {str(k) for k in (body.get("known_ids") or [])}
    max_scrolls = max(0, min(MAX_SCROLLS, int(body.get("max_scrolls") or 0)))
    empty = {"records": [], "stopped_at_known": False, "scrolls": 0}
    try:
        site = _site(body)
        _own_address(site, url)
        pace.check(site.name, need=max_scrolls + 1, kind="listing")   # the round fits the window and the hour
    except guard.Refused as exc:
        pace.count("refused")
        return call.answer("refused", error=str(exc), **empty)
    except pace_mod.Limited as exc:
        return _limited(call, exc, **empty)
    busy = _busy(call, site, **empty)
    if busy:
        return busy
    seen: Dict[str, Dict[str, Any]] = {}
    scrolls, stopped, empty_run = 0, False, 0
    async with sessions.opened(site, keep=site.name in sessions.kept_open) as context:
        if await session.session_cookie(context, site) is None:
            return _logged_out(call, **empty)
        counter = session.Counter(site)
        context.on("request", counter.request)
        context.on("response", counter.response)
        try:
            page = session.page_of(context) or await context.new_page()

            def result(state: str, **fields: Any) -> Dict[str, Any]:
                call.requests = counter.requests
                return call.answer(state, records=list(seen.values()), stopped_at_known=stopped, scrolls=scrolls,
                                   **fields)

            try:
                await call.act(site.name)
            except pace_mod.Limited as exc:
                return _limited(call, exc, **empty)
            response = await page.goto(url, wait_until="domcontentloaded", timeout=session.PAGE_TIMEOUT_MS)
            try:
                await page.wait_for_selector(site.record_selector, timeout=10000)
            except Exception:  # noqa: BLE001 - an empty listing, a wall: judged below
                pass
            await page.wait_for_timeout(SETTLE_MS)
            if "/login" in urllib.parse.urlsplit(page.url).path:
                return _logged_out(call, **empty)
            status = response.status if response else 0
            if counter.limited or status == 429:
                until = pace.limit(site.name, "429")
                return result("limited", until=until, reason="429")
            mark = challenge.marker(await page.content())
            if mark or status == 403:
                until = pace.limit(site.name, "challenge" if mark else "403")
                return result("challenged", until=until, marker=mark, status=status)
            script = site.extractor()
            found = _merge(await page.evaluate(script), seen)
            stopped = any(r["id"] in known for r in found)
            while not stopped and scrolls < max_scrolls:
                try:
                    await call.act(site.name)
                except pace_mod.Limited as exc:
                    return result("limited", until=exc.until, reason=exc.reason)
                before = await page.evaluate(_COUNT_JS, site.record_selector)
                await page.mouse.wheel(0, await page.evaluate(_TO_BOTTOM_JS))   # one wheel to the loader
                scrolls += 1
                try:
                    await page.wait_for_function(f"(n) => ({_COUNT_JS})({json.dumps(site.record_selector)}) > n",
                                                 arg=before, timeout=GROW_WAIT_MS)
                    await page.wait_for_timeout(SETTLE_MS)   # the rest of the batch
                except Exception:  # noqa: BLE001 - nothing new on this scroll
                    pass
                if counter.limited:
                    until = pace.limit(site.name, "429")
                    return result("limited", until=until, reason="429")
                found = _merge(await page.evaluate(script), seen)
                empty_run = 0 if found else empty_run + 1
                if empty_run >= EMPTY_SCROLLS_END:
                    break
                stopped = any(r["id"] in known for r in found)
            return result("ok")
        finally:
            context.remove_listener("request", counter.request)
            context.remove_listener("response", counter.response)


# A thread read (0293 slice 4): the lab's rule after its 157-click 429. Only a loader's own button inside the comment
# tree is clicked (site.loader_selector), never a link. Breadth first, as INSIGHT's cap keeps many voices: while the
# top-level comments are under `top_level`, the bottom loader ("View more comments", after a scroll to the bottom);
# then the biggest "N more replies" (live 2026-11-30: biggest-first alone spent 20 clicks on deep chains, 24
# top-level of 200). Every click a paced action; at most MAX_CLICKS; the page's address never changes.
MAX_CLICKS = 20
_PICK_JS = """([selector, wantTop]) => {
  const all = [...document.querySelectorAll(selector)].filter(b => !b.dataset.insightClicked && b.isConnected);
  const n = b => { const m = (b.innerText || b.textContent || '').match(/(\\d[\\d,]*)\\s+more repl/i);
                   return m ? parseInt(m[1].replace(/,/g, ''), 10) : -1; };
  const numbered = all.filter(b => n(b) >= 0).sort((a, b) => n(b) - n(a));
  const bottom = all.filter(b => n(b) < 0);
  // under the top-level target: the bottom loader first; at it: replies only (no more top-level loaded)
  const target = wantTop ? (bottom[bottom.length - 1] || numbered[0]) : numbered[0];
  if (!target) return null;
  target.dataset.insightClicked = '1';
  target.setAttribute('data-insight-target', '1');
  return {replies: n(target), bottom: n(target) < 0};
}"""


def _same_page(a: str, b: str) -> bool:
    return a.split("#", 1)[0].rstrip("/") == b.split("#", 1)[0].rstrip("/")


async def do_thread(body: Dict[str, Any]) -> Dict[str, Any]:
    call = Call("thread")
    url = str(body.get("url") or "")
    max_clicks = max(0, min(MAX_CLICKS, int(body.get("max_clicks") or MAX_CLICKS)))
    cap = max(1, min(500, int(body.get("cap") or 200)))
    top_cap = max(1, min(cap, int(body.get("top_level") or 60)))
    empty = {"post": None, "comments": [], "clicks": 0}
    try:
        site = _site(body)
        _own_address(site, url)
        pace.check(site.name, need=max_clicks + 1, kind="thread")   # threads read what listings leave
        if not site.thread_js:
            raise guard.Refused(f"{site.name} has no thread reader")
    except guard.Refused as exc:
        pace.count("refused")
        return call.answer("refused", error=str(exc), **empty)
    except pace_mod.Limited as exc:
        return _limited(call, exc, **empty)
    busy = _busy(call, site, **empty)
    if busy:
        return busy
    async with sessions.opened(site, keep=site.name in sessions.kept_open) as context:
        if await session.session_cookie(context, site) is None:
            return _logged_out(call, **empty)
        counter = session.Counter(site)
        context.on("request", counter.request)
        context.on("response", counter.response)
        clicks = 0
        try:
            page = session.page_of(context) or await context.new_page()
            try:
                await call.act(site.name)
            except pace_mod.Limited as exc:
                return _limited(call, exc, **empty)
            response = await page.goto(url, wait_until="domcontentloaded", timeout=session.PAGE_TIMEOUT_MS)
            try:
                await page.wait_for_selector(site.comment_selector, timeout=10000)
            except Exception:  # noqa: BLE001 - a thread with no comments yet
                pass
            await page.wait_for_timeout(SETTLE_MS)
            start = page.url
            script = site.extractor(site.thread_js)

            async def result(state: str, **fields: Any) -> Dict[str, Any]:
                got = await page.evaluate(script)
                call.requests = counter.requests
                return call.answer(state, post=got.get("post"), comments=got.get("comments") or [], clicks=clicks,
                                   **fields)

            if "/login" in urllib.parse.urlsplit(page.url).path:
                return _logged_out(call, **empty)
            status = response.status if response else 0
            if counter.limited or status == 429:
                return call.answer("limited", until=pace.limit(site.name, "429"), reason="429", **empty)
            mark = challenge.marker(await page.content())
            if mark or status == 403:
                until = pace.limit(site.name, "challenge" if mark else "403")
                return call.answer("challenged", until=until, marker=mark, status=status, **empty)
            while clicks < max_clicks:
                counts = await page.evaluate(
                    "(sel) => { const cs = [...document.querySelectorAll(sel)];"
                    " return [cs.length, cs.filter(c => (c.getAttribute('depth') || '0') === '0').length]; }",
                    site.comment_selector)
                if counts[0] >= cap:
                    break
                target = await page.evaluate(_PICK_JS, [site.loader_selector, counts[1] < top_cap])
                if target is None:
                    break
                try:
                    await call.act(site.name)
                except pace_mod.Limited as exc:
                    return await result("limited", until=exc.until, reason=exc.reason)
                if target.get("bottom"):
                    await page.mouse.wheel(0, await page.evaluate(_TO_BOTTOM_JS))
                handle = await page.query_selector('[data-insight-target="1"]')
                if handle is not None:
                    await handle.evaluate("b => b.removeAttribute('data-insight-target')")
                    try:
                        await handle.click(timeout=5000)
                    except Exception:  # noqa: BLE001 - it went away (loaded by itself): the next one
                        pass
                clicks += 1
                try:
                    await page.wait_for_function(f"(n) => ({_COUNT_JS})({json.dumps(site.comment_selector)}) > n",
                                                 arg=counts[0], timeout=GROW_WAIT_MS)
                    await page.wait_for_timeout(SETTLE_MS)
                except Exception:  # noqa: BLE001 - nothing new from this one
                    pass
                if not _same_page(page.url, start):
                    return call.answer("error", error="the page left the thread", clicks=clicks,
                                       post=None, comments=[], now_at=page.url[:200])
                if counter.limited:
                    return await result("limited", until=pace.limit(site.name, "429"), reason="429")
            return await result("ok")
        finally:
            context.remove_listener("request", counter.request)
            context.remove_listener("response", counter.response)


SUBSCRIPTION_PAGES = 4    # pages of a subscriptions list read, at most (each an action)


async def do_subscriptions(body: Dict[str, Any]) -> Dict[str, Any]:
    """The account's subscribed communities, read from the site's own page (never JSON), page by page."""
    call = Call("listing")
    empty = {"names": [], "pages": 0}
    try:
        site = _site(body)
        if not site.subscriptions:
            raise guard.Refused(f"{site.name} has no subscriptions page")
        _own_address(site, site.subscriptions)
        pace.check(site.name, need=SUBSCRIPTION_PAGES, kind="listing")
    except guard.Refused as exc:
        return call.answer("refused", error=str(exc), **empty)
    except pace_mod.Limited as exc:
        return _limited(call, exc, **empty)
    busy = _busy(call, site, **empty)
    if busy:
        return busy
    names: List[str] = []
    pages = 0
    async with sessions.opened(site, keep=site.name in sessions.kept_open) as context:
        if await session.session_cookie(context, site) is None:
            return _logged_out(call, **empty)
        counter = session.Counter(site)
        context.on("request", counter.request)
        context.on("response", counter.response)
        try:
            page = session.page_of(context) or await context.new_page()
            address: Optional[str] = site.subscriptions
            script = site.extractor(site.subscriptions_js)
            while address and pages < SUBSCRIPTION_PAGES:
                try:
                    _own_address(site, address)
                    await call.act(site.name)
                except (guard.Refused, pace_mod.Limited):
                    break
                response = await page.goto(address, wait_until="domcontentloaded", timeout=session.PAGE_TIMEOUT_MS)
                pages += 1
                await page.wait_for_timeout(SETTLE_MS)
                if counter.limited or (response is not None and response.status == 429):
                    call.requests = counter.requests
                    return call.answer("limited", until=pace.limit(site.name, "429"), reason="429", names=names,
                                       pages=pages)
                if "/login" in urllib.parse.urlsplit(page.url).path:
                    return _logged_out(call, **empty)
                got = await page.evaluate(script)
                names.extend(n for n in got.get("names") or [] if n not in names)
                address = got.get("next")
            call.requests = counter.requests
            return call.answer("ok", names=names, pages=pages)
        finally:
            context.remove_listener("request", counter.request)
            context.remove_listener("response", counter.response)


async def do_login_open(body: Dict[str, Any]) -> Dict[str, Any]:
    """Open an address the owner pasted (a magic login link) in the session's window."""
    call, address = Call(), str(body.get("address") or "")
    try:
        site = _site(body)
        _own_address(site, address)
        pace.check(site.name)
    except guard.Refused as exc:
        return call.answer("refused", error=str(exc), logged_in=False)
    except pace_mod.Limited as exc:
        return _limited(call, exc, logged_in=None)
    async with sessions.opened(site, keep=site.name in sessions.kept_open) as context:
        page = session.page_of(context) or await context.new_page()
        await call.act(site.name)
        response = await page.goto(address, wait_until="domcontentloaded", timeout=session.PAGE_TIMEOUT_MS)
        call.requests += 1
        await page.wait_for_timeout(4000)
        cookie = await session.session_cookie(context, site)
        parts = urllib.parse.urlsplit(page.url)
        return call.answer("ok", logged_in=cookie is not None, status=response.status if response else None,
                           now_at=f"{parts.netloc}{parts.path}"[:120], path=parts.path[:120] or "/",
                           title=(await page.title())[:120],
                           cookie_days_left=_days_left(cookie))


async def do_login_start(body: Dict[str, Any]) -> Dict[str, Any]:
    call = Call()
    try:
        site = _site(body)
        pace.check(site.name)
    except guard.Refused as exc:
        return call.answer("refused", error=str(exc))
    except pace_mod.Limited as exc:
        return _limited(call, exc)
    async with sessions.opened(site, keep=True) as context:
        page = session.page_of(context) or await context.new_page()
        await call.act(site.name)
        await page.goto(site.login, wait_until="domcontentloaded", timeout=session.PAGE_TIMEOUT_MS)
    if not any(p.poll() is None for p in _vnc):
        _vnc.append(subprocess.Popen(["x11vnc", "-display", session.DISPLAY, "-localhost", "-forever", "-shared",
                                      "-nopw", "-quiet"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        _vnc.append(subprocess.Popen(["websockify", "--web", "/usr/share/novnc", "6080", "localhost:5900"],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
    global _login_closer
    if _login_closer is not None:
        _login_closer.cancel()
    _login_closer = asyncio.get_running_loop().call_later(
        LOGIN_WINDOW_S, lambda: asyncio.ensure_future(do_login_end({"site": site.name})))
    return call.answer("ok", vnc="/vnc.html", vnc_port=6080, open_for_s=LOGIN_WINDOW_S)


async def do_logout(body: Dict[str, Any]) -> Dict[str, Any]:
    """Log the site's session out: its profile's cookies cleared (the login goes with them), the window closed."""
    call = Call()
    try:
        site = _site(body)
    except guard.Refused as exc:
        return call.answer("refused", error=str(exc))
    _stop_vnc()
    async with sessions.opened(site) as context:
        await context.clear_cookies()
    return call.answer("ok", logged_in=False)


def _stop_vnc() -> None:
    while _vnc:
        proc = _vnc.pop()
        proc.terminate()


async def do_login_end(body: Dict[str, Any]) -> Dict[str, Any]:
    call = Call()
    try:
        site = _site(body)
    except guard.Refused as exc:
        return call.answer("refused", error=str(exc))
    _stop_vnc()
    await sessions.close(site)
    return call.answer("ok")


# --------------------------------------------------------------------------- the server

async def do_health(_: Dict[str, Any]) -> Dict[str, Any]:
    return {"ok": True, "today": pace.today()}


async def do_pace(body: Dict[str, Any]) -> Dict[str, Any]:
    """GET: the pace in force; POST {gap_min, gap_max, budget}: INSIGHT's settings, bounded (pace.configure)."""
    if body:
        return {"state": "ok", **pace.configure(body.get("gap_min"), body.get("gap_max"), body.get("budget"))}
    return {"state": "ok", **pace.settings()}


async def do_stats(_: Dict[str, Any]) -> Dict[str, Any]:
    return {"today": pace.today(), "pace": pace.settings(), "login_open": any(p.poll() is None for p in _vnc),
            "sites": {name: pace.state(name) for name in sorted(pace.sites)},
            "recent_actions": {name: times[-20:] for name, times in pace.recent.items()}}


ROUTES: Dict[tuple, Callable[[Dict[str, Any]], Awaitable[Dict[str, Any]]]] = {
    ("GET", "/health"): do_health, ("GET", "/stats"): do_stats, ("POST", "/render"): do_render,
    ("POST", "/session/status"): do_status, ("POST", "/session/listing"): do_listing,
    ("POST", "/session/login_open"): do_login_open, ("POST", "/session/login_start"): do_login_start,
    ("POST", "/session/login_end"): do_login_end, ("POST", "/session/logout"): do_logout,
    ("POST", "/session/thread"): do_thread, ("POST", "/session/subscriptions"): do_subscriptions,
    ("GET", "/pace"): do_pace, ("POST", "/pace"): do_pace,
}


async def _handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    status, answer = 200, {}
    try:
        line = (await reader.readline()).decode("latin-1").split()
        headers: Dict[str, str] = {}
        while True:
            raw = await reader.readline()
            if raw in (b"\r\n", b"\n", b""):
                break
            name, _, value = raw.decode("latin-1").partition(":")
            headers[name.strip().lower()] = value.strip()
        length = min(int(headers.get("content-length") or 0), MAX_BODY)
        data = json.loads(await reader.readexactly(length)) if length else {}
        route = ROUTES.get((line[0], line[1].split("?", 1)[0])) if len(line) >= 2 else None
        if route is None:
            status, answer = 404, {"state": "error", "error": "no such call"}
        else:
            answer = await route(data if isinstance(data, dict) else {})
    except Exception as exc:  # noqa: BLE001 - one bad call never stops the service
        logger.exception("call failed: %s", " ".join(line[:2]) if 'line' in locals() else "?")
        status, answer = 500, {"state": "error", "error": f"{type(exc).__name__}: {str(exc)[:300]}".rstrip(": ")}
    payload = json.dumps(answer).encode("utf-8")
    writer.write(f"HTTP/1.1 {status} OK\r\nContent-Type: application/json\r\nContent-Length: {len(payload)}\r\n"
                 f"Connection: close\r\n\r\n".encode("latin-1") + payload)
    try:
        await writer.drain()
    finally:
        writer.close()


async def main() -> None:
    logging.basicConfig(level=os.getenv("BROWSER_LOG_LEVEL", "WARNING"))
    gone = session.clear_locks()
    if gone:
        logger.warning("cleared stale locks: %s", gone)
    server = await asyncio.start_server(_handle, "0.0.0.0", PORT, limit=MAX_BODY)
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
