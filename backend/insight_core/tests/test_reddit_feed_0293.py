"""The Reddit home feed and its suggestions (0293 slice 5), and Reddit rounds saved through the ingestion store path.

A fake browser service (FakeBrowser) replays the synthetic records of fixtures/reddit/{listing,home}_records.json (the
service's own tests read the same records back from pages); posts are saved by DbPostSaver, the runner's saver.
- A subreddit round saved twice: one row, two sightings, the latest points.
- A feed round: a followed subreddit's stored post gains only the home sighting (its rank), one not stored yet is
  left to its subreddit; other posts land in the feed source; no source is made; the subscriptions are read.
- Voices: a feed post counts as its subreddit (Mark X), so a feed of many subreddits is many voices.
- Suggestions: joined but not followed, and feed posts reaching News 3+ times in 14 days; hidden ones never; Follow
  is the owner's (nothing is added).
- The feed's source: made once from the settings page, read every 12 hours, switched off and on.
"""
from __future__ import annotations

import asyncio
import json
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psycopg

from insight_core.db.repo_browser_sessions import BrowserSessionsRepository
from insight_core.db.repo_posts import PostDraft, PostsRepository
from insight_core.db.repo_sources import SourcesRepository
from insight_core.ingestion.kinds import reddit
from insight_core.ingestion.ports import DbPostSaver
from insight_core.markx import repo as mx_repo, tasks
from insight_core.routers import browser_sessions as route
from insight_core.services import reddit_suggestions
from insight_core.services.browser_sessions import BrowserSessions
from insight_core.tests._db import db_url, delete_scratch_sources, insert_scratch_source, requires_test_db
from insight_core.tests._kind_fakes import FakeBrowser, FakeHttp
from insight_core.tests.test_markx_api import call
from insight_core.utils import voice

FIXTURES = Path(__file__).parent / "fixtures" / "reddit"
RECORDS = json.loads((FIXTURES / "listing_records.json").read_text())["records"]
HOME = json.loads((FIXTURES / "home_records.json").read_text())["records"]
NOW = datetime.now(timezone.utc).replace(microsecond=0)


def _status() -> dict:
    return {"state": "ok", "logged_in": True, "as": "test_reader", "cookie_days_left": 180.0}


def _listing(records) -> dict:
    return {"state": "ok", "records": records, "stopped_at_known": False, "scrolls": 2, "requests": 9, "actions": 3}


def run(coro):
    return asyncio.run(coro)


@requires_test_db
class Base(unittest.TestCase):
    def setUp(self):
        self.url = db_url()
        self.posts = PostsRepository(self.url)
        self.sessions = BrowserSessionsRepository(self.url)
        self.saver = DbPostSaver(self.url, self.posts)
        with psycopg.connect(self.url) as conn, conn.cursor() as cur:
            delete_scratch_sources(cur)
            cur.execute("DELETE FROM sources WHERE platform = 'reddit'")
            cur.execute("DELETE FROM browser_sessions")
            cur.execute("DELETE FROM system_settings WHERE key LIKE 'browser_%%'")
            cur.execute("DELETE FROM discover_hidden WHERE key LIKE 'reddit:%%'")
            cur.execute("INSERT INTO sources (platform, handle_or_url, enabled) VALUES ('reddit', 'r/examplesub', true) "
                        "RETURNING id")
            self.sub = str(cur.fetchone()[0])
            cur.execute("INSERT INTO sources (platform, handle_or_url, enabled, settings) "
                        "VALUES ('reddit', 'https://www.reddit.com/', true, %s::jsonb) RETURNING id",
                        (json.dumps({"reddit_feed": "home", "display_name": "Your Reddit feed"}),))
            self.feed = str(cur.fetchone()[0])
            conn.commit()
        self.clock = [NOW]

    def tearDown(self):
        with psycopg.connect(self.url) as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM sources WHERE platform = 'reddit'")
            cur.execute("DELETE FROM browser_sessions")
            cur.execute("DELETE FROM system_settings WHERE key LIKE 'browser_%%'")
            conn.commit()

    def kind(self, browser: FakeBrowser) -> reddit.RedditKind:
        return reddit.RedditKind(FakeHttp(), browser=browser, sessions=self.sessions,
                                 known_ids=self.posts.recent_external_ids, now=lambda: self.clock[0],
                                 followed_subreddits=SourcesRepository(self.url).followed_subreddits,
                                 stored_urls=self.posts.stored_urls)

    def source(self, source_id: str) -> dict:
        with psycopg.connect(self.url) as conn, conn.cursor() as cur:
            cur.execute("SELECT id::text, platform, handle_or_url, settings FROM sources WHERE id = %s", (source_id,))
            sid, platform, handle, settings = cur.fetchone()
        return {"id": sid, "platform": platform, "handle_or_url": handle, "settings": settings or {}}

    def round(self, source_id: str, browser: FakeBrowser):
        posts = run(self.kind(browser).fetch_latest(self.source(source_id), 50))
        return posts, self.saver.save([PostDraft(source_id, post) for post in posts])

    def rows(self) -> dict:
        with psycopg.connect(self.url) as conn, conn.cursor() as cur:
            cur.execute("""SELECT p.external_id, p.source_id::text, p.metadata FROM posts p JOIN sources s
                           ON s.id = p.source_id WHERE s.platform = 'reddit'""")
            return {r[0]: {"source": r[1], "metadata": r[2]} for r in cur.fetchall()}


class SavedThroughTheStore(Base):
    def test_a_subreddit_round_saved_twice_is_one_row_with_two_sightings(self):
        first = FakeBrowser(statuses=[_status()], listings=[_listing(RECORDS[1:3])])
        _, saved = self.round(self.sub, first)
        self.assertEqual(saved.inserted, 2)
        self.clock[0] = NOW + timedelta(hours=3)
        again = [{**r, "score": str(int(r["score"]) + 10)} for r in RECORDS[1:3]]
        _, saved = self.round(self.sub, FakeBrowser(statuses=[_status()], listings=[_listing(again)]))
        self.assertEqual((saved.inserted, saved.updated), (0, 2))
        rows = self.rows()
        self.assertEqual(sorted(rows), ["ex5", "ex6"])
        self.assertEqual(rows["ex6"]["metadata"]["reddit"]["points"], 105)
        self.assertEqual([s["points"] for s in rows["ex6"]["metadata"]["sightings"]], [95, 105])


class HomeFeed(Base):
    def test_a_feed_round(self):
        self.round(self.sub, FakeBrowser(statuses=[_status()], listings=[_listing([RECORDS[2]])]))   # ex5 stored
        with psycopg.connect(self.url) as conn, conn.cursor() as cur:
            cur.execute("SELECT count(*) FROM sources")
            sources_before = cur.fetchone()[0]
        browser = FakeBrowser(statuses=[_status()], listings=[_listing(HOME)])
        browser.subs = [{"state": "ok", "names": ["examplesub", "othersub", "fourthsub"], "pages": 2}]
        self.clock[0] = NOW + timedelta(hours=1)
        posts, saved = self.round(self.feed, browser)
        self.assertEqual([c[0] for c in browser.calls], ["status", "subscriptions", "listing"])
        self.assertEqual(browser.calls[2][2:], (reddit.HOME_FEED, [], reddit.FEED_SCROLLS))
        self.assertEqual(reddit.FEED_SCROLLS, 2)   # the owner's feed size: ~75 posts a read
        self.assertEqual([p["external_id"] for p in posts], ["os1", "ex5", "ts1", "os2"])   # ex9 left to its round
        rows = self.rows()
        self.assertNotIn("ex9", rows)
        self.assertEqual(rows["ex5"]["source"], self.sub)                                   # still the subreddit's
        self.assertEqual([(s["seen_on"], s.get("rank")) for s in rows["ex5"]["metadata"]["sightings"]],
                         [("r/examplesub/new", None), ("home", 2)])
        self.assertEqual((rows["os1"]["source"], rows["os1"]["metadata"]["sightings"][0]["rank"]), (self.feed, 1))
        self.assertEqual(rows["ts1"]["source"], self.feed)
        with psycopg.connect(self.url) as conn, conn.cursor() as cur:
            cur.execute("SELECT count(*) FROM sources")
            self.assertEqual(cur.fetchone()[0], sources_before)                             # no source made
        self.assertEqual(self.sessions.subscriptions("reddit")[0], ["examplesub", "othersub", "fourthsub"])
        # the next feed round, within the day: the subscriptions are not read again
        again = FakeBrowser(statuses=[_status()], listings=[_listing(HOME)])
        self.round(self.feed, again)
        self.assertEqual([c[0] for c in again.calls], ["status", "listing"])

    def test_a_feed_post_counts_as_its_subreddit(self):
        self.round(self.feed, FakeBrowser(statuses=[_status()], listings=[_listing(HOME)]))
        with psycopg.connect(self.url) as conn, conn.cursor() as cur:
            cur.execute("SELECT external_id, id::text FROM posts WHERE source_id = %s", (self.feed,))
            ids = dict(cur.fetchall())
            loaded = tasks.load_posts(cur, list(ids.values()), linked=False)
        by = {ext: loaded[pid] for ext, pid in ids.items()}
        self.assertEqual(voice.voice_of(by["os1"], voice.Policy.MARKX), "reddit.com/r/othersub")
        self.assertEqual(voice.voice_of(by["os2"], voice.Policy.MARKX), "reddit.com/r/othersub")
        self.assertEqual(voice.voice_of(by["ts1"], voice.Policy.MARKX), "reddit.com/r/thirdsub")
        self.assertEqual(voice.count([by["os1"], by["os2"], by["ts1"]], voice.Policy.MARKX), 2)   # not 1: the feed


class Suggestions(Base):
    def setUp(self):
        super().setUp()
        self.addCleanup(route.use, None)

    def _news(self, post_ids):
        with psycopg.connect(self.url) as conn, conn.cursor() as cur:
            run_id = mx_repo.start_run(cur, code_version="test", config={})
            cur.execute("""INSERT INTO mx_news (run_id, id, first_at, voices, reports, shares, mentions, score, posts)
                           VALUES (%s, %s, now(), 1, 1, 0, 0, 1, %s::jsonb)""",
                        (run_id, post_ids[0], json.dumps([{"post_id": p, "role": "report"} for p in post_ids])))
            conn.commit()

    def test_joined_and_feed_reasons_never_a_followed_or_hidden_one(self):
        extra = [{**HOME[0], "id": f"t3_os{n}", "title": f"Another othersub story number {n}",
                  "link": f"https://news.example.com/2026/11/story-{n}",
                  "permalink": f"/r/othersub/comments/os{n}/more_{n}/"} for n in (3, 4)]
        self.round(self.feed, FakeBrowser(statuses=[_status()], listings=[_listing(HOME + extra)]))
        self.sessions.keep_subscriptions("reddit", ["examplesub", "fourthsub", "thirdsub"], NOW)
        with psycopg.connect(self.url) as conn, conn.cursor() as cur:
            cur.execute("SELECT id::text FROM posts WHERE source_id = %s AND metadata->'reddit'->>'subreddit' = "
                        "'othersub'", (self.feed,))
            othersub = [r[0] for r in cur.fetchall()]
            cur.execute("SELECT id::text FROM posts WHERE source_id = %s AND metadata->'reddit'->>'subreddit' = "
                        "'thirdsub'", (self.feed,))
            thirdsub = [r[0] for r in cur.fetchall()]
        self.assertEqual(len(othersub), 4)
        self._news(othersub[:3] + thirdsub)
        status, page = call("GET", "/api/discover/reddit")
        self.assertEqual(status, 200)
        by = {r["subreddit"]: r for r in page["rows"]}
        # examplesub followed; fourthsub joined but none of its posts reached News or a track (0304: joined alone is
        # no reason, the way an account is joined to a platform's default subreddits); thirdsub joined, 1 reached
        self.assertEqual(sorted(by), ["r/othersub", "r/thirdsub"])
        self.assertEqual(by["r/othersub"]["reasons"], ["feed"])
        self.assertIn("3 of its posts in your Reddit feed reached News or a track in 14 days", by["r/othersub"]["why"])
        self.assertEqual((by["r/thirdsub"]["reasons"], by["r/thirdsub"]["address"]),
                         (["joined"], "https://www.reddit.com/r/thirdsub/"))
        self.assertIn("1 of its posts in your Reddit feed reached News", by["r/thirdsub"]["why"])
        self.assertEqual(page["feed_posts_bar"], reddit_suggestions.FEED_POSTS)
        self.assertEqual(call("POST", "/api/sources/suggested/hide", body={"key": by["r/thirdsub"]["key"]})[0], 200)
        self.assertEqual([r["subreddit"] for r in call("GET", "/api/discover/reddit")[1]["rows"]], ["r/othersub"])
        with psycopg.connect(self.url) as conn, conn.cursor() as cur:
            cur.execute("SELECT count(*) FROM sources WHERE handle_or_url ILIKE '%%othersub%%'")
            self.assertEqual(cur.fetchone()[0], 0)                             # nothing added


class FeedSource(Base):
    def test_made_once_read_twice_a_day_and_switched(self):
        with psycopg.connect(self.url) as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM sources WHERE id = %s", (self.feed,))
            conn.commit()
        route.use(BrowserSessions(self.url, browser=FakeBrowser()))
        self.addCleanup(route.use, None)
        status, body = call("PUT", "/api/browser/reddit/feed", body={"on": True})
        self.assertEqual((status, body["feed"]["enabled"]), (200, True))
        call("PUT", "/api/browser/reddit/feed", body={"on": True})
        with psycopg.connect(self.url) as conn, conn.cursor() as cur:
            cur.execute("""SELECT count(*), max(fetch_interval_hours_override), max(settings->>'display_name')
                             FROM sources WHERE settings->>'reddit_feed' = 'home'""")
            self.assertEqual(cur.fetchone(), (1, reddit.FEED_INTERVAL_HOURS, "Your Reddit feed"))
        self.assertFalse(call("PUT", "/api/browser/reddit/feed", body={"on": False})[1]["feed"]["enabled"])
        self.assertEqual(SourcesRepository(self.url).followed_subreddits(), {"examplesub"})


if __name__ == "__main__":
    unittest.main()
