"""gallery: a page followed for its pictures (0299): a portfolio's grid, a photo page, an image-of-the-day list.

Selected by settings.page_watch = {"gallery": true} on an rss source whose handle_or_url is the page. Each round reads
the page once and takes its gallery items (kinds/gallery_page.items: pure); an item not stored yet is a post: its
picture with its caption, at the page it opens when it opens one, else at the picture's address. The first read (no
item of the page stored) keeps every item, up to FIRST_ITEMS, as backlog dated by its address when it says (a
WordPress upload's month, else undated): never "new to you". Later an item not stored is new, dated now. A page
built by a script is rendered by the browser service when one is configured (ingestion/browser.py), else read as it
comes (no items: the preview says why).
"""
from __future__ import annotations

import asyncio
import html
import logging
import urllib.parse
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Sequence

from insight_core.db.repo_posts import BACKLOG_KEY
from insight_core.ingestion.http import KindHttp
from insight_core.ingestion.kinds import embedded_article, gallery_page
from insight_core.ingestion.kinds.base import BaseKind, Inspection, Source
from insight_core.utils.originals_rules import address_day, address_hint

logger = logging.getLogger("insight.ingestion.gallery")

FIRST_ITEMS = 500          # a first read keeps a gallery's items up to this many (a portfolio, not an archive)
PREVIEW_ITEMS = 5
ADAPTER = "gallery"

StoredUrls = Callable[[Sequence[str]], set]


def is_gallery(settings: Optional[Dict[str, Any]]) -> bool:
    watch = (settings or {}).get("page_watch")
    return isinstance(watch, dict) and watch.get("gallery") is True


async def read(http: KindHttp, url: str, browser: Any = None) -> Dict[str, Any]:
    """{items, script: the page is built by a script, rendered: the browser read it}. Raises what the request raises;
    ValueError for an address that is no http or https page (never asked)."""
    if urllib.parse.urlsplit(url).scheme.lower() not in ("http", "https"):
        raise ValueError("Only an http or https page can be followed")
    page, _ = await http.get_text(url)
    found = gallery_page.items(page, url)
    script = not found and embedded_article.script_rendered(page)
    if script and browser is not None:
        try:
            rendered, _ = await browser.get_text(url)
            found = gallery_page.items(rendered, url)
            return {"items": found, "script": not found, "rendered": True}
        except Exception as exc:  # noqa: BLE001 - the browser's failure is the plain read's answer
            logger.info("Gallery: the browser could not render %s (%s)", url, str(exc)[:200])
    return {"items": found, "script": script, "rendered": False}


def item_post(item: Dict[str, Any], source_url: str, *, date: Optional[datetime], backlog: bool) -> Dict[str, Any]:
    image, caption, link = item["image"], (item.get("caption") or "").strip(), item.get("link")
    name = caption or urllib.parse.unquote(urllib.parse.urlsplit(image).path.rsplit("/", 1)[-1]) or image
    figure = (f'<figure><img src="{html.escape(image, quote=True)}" alt="{html.escape(caption, quote=True)}"/>'
              + (f"<figcaption>{html.escape(caption)}</figcaption>" if caption else "") + "</figure>"
              + (f'<p><a href="{html.escape(link, quote=True)}">{html.escape(link)}</a></p>' if link else ""))
    hint = address_hint(image) if date is None else None
    post = {
        "platform": "rss",
        "source": source_url,
        "url": item["url"],
        "external_id": item["key"],
        "guid": item["key"],
        "title": name,
        "content": caption or name,
        "content_html": figure,
        "date": date or hint,
        **({"date_precision": "month"} if hint is not None and address_day(image) is None else {}),
        "media_urls": [image],
        "categories": [],
        "metadata": {"adapter": ADAPTER, "gallery": {"image": image, "page": source_url,
                                                     **({"link": link} if link else {})}},
    }
    if backlog:
        post[BACKLOG_KEY] = True
    return post


async def preview(http: KindHttp, url: str, browser: Any = None) -> Dict[str, Any]:
    """{found, script, items[{url, image, caption}]}: the page's gallery, the first PREVIEW_ITEMS; never raises."""
    try:
        got = await read(http, url, browser)
    except Exception as exc:  # noqa: BLE001 - a page that can't be read has no gallery
        logger.info("Gallery preview: %s could not be read (%s)", url, str(exc)[:200])
        return {"found": 0, "script": False, "items": []}
    return {"found": len(got["items"]), "script": got["script"],
            "items": [{"url": it["url"], "image": it["image"], "caption": it["caption"]}
                      for it in got["items"][:PREVIEW_ITEMS]]}


class GalleryKind(BaseKind):
    name = ADAPTER
    available_basis = "exact"    # the page's items, every one counted
    # nothing to archive: the first read keeps every item the page shows (a gallery has no older pages)
    archive_refused = "a gallery's first read keeps every picture on its page"

    def __init__(self, http: KindHttp, *, stored_urls: Optional[StoredUrls] = None,
                 browser: Optional[Callable[[], Any]] = None) -> None:
        self.http = http
        self.stored_urls = stored_urls
        self.browser = browser

    async def inspect(self, source: Source) -> Inspection:
        got = await read(self.http, str(source["handle_or_url"]), self.browser() if self.browser else None)
        return Inspection(len(got["items"]), len(got["items"]) or 1, None, raw={"rendered": got["rendered"]})

    def matches(self, source: Source) -> bool:
        return is_gallery(source.get("settings"))

    async def fetch_latest(self, source: Source, limit: int, **_: Any) -> List[Dict[str, Any]]:
        """The page's items not stored yet: on the first read every item (FIRST_ITEMS at most) as backlog, later the
        new ones (`limit` at most), dated now."""
        url = str(source["handle_or_url"])
        got = await read(self.http, url, self.browser() if self.browser else None)
        found = got["items"]
        stored = (await asyncio.to_thread(self.stored_urls, [it["url"] for it in found])
                  if self.stored_urls and found else set())
        first = not stored
        fresh = [it for it in found if it["url"] not in stored]
        now = datetime.now(timezone.utc)
        if first:
            return [item_post(it, url, date=None, backlog=True) for it in fresh[:FIRST_ITEMS]]
        return [item_post(it, url, date=now, backlog=False) for it in fresh[:limit]]


__all__ = ["ADAPTER", "GalleryKind", "is_gallery", "item_post", "preview", "read"]
