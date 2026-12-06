"""The browser service inside INSIGHT (0293, seam 1): one fake browser client (tests/_kind_fakes.FakeBrowser) replaces
the service; FakeHttp the network. Synthetic pages and made-up names only; nothing reaches any real site.

Slice 1, full text: a "needs script" read is rendered once and taken in full; a bot-wall 403 is rendered once; a
challenge is stored as challenged (a failed try, not read again for 7 days); 404/402/451, paywalled and plain 403
pages are never rendered, nor a post already full; a private address is refused before the browser is asked; a
limited browser is the HTTP client's limiting error; without the browser configured nothing changes.

Slice 2, Reddit through the session: the listing records of fixtures/reddit/listing_records.json (the same records the
service's own tests read back from a page) become posts with author, points, comments, flair, type, safe body HTML
and media; a round sends the stored ids and a new subreddit scrolls further; a post seen again gains a sighting and
its latest points, never a second row; a limited, budget-spent or logged-out answer stops the round and the next
round asks nothing.
"""
from __future__ import annotations

import json
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

BACKEND_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(BACKEND_DIR))

import psycopg

from insight_core.db.repo_browser_sessions import BrowserSessionsRepository
from insight_core.db.repo_posts import FULL_TEXT_FLAG, PAGE_OUTCOME_KEY, PAGE_TRIES_KEY, PostsRepository
from insight_core.ingestion import browser as browser_mod, full_text
from insight_core.ingestion.browser import BrowserClient, BrowserLimited
from insight_core.ingestion.http import AddressGuard, AddressNotAllowed, HttpError
from insight_core.ingestion.kinds import bot_wall, reddit
from insight_core.ingestion.kinds.base import KindUnavailable
from insight_core.ingestion.schedule import availability_from_env
from insight_core.ingestion.kinds.generic_rss import GenericRssKind
from insight_core.tests._db import db_url, delete_scratch_sources, insert_scratch_source, requires_test_db
from insight_core.tests._kind_fakes import FakeBrowser, FakeHttp

NOW = datetime(2026, 11, 29, 12, tzinfo=timezone.utc)
FEED_URL = "https://news.example.com/feed"
POST = "https://news.example.com/2026/11/a-built-story"
TITLE = "A story the site builds with a script"
TEASER = "The first lines of the story, as the feed gives them."
ARTICLE = " ".join(f"Paragraph {n}: the story told in full, sentence after sentence, as a reader sees it."
                   for n in range(40))
SCRIPT_PAGE = (f"<html><head><title>{TITLE}</title></head><body><div id=\"app\"></div>"
               "<noscript>You need to enable JavaScript to run this app.</noscript></body></html>")
RENDERED = (f"<html><head><title>{TITLE}</title></head><body><div id=\"app\"><article><h1>{TITLE}</h1>"
            f"<p>{TEASER}</p><p>{ARTICLE}</p></article></div></body></html>")
WALL = ("<html><head><title>Just a moment...</title></head><body><div id=\"challenge-platform\">"
        "Checking your browser</div></body></html>")
PAYWALLED = (f"<html><head><title>{TITLE}</title><script type=\"application/ld+json\">"
             + json.dumps({"@type": "NewsArticle", "headline": TITLE, "isAccessibleForFree": False})
             + f"</script></head><body><article><p>{TEASER}</p></article></body></html>")


BOT_WALLS = json.loads((Path(__file__).parent / "fixtures" / "bot_walls.json").read_text())["cases"]


def _feed(*items: tuple) -> str:
    body = "".join(f"<item><title>{title}</title><link>{link}</link><description>{text}</description>"
                   f"<pubDate>Sun, 29 Nov 2026 08:00:00 GMT</pubDate></item>" for link, title, text in items)
    return f'<rss version="2.0"><channel>{body}</channel></rss>'


def _src() -> dict:
    return {"id": "s1", "platform": "rss", "handle_or_url": FEED_URL, "settings": {}}


def _blocked(status: int, body: str = "<html><body>Forbidden</body></html>") -> HttpError:
    return HttpError(f"HTTP {status} while fetching {POST}", status=status, body=body)


def _outcome(post: dict) -> dict:
    return post["metadata"][PAGE_OUTCOME_KEY]


class FullTextThroughTheBrowser(unittest.IsolatedAsyncioTestCase):
    """GenericRssKind.fetch_latest, the entry point a feed's new teasers are read through."""

    async def _fetch(self, page, browser: FakeBrowser | None, *, body: str = TEASER) -> dict:
        http = FakeHttp({FEED_URL: _feed((POST, TITLE, body)), POST: page})
        kind = GenericRssKind(http, stored_urls=lambda urls: set(), clock=lambda: NOW)
        with mock.patch.object(browser_mod, "configured", lambda env=None: browser):
            [post] = await kind.fetch_latest(_src(), 10)
        return post

    async def test_needs_script_is_rendered_once_and_read_in_full(self):
        browser = FakeBrowser({POST: RENDERED})
        post = await self._fetch(SCRIPT_PAGE, browser)
        self.assertEqual(browser.rendered, [POST])
        self.assertIn("Paragraph 39: the story told in full", post["content"])
        self.assertTrue(post["metadata"][FULL_TEXT_FLAG])
        self.assertEqual((_outcome(post)["outcome"], _outcome(post)["rendered"]), (full_text.FULL, True))

    async def test_without_the_browser_nothing_changes(self):
        post = await self._fetch(SCRIPT_PAGE, None)
        self.assertEqual(_outcome(post), {"outcome": full_text.NEEDS_SCRIPT, "at": NOW.isoformat()})
        self.assertEqual(post["content"], TEASER)

    async def test_a_bot_wall_403_is_rendered_once(self):
        browser = FakeBrowser({POST: RENDERED})
        post = await self._fetch(_blocked(403, WALL), browser)
        self.assertEqual(browser.rendered, [POST])
        self.assertEqual(_outcome(post)["outcome"], full_text.FULL)
        self.assertIn("Paragraph 39", post["content"])

    async def test_a_403_article_that_loads_a_challenge_script_is_no_bot_wall(self):
        page = next(c["html"] for c in BOT_WALLS if c["name"] == "article_loading_the_challenge_platform_script")
        browser = FakeBrowser({POST: RENDERED})
        post = await self._fetch(_blocked(403, page), browser)
        self.assertEqual((browser.rendered, _outcome(post)["outcome"]), ([], "http:403"))

    async def test_a_plain_403_404_402_451_are_never_rendered(self):
        for status in (403, 404, 402, 451):
            browser = FakeBrowser({POST: RENDERED})
            post = await self._fetch(_blocked(status), browser)
            self.assertEqual(browser.rendered, [], status)
            self.assertEqual(_outcome(post)["outcome"], f"http:{status}")

    async def test_a_challenge_is_challenged_a_failed_try_and_a_summary_only_reason(self):
        browser = FakeBrowser({POST: {"state": "challenged", "challenged": True, "html": WALL, "marker": "title:x"}})
        post = await self._fetch(_blocked(403, WALL), browser)
        self.assertEqual(browser.rendered, [POST])
        self.assertEqual(_outcome(post), {"outcome": full_text.CHALLENGED, "at": NOW.isoformat(), "rendered": True})
        self.assertEqual(post["content"], TEASER, "a challenge page is never stored as the article")
        self.assertTrue(post["metadata"][PAGE_TRIES_KEY]["failed"])
        self.assertEqual(full_text.teaser_reason(post["metadata"]), "its page showed a bot check, even to a browser")

    async def test_paywalled_pages_are_never_rendered(self):
        browser = FakeBrowser({POST: RENDERED})
        post = await self._fetch(PAYWALLED, browser)
        self.assertEqual((browser.rendered, _outcome(post)["outcome"]), ([], full_text.PAYWALLED))

    async def test_a_post_already_full_is_never_rendered(self):
        browser = FakeBrowser({POST: RENDERED})
        post = await self._fetch(SCRIPT_PAGE, browser, body=ARTICLE)
        self.assertEqual(browser.rendered, [])
        self.assertNotIn(PAGE_OUTCOME_KEY, post["metadata"])

    async def test_a_rendered_page_that_is_short_stays_needs_script(self):
        browser = FakeBrowser({POST: SCRIPT_PAGE})
        post = await self._fetch(SCRIPT_PAGE, browser)
        self.assertEqual(browser.rendered, [POST])
        self.assertEqual((_outcome(post)["outcome"], _outcome(post)["rendered"]), (full_text.NEEDS_SCRIPT, True))

    async def test_a_limited_browser_is_the_limiting_http_error(self):
        until = NOW.timestamp() + 3600
        browser = FakeBrowser({POST: {"state": "limited", "until": until, "reason": "429"}},
                              clock=lambda: NOW.timestamp())
        with mock.patch.object(browser_mod, "configured", lambda env=None: browser):
            with self.assertRaises(BrowserLimited) as raised:
                await full_text.read_page(FakeHttp({POST: SCRIPT_PAGE}), POST, TEASER, title=TITLE, site=FEED_URL)
        self.assertTrue(raised.exception.limiting)
        self.assertEqual((raised.exception.status, raised.exception.retry_after), (429, 3600))
        post = await self._fetch(SCRIPT_PAGE, browser)   # the fetch keeps the summary; the try counts as failed
        self.assertEqual((_outcome(post)["outcome"], post["metadata"][PAGE_TRIES_KEY]["failed"]), ("http:429", True))


class BrowserClientRules(unittest.IsolatedAsyncioTestCase):
    """The real client over a fake transport: the address rule first, then the service's answers as HttpErrors."""

    def _client(self, answer: dict, *, private: bool = False) -> tuple:
        transport = FakeHttp({"http://browser:8790/render": answer})
        address = "10.1.2.3" if private else "93.184.216.34"
        client = BrowserClient("http://browser:8790", http=transport,
                               guard=AddressGuard(bridges=[], resolve=lambda host, port: [address]),
                               clock=lambda: 1000.0)
        return client, transport

    async def test_a_private_address_is_refused_before_the_browser_is_asked(self):
        client, transport = self._client({"state": "ok", "status": 200, "html": RENDERED}, private=True)
        with self.assertRaises(AddressNotAllowed):
            await client.get_text("http://intranet.example/page")
        with self.assertRaises(HttpError):
            await client.get_text("file:///etc/passwd")
        self.assertEqual(transport.posts, [])

    async def test_answers_become_the_http_clients_errors(self):
        client, transport = self._client({"state": "ok", "status": 200, "html": RENDERED, "final_url": POST,
                                          "requests": 7})
        html, headers = await client.get_text(POST)
        self.assertEqual((html, headers[browser_mod.FINAL_URL_HEADER]), (RENDERED, POST))
        self.assertEqual(transport.posts, [("http://browser:8790/render", {"url": POST})])
        cases = [({"state": "limited", "until": 4600.0, "reason": "budget"}, BrowserLimited, 429),
                 ({"state": "challenged", "challenged": True, "status": 403}, browser_mod.Challenged, 403),
                 ({"state": "ok", "status": 404, "html": ""}, HttpError, 404)]
        for answer, error, status in cases:
            client, _ = self._client(answer)
            with self.assertRaises(error) as raised:
                await client.get_text(POST)
            self.assertEqual(raised.exception.status, status)
        client, _ = self._client({"state": "limited", "until": 4600.0, "reason": "budget"})
        with self.assertRaises(BrowserLimited) as raised:
            await client.get_text(POST)
        self.assertEqual((raised.exception.retry_after, raised.exception.reason), (3600, "budget"))

    def test_configured_only_with_the_setting(self):
        self.assertIsNone(browser_mod.configured({}))
        self.assertIsInstance(browser_mod.configured({"INSIGHT_BROWSER_URL": "http://browser:8790"}), BrowserClient)

    def test_the_shared_bot_wall_cases(self):
        """The cases browser/tests/test_challenge.py runs the service's copy of the rule on too."""
        for case in BOT_WALLS:
            self.assertEqual(bot_wall.marker(case["html"]) is not None, case["challenge"], case["name"])

    def test_bot_walls_are_told_by_their_markers(self):
        self.assertEqual(bot_wall.marker(WALL), "title:Just a moment...")
        self.assertIsNotNone(bot_wall.marker("<html><body><div class=cf-turnstile></div></body></html>"))
        self.assertIsNone(bot_wall.marker("<html><head><title>Forbidden</title></head><body>No.</body></html>"))
        self.assertIsNone(bot_wall.marker(None))


@requires_test_db
class ChallengedWaitsAWeek(unittest.TestCase):
    """The store: a challenged teaser is not due again for 7 days; another failed read is due after one."""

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

    def _store(self, url: str, outcome: str, days_ago: float) -> None:
        at = NOW - timedelta(days=days_ago)
        metadata = {PAGE_TRIES_KEY: {"count": 1, "last_at": at.isoformat(), "failed": True},
                    PAGE_OUTCOME_KEY: {"outcome": outcome, "at": at.isoformat()}}
        with psycopg.connect(self.url) as conn, conn.cursor() as cur:
            self.repo.upsert_post(cur, {"url": url, "title": f"A teaser {url}", "content": f"Short, {url}.", "date": None,
                                        "metadata": metadata}, self.source_id)
            conn.commit()

    def test_a_challenge_waits_seven_days(self):
        base = "https://news.example.com/wait"
        self._store(f"{base}/challenged-6-days", full_text.CHALLENGED, 6)
        self._store(f"{base}/challenged-8-days", full_text.CHALLENGED, 8)
        self._store(f"{base}/403-2-days", "http:403", 2)
        due = [p["url"] for p in self.repo.teasers_to_read_again(
            self.source_id, now=NOW, max_tries=full_text.MAX_PAGE_TRIES, apart=full_text.RETRY_APART,
            limit=full_text.RETRY_SLICE, waits=full_text.RETRY_WAITS)]
        self.assertEqual(sorted(due), [f"{base}/403-2-days", f"{base}/challenged-8-days"])


RECORDS = json.loads((Path(__file__).parent / "fixtures" / "reddit" / "listing_records.json").read_text())["records"]
SUB = "r/examplesub"


def _status(**fields) -> dict:
    return {"state": "ok", "logged_in": True, "as": "test_reader", "checked_at": NOW.timestamp(),
            "cookie_days_left": 180.5, "requests": 1, "actions": 1, **fields}


def _listing(records, **fields) -> dict:
    return {"state": "ok", "records": records, "stopped_at_known": False, "scrolls": 2, "requests": 44, "actions": 3,
            **fields}


def _scored(record: dict, points: int, comments: int) -> dict:
    return {**record, "score": str(points), "comments": str(comments)}


class RecordsArePosts(unittest.TestCase):
    """reddit.record_post: a listing record as a post of the same shape as every kind's."""

    def test_a_text_post(self):
        post = reddit.record_post(RECORDS[1], seen_at=NOW, seen_on="r/examplesub/new")
        self.assertEqual(post["url"], "https://reddit.com/r/examplesub/comments/ex6/how_we_run_the_example_model_a/")
        self.assertEqual((post["external_id"], post["title"], post["date"]),
                         ("ex6", "How we run the example model at home", datetime(2026, 11, 29, 15, 42, 35, 469000,
                                                                                    tzinfo=timezone.utc)))
        html = post["content_html"]
        for kept in ("<ul><li>first way</li>", "<pre><code>run --model example-7b", "<table><thead><tr><th>setup",
                     '<a href="https://docs.example.org/run">the docs page</a>'):
            self.assertIn(kept, html)
        for gone in ("<script", "window.x", "onclick", "<object", "slot=", "<div"):
            self.assertNotIn(gone, html)
        meta = post["metadata"]["reddit"]
        self.assertEqual((meta["points"], meta["comments"], meta["flair"], meta["type"], meta["author"]),
                         (95, 75, "Question | Help", "text", "reader_six"))
        self.assertEqual(post["metadata"]["sightings"], [{"points": 95, "comments": 75, "seen_at": NOW.isoformat(),
                                                          "seen_on": "r/examplesub/new"}])
        self.assertEqual(post["categories"], ["examplesub", "Question | Help"])

    def test_a_link_post_shares_its_page_and_keeps_its_media(self):
        post = reddit.record_post(RECORDS[0], seen_at=NOW, seen_on="r/examplesub/new")
        from insight_core.utils.post_fields import link_post_target
        from insight_core.utils.post_links import reddit_author
        self.assertEqual(link_post_target(post["content_html"]), "https://huggingface.co/example-org/example-7")
        self.assertEqual(reddit_author(post["content_html"]), "reader_seven")
        self.assertEqual(post["media_urls"], ["https://preview.redd.it.invalid/thumb7.png?width=140"])
        self.assertEqual(post["metadata"]["reddit"]["domain"], "huggingface.co")

    def test_the_sanitizer_leaves_the_article_readers_names_alone(self):
        from insight_core.ingestion.kinds import parsing
        self.assertTrue({"meta", "link", "input", "source"} <= parsing.VOID_TAGS)   # the reader's, never redefined

    def test_an_ad_is_no_post(self):
        self.assertIsNone(reddit.record_post({**RECORDS[0], "promoted": True}, seen_at=NOW, seen_on="x"))

    def test_the_browser_needs_no_reddit_app(self):
        from insight_core.ingestion.credentials import MappingCredentials
        self.assertIsNone(availability_from_env({"INSIGHT_BROWSER_URL": "http://browser:8790"},
                                                credentials=MappingCredentials()).reddit_reason)
        self.assertEqual(availability_from_env({}, credentials=MappingCredentials()).reddit_reason,
                         reddit.NO_CREDENTIALS)


@requires_test_db
class SubredditRounds(unittest.IsolatedAsyncioTestCase):
    """RedditKind.fetch_latest through a fake session, its posts saved by the real upsert."""

    def setUp(self):
        self.url = db_url()
        self.repo = PostsRepository(self.url)
        self.sessions = BrowserSessionsRepository(self.url)
        with psycopg.connect(self.url) as conn, conn.cursor() as cur:
            delete_scratch_sources(cur)
            cur.execute("DELETE FROM browser_sessions")
            self.source_id = insert_scratch_source(cur, platform="reddit")
            conn.commit()
        self.source = {"id": self.source_id, "platform": "reddit", "handle_or_url": SUB, "settings": {}}
        self.clock = [NOW]

    def tearDown(self):
        with psycopg.connect(self.url) as conn, conn.cursor() as cur:
            delete_scratch_sources(cur)
            cur.execute("DELETE FROM browser_sessions")
            conn.commit()

    def _kind(self, browser: FakeBrowser) -> reddit.RedditKind:
        return reddit.RedditKind(FakeHttp(), browser=browser, sessions=self.sessions,
                                 known_ids=self.repo.recent_external_ids, now=lambda: self.clock[0])

    def _save(self, posts: list) -> list:
        with psycopg.connect(self.url) as conn, conn.cursor() as cur:
            saved = [self.repo.upsert_post(cur, post, self.source_id) for post in posts]
            conn.commit()
        return saved

    def _rows(self) -> dict:
        with psycopg.connect(self.url) as conn, conn.cursor() as cur:
            cur.execute("""SELECT p.external_id, p.metadata, p.content_html, pp.author FROM posts p
                           LEFT JOIN post_parts pp ON pp.post_id = p.id WHERE p.source_id = %s""", (self.source_id,))
            return {row[0]: {"metadata": row[1], "html": row[2], "author": row[3]} for row in cur.fetchall()}

    async def test_a_round_then_an_overlapping_round(self):
        first = FakeBrowser(statuses=[_status()], listings=[_listing(RECORDS[2:])])
        posts = await self._kind(first).fetch_latest(self.source, 50)
        self.assertEqual(first.calls[1], ("listing", "reddit", "https://www.reddit.com/r/examplesub/new/", [],
                                          reddit.FIRST_ROUND_SCROLLS))
        self.assertEqual([inserted for _, inserted in self._save(posts)], [True] * 5)
        rows = self._rows()
        self.assertEqual(rows["ex4"]["author"], "reader_four")
        self.assertEqual(rows["ex4"]["metadata"]["reddit"]["points"], 23)
        self.assertEqual(self.sessions.get("reddit").account, "test_reader")

        # 2.5 h later: one new post on top, the known ones with more points; the service stopped at the first known
        self.clock[0] = NOW + timedelta(hours=2, minutes=30)
        again = [RECORDS[1], _scored(RECORDS[2], 52, 14), _scored(RECORDS[3], 30, 9)]
        second = FakeBrowser(statuses=[_status()], listings=[_listing(again, stopped_at_known=True, scrolls=0)])
        posts = await self._kind(second).fetch_latest(self.source, 50)
        listing = second.calls[1]
        self.assertEqual(listing[4], reddit.ROUND_SCROLLS)
        self.assertEqual(set(listing[3]), {"t3_ex5", "t3_ex4", "t3_ex3", "t3_ex2", "t3_ex1"})
        self.assertEqual([inserted for _, inserted in self._save(posts)], [True, False, False])
        rows = self._rows()
        self.assertEqual(len(rows), 6)
        self.assertEqual(rows["ex5"]["metadata"]["reddit"]["points"], 52)
        self.assertEqual([s["points"] for s in rows["ex5"]["metadata"]["sightings"]], [40, 52])
        self.assertEqual([s["points"] for s in rows["ex3"]["metadata"]["sightings"]], [310])   # not seen again

    async def test_a_post_seen_three_times_has_three_sightings_and_one_row(self):
        for hours, points in ((0, 95), (3, 120), (6, 160)):
            self.clock[0] = NOW + timedelta(hours=hours)
            browser = FakeBrowser(statuses=[_status()], listings=[_listing([_scored(RECORDS[1], points, points // 2)])])
            self._save(await self._kind(browser).fetch_latest(self.source, 50))
        self._save(await self._kind(browser).fetch_latest(self.source, 50))   # the same sighting saved twice
        rows = self._rows()
        self.assertEqual(list(rows), ["ex6"])
        meta = rows["ex6"]["metadata"]
        self.assertEqual((meta["reddit"]["points"], meta["reddit"]["comments"]), (160, 80))
        self.assertEqual([(s["points"], s["seen_at"]) for s in meta["sightings"]],
                         [(95, NOW.isoformat()), (120, (NOW + timedelta(hours=3)).isoformat()),
                          (160, (NOW + timedelta(hours=6)).isoformat())])
        self.assertIn("<table>", rows["ex6"]["html"])
        self.assertNotIn("<script", rows["ex6"]["html"])

    async def test_a_limited_answer_stops_the_round_and_the_next_asks_nothing(self):
        until = (NOW + timedelta(hours=1)).timestamp()
        browser = FakeBrowser(statuses=[_status()], listings=[{"state": "limited", "until": until, "reason": "429",
                                                               "records": [], "requests": 3, "actions": 1}])
        with self.assertRaises(BrowserLimited) as raised:
            await self._kind(browser).fetch_latest(self.source, 50)
        self.assertTrue(raised.exception.limiting)
        kept = self.sessions.get("reddit")
        self.assertEqual((kept.paused_until.timestamp(), kept.pause_reason), (until, "429"))
        idle = FakeBrowser(statuses=[_status()], listings=[_listing(RECORDS)])
        self.clock[0] = NOW + timedelta(minutes=30)
        with self.assertRaises(KindUnavailable):
            await self._kind(idle).fetch_latest(self.source, 50)
        self.assertEqual(idle.calls, [])
        self.clock[0] = NOW + timedelta(hours=1, minutes=1)   # the pause is over
        self.assertEqual(len(await self._kind(idle).fetch_latest(self.source, 50)), len(RECORDS))

    async def test_a_spent_budget_waits_for_the_next_day(self):
        tomorrow = datetime(2026, 11, 30, tzinfo=timezone.utc).timestamp()
        browser = FakeBrowser(statuses=[{"state": "limited", "until": tomorrow, "reason": "budget", "requests": 0,
                                         "actions": 0}])
        with self.assertRaises(BrowserLimited):
            await self._kind(browser).fetch_latest(self.source, 50)
        idle = FakeBrowser(statuses=[_status()], listings=[_listing(RECORDS)])
        self.clock[0] = NOW + timedelta(hours=11)
        with self.assertRaises(KindUnavailable):
            await self._kind(idle).fetch_latest(self.source, 50)
        self.assertEqual(idle.calls, [])

    async def test_a_full_window_is_a_skip_never_a_pause(self):
        # the pace's 10 minutes are full (2026-12-01): the round waits a tick; no pause, no error, nothing limited us
        until = (NOW + timedelta(minutes=4)).timestamp()
        browser = FakeBrowser(statuses=[_status()], listings=[{"state": "limited", "until": until, "reason": "window",
                                                               "records": [], "requests": 0, "actions": 0}])
        with self.assertRaises(KindUnavailable) as raised:
            await self._kind(browser).fetch_latest(self.source, 50)
        self.assertTrue(raised.exception.reason.startswith(reddit.READER_RESTING))
        kept = self.sessions.get("reddit")
        self.assertEqual((kept.paused_until, kept.last_error), (None, None))
        self.clock[0] = NOW + timedelta(minutes=5)
        later = FakeBrowser(statuses=[_status()], listings=[_listing(RECORDS)])
        self.assertEqual(len(await self._kind(later).fetch_latest(self.source, 50)), len(RECORDS))

    async def test_a_spent_hour_is_a_skip_never_a_pause(self):
        # 0303: the day's budget spread over its hours; this hour's share read, the round waits for the next hour
        until = (NOW + timedelta(minutes=40)).timestamp()
        for answer in ("statuses", "listings"):
            limited = {"state": "limited", "until": until, "reason": "hour", "records": [], "requests": 0,
                       "actions": 0}
            browser = FakeBrowser(statuses=[limited if answer == "statuses" else _status()],
                                  listings=[limited] if answer == "listings" else [])
            with self.assertRaises(KindUnavailable) as raised:
                await self._kind(browser).fetch_latest(self.source, 50)
            self.assertTrue(raised.exception.reason.startswith(reddit.READER_HOUR), answer)
            kept = self.sessions.get("reddit")
            self.assertEqual((kept.paused_until if kept else None, kept.last_error if kept else None), (None, None))

    async def test_a_login_window_open_is_a_skip_never_a_failure(self):
        browser = FakeBrowser(statuses=[_status()], listings=[{"state": "busy", "reason": "login open", "records": [],
                                                               "actions": 0, "requests": 0}])
        with self.assertRaises(KindUnavailable) as raised:
            await self._kind(browser).fetch_latest(self.source, 50)
        self.assertEqual(raised.exception.reason, reddit.LOGIN_OPEN)
        kept = self.sessions.get("reddit")
        self.assertEqual((kept.paused_until, kept.last_error), (None, None))   # no pause, no error kept

    async def test_logged_out_stops_after_one_call(self):
        browser = FakeBrowser(statuses=[{"state": "logged_out", "logged_in": False, "requests": 0, "actions": 0}],
                              listings=[_listing(RECORDS)])
        with self.assertRaises(KindUnavailable) as raised:
            await self._kind(browser).fetch_latest(self.source, 50)
        self.assertEqual(raised.exception.reason, reddit.LOG_IN_AGAIN)
        self.assertEqual(browser.calls, [("status", "reddit")])
        kept = self.sessions.get("reddit")
        self.assertEqual((kept.logged_in, kept.last_error), (False, "session: logged out"))
        self.clock[0] = NOW + timedelta(hours=1)
        idle = FakeBrowser(statuses=[_status()], listings=[_listing(RECORDS)])
        with self.assertRaises(KindUnavailable):
            await self._kind(idle).fetch_latest(self.source, 50)
        self.assertEqual(idle.calls, [])


if __name__ == "__main__":
    unittest.main()
