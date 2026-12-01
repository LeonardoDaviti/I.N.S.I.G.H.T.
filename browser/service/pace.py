"""The reader's pace, per site: the one place the browser service decides whether it may act now (0293).

An action is what a reader does: open a page, scroll, click. Each site's actions are spaced GAP_MIN_S..GAP_MAX_S
apart (jittered), at most WINDOW_ACTIONS in any WINDOW_S (Reddit answered 429 twice on 2026-12-01 after ~50 actions
in 4-5 minutes) and at most DAILY_ACTIONS a UTC day. A call needing more actions than the window has left is
"window"-limited until it fits: never a pause, nothing limited us. The first 429, 403 or challenge pauses the site
PAUSE_S (an hour), doubling on each repeat while the last pause is under a day old. The state is kept in one JSON file on the state
volume, so a restart neither bursts nor forgets a pause. Every answer the service gives reads its counts here.
"""
from __future__ import annotations

import asyncio
import json
import os
import random
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable, Dict, Optional

GAP_MIN_S = float(os.getenv("BROWSER_GAP_MIN_S", "3"))
GAP_MAX_S = float(os.getenv("BROWSER_GAP_MAX_S", "5"))
DAILY_ACTIONS = int(os.getenv("BROWSER_DAILY_ACTIONS", "300"))
PAUSE_S = float(os.getenv("BROWSER_PAUSE_S", "3600"))
WINDOW_S = float(os.getenv("BROWSER_WINDOW_S", "600"))
WINDOW_ACTIONS = int(os.getenv("BROWSER_WINDOW_ACTIONS", "24"))
WINDOW_WAIT_MAX_S = 60.0       # an action inside a started call waits this long for the window, else the call stops
MAX_PAUSE_S = 7 * 86400.0
REPEAT_WINDOW_S = 86400.0      # a limit within a day of the last pause doubles it; later, it starts over
COUNTERS = ("actions", "requests", "renders", "limited", "challenges", "logouts", "refused")
# What INSIGHT's settings may set (POST /pace): never faster than a reader, never a runaway budget.
MIN_GAP_S = 3.0
MAX_GAP_S = 120.0
MAX_BUDGET = 2000


class Limited(Exception):
    """The site may not be acted on until `until` (epoch seconds): paused after a limit, or its day's budget spent."""

    def __init__(self, site: str, until: float, reason: str) -> None:
        super().__init__(f"{site} limited until {until:.0f} ({reason})")
        self.site = site
        self.until = until
        self.reason = reason


@dataclass
class _Site:
    day: str = ""
    actions: int = 0
    last_at: float = 0.0
    paused_until: float = 0.0
    pause_s: float = 0.0
    paused_at: float = 0.0
    reason: str = ""
    times: list = field(default_factory=list)   # the action times inside the window (kept: a restart never bursts)


def _day(at: float) -> str:
    return datetime.fromtimestamp(at, timezone.utc).strftime("%Y-%m-%d")


def _next_day(at: float) -> float:
    start = datetime.fromtimestamp(at, timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    return (start + timedelta(days=1)).timestamp()


class Pace:
    def __init__(self, path: Optional[str] = None, *, gap: tuple = (GAP_MIN_S, GAP_MAX_S),
                 budget: int = DAILY_ACTIONS, pause_s: float = PAUSE_S,
                 clock: Callable[[], float] = time.time,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
                 rand: Callable[[float, float], float] = random.uniform) -> None:
        self.path = path
        self.gap = gap
        self.budget = budget
        self.pause_s = pause_s
        self.clock = clock
        self.sleep = sleep
        self.rand = rand
        self.sites: Dict[str, _Site] = {}
        self.counters: Dict[str, Dict[str, int]] = {}     # day -> counter -> n
        self.recent: Dict[str, list] = {}                 # site -> the last action times (the pace test reads them)
        self.configured: Optional[Dict[str, Any]] = None  # INSIGHT's settings (POST /pace), over the environment's
        self._locks: Dict[str, asyncio.Lock] = {}
        self._load()

    # ------------------------------------------------------------------ state

    def _load(self) -> None:
        if not self.path or not os.path.exists(self.path):
            return
        try:
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return
        self.sites = {k: _Site(**{f: v for f, v in s.items() if f in _Site.__dataclass_fields__})
                      for k, s in (data.get("sites") or {}).items()}
        self.counters = data.get("counters") or {}
        settings = data.get("settings") or {}
        if settings:
            self.configure(settings.get("gap_min"), settings.get("gap_max"), settings.get("budget"), save=False)

    def _save(self) -> None:
        if not self.path:
            return
        days = sorted(self.counters)[-31:]   # a month of daily counters; the backend keeps its own
        data = {"sites": {k: vars(s) for k, s in self.sites.items()},
                "counters": {d: self.counters[d] for d in days},
                **({"settings": self.configured} if self.configured else {})}
        folder = os.path.dirname(self.path) or "."
        fd, tmp = tempfile.mkstemp(dir=folder, prefix=".pace-")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.replace(tmp, self.path)

    def _site(self, site: str) -> _Site:
        state = self.sites.setdefault(site, _Site())
        today = _day(self.clock())
        if state.day != today:
            state.day, state.actions = today, 0
        return state

    def count(self, name: str, n: int = 1) -> None:
        today = self.counters.setdefault(_day(self.clock()), {})
        today[name] = today.get(name, 0) + n
        self._save()

    def configure(self, gap_min: Any = None, gap_max: Any = None, budget: Any = None, *, save: bool = True) -> Dict[str, Any]:
        """INSIGHT's pace settings, bounded (MIN_GAP_S..MAX_GAP_S between actions, 1..MAX_BUDGET a day); kept in the
        state file, so a restart keeps them. Returns the pace in force."""
        low = min(MAX_GAP_S, max(MIN_GAP_S, float(gap_min if gap_min is not None else self.gap[0])))
        high = min(MAX_GAP_S, max(low, float(gap_max if gap_max is not None else self.gap[1])))
        self.gap = (low, high)
        self.budget = min(MAX_BUDGET, max(1, int(budget if budget is not None else self.budget)))
        self.configured = self.settings()
        if save:
            self._save()
        return self.settings()

    def settings(self) -> Dict[str, Any]:
        return {"gap_min": self.gap[0], "gap_max": self.gap[1], "budget": self.budget}

    def today(self) -> Dict[str, int]:
        return {name: self.counters.get(_day(self.clock()), {}).get(name, 0) for name in COUNTERS}

    # ------------------------------------------------------------------ decisions

    def _window_until(self, state: _Site, need: int, now: float) -> float:
        """When `need` more actions fit in the window (now, or a later epoch second)."""
        state.times = [t for t in state.times if t > now - WINDOW_S]
        need = max(1, min(int(need), WINDOW_ACTIONS))
        over = len(state.times) + need - WINDOW_ACTIONS
        return now if over <= 0 else sorted(state.times)[over - 1] + WINDOW_S

    def check(self, site: str, need: int = 1) -> None:
        """Raises Limited when the site is paused, its day's actions are spent, or `need` actions (a call's most)
        do not fit in the window."""
        now = self.clock()
        state = self._site(site)
        if state.paused_until > now:
            raise Limited(site, state.paused_until, state.reason or "paused")
        if state.actions >= self.budget:
            raise Limited(site, _next_day(now), "budget")
        until = self._window_until(state, need, now)
        if until > now:
            raise Limited(site, until, "window")

    async def act(self, site: str) -> None:
        """One reader action on the site: waits its gap since the last one, then counts it. Raises Limited."""
        lock = self._locks.setdefault(site, asyncio.Lock())
        async with lock:
            now = self.clock()
            state = self._site(site)
            until = self._window_until(state, 1, now)
            if now < until <= now + WINDOW_WAIT_MAX_S:
                await self.sleep(until - now)   # the reader rests a moment; a longer rest stops the call (check)
            self.check(site)
            state = self._site(site)
            wait = state.last_at + self.rand(*self.gap) - self.clock()
            if wait > 0:
                await self.sleep(wait)
            self.check(site)
            state = self._site(site)
            state.actions += 1
            state.last_at = self.clock()
            state.times.append(state.last_at)
            self.recent.setdefault(site, []).append(state.last_at)
            del self.recent[site][:-50]
            self.count("actions")

    def limit(self, site: str, reason: str) -> float:
        """The site limited us (a 429, a 403, a challenge): pause it. Returns until when."""
        now = self.clock()
        state = self._site(site)
        repeat = state.paused_at and now - state.paused_at < REPEAT_WINDOW_S + state.pause_s
        state.pause_s = min(MAX_PAUSE_S, 2 * state.pause_s) if repeat and state.pause_s else self.pause_s
        state.paused_at = now
        state.paused_until = now + state.pause_s
        state.reason = reason
        self.count("limited" if reason == "429" else "challenges")
        return state.paused_until

    def state(self, site: str) -> Dict[str, Any]:
        state = self._site(site)
        now = self.clock()
        return {"site": site, "actions_today": state.actions, "budget": self.budget,
                "paused_until": state.paused_until if state.paused_until > now else None,
                "reason": state.reason if state.paused_until > now else None}
