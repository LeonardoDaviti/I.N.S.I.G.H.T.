"""The browser service inside INSIGHT (0293, seam 1): one fake browser client (tests/_kind_fakes.FakeBrowser) replaces
the service; FakeHttp the network. Synthetic pages and made-up names only; nothing reaches any real site.

Slice 1, full text: a "needs script" read is rendered once and taken in full; a bot-wall 403 is rendered once; a
challenge is stored as challenged (a failed try, not read again for 7 days); 404/402/451, paywalled and plain 403
pages are never rendered, nor a post already full; a private address is refused before the browser is asked; a
limited browser is the HTTP client's limiting error; without the browser configured nothing changes.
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

from insight_core.db.repo_posts import FULL_TEXT_FLAG, PAGE_OUTCOME_KEY, PAGE_TRIES_KEY, PostsRepository
from insight_core.ingestion import browser as browser_mod, full_text
from insight_core.ingestion.browser import BrowserClient, BrowserLimited
from insight_core.ingestion.http import AddressGuard, AddressNotAllowed, HttpError
from insight_core.ingestion.kinds import bot_wall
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


if __name__ == "__main__":
    unittest.main()
