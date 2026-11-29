"""0293's leftovers: a subreddit's cadence bounded 1-12 h by its own post rate; the browser service's counters on
/metrics; the owner's one-off browser repair of posts stored needs_script or http:403 (dry run first, never
automatic). A fake browser (FakeBrowser) and FakeHttp only; synthetic posts."""
from __future__ import annotations

import json
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

import psycopg

from insight_core.db.repo_posts import FULL_TEXT_FLAG, PAGE_OUTCOME_KEY, PostsRepository
from insight_core.ingestion import browser as browser_mod, full_text
from insight_core.ingestion.http import HttpError
from insight_core.ingestion.kinds import KindRegistry
from insight_core.ingestion.kinds.reddit import REDDIT_PROFILE
from insight_core.ingestion.schedule import CadenceStats, CadenceTier, fetch_interval
from insight_core.scripts.repair_full_text import Repair
from insight_core.services import data_repairs, metrics
from insight_core.tests._db import db_url, delete_scratch_sources, insert_scratch_source, requires_test_db
from insight_core.tests._kind_fakes import FakeBrowser, FakeHttp
from insight_core.tests.test_browser_0293 import ARTICLE, RENDERED, SCRIPT_PAGE, TITLE, WALL

NOW = datetime(2026, 11, 30, 12, tzinfo=timezone.utc)


def _stats(gap: timedelta | None, tier: CadenceTier, override: float | None = None) -> CadenceStats:
    return CadenceStats(post_count=100, mean_gap=gap, sample_size=50, tier=tier, override_hours=override,
                        max_posts_per_fetch=100, last_success_at=NOW, last_outcome=None, consecutive_failures=0,
                        next_retry_at=None)


class Cadence(unittest.TestCase):
    def test_a_subreddit_is_read_by_its_own_rate_within_1_to_12_hours(self):
        busy = fetch_interval(_stats(timedelta(minutes=20), CadenceTier.FAST), REDDIT_PROFILE)
        self.assertEqual(busy[0], timedelta(hours=1))
        quiet = fetch_interval(_stats(timedelta(days=3), CadenceTier.MEDIUM), REDDIT_PROFILE)
        self.assertEqual(quiet, (timedelta(hours=12), "profile_ceiling"))
        mid = fetch_interval(_stats(timedelta(hours=5), CadenceTier.FAST), REDDIT_PROFILE)
        self.assertEqual(mid, (timedelta(hours=5), "tier"))
        self.assertEqual(fetch_interval(_stats(None, CadenceTier.UNKNOWN), REDDIT_PROFILE)[0], timedelta(hours=6))
        self.assertEqual(fetch_interval(_stats(timedelta(days=3), CadenceTier.MEDIUM, override=12), REDDIT_PROFILE),
                         (timedelta(hours=12), "override"))   # the home feed's 12 h is its own setting


class Counters(unittest.TestCase):
    def test_the_services_counts_on_metrics(self):
        browser = FakeBrowser()
        browser.scripted = {"stats": {"today": {"requests": 140, "actions": 12, "renders": 3, "limited": 1,
                                                "challenges": 2, "logouts": 0, "refused": 4},
                                      "sites": {"reddit": {"paused_until": 1.0}, "news.example.com": {}}}}
        page = metrics.Page()
        metrics.browser(page, browser)
        text = metrics.render(page)
        self.assertIn("insight_browser_up 1", text)
        self.assertIn('insight_browser_today{counter="requests"} 140', text)
        self.assertIn('insight_browser_today{counter="challenges"} 2', text)
        self.assertIn('insight_browser_paused{site="reddit"} 1', text)
        down = FakeBrowser()
        down.scripted = {"stats": HttpError("Failed fetching: refused")}
        page = metrics.Page()
        metrics.browser(page, down)
        self.assertIn("insight_browser_up 0", metrics.render(page))
        page = metrics.Page()
        with mock.patch.object(browser_mod, "configured", lambda env=None: None):
            metrics.browser(page)
        self.assertEqual(metrics.render(page), "\n")   # no service: nothing on the page


class _StubYouTube:
    pass


@requires_test_db
class BrowserRepair(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.url = db_url()
        self.repo = PostsRepository(self.url)
        with psycopg.connect(self.url) as conn, conn.cursor() as cur:
            delete_scratch_sources(cur)
            self.source_id = insert_scratch_source(cur)
            conn.commit()

    def tearDown(self):
        with psycopg.connect(self.url) as conn, conn.cursor() as cur:
            delete_scratch_sources(cur)
            conn.commit()

    def _store(self, url: str, outcome: str) -> str:
        with psycopg.connect(self.url) as conn, conn.cursor() as cur:
            pid, _ = self.repo.upsert_post(cur, {"url": url, "title": f"{TITLE} {url}", "content": f"Short ({url}).",
                                                 "date": None, "metadata": {PAGE_OUTCOME_KEY: {"outcome": outcome,
                                                                                               "at": NOW.isoformat()}}},
                                           self.source_id)
            conn.commit()
        return pid

    def _meta(self, pid: str) -> dict:
        with psycopg.connect(self.url) as conn, conn.cursor() as cur:
            cur.execute("SELECT metadata, content FROM posts WHERE id = %s", (pid,))
            meta, content = cur.fetchone()
        return {**meta, "_content": content}

    async def test_dry_run_first_then_only_the_two_outcomes_through_the_browser(self):
        script, wall, plain, longer = (f"https://news.example.com/r/{n}" for n in ("script", "wall", "plain", "longer"))
        ids = {u: self._store(u, o) for u, o in ((script, "needs_script"), (wall, "http:403"), (plain, "http:403"),
                                                 (longer, "nothing_longer"))}
        http = FakeHttp({script: SCRIPT_PAGE, wall: HttpError("HTTP 403", status=403, body=WALL),
                         plain: HttpError("HTTP 403", status=403, body="<html><body>Forbidden</body></html>"),
                         longer: ARTICLE})
        browser = FakeBrowser({script: RENDERED, wall: RENDERED})
        registry = KindRegistry.default(http, _StubYouTube(), db_url=self.url)
        with mock.patch.object(browser_mod, "configured", lambda env=None: None):
            off = await Repair(self.url, http=http, registry=registry).run(browser=True, source_id=self.source_id)
        self.assertIn("not configured", off["error"])
        with mock.patch.object(browser_mod, "configured", lambda env=None: browser):
            dry = await Repair(self.url, http=http, registry=registry).run(browser=True, dry_run=True,
                                                                         source_id=self.source_id)
            self.assertEqual((dry["candidates"], dry["to_read"]), (3, 3))
            self.assertEqual((http.requests, browser.rendered), ([], []))      # the dry run read nothing
            done = await Repair(self.url, http=http, registry=registry).run(browser=True, source_id=self.source_id)
        self.assertEqual(sorted(browser.rendered), sorted([script, wall]))   # the plain 403 is never rendered
        self.assertNotIn(longer, http.requests)                              # nothing_longer is not this repair's
        self.assertEqual(done["repaired"], 2)
        for url in (script, wall):
            meta = self._meta(ids[url])
            self.assertTrue(meta[FULL_TEXT_FLAG])
            self.assertEqual(meta[PAGE_OUTCOME_KEY]["rendered"], True)
            self.assertIn("Paragraph 39", meta["_content"])
        self.assertEqual(self._meta(ids[plain])[PAGE_OUTCOME_KEY]["outcome"], "http:403")

    def test_it_is_no_automatic_repair(self):
        self.assertNotIn("browser", " ".join(r.name for r in data_repairs.REPAIRS))


if __name__ == "__main__":
    unittest.main()
