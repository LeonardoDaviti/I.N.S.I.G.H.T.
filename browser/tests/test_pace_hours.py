"""The day spread over its hours (0303): a reading call starts only inside its hour's allowance (budget/24 plus what
earlier hours of the same UTC day left, at most CARRY_HOURS' worth). Listings first: a listing starts while the hour
has an action left (its overrun is the next hours' debt); a thread only when its whole round fits and still leaves
the listings their share. A call that does not fit is "hour"-limited until the next hour, never a pause. The day's
total never rises. No Docker, no network:  python3 -m unittest browser.tests.test_pace_hours -v
"""
from __future__ import annotations

import asyncio
import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path

SERVICE = Path(__file__).resolve().parents[2] / "browser" / "service" / "pace.py"
_spec = importlib.util.spec_from_file_location("pace_hours", SERVICE)
pace = importlib.util.module_from_spec(_spec)
sys.modules["pace_hours"] = pace   # dataclasses look their module up
_spec.loader.exec_module(pace)

T0 = 1_796_083_200.0   # 2026-12-01 00:00 UTC
H = 3600.0


class Clock:
    def __init__(self, at: float) -> None:
        self.now = at

    def __call__(self) -> float:
        return self.now

    async def sleep(self, s: float) -> None:
        self.now += s


def _pace(at=T0 + 12 * H, budget=300, path=None):
    clock = Clock(at)
    return pace.Pace(path, gap=(3.0, 3.0), budget=budget, clock=clock, sleep=clock.sleep, rand=lambda a, b: a), clock


async def _acts(p, n, site="reddit"):
    for _ in range(n):
        await p.act(site)


def _reason(p, **kw):
    try:
        p.check("reddit", **kw)
    except pace.Limited as exc:
        return exc.reason, exc.until
    return None, None


class Allowance(unittest.TestCase):
    def test_the_hours_sum_to_the_day(self):
        p, _ = _pace()
        for budget in (300, 450, 7, 1, 2000):
            p.budget = budget
            self.assertEqual(sum(p.allowance(h) for h in range(24)), budget)
        p.budget = 300
        self.assertEqual({p.allowance(h) for h in range(24)}, {12, 13})

    def test_a_listing_stops_at_the_hours_allowance_until_the_next_hour_never_a_pause(self):
        p, clock = _pace()                        # 12:00, a fresh hour: 12 or 13 actions, no carry
        allowed = p.allowance(int(clock.now // H))
        asyncio.run(_acts(p, allowed))
        reason, until = _reason(p, need=9, kind="listing")
        self.assertEqual((reason, until), ("hour", T0 + 13 * H))
        self.assertIsNone(p.state("reddit")["paused_until"])
        self.assertEqual(p.today()["limited"], 0)
        p.check("reddit")                         # no kind (a render, a login): the hour does not gate it
        clock.now = T0 + 13 * H
        p.check("reddit", need=9, kind="listing")

    def test_a_listing_starts_with_one_action_left_and_its_overrun_is_the_next_hours_debt(self):
        p, clock = _pace()
        allowed = p.allowance(12)
        asyncio.run(_acts(p, allowed - 1))
        p.check("reddit", need=9, kind="listing")   # one left: the listing starts
        asyncio.run(_acts(p, 9))                    # and spends 8 more than the hour had
        clock.now = T0 + 13 * H
        hour = p.state("reddit")["hour"]
        self.assertEqual((hour["carry"], hour["left"]), (-8, p.allowance(13) - 8))

    def test_a_thread_reads_only_what_the_listings_leave(self):
        p, clock = _pace()                          # a fresh hour: 12 left, under a thread's 21 + 8
        self.assertEqual(_reason(p, need=21, kind="thread")[0], "hour")
        p.check("reddit", need=9, kind="listing")   # the same hour still lets a listing start
        clock.now = T0 + 15 * H                     # three quiet hours: 2 hours' worth carried (25) + 13 = 38
        hour = p.state("reddit")["hour"]
        self.assertEqual((hour["carry"], hour["left"]), (25, 25 + p.allowance(15)))
        p.check("reddit", need=21, kind="thread")   # 38 >= 21 + 8
        asyncio.run(_acts(p, 10))                   # listings spent 10: 28 left, under 29
        self.assertEqual(_reason(p, need=21, kind="thread")[0], "hour")
        p.check("reddit", need=9, kind="listing")
        p.check("reddit", need=5, kind="thread")    # a small read still fits: 5 + 8 <= 28

    def test_unused_hours_carry_two_hours_at_most_and_never_into_the_next_day(self):
        p, clock = _pace(at=T0 + 20 * H)
        p.check("reddit")
        clock.now = T0 + 23 * H
        self.assertEqual(p.state("reddit")["hour"]["carry"], 25)
        clock.now = T0 + 24 * H + 60                # midnight: the unused carry is gone
        self.assertEqual(p.state("reddit")["hour"]["carry"], 0)
        clock.now = T0 + 25 * H
        self.assertEqual(p.state("reddit")["hour"]["carry"], p.allowance(0))

    def test_a_debt_survives_midnight(self):
        p, clock = _pace(at=T0 + 23 * H)
        asyncio.run(_acts(p, p.allowance(23) + 6))
        clock.now = T0 + 24 * H
        self.assertEqual(p.state("reddit")["hour"]["carry"], -6)

    def test_the_day_never_reads_more_than_its_budget(self):
        """A reader asking all day long (listings, threads, ever more): the day ends at the budget, spread so no
        hour reads more than its allowance and two hours' carry plus one round's overrun."""
        p, clock = _pace(at=T0)
        per_hour = {}

        async def reader():
            while clock.now < T0 + 24 * H:
                for kind, need, spend in (("thread", 21, 6), ("listing", 9, 3)):
                    try:
                        p.check("reddit", need=need, kind=kind)
                    except pace.Limited as exc:
                        if exc.reason == "budget":
                            return
                        continue
                    for _ in range(spend):
                        try:
                            await p.act("reddit")
                        except pace.Limited:
                            return
                        per_hour[int((clock.now - T0) // H)] = per_hour.get(int((clock.now - T0) // H), 0) + 1
                clock.now += 300
        asyncio.run(reader())
        self.assertLessEqual(sum(per_hour.values()), 300)
        self.assertGreaterEqual(len(per_hour), 22)              # read through the day, not by 07:00
        self.assertLessEqual(max(per_hour.values()), 13 + 25 + 9)

    def test_a_restart_keeps_the_hour(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "pace.json")
            p, clock = _pace(path=path)
            asyncio.run(_acts(p, p.allowance(12)))
            again = pace.Pace(path, budget=300, clock=clock, sleep=clock.sleep)
            self.assertEqual(_reason(again, kind="listing")[0], "hour")

    def test_an_old_state_file_without_the_hour_loads(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "pace.json")
            with open(path, "w", encoding="utf-8") as f:
                f.write('{"sites": {"reddit": {"day": "2026-12-01", "actions": 305, "last_at": 0, "times": []}}}')
            clock = Clock(T0 + 7 * H)
            p = pace.Pace(path, budget=300, clock=clock, sleep=clock.sleep)
            self.assertEqual(_reason(p, kind="listing")[0], "budget")
            clock.now = T0 + 24 * H + 60
            p.check("reddit", need=9, kind="listing")


if __name__ == "__main__":
    unittest.main()
