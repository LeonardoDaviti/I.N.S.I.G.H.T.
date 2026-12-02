"""page_watch (0028): a page without a feed, followed through its links and the sitemap. Fixtures trimmed from
https://www.anthropic.com/news, its robots.txt, sitemap.xml, one article and one category page.
"""
from __future__ import annotations

import asyncio
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Tuple
from unittest import mock

BACKEND_DIR = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(BACKEND_DIR))

import main
from insight_core.ingestion.http import HttpError
from insight_core.ingestion.kinds import KindRegistry, page_watch
from insight_core.ingestion.kinds.base import RateLimit
from insight_core.ingestion.kinds.page_watch import PageWatchKind, infer_prefix, preview
from insight_core.services import registry as services_registry
from insight_core.tests._asgi import call
from insight_core.tests._kind_fakes import FakeHttp

SITE = "https://www.anthropic.com"
LISTING = f"{SITE}/news"
PARAGRAPH = "<p>" + "Distillation attacks harvest a model's outputs to train a copy of it. " * 12 + "</p>"

NEWS_PAGE = f"""<!DOCTYPE html><html><head><title>Newsroom \\ Anthropic</title>
<link rel="canonical" href="{SITE}/news"/></head><body>
<nav><a href="/">Home</a><a href="/claude-opus-5-5">Claude Opus</a><a href="#main-content">Skip</a></nav>
<main><h1>Newsroom</h1>
<a href="/news/announcements">Announcements</a>
<a href="/news/public-benefit-fund"><h3>Public benefit fund</h3></a><a href="/news/announcements">Announcements</a>
<a href="/news/distillation-defenses#top">Distillation defenses</a>
<a href="https://www.anthropic.com/news/s1-sec/">S-1</a>
<a href="/news/public-benefit-fund">Public benefit fund again</a>
<a href="https://example.com/news/elsewhere">Elsewhere</a>
</main></body></html>"""

ROBOTS = f"User-Agent: *\nAllow: /\n\nSitemap: {SITE}/sitemap.xml\n"


def url_entry(path: str, lastmod: str) -> str:
    return f"<url><loc>{SITE}{path}</loc><lastmod>{lastmod}</lastmod></url>"


SITEMAP = ('<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
           + url_entry("/", "2026-10-21T19:10:47.000Z")
           + url_entry("/careers", "2026-10-20T00:00:00.000Z")
           + url_entry("/news", "2026-10-14T00:00:00.000Z")
           + url_entry("/news/100k-context-windows", "2026-10-14T00:00:00.000Z")
           + url_entry("/news/announcements", "2026-10-14T00:00:00.000Z")
           + url_entry("/news/claude-2", "2026-10-16T00:00:00.000Z")
           + url_entry("/news/distillation-defenses", "2026-10-14T00:00:00.000Z")
           + url_entry("/news/s1-sec", "2026-10-14T00:00:00.000Z")
           + url_entry("/news/public-benefit-fund", "2026-10-14T00:00:00.000Z")
           + "</urlset>")


def article(title: str, published: str | None = None, *, og_type: str = "article", body: str = PARAGRAPH) -> str:
    meta = f'<meta property="article:published_time" content="{published}"/>' if published else ""
    return (f'<!DOCTYPE html><html><head><title>{title} \\ Anthropic</title>'
            f'<meta property="og:title" content="{title}"/><meta property="og:type" content="{og_type}"/>'
            f'<meta property="og:image" content="https://www-cdn.anthropic.com/images/{title[:4]}.jpg"/>{meta}'
            f'</head><body><nav><a href="/news">News</a></nav><article><h1>{title}</h1>{body}</article>'
            '<footer><p>Footer</p></footer></body></html>')


CATEGORY = article("Announcements", og_type="website",
                   body="".join(f'<a href="/news/x{n}"><p>An article teaser number {n} with words.</p></a>' for n in range(40)))
JS_SHELL = '<!DOCTYPE html><html><head><title>Pipecraft</title></head><body><div id="root"></div><script src="/app.js"></script></body></html>'


def anthropic(**overrides) -> dict:
    responses = {
        LISTING: NEWS_PAGE,
        f"{SITE}/robots.txt": ROBOTS,
        f"{SITE}/sitemap.xml": SITEMAP,
        f"{SITE}/news/announcements": CATEGORY,
        f"{SITE}/news/public-benefit-fund": article("Public benefit fund", "2026-10-22T00:00:00.000Z"),
        f"{SITE}/news/distillation-defenses": article("Strengthening our defenses against distillation attacks",
                                                      "2026-10-12T00:00:00.000Z"),
        f"{SITE}/news/s1-sec": article("Anthropic files S-1", "2026-10-20T00:00:00.000Z"),
        f"{SITE}/news/claude-2": article("Claude 2", "2023-07-11T00:00:00.000Z"),
        f"{SITE}/news/100k-context-windows": article("100K context windows"),   # no page date
    }
    responses.update(overrides)
    return responses


def source(**settings) -> dict:
    return {"id": "s1", "platform": "rss", "handle_or_url": LISTING, "settings": {"page_watch": settings}}


def run(coro):
    return asyncio.run(coro)


class PrefixTests(unittest.TestCase):
    def test_the_listing_path_is_the_prefix(self):
        self.assertEqual(infer_prefix(f"{SITE}/news", []), "/news/")
        self.assertEqual(infer_prefix(f"{SITE}/blog/", []), "/blog/")

    def test_a_site_root_takes_the_most_common_first_segment_of_its_deep_links(self):
        links = [f"{SITE}/posts/a", f"{SITE}/posts/b", f"{SITE}/about", f"{SITE}/tags/x", "https://x.example/p/q/r"]
        self.assertEqual(infer_prefix(f"{SITE}/", links), "/posts/")
        self.assertEqual(infer_prefix(f"{SITE}/", [f"{SITE}/about"]), "/")

    def test_one_deep_link_is_no_section(self):
        """A site whose pages sit at its root and whose one deep link is its CDN's: the whole site is watched."""
        links = [f"{SITE}/orbs.html", f"{SITE}/voice.html", f"{SITE}/cdn-cgi/l/email-protection",
                 f"{SITE}/cdn-cgi/l/email-protection#x"]
        self.assertEqual(infer_prefix(f"{SITE}/", links), "/")


class PageWatchKindTests(unittest.TestCase):
    def setUp(self):
        page_watch.SKIPPED.clear()
        self.addCleanup(page_watch.SKIPPED.clear)

    def kind(self, responses=None, stored=()):
        self.http = FakeHttp(responses or anthropic())
        self.lookups = []

        def stored_urls(urls):
            self.lookups.append(list(urls))
            return set(stored) & set(urls)

        return PageWatchKind(self.http, stored_urls=stored_urls)

    def test_matches_only_on_the_setting_and_the_registry_resolves_it_first(self):
        kind = self.kind()
        self.assertTrue(kind.matches(source()))
        self.assertFalse(kind.matches({"platform": "rss", "handle_or_url": LISTING, "settings": {}}))
        registry = KindRegistry.default(self.http, None)
        self.assertEqual(registry.resolve(source(prefix="/news/")).name, "page_watch")
        self.assertEqual(registry.resolve({"platform": "rss", "handle_or_url": "https://gwern.net",
                                           "settings": {"page_watch": {}}}).name, "page_watch")

    def test_fetch_reads_listing_links_in_page_order_then_the_sitemap_by_lastmod(self):
        kind = self.kind()
        posts = run(kind.fetch_latest(source(prefix="/news/"), 10))
        self.assertEqual([post["url"] for post in posts], [
            f"{SITE}/news/public-benefit-fund", f"{SITE}/news/distillation-defenses", f"{SITE}/news/s1-sec",
            f"{SITE}/news/claude-2", f"{SITE}/news/100k-context-windows",
        ])
        # Robots named the sitemap; other hosts, the listing itself and fragments are left out.
        self.assertEqual(self.http.requests[:3], [LISTING, f"{SITE}/robots.txt", f"{SITE}/sitemap.xml"])
        self.assertNotIn("https://example.com/news/elsewhere", self.http.requests)
        self.assertEqual(self.http.requests.count(f"{SITE}/news/public-benefit-fund"), 1)
        # A pause between two article pages, none before the first.
        self.assertEqual(self.http.sleeper.calls, [kind.PAGE_DELAY_SECONDS] * 5)

    def test_one_article_in_full_with_the_page_date(self):
        posts = run(self.kind().fetch_latest(source(), 3))
        post = next(p for p in posts if p["url"].endswith("distillation-defenses"))
        self.assertEqual(post["title"], "Strengthening our defenses against distillation attacks")
        self.assertEqual(post["date"], datetime(2026, 10, 12, tzinfo=timezone.utc))   # not lastmod 10-14
        self.assertIn("Distillation attacks harvest", post["content"])
        self.assertNotIn("Footer", post["content"])
        self.assertEqual(post["media_urls"], ["https://www-cdn.anthropic.com/images/Stre.jpg"])
        self.assertEqual(post["platform"], "rss")
        self.assertEqual(post["source"], LISTING)
        # how well the page was read (0032), next to the kind's name
        self.assertEqual(post["metadata"], {"adapter": "page_watch", "page_read": {
            "page_images": 0, "kept_images": 0, "text_chars": len(post["content"]), "short_opening": False}})

    def test_the_title_loses_the_site_suffix(self):
        site_named = (f'<meta property="og:title" content="Voxtral 3: Speech &amp; Voice | Mistral">'
                      f'<meta property="og:site_name" content="Mistral">'
                      f'<meta property="article:published_time" content="2026-10-22T09:00:00+02:00"><article>{PARAGRAPH}</article>')
        title_tag = f'<title>Claude 2 \\ Anthropic</title><time datetime="2023-07-11">July</time><article>{PARAGRAPH}</article>'
        kept = (f'<meta property="og:title" content="Claude 2 - the next model"><time datetime="2023-07-11">July</time>'
                f'<article>{PARAGRAPH}</article>')
        responses = {**anthropic(), f"{SITE}/news/s1-sec": site_named, f"{SITE}/news/claude-2": title_tag,
                     f"{SITE}/news/100k-context-windows": kept}
        titles = {p["url"].rsplit("/", 1)[1]: p["title"] for p in run(self.kind(responses).fetch_latest(source(), 10))}
        self.assertEqual(titles["s1-sec"], "Voxtral 3: Speech & Voice")
        self.assertEqual(titles["claude-2"], "Claude 2")
        self.assertEqual(titles["100k-context-windows"], "Claude 2 - the next model")

    def test_an_og_title_that_names_the_site_or_repeats_the_title_tag(self):
        # vuzix.com's blog: og:title is the shop's name; lesswrong.com: og:title is the <title>.
        shop = ('<meta property="og:site_name" content="Vuzix Corporation"><meta property="og:title" content="Vuzix Corporation">'
                "<title>How AI Workers Help &ndash; Vuzix Corporation</title>")
        same = ('<meta property="og:title" content="AGI Ruin: A List of Lethalities — LessWrong">'
                "<title>AGI Ruin: A List of Lethalities — LessWrong</title>")
        self.assertEqual(page_watch.page_title(shop, "https://www.vuzix.com/blogs/x"), "How AI Workers Help")
        self.assertEqual(page_watch.page_title(same, "https://www.lesswrong.com/posts/x"), "AGI Ruin: A List of Lethalities")

    def test_a_page_without_a_date_of_its_own_takes_the_lastmod(self):
        posts = run(self.kind().fetch_latest(source(), 10))
        undated = next(p for p in posts if p["url"].endswith("100k-context-windows"))
        self.assertEqual(undated["date"], datetime(2026, 10, 14, tzinfo=timezone.utc))

    def test_a_page_dated_only_in_its_text_is_an_article_and_two_dates_are_not(self):
        # ai.meta.com's articles have no date metadata and no og:type, only "June 29, 2026" on the page.
        plain = ('<html><head><title>Brain2Qwerty | Meta AI</title></head><body><p>June 29, 2026</p>'
                 f'<article><h1>Brain2Qwerty</h1>{PARAGRAPH}</article></body></html>')
        listing = plain.replace("June 29, 2026", "June 29, 2026</p><p>May 2, 2026")
        kind = self.kind(anthropic(**{f"{SITE}/news/public-benefit-fund": plain, f"{SITE}/news/s1-sec": listing}))
        posts = {post["url"]: post for post in run(kind.fetch_latest(source(prefix="/news/"), 10))}
        self.assertEqual(posts[f"{SITE}/news/public-benefit-fund"]["date"], datetime(2026, 6, 29, tzinfo=timezone.utc))
        self.assertNotIn(f"{SITE}/news/s1-sec", posts)

    def test_a_tag_page_of_dated_cards_is_no_post_but_one_time_tag_dates_one(self):
        cards = "".join(f'<div><time datetime="2026-10-{n + 10}">Oct {n + 10}</time>{PARAGRAPH}</div>' for n in range(8))
        tag_page = f"<html><head><title>Agents | Blog</title></head><body><main>{cards}</main></body></html>"
        one = f'<html><head><title>One</title></head><body><article><time datetime="2026-10-03">x</time>{PARAGRAPH}</article></body></html>'
        same = one.replace("</article>", '<time datetime="2026-10-03">again</time></article>')
        kind = self.kind(anthropic(**{f"{SITE}/news/public-benefit-fund": tag_page, f"{SITE}/news/s1-sec": one,
                                      f"{SITE}/news/claude-2": same}))
        posts = {post["url"]: post for post in run(kind.fetch_latest(source(prefix="/news/"), 10))}
        self.assertNotIn(f"{SITE}/news/public-benefit-fund", posts)
        self.assertEqual(posts[f"{SITE}/news/s1-sec"]["date"], datetime(2026, 10, 3, tzinfo=timezone.utc))
        self.assertEqual(posts[f"{SITE}/news/claude-2"]["date"], datetime(2026, 10, 3, tzinfo=timezone.utc))

    def test_a_category_page_is_no_post_and_is_not_read_again(self):
        # A run builds its own registry, so each fetch has a fresh kind (ingestion.default_runner).
        run(self.kind().fetch_latest(source(), 10))
        self.assertIn(f"{SITE}/news/announcements", self.http.requests)
        run(self.kind().fetch_latest(source(), 10))
        self.assertNotIn(f"{SITE}/news/announcements", self.http.requests)

    def test_a_failed_page_is_read_again_only_the_next_day(self):
        broken = anthropic(**{f"{SITE}/news/s1-sec": ValueError("HTTP 404")})
        with mock.patch.object(page_watch.time, "monotonic", return_value=1000.0):
            run(self.kind(broken).fetch_latest(source(), 10))
            run(self.kind(broken).fetch_latest(source(), 10))
            self.assertNotIn(f"{SITE}/news/s1-sec", self.http.requests)
        with mock.patch.object(page_watch.time, "monotonic", return_value=1000.0 + page_watch.FAILED_RETRY_S):
            posts = run(self.kind().fetch_latest(source(), 10))
        self.assertIn(f"{SITE}/news/s1-sec", [p["url"] for p in posts])

    def test_pages_that_are_no_post_do_not_use_up_the_limit(self):
        categories = [f"/news/topic-{n}" for n in range(8)]
        listing = NEWS_PAGE.replace("<main>", "<main>" + "".join(f'<a href="{path}">Topic</a>' for path in categories))
        responses = anthropic(**{LISTING: listing, **{f"{SITE}{path}": CATEGORY for path in categories}})
        posts = run(self.kind(responses).fetch_latest(source(), 1))
        self.assertEqual([p["url"] for p in posts], [f"{SITE}/news/public-benefit-fund"])
        # Bounded all the same: at most SKIP_READS pages that are no post.
        page_watch.SKIPPED.clear()
        many = [f"/news/topic-{n}" for n in range(page_watch.SKIP_READS + 3)]
        listing = NEWS_PAGE.replace("<main>", "<main>" + "".join(f'<a href="{path}">Topic</a>' for path in many))
        responses = anthropic(**{LISTING: listing, **{f"{SITE}{path}": CATEGORY for path in many}})
        self.assertEqual(run(self.kind(responses).fetch_latest(source(), 1)), [])
        self.assertEqual(sum("/news/topic-" in url for url in self.http.requests), page_watch.SKIP_READS)

    def test_stored_urls_are_not_read_and_the_limit_counts_posts(self):
        kind = self.kind(stored=[f"{SITE}/news/public-benefit-fund", f"{SITE}/news/s1-sec"])
        posts = run(kind.fetch_latest(source(), 2))
        self.assertEqual([p["url"] for p in posts], [f"{SITE}/news/distillation-defenses", f"{SITE}/news/claude-2"])
        self.assertNotIn(f"{SITE}/news/s1-sec", self.http.requests)
        self.assertIn(f"{SITE}/news/s1-sec", self.lookups[0])

    def test_without_robots_the_sitemap_is_looked_for_at_its_usual_address(self):
        responses = anthropic()
        del responses[f"{SITE}/robots.txt"]
        posts = run(self.kind(responses).fetch_latest(source(), 10))
        self.assertIn(f"{SITE}/news/claude-2", [p["url"] for p in posts])

    def test_a_sitemap_index_is_followed(self):
        index = (f'<?xml version="1.0"?><sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
                 f"<sitemap><loc>{SITE}/sitemap-old.xml.gz</loc></sitemap>"
                 f"<sitemap><loc>{SITE}/sitemap-news.xml</loc></sitemap></sitemapindex>")
        responses = anthropic(**{f"{SITE}/sitemap.xml": index, f"{SITE}/sitemap-news.xml": SITEMAP})
        posts = run(self.kind(responses).fetch_latest(source(), 10))
        self.assertIn(f"{SITE}/news/claude-2", [p["url"] for p in posts])
        self.assertNotIn(f"{SITE}/sitemap-old.xml.gz", self.http.requests)

    def test_a_malformed_link_is_skipped(self):
        listing = NEWS_PAGE.replace("<main>", '<main><a href="http://[x/">Broken</a>')
        robots = ROBOTS + "Sitemap: http://[x/sitemap.xml\n"
        sitemap = SITEMAP.replace("</urlset>", "<url><loc>http://[x/news/y</loc></url></urlset>")
        posts = run(self.kind(anthropic(**{LISTING: listing, f"{SITE}/robots.txt": robots,
                                           f"{SITE}/sitemap.xml": sitemap})).fetch_latest(source(), 10))
        self.assertEqual(len(posts), 5)

    def test_a_sitemap_is_read_up_to_its_cap_and_a_cut_off_one_keeps_its_first_entries(self):
        cap = SITEMAP.index("/news/claude-2") + 80      # cut inside the next <url>
        with mock.patch.object(page_watch, "SITEMAP_MAX_BYTES", cap):
            inspection = run(self.kind().inspect(source()))
        self.assertEqual(self.http.byte_caps[f"{SITE}/sitemap.xml"], cap)
        self.assertEqual(inspection.raw["sitemap_urls"], 3)     # 100k-context-windows, announcements, claude-2

    def test_a_failing_article_page_is_skipped_but_a_limiting_one_stops_the_fetch(self):
        posts = run(self.kind(anthropic(**{f"{SITE}/news/s1-sec": ValueError("HTTP 404")})).fetch_latest(source(), 10))
        self.assertNotIn(f"{SITE}/news/s1-sec", [p["url"] for p in posts])
        page_watch.SKIPPED.clear()
        limited = anthropic(**{f"{SITE}/news/s1-sec": HttpError("HTTP 429", status=429)})
        with self.assertRaises(HttpError):
            run(self.kind(limited).fetch_latest(source(), 10))

    def test_inspect_reports_the_section(self):
        inspection = run(self.kind().inspect(source()))
        self.assertEqual(inspection.available_posts, 6)
        self.assertEqual(inspection.raw["prefix"], "/news/")
        self.assertEqual(inspection.raw["sitemap_urls"], 6)

    def test_archive_covers_the_section_one_page_each_and_resumes(self):
        kind = self.kind()
        rate = kind.profile.rate_limit()
        pages = run(self._pages(kind, source(), 100, None, rate))
        self.assertEqual(len(pages), 6)
        posts = [post for page in pages for post in page.posts]
        self.assertEqual(len(posts), 5)            # the category page is no post
        self.assertEqual(pages[-1].checkpoint["next_index"], 6)
        self.assertTrue(kind.checkpoint_resumable(pages[2].checkpoint))
        self.assertIsNone(run(kind.start_checkpoint(source(), {"post_count": 5})))

        self.http.requests.clear()
        resumed = run(self._pages(kind, source(), 100, pages[3].checkpoint, rate))
        self.assertEqual([p.posts[0]["url"] for p in resumed], [f"{SITE}/news/claude-2", f"{SITE}/news/100k-context-windows"])
        self.assertEqual(resumed[-1].checkpoint["collected_posts"], 5)

    @staticmethod
    async def _pages(kind, src, target, checkpoint, rate: RateLimit):
        return [page async for page in kind.archive_pages(src, target, checkpoint, rate)]


class PreviewTests(unittest.TestCase):
    def test_preview_counts_the_articles_and_reads_the_first_five(self):
        http = FakeHttp(anthropic())
        result = run(preview(http, "www.anthropic.com/news"))
        self.assertEqual((result["prefix"], result["found"], result["sitemap"]), ("/news/", 6, True))
        self.assertEqual([item["title"] for item in result["items"]], [
            "Public benefit fund", "Strengthening our defenses against distillation attacks", "Anthropic files S-1",
            "Claude 2", "100K context windows",
        ])
        self.assertEqual(result["items"][0], {"url": f"{SITE}/news/public-benefit-fund", "title": "Public benefit fund",
                                              "published_at": "2026-10-22T00:00:00+00:00"})

    def test_a_redirected_listing_takes_the_prefix_of_where_it_landed(self):
        # deepmind.google/discover/blog/ -> /blog/, groq.com/news -> /blog
        moved = NEWS_PAGE.replace('href="/news/', 'href="/blog/').replace(f"{SITE}/news/s1-sec/", f"{SITE}/blog/s1-sec/")
        responses = {f"{SITE}/blog": moved, f"{SITE}/robots.txt": "",
                     f"{SITE}/blog/public-benefit-fund": article("Public benefit fund", "2026-10-22T00:00:00.000Z")}
        http = FakeHttp(responses, redirects={LISTING: f"{SITE}/blog"})
        http.responses[LISTING] = moved
        result = run(preview(http, LISTING))
        self.assertEqual(result["prefix"], "/blog/")
        self.assertIn("Public benefit fund", [item["title"] for item in result["items"]])

    def test_a_sitemap_that_is_not_xml_is_no_sitemap(self):
        # a sitemap answered with bytes that aren't XML (compressed, no .gz name) must not fail the preview
        http = FakeHttp(anthropic(**{f"{SITE}/sitemap.xml": "\x1f\x8b\x08 not xml at all"}))
        result = run(preview(http, LISTING))
        self.assertEqual((result["prefix"], result["sitemap"]), ("/news/", False))
        self.assertGreater(result["found"], 0)

    def test_a_prefix_override_narrows_the_section(self):
        result = run(preview(FakeHttp(anthropic()), LISTING, "news/claude"))
        self.assertEqual((result["prefix"], result["found"]), ("/news/claude/", 0))

    def test_a_javascript_shell_has_no_readable_articles(self):
        site = "https://www.pipecraft.me"
        shell = JS_SHELL.replace("</body>", '<a href="/posts/one">One</a><a href="/posts/two">Two</a></body>')
        http = FakeHttp({f"{site}/": shell, f"{site}/posts/one": JS_SHELL, f"{site}/posts/two": JS_SHELL})
        result = run(preview(http, f"{site}/"))
        self.assertEqual((result["prefix"], result["found"], result["sitemap"], result["items"]), ("/posts/", 2, False, []))


EX = "https://www.example.com"
MENU = ('<header><a href="/">Home</a><a href="/pricing">Pricing</a><a href="/product/sales-engagement-suite">Suite</a>'
        '<a href="/resources/articles">Articles</a></header>'
        '<nav><a href="/solutions/for-revenue-teams-everywhere">Teams</a><a href="/about">About</a></nav>')
FOOTER = '<footer><a href="/careers">Careers</a><a href="/post/one-footer-link-here">Old post</a></footer>'
SLUGS = ("why-rates-rose-again", "how-we-plan-meetings", "the-quarter-in-review", "a-new-routing-engine")


def listing_page(*paths: str) -> str:
    cards = "".join(f'<a href="{path}"><h3>{path}</h3></a>' for path in paths)
    return f"<!DOCTYPE html><html><head><title>Listing</title></head><body>{MENU}<main>{cards}</main>{FOOTER}</body></html>"


def sitemap_of(*paths: str) -> str:
    return ('<?xml version="1.0" encoding="UTF-8"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
            + "".join(f"<url><loc>{EX}{path}</loc><lastmod>2026-10-0{n % 9 + 1}</lastmod></url>"
                      for n, path in enumerate(paths)) + "</urlset>")


def example_site(listing: str, page: str, sitemap: str = "", articles=()) -> dict:
    responses = {f"{EX}{listing}": page, f"{EX}/robots.txt": f"Sitemap: {EX}/sitemap.xml\n"}
    if sitemap:
        responses[f"{EX}/sitemap.xml"] = sitemap
    for n, path in enumerate(articles):
        responses[f"{EX}{path}"] = article(f"Article {n}", f"2026-10-{10 + n:02d}T00:00:00.000Z")
    return responses


class SectionPrefixTests(unittest.TestCase):
    """A listing page whose own path holds no articles is followed under its article links' section; the pages that
    work today keep the listing's path."""

    def preview(self, listing: str, page: str, sitemap: str = "", articles=(), prefix=None):
        self.http = FakeHttp(example_site(listing, page, sitemap, articles))
        return run(preview(self.http, f"{EX}{listing}", prefix))

    def test_a_listing_whose_articles_live_elsewhere_takes_their_section(self):
        posts = [f"/post/{slug}" for slug in SLUGS]
        result = self.preview("/resources/articles", listing_page(*posts),
                              sitemap_of("/", "/pricing", *posts, "/post/an-older-post-only-here"), posts)
        self.assertEqual((result["prefix"], result["found"], result["sitemap"]), ("/post/", 6, True))
        self.assertEqual(len(result["items"]), 4)
        self.assertEqual(self.http.requests.count(f"{EX}/sitemap.xml"), 1)   # read once for both prefixes

    def test_a_blog_listing_keeps_its_path(self):
        posts = [f"/blog/{slug}" for slug in SLUGS]
        result = self.preview("/blog", listing_page(*posts, *(f"/post/{slug}" for slug in SLUGS)), "", posts)
        self.assertEqual((result["prefix"], result["found"]), ("/blog/", 4))

    def test_a_news_listing_of_dated_paths_keeps_its_path(self):
        posts = [f"/news/2026/{slug}" for slug in SLUGS]
        result = self.preview("/news", listing_page(*posts), sitemap_of(*posts), posts)
        self.assertEqual((result["prefix"], result["found"]), ("/news/", 4))

    def test_a_listing_built_by_script_whose_sitemap_fills_its_path_keeps_it(self):
        # No article links under /news on the page; the sitemap has them: today's behaviour stays.
        news = [f"/news/{slug}" for slug in SLUGS]
        page = listing_page(*(f"/post/{slug}" for slug in SLUGS))
        result = self.preview("/news", page, sitemap_of(*news), news)
        self.assertEqual((result["prefix"], result["found"]), ("/news/", 4))

    def test_a_page_of_menu_links_keeps_its_path(self):
        menu = [f"/solutions/{slug}" for slug in SLUGS] + [f"/product/{slug}" for slug in SLUGS] + ["/pricing", "/about"]
        result = self.preview("/insights", listing_page(*menu))
        self.assertEqual((result["prefix"], result["found"]), ("/insights/", 0))

    def test_too_few_article_links_keep_the_path(self):
        result = self.preview("/insights", listing_page("/post/why-rates-rose-again", "/post/how-we-plan-meetings"))
        self.assertEqual(result["prefix"], "/insights/")

    def test_a_home_page_is_unchanged(self):
        posts = [f"/posts/{slug}" for slug in SLUGS]
        result = self.preview("/", listing_page(*posts), "", posts)
        self.assertEqual((result["prefix"], result["found"]), ("/posts/", 4))

    def test_the_owners_prefix_always_wins(self):
        posts = [f"/post/{slug}" for slug in SLUGS]
        result = self.preview("/resources/articles", listing_page(*posts), "", posts, prefix="resources/articles")
        self.assertEqual((result["prefix"], result["found"]), ("/resources/articles/", 0))

    def test_the_section_is_the_most_linked_and_a_tie_goes_to_the_first(self):
        from insight_core.ingestion.kinds.page_watch import section_prefix
        links = [f"{EX}/stories/{slug}" for slug in SLUGS[:3]] + [f"{EX}/post/{slug}" for slug in SLUGS[:3]]
        self.assertEqual(section_prefix(f"{EX}/resources", links), "/stories/")
        self.assertEqual(section_prefix(f"{EX}/resources", list(reversed(links))), "/post/")
        self.assertEqual(section_prefix(f"{EX}/resources", links + [f"{EX}/post/{SLUGS[3]}"]), "/post/")
        # Not article-shaped (one segment, a short slug), another site, or a menu section: no section.
        self.assertIsNone(section_prefix(f"{EX}/resources", [f"{EX}/{slug}" for slug in SLUGS]
                                         + [f"{EX}/post/{n}" for n in range(5)]
                                         + [f"https://other.example.org/post/{slug}" for slug in SLUGS]
                                         + [f"{EX}/tags/{slug}" for slug in SLUGS]))


class PreviewRouteTests(unittest.TestCase):
    def setUp(self):
        self.http = FakeHttp(anthropic())
        patcher = mock.patch.object(main, "FEED_FINDER_HTTP", self.http)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_the_route_shape(self):
        status, _, body = call(main.app, "POST", "/api/sources/page-watch/preview", json_body={"url": LISTING})
        self.assertEqual(status, 200)
        self.assertEqual(set(body), {"success", "prefix", "found", "sitemap", "items", "why", "gallery"})
        self.assertEqual((body["success"], body["prefix"], body["found"], len(body["items"])), (True, "/news/", 6, 5))

    def test_an_unreadable_page_is_an_error(self):
        status, _, body = call(main.app, "POST", "/api/sources/page-watch/preview",
                               json_body={"url": "https://nothing.example/"})
        self.assertGreaterEqual(status, 400)
        self.assertFalse(body.get("success", False))

    def test_the_sites_answer_stays_out_of_the_error(self):
        self.http.responses["https://secret.example/"] = HttpError(
            "HTTP 500 while fetching https://secret.example/: internal token abc123", status=500)
        status, _, body = call(main.app, "POST", "/api/sources/page-watch/preview",
                               json_body={"url": "https://secret.example/"})
        self.assertEqual(status, 400)
        self.assertNotIn("abc123", str(body))
        self.assertIn("HTTP 500", str(body))

    def test_only_http_and_https_pages_are_previewed(self):
        status, _, body = call(main.app, "POST", "/api/sources/page-watch/preview",
                               json_body={"url": "file:///etc/hostname"})
        self.assertEqual(status, 400)
        self.assertEqual(self.http.requests, [])


class AddPageWatchSourceTests(unittest.TestCase):
    def test_add_passes_settings_page_watch(self):
        added = {}

        def add_with_settings(platform, handle, *, settings=None, enabled=True):
            added.update(platform=platform, handle=handle, settings=settings)
            return {"source_id": "new", "handle": handle}

        fake = SimpleNamespace(sources=SimpleNamespace(add_with_settings=add_with_settings))
        self.addCleanup(services_registry.use, services_registry.use(fake))
        with mock.patch.object(main, "_export_sources_json"):
            status, _, _ = call(main.app, "POST", "/api/sources", json_body={
                "handle_or_url": LISTING, "display_name": "Anthropic News", "page_watch": {"prefix": "/news/"}})
        self.assertEqual(status, 200)
        self.assertEqual(added["settings"], {"display_name": "Anthropic News", "page_watch": {"prefix": "/news/"}})

    def test_the_setting_is_validated(self):
        from insight_core.services.sources_service import SourcesService

        self.assertEqual(SourcesService._valid_settings({"page_watch": {"prefix": "news"}}),
                         {"page_watch": {"prefix": "/news/"}})
        self.assertEqual(SourcesService._valid_settings({"page_watch": {}}), {"page_watch": {}})
        with self.assertRaises(ValueError):
            SourcesService._valid_settings({"page_watch": "yes"})


def paper(*metas: Tuple[str, str], body: str = "") -> str:
    """A fictional paper's page: its <meta name> tags, a title and an abstract."""
    tags = "".join(f'<meta name="{name}" content="{value}" />' for name, value in metas)
    return (f"<html><head><title>On Quiet Lattices of Imaginary Moss</title>{tags}</head>"
            f"<body><article><h1>On Quiet Lattices of Imaginary Moss</h1>{body}{PARAGRAPH}</article></body></html>")


def day(year: int, month: int, date: int) -> datetime:
    return datetime(year, month, date, tzinfo=timezone.utc)



class AddressAndFutureDateTests(unittest.TestCase):
    """The address's day ranks above a date written once on the page (a sponsor's or an event's), and no date more than
    a day ahead is a post's."""

    PAGE = ('<html><head><title>x</title><meta property="og:type" content="article"></head><body><article>'
            '<p>Some text.</p><aside>Join us on November 17, 2099 for the launch.</aside></article></body></html>')

    def test_the_address_day_beats_a_written_date(self):
        from insight_core.ingestion.kinds.page_watch import page_date
        got = page_date(self.PAGE, "https://blog.example/2025/Nov/5/a-post/")
        self.assertEqual(got.date().isoformat(), "2025-11-05")

    def test_a_future_written_date_is_no_date(self):
        from insight_core.ingestion.kinds.page_watch import page_date
        self.assertIsNone(page_date(self.PAGE, "https://blog.example/a-post/"))
        self.assertIsNone(page_date(self.PAGE))

    def test_a_future_meta_date_is_skipped_for_the_next_source(self):
        from insight_core.ingestion.kinds.page_watch import page_date
        page = ('<html><head><meta property="article:published_time" content="2099-01-01T00:00:00Z">'
                '<meta name="citation_date" content="2024/03/08"></head><body></body></html>')
        self.assertEqual(page_date(page).date().isoformat(), "2024-03-08")

    def test_a_structured_date_still_beats_the_address(self):
        from insight_core.ingestion.kinds.page_watch import page_date
        page = '<html><head><meta property="article:published_time" content="2025-11-06T09:00:00Z"></head></html>'
        self.assertEqual(page_date(page, "https://blog.example/2025/Nov/5/a/").date().isoformat(), "2025-11-06")


class BodyDateTrustTests(unittest.TestCase):
    """The page's markup, then its address's day, and only then a date read from its body; a body date its address
    contradicts, or one before the web began, is held (no date), not guessed (0228)."""

    @staticmethod
    def page(body: str, tags: str = "") -> str:
        return (f'<html><head><title>x</title><meta property="og:type" content="article">{tags}</head><body><article>'
                f"<h1>A worked example</h1>{PARAGRAPH}{body}</article></body></html>")

    QUOTED = "<p>The example asks: what was the subscriber base on the precise date of May 31, 2020?</p>"

    def test_a_date_quoted_in_the_body_never_beats_the_addresss_day(self):
        from insight_core.ingestion.kinds.page_watch import DATED_BY_ADDRESS, page_dating
        got = page_dating(self.page(self.QUOTED), "https://blog.example/2024/Aug/30/a-tutorial/")
        self.assertEqual(got, (day(2024, 8, 30), DATED_BY_ADDRESS))

    def test_the_pages_markup_beats_both(self):
        from insight_core.ingestion.kinds.page_watch import DATED_BY_PAGE, page_dating
        tags = '<meta property="article:published_time" content="2024-08-31T10:00:00Z">'
        got = page_dating(self.page(self.QUOTED, tags), "https://blog.example/2024/Aug/30/a-tutorial/")
        self.assertEqual(got, (datetime(2024, 8, 31, 10, tzinfo=timezone.utc), DATED_BY_PAGE))

    def test_a_body_date_outside_the_addresss_month_is_held(self):
        from insight_core.ingestion.kinds import page_watch
        got = page_watch.page_dating(self.page(self.QUOTED), "https://blog.example/2024/08/a-tutorial/")
        self.assertEqual(got, (None, page_watch.DATE_HELD))
        # held, the archive's page sorts at its address's month (older_date), never at the quoted day
        post = page_watch.post_from(self.page(self.QUOTED), "https://blog.example", "https://blog.example/2024/08/a-tutorial/", None)
        self.assertEqual(post["date"], day(2024, 8, 1))

    def test_a_body_date_inside_the_addresss_month_is_its_day(self):
        from insight_core.ingestion.kinds.page_watch import DATED_BY_BODY, page_dating
        got = page_dating(self.page("<p>Posted August 12, 2024.</p>"), "https://blog.example/2024/08/a-note/")
        self.assertEqual(got, (day(2024, 8, 12), DATED_BY_BODY))

    def test_a_body_date_with_no_address_date_is_kept(self):
        from insight_core.ingestion.kinds.page_watch import DATED_BY_BODY, page_dating
        self.assertEqual(page_dating(self.page(self.QUOTED), "https://blog.example/a-tutorial/"),
                         (day(2020, 5, 31), DATED_BY_BODY))

    def test_a_body_date_before_the_web_is_held(self):
        from insight_core.ingestion.kinds.page_watch import DATE_HELD, page_dating
        got = page_dating(self.page("<p>The landing was on July 20, 1969.</p>"), "https://blog.example/a-history/")
        self.assertEqual(got, (None, DATE_HELD))
        # in the markup, an older date is the page's own (a scanned paper's)
        tags = '<meta name="citation_publication_date" content="1969/07/20">'
        self.assertEqual(page_dating(self.page("", tags), "https://blog.example/a-paper/")[0], day(1969, 7, 20))


class ScholarlyDateTests(unittest.TestCase):
    """A paper's scholarly meta tags (Highwire / Google Scholar, Dublin Core, PRISM) date its page."""

    def test_each_tag_dates_a_paper(self):
        for name in ("citation_publication_date", "citation_date", "citation_online_date", "citation_cover_date",
                     "DC.date.issued", "dc.date.issued", "DC.Date.created", "dcterms.issued", "prism.publicationDate"):
            with self.subTest(name=name):
                self.assertEqual(page_watch.page_date(paper((name, "2026/06/11"))), day(2026, 6, 11))

    def test_each_form_is_one_day_in_utc(self):
        forms = {"2026/06/11": day(2026, 6, 11), "2026-06-11": day(2026, 6, 11), "2026/6/1": day(2026, 6, 1),
                 "2026 Jun 11": day(2026, 6, 11), "Jun 11, 2026": day(2026, 6, 11), "11 June 2026": day(2026, 6, 11),
                 "2026-06-11T08:30:00Z": datetime(2026, 6, 11, 8, 30, tzinfo=timezone.utc)}
        for value, expected in forms.items():
            with self.subTest(value=value):
                self.assertEqual(page_watch.page_date(paper(("citation_date", value))), expected)

    def test_the_first_publication_wins_over_a_later_version_or_cover(self):
        # A paper's v3 (its online date) or its issue's cover date never moves its date.
        updated = paper(("citation_online_date", "2026/11/04"), ("citation_date", "2026/06/11"))
        covered = paper(("citation_cover_date", "2026/09/01"), ("citation_publication_date", "2026/05/02"),
                        ("citation_date", "2026/06/11"))
        self.assertEqual(page_watch.page_date(updated), day(2026, 6, 11))
        self.assertEqual(page_watch.page_date(covered), day(2026, 5, 2))
        self.assertEqual(page_watch.page_date(paper(("citation_online_date", "2026/11/04"))), day(2026, 11, 4))

    def test_a_year_or_a_month_alone_is_no_date(self):
        # Stored as the 1st it would read as precise: the next tag dates the paper, or nothing does.
        self.assertIsNone(page_watch.page_date(paper(("citation_publication_date", "2026"))))
        self.assertIsNone(page_watch.page_date(paper(("citation_publication_date", "2026/6"))))
        self.assertEqual(page_watch.page_date(paper(("citation_publication_date", "2026"),
                                                    ("citation_online_date", "2026/03/09"))), day(2026, 3, 9))
        for value in ("", "soon", "2026/13/40"):
            self.assertIsNone(page_watch.scholarly_date(value))

    def test_a_reference_list_names_no_date(self):
        # A paper's references carry their own years inside citation_reference: never its date.
        cited = paper(("citation_reference", "citation_title=An Older Moss;citation_publication_date=2011;"))
        self.assertIsNone(page_watch.page_date(cited))

    def test_dates_read_before_keep_their_place(self):
        # The page's own published time, JSON-LD, meta date and one <time> still come first.
        scholarly = ("citation_publication_date", "2026/01/01")
        self.assertEqual(page_watch.page_date(paper(("article:published_time", "2026-01-02"), scholarly)), day(2026, 1, 2))
        self.assertEqual(page_watch.page_date(paper(("dc.date", "2026-07-24"), scholarly)), day(2026, 7, 24))
        self.assertEqual(page_watch.page_date(paper(scholarly, body='<time datetime="2026-02-03">x</time>')),
                         day(2026, 2, 3))
        ld = '<script type="application/ld+json">{"datePublished": "2026-04-05"}</script>'
        self.assertEqual(page_watch.page_date(paper(scholarly, body=ld)), day(2026, 4, 5))
        # A date written in the text is a guess: the tag comes before it; without a tag it still dates.
        self.assertEqual(page_watch.page_date(paper(scholarly, body="<p>June 29, 2026</p>")), day(2026, 1, 1))
        self.assertEqual(page_watch.page_date(paper(body="<p>June 29, 2026</p>")), day(2026, 6, 29))

    def test_a_saved_paper_takes_its_scholarly_date(self):
        page = paper(("citation_date", "2026/06/11"), ("citation_online_date", "2026/11/04"))
        post = page_watch.article_post(page, "https://saved.example", "https://papers.example.org/abs/1234",
                                       page_watch.page_date(page), adapter="saved")
        self.assertEqual(post["date"], day(2026, 6, 11))


if __name__ == "__main__":
    unittest.main()
