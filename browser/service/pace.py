"""The reader's pace, per site: the one place the browser service decides whether it may act now (0293).

An action is what a reader does: open a page, scroll, click. Each site's actions are spaced GAP_MIN_S..GAP_MAX_S
apart (jittered), at most WINDOW_ACTIONS in any WINDOW_S (Reddit answered 429 twice on 2026-12-01 after ~50 actions
in 4-5 minutes) and at most DAILY_ACTIONS a UTC day. A call needing more actions than the window has left is
"window"-limited until it fits: never a pause, nothing limited us. The first 429, 403 or challenge pauses the site
PAUSE_S (an hour), doubling on each repeat while the last pause is under a day old. The state is kept in one JSON file on the state
volume, so a restart neither bursts nor forgets a pause. Every answer the service gives reads its counts here.

The day is spread over its hours (0303): a reading call (`kind` "listing" or "thread") starts only inside its hour's
allowance: DAILY_ACTIONS/24 an hour, plus what earlier hours of the same UTC day left unused, at most CARRY_HOURS
hours' worth (`_roll`). A listing starts while the hour has an action left; what its round spends over is taken from
the next hours (a debt), so listings come first. A thread read starts only when its whole round fits and still leaves
the listings their share of the hour (1 - THREAD_SHARE of its allowance): threads read what listings leave and never
borrow. A call that does not fit is "hour"-limited until the next hour: never a pause, like "window". Calls with no
kind (a public page's render, the owner's login) and the actions inside a started call are not gated by the hour.
"""
from __future__ import annotations

import asyncio
import json
import math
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
HOUR_S = 3600.0
SPREAD = os.getenv("BROWSER_SPREAD", "1") != "0"                 # "0": the day's budget in one lump (Docker tests)
CARRY_HOURS = float(os.getenv("BROWSER_CARRY_HOURS", "2"))       # unused hours' allowance carried, at most this much
THREAD_SHARE = float(os.getenv("BROWSER_THREAD_SHARE", "0.4"))   # of an hour's allowance, what threads may take
KINDS = ("listing", "thread")                                    # the reading calls the hour gates
COUNTERS = ("actions", "requests", "renders", "limited", "challenges", "logouts", "refused")
# What INSIGHT's settings may set (POST /pace): never faster than a reader, never a runaway budget.
MIN_GAP_S = 3.0
MAX_GAP_S = 120.0
MAX_BUDGET = 2000


class Limited(Exception):
    """The site may not be acted on until `until` (epoch seconds): paused after a limit, its day's budget spent, or
    (never a pause) the window or the hour's share full."""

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
    hour: int = -1              # the epoch hour the next two are for (0303)
    hour_actions: int = 0       # every action on the site in that hour
    carry: int = 0              # earlier hours' unused allowance (at most CARRY_HOURS' worth), or a debt (negative)


def _day(at: float) -> str:
    return datetime.fromtimestamp(at, timezone.utc).strftime("%Y-%m-%d")


def _next_hour(at: float) -> float:
    return (int(at // HOUR_S) + 1) * HOUR_S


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
        self._roll(state, int(self.clock() // HOUR_S))
        return state

    # ------------------------------------------------------------------ the day spread over its hours (0303)

    def allowance(self, hour: int) -> int:
        """Epoch hour `hour`'s share of the day's budget: budget/24, the remainder spread so a day's 24 sum to it."""
        h = hour % 24
        return self.budget * (h + 1) // 24 - self.budget * h // 24

    def _carry_cap(self) -> int:
        return int(round(CARRY_HOURS * self.budget / 24))

    def _roll(self, state: _Site, now_hour: int) -> None:
        """A new hour: what the last one left (its allowance and carry less its actions) is carried, at most
        CARRY_HOURS' worth, and so is each hour no call came in. A UTC day starts with no unused carry; a debt stays."""
        if state.hour == now_hour:
            return
        if state.hour < 0 or now_hour < state.hour:   # the first call (or a clock set back): a fresh hour
            state.hour, state.hour_actions, state.carry = now_hour, 0, 0
            return
        left = state.carry + self.allowance(state.hour) - state.hour_actions
        hour = max(state.hour, now_hour - 48)   # after a long sleep two days of empty hours say all there is to say
        while hour < now_hour:
            left = min(left, self._carry_cap())
            hour += 1
            if hour % 24 == 0:
                left = min(left, 0)
            if hour < now_hour:
                left += self.allowance(hour)
        state.hour, state.hour_actions, state.carry = now_hour, 0, left

    def _hour_left(self, state: _Site) -> int:
        """The actions the hour still allows: its allowance plus the carry less what it spent, within the day's."""
        return min(state.carry + self.allowance(state.hour) - state.hour_actions, self.budget - state.actions)

    def _listing_share(self, state: _Site) -> int:
        """What a thread read must leave the listings this hour: 1 - THREAD_SHARE of the hour's allowance."""
        return math.ceil((1 - THREAD_SHARE) * self.allowance(state.hour) - 1e-9)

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

    def check(self, site: str, need: int = 1, kind: Optional[str] = None) -> None:
        """Raises Limited when the site is paused, its day's actions are spent, a reading call (`kind` listing or
        thread) does not fit its hour's allowance, or `need` actions (a call's most) do not fit in the window."""
        now = self.clock()
        state = self._site(site)
        if state.paused_until > now:
            raise Limited(site, state.paused_until, state.reason or "paused")
        if state.actions >= self.budget:
            raise Limited(site, _next_day(now), "budget")
        if SPREAD and kind in KINDS:
            floor = 1 if kind == "listing" else max(1, int(need)) + self._listing_share(state)
            if self._hour_left(state) < floor:
                raise Limited(site, _next_hour(now), "hour")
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
            state.hour_actions += 1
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
                "reason": state.reason if state.paused_until > now else None,
                "hour": ({"allowance": self.allowance(state.hour), "actions": state.hour_actions,
                          "carry": state.carry, "left": max(0, self._hour_left(state)),
                          "next_at": _next_hour(now)} if SPREAD else None)}
