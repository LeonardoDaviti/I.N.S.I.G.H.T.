"""0301: INSIGHT names itself to the sites it reads, a site's stand-in feed for a refused reader names nothing, and
every feed-like kind names an unnamed source.

1. The User-Agent: the app, its version and the project's address (a generic "<name> Fetcher/1.0" gets stub feeds).
2. A feed answered from another address with one item, where the source holds more posts, is the site refusing the
   reader: the fetch fails saying so, nothing of it is stored and its title never becomes the name.
3. substack and page_watch give an unnamed source its own name, as generic_rss does; a set name is never asked.

No network: FakeHttp answers.
"""
from __future__ import annotations

import os
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

BACKEND_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(BACKEND_DIR))

from insight_core.ingestion import http as kind_http
from insight_core.ingestion.http import AddressMemory, KindHttp
from insight_core.ingestion.kinds import page_watch
from insight_core.ingestion.kinds.base import EmptyFetch, redirected_single, refused_feed, unnamed
from insight_core.ingestion.kinds.generic_rss import GenericRssKind
from insight_core.ingestion.kinds.page_watch import PageWatchKind
from insight_core.ingestion.kinds.substack import SubstackKind
from insight_core.tests import test_page_watch as pw
from insight_core.tests._kind_fakes import FakeHttp

NOW = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
FEED = "https://blog.example/feed/?atom"
STUB = "https://blog.example/stub/blocked.atom"


def atom(title: str, *entries: str) -> str:
    body = "".join(f"<entry><title>{t}</title><link href='https://blog.example/{i}'/><id>urn:{i}</id>"
                   f"<updated>2026-12-0{1 + i % 5}T00:00:00Z</updated><content>x</content></entry>"
                   for i, t in enumerate(entries))
    return f"<?xml version='1.0'?><feed xmlns='http://www.w3.org/2005/Atom'><title>{title}</title>{body}</feed>"


REAL = atom("Example Thoughts", "One", "Two", "Three")
REFUSAL = atom("Example Thoughts: Your feed reader has a problem", "Your feed reader User-Agent is generic")


def rss_source(posts: int = 40, **settings) -> dict:
    return {"id": "s1", "platform": "rss", "handle_or_url": FEED, "settings": dict(settings), "post_count": posts}


class UserAgentTests(unittest.TestCase):
    def test_it_names_the_app_its_version_and_the_project(self):
        agent = kind_http.insight_user_agent({"INSIGHT_VERSION": "Mark X v10.67 (Stealth)"})
        self.assertEqual(agent, f"INSIGHT/10.67 (feed reader; +{kind_http.PROJECT_URL})")
        self.assertTrue(kind_http.PROJECT_URL.startswith("https://"))
        self.assertNotIn("@", agent, "no e-mail address in the agent")

    def test_the_version_comes_from_the_stamp_else_the_checkout_else_dev(self):
        self.assertEqual(kind_http.app_version({"INSIGHT_VERSION": "v9.7"}), "9.7")
        checkout = (BACKEND_DIR.parent / "VERSION")
        if checkout.exists():
            self.assertRegex(kind_http.app_version({}), r"^\d+(\.\d+)+$")
        original = kind_http._VERSION_FILE
        kind_http._VERSION_FILE = Path("/nonexistent/VERSION")
        try:
            self.assertEqual(kind_http.app_version({}), "dev")
        finally:
            kind_http._VERSION_FILE = original

    def test_the_default_client_sends_it_and_rss_user_agent_still_replaces_it(self):
        with mock.patch.dict(os.environ):
            os.environ.pop("RSS_USER_AGENT", None)
            self.assertEqual(KindHttp().user_agent, kind_http.DEFAULT_USER_AGENT)
        with mock.patch.dict(os.environ, {"RSS_USER_AGENT": "Owner/1"}):
            self.assertEqual(KindHttp().user_agent, "Owner/1")
        self.assertTrue(kind_http.DEFAULT_USER_AGENT.startswith("INSIGHT/"))
        self.assertNotIn("Fetcher/1.0", kind_http.DEFAULT_USER_AGENT)
        self.assertEqual(KindHttp(user_agent="Mine/2").user_agent, "Mine/2")


class RefusedFeedRuleTests(unittest.TestCase):
    def test_a_redirect_to_a_one_item_feed_where_posts_are_stored_is_a_refusal(self):
        line = refused_feed(FEED, STUB, 1, 40)
        self.assertIn("refuses our reader", line)
        self.assertIn(STUB, line)

    def test_what_is_no_refusal(self):
        self.assertIsNone(refused_feed(FEED, FEED, 1, 40), "the feed's own address: a quiet feed of one item")
        self.assertIsNone(refused_feed(FEED, STUB, 12, 40), "a feed that moved keeps its items")
        self.assertIsNone(refused_feed(FEED, STUB, 1, 1), "a new source is not judged")
        self.assertIsNone(refused_feed(FEED, None, 1, 40), "no known landing: nothing to compare")
        self.assertIsNone(refused_feed("https://blog.example/feed", "https://blog.example/feed/", 1, 40),
                          "the same address written another way is no redirect")

    def test_a_redirected_one_item_feed_never_names(self):
        self.assertTrue(redirected_single(FEED, STUB, 1))
        self.assertFalse(redirected_single(FEED, STUB, 2))

    def test_unnamed(self):
        self.assertTrue(unnamed({"settings": {}}))
        self.assertTrue(unnamed({"settings": {"display_name": "  "}}))
        self.assertTrue(unnamed({}))
        self.assertFalse(unnamed({"settings": {"display_name": "Mine"}}))


class RefusedFeedFetchTests(unittest.IsolatedAsyncioTestCase):
    async def fetch(self, source: dict, body: str, landed: str):
        kind = GenericRssKind(FakeHttp({FEED: body}, redirects={FEED: landed}))
        return await kind.fetch_latest(source, 20, memory=AddressMemory(now=NOW))

    async def test_the_stand_in_fails_the_fetch_and_stores_nothing(self):
        with self.assertRaises(EmptyFetch) as caught:
            await self.fetch(rss_source(), REFUSAL, STUB)
        self.assertIn("refuses our reader", str(caught.exception))

    async def test_a_new_unnamed_source_takes_no_name_from_a_stand_in(self):
        got = await self.fetch(rss_source(posts=0), REFUSAL, STUB)
        self.assertIsNone(got.title)

    async def test_the_real_feed_names_and_stores(self):
        got = await self.fetch(rss_source(posts=0), REAL, FEED)
        self.assertEqual(got.title, "Example Thoughts")
        self.assertEqual(len(got), 3)
        moved = await self.fetch(rss_source(), REAL, "https://blog.example/new/feed.atom")
        self.assertEqual(len(moved), 3, "a moved feed with its items is read as before")

    async def test_a_one_item_feed_at_its_own_address_is_read(self):
        got = await self.fetch(rss_source(), atom("Example Thoughts", "Only"), FEED)
        self.assertEqual(len(got), 1)


SUB = "https://example.substack.com"
SUB_ARCHIVE = f"{SUB}/api/v1/archive?sort=new&limit=1"


def substack_http(feed: str | Exception | None = None) -> FakeHttp:
    import json
    item = {"id": 1, "slug": "free", "audience": "everyone", "wordcount": 3, "title": "Free", "subtitle": "",
            "post_date": "2026-12-05T02:50:52.764Z", "canonical_url": f"{SUB}/p/free", "body_html": None}
    responses = {SUB_ARCHIVE: json.dumps([item]),
                 f"{SUB}/api/v1/posts/free": json.dumps({**item, "body_html": "<p>one two three</p>"})}
    if feed is not None:
        responses[f"{SUB}/feed"] = feed
    return FakeHttp(responses)


def substack_source(**settings) -> dict:
    return {"id": "s1", "platform": "rss", "handle_or_url": f"{SUB}/", "settings": dict(settings)}


class SubstackNameTests(unittest.IsolatedAsyncioTestCase):
    async def test_an_unnamed_publication_takes_its_feed_title(self):
        http = substack_http(atom("Example Letters", "Free"))
        got = await SubstackKind(http, sid="").fetch_latest(substack_source(), 1)
        self.assertEqual(len(got), 1)
        self.assertEqual(got.title, "Example Letters")

    async def test_a_named_publication_asks_nothing_more(self):
        http = substack_http(atom("Example Letters", "Free"))
        got = await SubstackKind(http, sid="").fetch_latest(substack_source(display_name="Mine"), 1)
        self.assertIsNone(got.title)
        self.assertNotIn(f"{SUB}/feed", http.requests)

    async def test_a_feed_that_does_not_answer_costs_no_post(self):
        got = await SubstackKind(substack_http(), sid="").fetch_latest(substack_source(), 1)
        self.assertEqual(len(got), 1)
        self.assertIsNone(got.title)

    async def test_the_feed_read_instead_of_the_archive_is_not_read_twice(self):
        import json
        feed = (f"<?xml version='1.0'?><rss version='2.0'><channel><title>Example Letters</title><item><title>Free"
                f"</title><link>{SUB}/p/free</link><pubDate>Sat, 05 Dec 2026 02:50:52 +0000</pubDate>"
                "<description>one two three</description></item></channel></rss>")
        http = FakeHttp({SUB_ARCHIVE: ValueError("HTTP 500 while fetching"), f"{SUB}/feed": feed,
                         f"{SUB}/api/v1/posts/free": json.dumps({"slug": "free", "title": "Free",
                                                                  "canonical_url": f"{SUB}/p/free",
                                                                  "post_date": "2026-12-05T02:50:52Z",
                                                                  "body_html": "<p>one two three</p>"})})
        got = await SubstackKind(http, sid="").fetch_latest(substack_source(), 1)
        self.assertEqual(got.title, "Example Letters")
        self.assertEqual(http.requests.count(f"{SUB}/feed"), 1)


class PageWatchNameTests(unittest.TestCase):
    def setUp(self):
        page_watch.SKIPPED.clear()
        self.addCleanup(page_watch.SKIPPED.clear)

    def fetch(self, source: dict, listing: str = pw.NEWS_PAGE):
        import asyncio
        kind = PageWatchKind(FakeHttp(pw.anthropic(**{pw.LISTING: listing})), stored_urls=lambda urls: set())
        return asyncio.run(kind.fetch_latest(source, 2))

    def test_an_unnamed_page_takes_its_site_name(self):
        listing = pw.NEWS_PAGE.replace("<title>", '<meta property="og:site_name" content="Anthropic"/><title>', 1)
        self.assertEqual(self.fetch(pw.source(prefix="/news/"), listing).title, "Anthropic")

    def test_else_its_title(self):
        self.assertEqual(self.fetch(pw.source(prefix="/news/")).title, "Newsroom \\ Anthropic")

    def test_a_named_page_is_not_renamed(self):
        named = pw.source(prefix="/news/")
        named["settings"]["display_name"] = "Mine"
        self.assertIsNone(self.fetch(named).title)


if __name__ == "__main__":
    unittest.main()
