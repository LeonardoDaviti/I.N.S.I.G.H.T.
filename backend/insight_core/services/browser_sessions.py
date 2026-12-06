"""The settings page's browser sessions (0293 slice 3): each session site's state, logging in and out, and the pace.

- `view`: {sites [{site, label, logged_in, account, checked_at, cookie_days_left, last_error, paused_until,
  pause_reason, login {open, until, vnc}, hour}], pace {gap_min, gap_max, budget}, today {counters}}; the service's
  pace, counters and each site's hour (0303: {allowance, actions, carry, left, next_at}) when it answers
  (`service_error` when not).
- `login_start`: the service opens the site's login page in its window and its noVNC; INSIGHT keeps one random token
  for the window (browser_sessions.login_token, LOGIN_WINDOW long) that its proxy answers to: the window is reachable
  only through the API (no published port), only while logging in, only with the token.
- `login_open`: an address the owner pastes (a magic link) opened in that window; `check`: the session asked now;
  `login_end` closes the window (the token goes); `logout` clears the site's cookies in its profile.
- `set_pace`: the daily budget and the gap between actions, bounded here as the service bounds them (gap >= 3 s,
  budget <= MAX_BUDGET), kept in system_settings (PACE_KEY) and sent to the service, which keeps them across restarts.

The password never passes INSIGHT: the owner types it into the site's own page in the window, or pastes a link.
"""
from __future__ import annotations

import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, Mapping, Optional

from insight_core.db import database as db
from insight_core.db.repo_browser_sessions import BrowserSessionsRepository, SessionState
from insight_core.db.repo_operations import SystemSettingsRepository
from insight_core.ingestion import browser as browser_mod

SITES = {"reddit": "Reddit"}
PACE_KEY = "browser_pace"
LOGIN_WINDOW = timedelta(minutes=15)      # the service closes its window after BROWSER_LOGIN_WINDOW_S (900) too
MIN_GAP_S, MAX_GAP_S, MAX_BUDGET = 3.0, 120.0, 2000
VNC_ROUTE = "/api/browser/vnc"


class NotConfigured(LookupError):
    """No browser service (INSIGHT_BROWSER_URL unset): the API answers 404."""


def bounded_pace(settings: Mapping[str, Any]) -> Dict[str, Any]:
    """{gap_min, gap_max, budget} within the bounds (the service's own: browser/service/pace.py)."""
    def number(key: str, default: float) -> float:
        try:
            return float(settings.get(key, default))
        except (TypeError, ValueError):
            raise ValueError(f"{key} must be a number") from None
    low = min(MAX_GAP_S, max(MIN_GAP_S, number("gap_min", MIN_GAP_S)))
    high = min(MAX_GAP_S, max(low, number("gap_max", max(low, 5.0))))
    budget = int(min(MAX_BUDGET, max(1, number("budget", 300))))
    return {"gap_min": low, "gap_max": high, "budget": budget}


def _iso(value: Optional[datetime]) -> Optional[str]:
    return value.isoformat() if value else None


class BrowserSessions:
    def __init__(self, db_url: str, *, browser: Any = browser_mod.CONFIGURED,
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> None:
        self.db_url = db_url
        self._browser = browser
        self.repo = BrowserSessionsRepository(db_url)
        self.now = now

    @property
    def browser(self) -> Any:
        found = browser_mod.resolve(self._browser)
        if found is None:
            raise NotConfigured("The browser service is not configured (INSIGHT_BROWSER_URL).")
        return found

    def _site(self, site: str) -> str:
        if site not in SITES:
            raise NotConfigured(f"No session site {site!r}.")
        return site

    # ------------------------------------------------------------------ the page

    def _row(self, site: str, state: Optional[SessionState]) -> Dict[str, Any]:
        state = state or SessionState(site)
        now = self.now()
        open_ = bool(state.login_token and state.login_until and state.login_until > now)
        return {"site": site, "label": SITES[site], "logged_in": state.logged_in, "account": state.account,
                "checked_at": _iso(state.checked_at), "cookie_days_left": state.cookie_days_left,
                "last_error": state.last_error,
                "paused_until": _iso(state.paused_until) if state.paused_until and state.paused_until > now else None,
                "pause_reason": state.pause_reason if state.paused_until and state.paused_until > now else None,
                "login": {"open": open_, "until": _iso(state.login_until) if open_ else None,
                          "vnc": self.vnc_page(state.login_token) if open_ else None}}

    @staticmethod
    def vnc_page(token: Optional[str]) -> Optional[str]:
        """The login window's page through the API's proxy (noVNC's own page, connecting back through it)."""
        if not token:
            return None
        base = f"{VNC_ROUTE}/{token}"
        return f"{base}/vnc.html?autoconnect=1&resize=scale&reconnect=1&path={base.lstrip('/')}/websockify"

    async def view(self) -> Dict[str, Any]:
        browser = self.browser
        kept = {s.site: s for s in self.repo.all()}
        out: Dict[str, Any] = {"sites": [self._row(site, kept.get(site)) for site in SITES], "pace": self.saved_pace(),
                               "today": None, "service_error": None, "feed": self.feed_source()}
        try:
            out["pace"] = {k: v for k, v in (await browser.pace()).items() if k != "state"}
            stats = await browser.stats()
            out["today"] = stats.get("today")
            for row in out["sites"]:   # the hour's share (0303): {allowance, actions, carry, left, next_at}
                row["hour"] = ((stats.get("sites") or {}).get(row["site"]) or {}).get("hour")
        except Exception as exc:  # noqa: BLE001 - the page shows what INSIGHT keeps
            out["service_error"] = f"The browser service did not answer: {type(exc).__name__}"
        return out

    async def _state(self, site: str) -> Dict[str, Any]:
        return self._row(site, self.repo.get(site))

    # ------------------------------------------------------------------ the session

    async def check(self, site: str) -> Dict[str, Any]:
        """Ask the service now whether the session is logged in, and keep what it says."""
        site = self._site(site)
        answer = await self.browser.session_status(site)
        now = self.now()
        before = self.repo.get(site)
        if answer.get("state") == "limited" and answer.get("reason") in ("window", "hour"):
            pass   # the pace's own rest (0303): no pause to keep, the session is as it was
        elif answer.get("state") == "limited":
            self.repo.record(site, paused_until=datetime.fromtimestamp(float(answer.get("until") or 0), timezone.utc),
                             pause_reason=str(answer.get("reason") or "limited"))
        elif answer.get("state") in ("ok", "logged_out"):
            self.repo.record(site, logged_in=bool(answer.get("logged_in")), account=answer.get("as"), checked_at=now,
                             cookie_days_left=answer.get("cookie_days_left"),
                             last_error=None if answer.get("logged_in") else "logged out")
            if answer.get("logged_in") and (before is None or not before.logged_in):
                self.fresh_start(site)
        else:
            self.repo.record(site, last_error=f"check: {answer.get('state')} {answer.get('error') or ''}".strip())
        return await self._state(site)

    async def login_start(self, site: str) -> Dict[str, Any]:
        site = self._site(site)
        answer = await self.browser.login_start(site)
        if answer.get("state") != "ok":
            raise ValueError(f"The browser could not open the login: {answer.get('reason') or answer.get('state')}")
        self.repo.record(site, login_token=secrets.token_urlsafe(24), login_until=self.now() + LOGIN_WINDOW)
        return await self._state(site)

    async def login_open(self, site: str, address: Any) -> Dict[str, Any]:
        """Open a pasted address (a magic link) in the login window; then the session is checked."""
        site = self._site(site)
        if not isinstance(address, str) or not address.strip().startswith(("https://", "http://")):
            raise ValueError("Paste the whole address, starting with https://")
        answer = await self.browser.login_open(site, address.strip())
        if answer.get("state") == "refused":
            raise ValueError("That address is not the site's own: only its login links are opened.")
        if answer.get("state") != "ok":
            raise ValueError(f"The browser could not open it: {answer.get('reason') or answer.get('state')}")
        row = await self.check(site)
        # what the site showed after the link: its page's title and address path (an expired link, a button to press)
        return {**row, "opened": {"title": answer.get("title"), "path": answer.get("path") or answer.get("now_at"),
                                  "logged_in": bool(answer.get("logged_in"))}}

    async def login_end(self, site: str) -> Dict[str, Any]:
        site = self._site(site)
        self.repo.record(site, login_token=None, login_until=None)
        await self.browser.login_end(site)
        return await self.check(site)

    async def logout(self, site: str) -> Dict[str, Any]:
        site = self._site(site)
        self.repo.record(site, login_token=None, login_until=None)
        await self.browser.logout(site)
        self.repo.record(site, logged_in=False, account=None, cookie_days_left=None, checked_at=self.now(),
                         last_error="logged out from INSIGHT")
        return await self._state(site)

    def fresh_start(self, site: str) -> int:
        """The session just logged in: its sources' failures and backoff go (fetch_state.clear_failures, the one place
        for it), so a source that failed before the session (Reddit's refused API: 11 failures, a 4-day backoff) is
        read at the next tick. Only the enabled sources whose kind reads through this session. Returns how many."""
        from insight_core.db.repo_fetch_state import FetchStateRepository
        from insight_core.db.repo_sources import SourcesRepository
        with db.transaction(self.db_url) as cur:
            ids = SourcesRepository.session_sources_in(cur, site)
            for source_id in ids:
                FetchStateRepository().clear_failures(cur, source_id)
        return len(ids)

    def window(self, token: str) -> Optional[str]:
        """The site whose login window this token opens, else None (the proxy answers 404)."""
        found = self.repo.by_login_token(token)
        return found.site if found else None

    # ------------------------------------------------------------------ the home feed (slice 5)

    def feed_source(self) -> Optional[Dict[str, Any]]:
        """The account's home-feed source {id, enabled}, else None."""
        from insight_core.ingestion.kinds.reddit import FEED_SETTING
        with db.connection(self.db_url) as conn, conn.cursor() as cur:
            cur.execute("SELECT id::text, enabled FROM sources WHERE platform = 'reddit' AND settings ->> %s = 'home' "
                        "ORDER BY created_at LIMIT 1", (FEED_SETTING,))
            row = cur.fetchone()
        return {"id": row[0], "enabled": row[1]} if row else None

    async def feed(self, site: str, on: Any) -> Dict[str, Any]:
        """Read the account's home feed (on: its one source, "Your Reddit feed", made once, read every
        FEED_INTERVAL_HOURS) or stop (off: the source switched off, its posts kept)."""
        from insight_core.db.repo_sources import SourcesRepository
        from insight_core.ingestion.kinds.reddit import FEED_INTERVAL_HOURS, FEED_NAME, FEED_SETTING, HOME_FEED
        self._site(site)
        self.browser   # noqa: B018 - NotConfigured when there is none
        found = self.feed_source()
        repo = SourcesRepository(self.db_url)
        with db.transaction(self.db_url) as cur:
            if found is None and on:
                source_id = repo.insert_source(cur, "reddit", HOME_FEED, in_main_digest=True)
                repo.merge_source_settings(cur, source_id, {FEED_SETTING: "home", "display_name": FEED_NAME})
                cur.execute("UPDATE sources SET fetch_interval_hours_override = %s WHERE id = %s::uuid",
                            (FEED_INTERVAL_HOURS, source_id))
            elif found is not None:
                repo.update_enabled(cur, found["id"], bool(on))
        return {"feed": self.feed_source()}

    # ------------------------------------------------------------------ the pace

    def saved_pace(self) -> Dict[str, Any]:
        with db.connection(self.db_url) as conn, conn.cursor() as cur:
            found = SystemSettingsRepository.get(cur, PACE_KEY)
        return bounded_pace(found[0] if found and isinstance(found[0], dict) else {})

    async def set_pace(self, settings: Mapping[str, Any]) -> Dict[str, Any]:
        pace = bounded_pace(settings)
        with db.transaction(self.db_url) as cur:
            SystemSettingsRepository.upsert(cur, PACE_KEY, pace)
        answer = await self.browser.pace(pace)
        return {k: v for k, v in answer.items() if k != "state"}
