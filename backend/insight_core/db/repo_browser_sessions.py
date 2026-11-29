"""The browser service's sessions as INSIGHT knows them (0293): browser_sessions, one row a site.

Written by the session kinds' rounds (kinds/reddit.py) and the settings page's actions (services/browser_sessions):
logged in or not and as whom, when checked, the login cookie's days left, the last error, the pause the service set,
and while a login is open its window's proxy token. Read by the next round first (a paused or logged-out site does
nothing) and by the settings page ("Reddit: logged in as ..." / "log in again").
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import List, Optional, Tuple

from insight_core.db import database as db

SUBSCRIPTIONS_KEY = "browser_subscriptions:"
COLUMNS = ("logged_in", "account", "checked_at", "cookie_days_left", "last_error", "paused_until", "pause_reason",
           "login_token", "login_until")


@dataclass(frozen=True)
class SessionState:
    site: str
    logged_in: bool = False
    account: Optional[str] = None
    checked_at: Optional[datetime] = None
    cookie_days_left: Optional[float] = None
    last_error: Optional[str] = None
    paused_until: Optional[datetime] = None
    pause_reason: Optional[str] = None
    login_token: Optional[str] = None     # the login window's proxy token, only while a login is open (slice 3)
    login_until: Optional[datetime] = None


class BrowserSessionsRepository:
    def __init__(self, db_url: str) -> None:
        self.db_url = db_url

    def get(self, site: str) -> Optional[SessionState]:
        with db.connection(self.db_url) as conn, conn.cursor() as cur:
            cur.execute(f"SELECT site, {', '.join(COLUMNS)} FROM browser_sessions WHERE site = %s", (site,))
            row = cur.fetchone()
        return SessionState(*row) if row else None

    def record(self, site: str, **fields) -> SessionState:
        """Set the given columns of the site's row (made when missing); the others stay."""
        unknown = set(fields) - set(COLUMNS)
        if unknown:
            raise ValueError(f"not a session column: {sorted(unknown)}")
        names = list(fields)
        with db.transaction(self.db_url) as cur:
            cur.execute(
                f"""INSERT INTO browser_sessions (site{''.join(', ' + n for n in names)})
                    VALUES (%(site)s{''.join(f', %({n})s' for n in names)})
                    ON CONFLICT (site) DO UPDATE SET
                        {''.join(f'{n} = EXCLUDED.{n}, ' for n in names)}updated_at = now()""",
                {"site": site, **fields})
        found = self.get(site)
        assert found is not None
        return found

    def by_login_token(self, token: str) -> Optional[SessionState]:
        """The session whose login window is open with this token (and not past its time), else None."""
        if not token:
            return None
        with db.connection(self.db_url) as conn, conn.cursor() as cur:
            cur.execute(f"""SELECT site, {', '.join(COLUMNS)} FROM browser_sessions
                             WHERE login_token = %s AND login_until > now()""", (token,))
            row = cur.fetchone()
        return SessionState(*row) if row else None

    def all(self) -> List[SessionState]:
        with db.connection(self.db_url) as conn, conn.cursor() as cur:
            cur.execute(f"SELECT site, {', '.join(COLUMNS)} FROM browser_sessions ORDER BY site")
            return [SessionState(*row) for row in cur.fetchall()]

    # the account's subscriptions (0293 slice 5), read once a day by the home feed's round: system_settings
    def subscriptions(self, site: str) -> Optional[Tuple[List[str], datetime]]:
        """(the names, when read), or None before the first read."""
        from insight_core.db.repo_operations import SystemSettingsRepository
        with db.connection(self.db_url) as conn, conn.cursor() as cur:
            found = SystemSettingsRepository.get(cur, SUBSCRIPTIONS_KEY + site)
        if not found or not isinstance(found[0], dict):
            return None
        return list(found[0].get("names") or []), datetime.fromisoformat(found[0]["at"])

    def keep_subscriptions(self, site: str, names: List[str], at: datetime) -> None:
        from insight_core.db.repo_operations import SystemSettingsRepository
        with db.transaction(self.db_url) as cur:
            SystemSettingsRepository.upsert(cur, SUBSCRIPTIONS_KEY + site, {"names": list(names), "at": at.isoformat()})
