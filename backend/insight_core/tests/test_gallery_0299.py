"""A page followed for its pictures (0299): the gallery reader (kinds/gallery_page, pure), the gallery kind (first read
backlog, later new items dated now, a script-built page rendered by the browser), the preview's `why` for a page with
no articles, and the setting. Synthetic pages only (shapes seen on real portfolio, photo and image-of-the-day pages,
never their names); nothing reaches any real site.
"""
from __future__ import annotations

import asyncio
import unittest
from datetime import datetime, timezone

from insight_core.db.repo_posts import BACKLOG_KEY
from insight_core.ingestion.kinds import gallery, gallery_page, page_watch
from insight_core.tests._kind_fakes import FakeHttp

PAGE = "https://studio.example/work/logos/"
UP = "https://studio.example/uploads"

FRAME = """<header><a href="/"><img src="/uploads/site-logo.png" width="180" height="60" alt="Studio"></a>
<nav><img src="/icons/menu.png" alt="menu"></nav></header>"""
FOOTER = """<footer><img src="/uploads/badge.png" alt="badge"></footer>"""


def grid_item(year: int, month: int, name: str, *, caption: str = "", srcset: bool = True) -> str:
    """A WordPress grid item: the picture opens itself (a lightbox), its caption a data-title and a title link."""
    img = f"{UP}/{year}/{month:02d}/{name}.jpg"
    sizes = f' srcset="{img} 500w, {UP}/{year}/{month:02d}/{name}-300x172.jpg 300w"' if srcset else ""
    return (f'<div class="grid_item {year}"><div data-title="{caption or name.title()}"><a class="grid_link" href="{img}">'
            f'<img width="500" height="286" src="{UP}/{year}/{month:02d}/{name}-300x172.jpg"{sizes} alt="{name}"></a>'
            f'<div class="grid_details"><a class="grid_title" href="{img}">{caption or name.title()}</a></div></div></div>')


def wp_grid(n: int = 6) -> str:
    items = "".join(grid_item(2026, 12 - (i % 2), f"logo-{i}") for i in range(n))
    return (f"<html><body>{FRAME}<main><h1>Logo Design</h1><ul class='filters'><li>2026</li><li>2025</li></ul>"
            f"<div class='grid'><div class='grid_item grid_first'></div>{items}</div></main>{FOOTER}</body></html>")


def figure_grid() -> str:
    """Figures with captions that each open their own page (a photo page, an image-of-the-day list)."""
    figs = "".join(f'<figure><a href="/photos/{i}/"><img data-src="/img/{i}-large.webp" src="data:image/gif;base64,R0"'
                   f' alt="alt {i}"></a><figcaption>Photo {i}: a caption</figcaption></figure>' for i in range(5))
    return f"<html><body>{FRAME}<section class='photos'>{figs}</section></body></html>"


class Reader(unittest.TestCase):
    def test_a_grid_gives_each_picture_with_its_caption_and_the_frame_none(self):
        got = gallery_page.items(wp_grid(), PAGE)
        self.assertEqual([it["caption"] for it in got], [f"Logo-{i}" for i in range(6)])
        self.assertEqual(got[0]["image"], f"{UP}/2026/12/logo-0.jpg")          # srcset's largest, not the thumb
        self.assertEqual(got[0]["url"], got[0]["image"])                       # opens itself: kept at the picture
        self.assertIsNone(got[0]["link"])
        self.assertNotIn("site-logo", " ".join(it["image"] for it in got))     # header, nav, footer: never items

    def test_figures_open_their_pages_and_lazy_pictures_are_read(self):
        got = gallery_page.items(figure_grid(), PAGE)
        self.assertEqual(len(got), 5)
        self.assertEqual(got[1], {"key": "https://studio.example/photos/1/", "url": "https://studio.example/photos/1/",
                                  "image": "https://studio.example/img/1-large.webp", "caption": "Photo 1: a caption",
                                  "link": "https://studio.example/photos/1/"})

    def test_a_few_pictures_icons_and_a_text_list_are_no_gallery(self):
        three = "".join(grid_item(2026, 1, f"x{i}") for i in range(3))
        self.assertEqual(gallery_page.items(f"<div class='grid'>{three}</div>", PAGE), [])
        icons = "".join(f'<li><img src="/i/{i}.png" width="24" height="24"></li>' for i in range(10))
        self.assertEqual(gallery_page.items(f"<ul>{icons}</ul>", PAGE), [])
        links = "".join(f'<li><a href="/post/{i}/">Post {i}</a></li>' for i in range(30))
        self.assertEqual(gallery_page.items(f"<ul>{links}</ul>", PAGE), [])
        svgs = "".join(f'<div><img src="/i/{i}.svg"></div>' for i in range(6))
        self.assertEqual(gallery_page.items(f"<div>{svgs}</div>", PAGE), [])

    def test_one_picture_twice_is_one_item(self):
        twice = wp_grid(4).replace("</div></main>", grid_item(2026, 12, "logo-0") + "</div></main>")
        self.assertEqual(len(gallery_page.items(twice, PAGE)), 4)


def _source(**settings):
    return {"id": "g1", "platform": "rss", "handle_or_url": PAGE,
            "settings": {"page_watch": {"gallery": True}, **settings}}


class Kind(unittest.IsolatedAsyncioTestCase):
    async def test_the_first_read_is_backlog_then_new_pictures_are_new(self):
        stored: set = set()
        kind = gallery.GalleryKind(FakeHttp({PAGE: wp_grid(6)}), stored_urls=lambda urls: {u for u in urls if u in stored})
        first = await kind.fetch_latest(_source(), 3)
        self.assertEqual(len(first), 6)                                           # the whole gallery, past `limit`
        self.assertTrue(all(p.get(BACKLOG_KEY) for p in first))
        self.assertEqual((first[0]["date"], first[0]["date_precision"]),
                         (datetime(2026, 12, 1, tzinfo=timezone.utc), "month"))  # the upload's month
        self.assertEqual(first[0]["media_urls"], [f"{UP}/2026/12/logo-0.jpg"])
        self.assertIn("<figcaption>Logo-0</figcaption>", first[0]["content_html"])
        stored.update(p["url"] for p in first)
        page = wp_grid(6).replace("<div class='grid_item grid_first'></div>",
                                  "<div class='grid_item grid_first'></div>" + grid_item(2026, 12, "logo-new", caption="New Co"))
        kind.http = FakeHttp({PAGE: page})
        later = await kind.fetch_latest(_source(), 3)
        self.assertEqual([p["title"] for p in later], ["New Co"])
        self.assertNotIn(BACKLOG_KEY, later[0])
        self.assertGreater(later[0]["date"], datetime(2026, 1, 1, tzinfo=timezone.utc))   # now

    async def test_a_page_built_by_a_script_is_rendered_by_the_browser(self):
        shell = '<html><body><div id="root"></div><script src="/app.js"></script></body></html>'

        class Browser:
            calls = []

            async def get_text(self, url):
                self.calls.append(url)
                return figure_grid(), {}
        browser = Browser()
        got = await gallery.read(FakeHttp({PAGE: shell}), PAGE, browser)
        self.assertEqual((len(got["items"]), got["rendered"], got["script"]), (5, True, False))
        self.assertEqual(Browser.calls, [PAGE])
        plain = await gallery.read(FakeHttp({PAGE: shell}), PAGE, None)
        self.assertEqual((plain["items"], plain["script"]), ([], True))

    def test_the_setting_picks_the_gallery_never_page_watching(self):
        from insight_core.services.sources_service import _valid_page_watch
        self.assertTrue(gallery.GalleryKind(FakeHttp()).matches(_source()))
        self.assertFalse(page_watch.PageWatchKind(FakeHttp()).matches(_source()))
        self.assertTrue(page_watch.PageWatchKind(FakeHttp()).matches({"settings": {"page_watch": {"prefix": "/a/"}}}))
        self.assertEqual(_valid_page_watch({"gallery": True, "prefix": "/x/"}), {"gallery": True})


class Why(unittest.TestCase):
    def test_why_a_preview_shows_no_article(self):
        self.assertEqual(page_watch.why_none({}, 0), "none")
        self.assertEqual(page_watch.why_none({"page": 3, "script": 1}, 4), "script")
        self.assertEqual(page_watch.why_none({"page": 4}, 4), "pages")
        self.assertEqual(page_watch.why_none({"failed": 4}, 4), "failed")

    def test_the_preview_of_a_gallery_page(self):
        got = asyncio.run(gallery.preview(FakeHttp({PAGE: wp_grid(7)}), PAGE))
        self.assertEqual((got["found"], got["script"], len(got["items"])), (7, False, 5))
        self.assertEqual(asyncio.run(gallery.preview(FakeHttp({}), PAGE)), {"found": 0, "script": False, "items": []})


if __name__ == "__main__":
    unittest.main()
