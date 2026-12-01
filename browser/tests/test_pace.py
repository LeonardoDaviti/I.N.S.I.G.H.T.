"""The reader's window (0293, 2026-12-01): at most WINDOW_ACTIONS in any WINDOW_S per site. A call needing more than
the window has left is "window"-limited (no pause); an action inside a call waits a short rest, a long one stops it.
No Docker, no network:  python3 -m unittest browser.tests.test_pace -v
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
_spec = importlib.util.spec_from_file_location("pace_window", SERVICE)
pace = importlib.util.module_from_spec(_spec)
sys.modules["pace_window"] = pace   # dataclasses look their module up
_spec.loader.exec_module(pace)

W, N = pace.WINDOW_S, pace.WINDOW_ACTIONS
T0 = 1_796_083_200.0   # 2026-11-30 00:00 UTC


class Clock:
    def __init__(self) -> None:
        self.now = T0 + 12 * 3600

    def __call__(self) -> float:
        return self.now

    async def sleep(self, s: float) -> None:
        self.now += s


def _pace(path=None):
    clock = Clock()
    return pace.Pace(path, gap=(3.0, 3.0), budget=1000, clock=clock, sleep=clock.sleep, rand=lambda a, b: a), clock


async def _acts(p, n, site="reddit"):
    for _ in range(n):
        await p.act(site)


class Window(unittest.TestCase):
    def test_a_full_window_limits_with_window_never_a_pause(self):
        p, clock = _pace()
        asyncio.run(_acts(p, N))
        with self.assertRaises(pace.Limited) as raised:
            p.check("reddit")
        self.assertEqual(raised.exception.reason, "window")
        first = clock.now - 3.0 * (N - 1)
        self.assertAlmostEqual(raised.exception.until, first + W)          # when the oldest action leaves
        self.assertIsNone(p.state("reddit")["paused_until"])               # no pause kept
        self.assertEqual(p.today()["limited"], 0)

    def test_a_call_starts_only_when_all_it_needs_fits(self):
        p, clock = _pace()
        asyncio.run(_acts(p, N - 9))
        p.check("reddit", need=9)                                          # fits exactly
        with self.assertRaises(pace.Limited):
            p.check("reddit", need=10)
        p.check("other", need=N)                                           # each site its own window
        with self.assertRaises(pace.Limited) as raised:
            p.check("reddit", need=500)                                    # a call above the window needs it all
        clock.now = raised.exception.until
        p.check("reddit", need=500)

    def test_an_action_rests_a_little_and_stops_after_a_long_rest(self):
        p, clock = _pace()
        asyncio.run(_acts(p, N))
        clock.now += W - 30 - 3.0 * (N - 1)                                # the oldest leaves in 30 s: a rest
        before = clock.now
        asyncio.run(p.act("reddit"))
        self.assertGreaterEqual(clock.now - before, 30)
        p2, clock2 = _pace()
        asyncio.run(_acts(p2, N))                                          # the oldest leaves in minutes: stop
        with self.assertRaises(pace.Limited) as raised:
            asyncio.run(p2.act("reddit"))
        self.assertEqual(raised.exception.reason, "window")
        self.assertEqual(p2.state("reddit")["actions_today"], N)

    def test_never_more_than_the_window_in_any_ten_minutes(self):
        p, clock = _pace()
        done = []

        async def reader():
            for _ in range(200):
                try:
                    p.check("reddit", need=9)
                except pace.Limited as exc:
                    clock.now = exc.until
                    continue
                for _ in range(9):
                    await p.act("reddit")
                    done.append(clock.now)
        asyncio.run(reader())
        for i, t in enumerate(done):
            inside = [u for u in done[i:] if u < t + W]
            self.assertLessEqual(len(inside), N)
        self.assertGreater(len(done), 100)

    def test_a_restart_remembers_the_window(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "pace.json")
            p, clock = _pace(path)
            asyncio.run(_acts(p, N))
            again = pace.Pace(path, clock=clock, sleep=clock.sleep)
            with self.assertRaises(pace.Limited) as raised:
                again.check("reddit")
            self.assertEqual(raised.exception.reason, "window")


if __name__ == "__main__":
    unittest.main()
