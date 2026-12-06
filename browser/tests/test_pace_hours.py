"""The day spread over its hours (0303): each hour allows budget/24, in two parts (THREAD_SHARE for threads, the rest
for listings), each carrying what earlier hours of the same UTC day left, at most CARRY_HOURS of it. A part is held
for its kind while that kind is due (asked within DUE_S); otherwise the other kind may use its leftover. A listing
starts with one action left (its overrun is a debt); a thread when its whole round fits. A call that does not fit is
"hour"-limited until the next hour, never a pause. The day's total never rises.
No Docker, no network:  python3 -m unittest browser.tests.test_pace_hours -v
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
    p = pace.Pace(path, gap=(3.0, 3.0), budget=budget, clock=clock, sleep=clock.sleep, rand=lambda a, b: a)
    return p, clock


async def _acts(p, n, kind="listing", site="reddit"):
    for _ in range(n):
        await p.act(site, kind)


def _reason(p, **kw):
    try:
        p.check("reddit", **kw)
    except pace.Limited as exc:
        return exc.reason, exc.until
    return None, None


def _parts(p):
    hour = p.state("reddit")["hour"]
    return hour["listings_left"], hour["threads_left"]


class Allowance(unittest.TestCase):
    def setUp(self):
        self.window = pace.WINDOW_ACTIONS
        pace.WINDOW_ACTIONS = 10_000   # the window is test_pace's; here only the hour limits
        self.addCleanup(setattr, pace, "WINDOW_ACTIONS", self.window)

    def test_the_hours_sum_to_the_day_and_split_in_two_parts(self):
        p, _ = _pace()
        for budget in (300, 450, 7, 1, 2000):
            p.budget = budget
            self.assertEqual(sum(p.allowance(h) for h in range(24)), budget)
            self.assertEqual(sum(sum(p.shares(h)) for h in range(24)), budget)
        p.budget = 300
        self.assertEqual({p.shares(h) for h in range(24)}, {(7, 5), (8, 5)})   # 12 or 13 an hour, 5 for threads

    def test_a_listing_stops_at_its_part_while_threads_are_due_never_a_pause(self):
        p, clock = _pace()                                  # 12:00: listings 7, threads 5
        p.check("reddit", need=3, kind="thread")            # a thread asked: threads are due
        asyncio.run(_acts(p, 1, "thread"))
        p.check("reddit", need=9, kind="listing")
        asyncio.run(_acts(p, 7))
        reason, until = _reason(p, need=9, kind="listing")
        self.assertEqual((reason, until), ("hour", T0 + 13 * H))
        self.assertIsNone(p.state("reddit")["paused_until"])
        self.assertEqual(p.today()["limited"], 0)
        p.check("reddit")                                   # no kind (a render, a login): never gated by the hour
        self.assertEqual(_parts(p), (0, 4))                 # the threads' part is held for them
        p.check("reddit", need=4, kind="thread")
        clock.now = T0 + 13 * H
        p.check("reddit", need=9, kind="listing")

    def test_with_no_thread_due_a_listing_uses_the_threads_part(self):
        p, clock = _pace()
        asyncio.run(_acts(p, 7))
        p.check("reddit", need=9, kind="listing")           # threads never asked: their 5 are free
        asyncio.run(_acts(p, 5))
        self.assertEqual(_reason(p, need=9, kind="listing")[0], "hour")

    def test_a_thread_has_its_part_however_busy_the_listings(self):
        p, clock = _pace()
        p.check("reddit", need=3, kind="thread")            # a thread is due (the discussions pass asked)
        p.check("reddit", need=9, kind="listing")           # listings are due
        asyncio.run(_acts(p, 7))
        self.assertEqual(_reason(p, need=9, kind="listing")[0], "hour")
        p.check("reddit", need=3, kind="thread")            # 5 held for threads
        asyncio.run(_acts(p, 3, "thread"))
        p.check("reddit", need=2, kind="thread")
        self.assertEqual(_reason(p, need=3, kind="thread")[0], "hour")   # 2 left: a 3-action read waits

    def test_with_no_listing_due_a_thread_uses_the_listings_part(self):
        p, clock = _pace()
        p.check("reddit", need=12, kind="thread")           # 5 + the listings' 7 (no listing asked)
        p.check("reddit", need=9, kind="listing")           # now listings are due
        self.assertEqual(_reason(p, need=12, kind="thread")[0], "hour")
        clock.now += pace.DUE_S + 1                          # listings stopped asking: their part is free again
        p.check("reddit", need=12, kind="thread")

    def test_a_thread_bigger_than_its_part_waits_for_the_part_to_fill(self):
        p, clock = _pace()
        p.check("reddit", need=9, kind="listing")
        self.assertEqual(_reason(p, need=21, kind="thread")[0], "hour")
        clock.now = T0 + 15 * H                              # three hours: 10 carried (2 hours of 5) + 5 = 15
        p.check("reddit", need=9, kind="listing")
        self.assertEqual(_parts(p)[1], 15)
        p.check("reddit", need=21, kind="thread")           # bigger than any part: a full part lets it start

    def test_a_listings_overrun_is_its_next_hours_debt(self):
        p, clock = _pace()
        p.check("reddit", kind="thread")                    # threads due: no lending this hour
        asyncio.run(_acts(p, 6))
        p.check("reddit", need=9, kind="listing")           # one left: the listing starts
        asyncio.run(_acts(p, 9))                            # and spends 8 more than its part
        self.assertEqual(_parts(p), (0, 0))                 # the overrun took the threads' unspent part first
        clock.now = T0 + 13 * H
        self.assertEqual(_parts(p), (p.shares(13)[0] - 3, 5))   # the rest (3) is the listings' debt

    def test_each_part_carries_two_hours_at_most_and_never_into_the_next_day(self):
        p, clock = _pace(at=T0 + 20 * H)
        p.check("reddit")
        clock.now = T0 + 23 * H
        self.assertEqual(p.state("reddit")["hour"]["carry"], 15 + 10)   # listings 2 h of 7.5, threads 2 h of 5
        self.assertEqual(_parts(p), (15 + p.shares(23)[0], 10 + 5))
        clock.now = T0 + 24 * H + 60                        # midnight: the unused carry is gone
        self.assertEqual(p.state("reddit")["hour"]["carry"], 0)

    def test_a_debt_survives_midnight(self):
        p, clock = _pace(at=T0 + 23 * H)
        asyncio.run(_acts(p, 13 + 6))
        clock.now = T0 + 24 * H
        self.assertEqual(p.state("reddit")["hour"]["carry"], -6)

    def test_a_busy_day_reads_both_kinds_every_hour_and_never_more_than_its_budget(self):
        p, clock = _pace(at=T0)
        rounds, threads, spent = {}, {}, [0]

        async def reader():
            while clock.now < T0 + 24 * H:
                hour = int((clock.now - T0) // H)
                for kind, need, spend, seen in (("listing", 9, 8, rounds), ("thread", 3, 2, threads)):
                    try:
                        p.check("reddit", need=need, kind=kind)
                    except pace.Limited:
                        continue
                    await _acts(p, spend, kind)
                    spent[0] += spend
                    seen[hour] = seen.get(hour, 0) + 1
                clock.now += 300
        asyncio.run(reader())
        self.assertLessEqual(spent[0], 300)
        self.assertEqual((len(rounds), len(threads)), (24, 24))   # listings and threads in every hour
        self.assertGreaterEqual(sum(threads.values()), 48)

    def test_a_restart_keeps_the_hour(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "pace.json")
            p, clock = _pace(path=path)
            p.check("reddit", kind="thread")
            asyncio.run(_acts(p, 7))
            again = pace.Pace(path, budget=300, clock=clock, sleep=clock.sleep)
            self.assertEqual(_reason(again, kind="listing")[0], "hour")

    def test_an_old_state_file_without_the_hour_loads(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "pace.json")
            with open(path, "w", encoding="utf-8") as f:
                f.write('{"sites": {"reddit": {"day": "2026-12-01", "actions": 305, "last_at": 0, "times": [],'
                        ' "carry": 4}}}')
            clock = Clock(T0 + 7 * H)
            p = pace.Pace(path, budget=300, clock=clock, sleep=clock.sleep)
            self.assertEqual(_reason(p, kind="listing")[0], "budget")
            clock.now = T0 + 24 * H + 60
            p.check("reddit", need=9, kind="listing")


if __name__ == "__main__":
    unittest.main()
