"""generic_rss: any RSS/Atom feed (the fallback kind).

A live fetch asks conditionally (304: no new posts); a teaser post is expanded from its article page
(ingestion/full_text.py) and a stored teaser whose page read failed is read again later. The archive reads the
feed, then each strategy of archive_ladder that finds more (feed paging, platform API, sitemap, listing pages,
opt-in Web Archive), resumable by its checkpoint; address-found posts are read one page each with page watch's
reader. It keeps to the source's own site (archive_ladder.source_site: `foreign_site`): every address strategy's
page is asked archive_ladder.own_site before it is read (_sitemap_post), and a listing reads the shape of the feed's
items on that site, so a page another site's (a link blog's links) is a linked page, never the source's post. It
stops on `low_yield`, and waits MIN_PAGE_DELAY_S between crawled pages. Nothing stored is removed."""
from __future__ import annotations

import asyncio
import json
import logging
import time
import urllib.parse
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from insight_core.ingestion import archive_ladder, feed_alternates, full_text
from insight_core.ingestion.http import AddressMemory, HttpError, KindHttp
from insight_core.ingestion.kinds import parsing
from insight_core.db.repo_posts import BACKLOG_KEY
from insight_core.ingestion.kinds.base import (
    ArchivePage,
    BaseKind,
    EmptyFetch,
    Inspection,
    PolitenessProfile,
    SKIP_NO_POST,
    SKIP_STORED,
    SKIP_UNREADABLE,
    UNREADABLE,
    FetchedPosts,
    Source,
    checked_fetch,
    redirected_single,
    refused_feed,
    resume_counts,
    skipped_counts,
    unnamed,
)
from insight_core.utils.addresses import host_of, publication_of
from insight_core.utils.json_safe import iso
from insight_core.utils.originals_rules import address_hint
from insight_core.utils.url_normalization import normalize_url

logger = logging.getLogger("insight.ingestion.generic_rss")

GENERIC_RSS_PROFILE = PolitenessProfile(concurrency_pool="host-lock")
# The archive's checkpoint past the feed: an index into the site's sitemap posts.
SITEMAP_MODE = "sitemap"
# The ladder's other strategies' checkpoints.
FEED_PAGES_MODE = "feed_pages"
API_MODE = "api"
LISTING_MODE = "listing"
WEB_ARCHIVE_MODE = "web_archive"
LADDER_MODES = frozenset({SITEMAP_MODE, FEED_PAGES_MODE, API_MODE, LISTING_MODE, WEB_ARCHIVE_MODE})
# The strategies whose posts are read one page each (page_size 1).
ADDRESS_STRATEGIES = frozenset({archive_ladder.SITEMAP, archive_ladder.LISTING, archive_ladder.WEB_ARCHIVE})
PLAN_TTL_S = 600        # a plan's ladder is reused by the archive that follows it this long
LADDER_ITEMS = 50       # the feed's item addresses a checkpoint keeps (the posts' shape, on a resume)
UNBOUNDED = 10 ** 9


class LearnedLadder:
    """The learned ladder's store (system_settings archive_learned): get() -> {platform: {strategy: posts}},
    add(platform, strategy, posts). Blocking; the kind calls it in a thread."""

    def __init__(self, db_url: str) -> None:
        self.db_url = db_url

    def get(self) -> dict:
        from insight_core.db import database as db
        from insight_core.db.repo_operations import SystemSettingsRepository

        with db.connection(self.db_url) as conn, conn.cursor() as cur:
            found = SystemSettingsRepository.get(cur, archive_ladder.LEARNED_KEY)
        return found[0] if found and isinstance(found[0], dict) else {}

    def add(self, platform: str, strategy: str, posts: int) -> None:
        from insight_core.db import database as db
        from insight_core.db.repo_operations import SystemSettingsRepository

        with db.transaction(self.db_url) as cur:
            cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (archive_ladder.LEARNED_KEY,))
            found = SystemSettingsRepository.get(cur, archive_ladder.LEARNED_KEY)
            current = found[0] if found and isinstance(found[0], dict) else {}
            SystemSettingsRepository.upsert(cur, archive_ladder.LEARNED_KEY,
                                            archive_ladder.learned_after(current, platform, strategy, posts))

# Which of these urls are already stored (blocking; run in a thread).
StoredUrls = Callable[[Sequence[str]], set]
# A source's stored teasers due another page read (blocking; run in a thread): PostsRepository.teasers_to_read_again.
TeasersDue = Callable[..., List[Dict[str, Any]]]


def whole_answer(source: Source, feed_text: str, url: str, parsed: List[Dict[str, Any]],
                 limit: int) -> List[Dict[str, Any]]:
    """The items a read keeps: the newest `limit`, or, on a saved search's first read (no post stored yet), its
    whole answer. A saved search (feed_finder.is_search_feed: an arXiv query, a search's feed) holds all it is in one
    read and is no site's own feed, so no archive reaches its older items; the items past `limit` are its backlog
    (BACKLOG_KEY: never new to you), as an archive's pages are."""
    from insight_core.ingestion import feed_finder   # it reads feeds through this package

    if len(parsed) <= limit or source.get("post_count") != 0 or not feed_finder.is_search_feed(
            parsing.feed_channel_title(feed_text) or "", url):
        return parsed[:limit]
    for post in parsed[limit:]:
        post[BACKLOG_KEY] = True
    logger.info("%s: a saved search's first read keeps its whole answer (%s items)", url, len(parsed))
    return list(parsed)


class GenericRssKind(BaseKind):
    name = "generic_rss"
    available_basis = "feed_window"
    chronological = True   # its archive goes newest first: back to a date stops past it
    conditional = True
    reads_posts = True   # read_post: one page of its site, as the site reader reads it
    profile = GENERIC_RSS_PROFILE

    def __init__(self, http: KindHttp, *, stored_urls: Optional[StoredUrls] = None,
                 teasers_due: Optional[TeasersDue] = None,
                 clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
                 learned: Optional[Any] = None, min_page_delay: float = archive_ladder.MIN_PAGE_DELAY_S) -> None:
        self.http = http
        # an address crawl's least gap between two pages, beyond the source's own page delay; tests pass 0
        self.min_page_delay = min_page_delay
        self.stored_urls = stored_urls
        self.teasers_due = teasers_due
        self.clock = clock
        self.learned = learned      # LearnedLadder (or a stand-in): None keeps the default order
        self._plans: Dict[str, Tuple[float, Any]] = {}   # source id -> (monotonic, its plan's LadderResult)

    def matches(self, source: Source) -> bool:
        return True  # the fallback

    async def fetch_latest(self, source: Source, limit: int, *,
                           memory: Optional[AddressMemory] = None) -> List[Dict[str, Any]]:
        """With memory, the feed is asked conditionally: unchanged (304) is no new posts. Either way the source's
        teasers due another read come after."""
        url = str(source["handle_or_url"])
        posts: List[Dict[str, Any]] = []
        failure: Optional[str] = None
        warning: Optional[str] = None
        landed: Optional[str] = None     # where the feed answered from after redirects (known through memory)
        try:
            if memory is None:
                feed_text, _ = await self.http.get_text(url)
            else:
                answer = await memory.get(self.http, url)
                feed_text = None if answer.not_modified else answer.text
                landed = answer.url
        except HttpError as exc:
            # an address another way also reads (feed_alternates: hnrss.org from Hacker News' search), read so
            instead = await feed_alternates.read_instead(self.http, url, exc)
            if instead is None:
                raise
            feed_text, warning = instead.text, instead.line
        items = 0 if feed_text is None else parsing.feed_items(feed_text)
        refused = refused_feed(url, landed, items, source.get("post_count"))
        if refused:
            # the site's stand-in for this reader: nothing of it is stored, its title names nothing, the fetch is an
            # error saying so (health shows it, backoff applies, the source keeps its name)
            raise EmptyFetch(refused)
        if feed_text is not None:
            # a feed with items none of which were read is an error, not "empty"; items that would be stored as
            # fewer posts than they are, a failure saying so
            parsed = parsing.parse_feed_posts(feed_text, url)
            # an item the parser could not read is skipped and said, the rest stored
            checked = checked_fetch(parsed, parsing.feed_items(feed_text) if not parsed else len(parsed), {},
                                    broken=parsed.broken)
            failure = checked.failure
            warning = "; ".join(filter(None, (warning, checked.warning))) or None   # a few items sharing an address
            posts = await self._maybe_expand(source, whole_answer(source, feed_text, url, parsed, limit))
        result = FetchedPosts(await self._read_again(source, posts))
        result.failure = failure
        result.warning = warning
        if feed_text is not None:
            from insight_core.ingestion.kinds import substack   # substack's module reads feeds through parsing too

            if substack.feed_signal(feed_text) == "generator" and not substack.is_platform_host(host_of(url)):
                result.recognised = {"substack": True}   # a Substack publication on its own domain
            if unnamed(source) and not redirected_single(url, landed, items):
                result.title = parsing.feed_channel_title(feed_text)   # an unnamed source's own name
        return result

    # ------------------------------------------------------------------ the archive

    async def _ladder(self, source: Source, feed: List[Dict[str, Any]], feed_text: str,
                      headers: Optional[Dict[str, str]] = None) -> "archive_ladder.LadderResult":
        """The site's platform and every strategy's probe (archive_ladder), kept PLAN_TTL_S for the archive
        that follows its plan."""
        learned = None
        if self.learned is not None:
            try:
                learned = await asyncio.to_thread(self.learned.get)
            except Exception as exc:  # noqa: BLE001 - the default order
                logger.warning("Archive: the learned ladder could not be read: %s", exc)
        result = await archive_ladder.Ladder(self, source, feed, feed_text, headers, learned=learned).run()
        if source.get("id"):
            self._plans[str(source["id"])] = (time.monotonic(), result)
        return result

    def _planned(self, source: Source) -> Optional["archive_ladder.LadderResult"]:
        kept = self._plans.pop(str(source.get("id") or ""), None)
        return kept[1] if kept and time.monotonic() - kept[0] < PLAN_TTL_S else None

    async def inspect(self, source: Source) -> Inspection:
        """The feed's posts and the ladder's look at the rest of the site: the platform, each strategy's outcome
        and the site's size (`smart`); the sitemap's older posts."""
        url = str(source["handle_or_url"])
        try:
            feed_text, headers = await self.http.get_text(url)
        except HttpError as exc:
            instead = await feed_alternates.read_instead(self.http, url, exc)
            if instead is None:
                raise
            feed_text, headers = instead.text, {}
        posts = parsing.parse_feed_posts(feed_text, url)
        oldest = posts[-1]["date"] if posts else None
        result = await self._ladder(source, posts, feed_text, headers)
        smart = result.smart()
        raw: Dict[str, Any] = {"smart": smart}
        sitemap = result.probes.get(archive_ladder.SITEMAP)
        if sitemap is not None and sitemap.more:
            raw.update(sitemap_posts=sitemap.new, sitemap_prefix=sitemap.state.get("prefix"))
        found = result.found
        # The site's size: the largest trustworthy estimate; unknown (None) when a strategy found more and none
        # can say how many; the feed's own count when nothing finds more.
        available = smart["estimate"] if (result.estimate or not found) else None
        by_address = bool(found) and found[0] in ADDRESS_STRATEGIES
        return Inspection(
            available_posts=available,
            page_size=1 if by_address else max(1, len(posts)),
            first_post_date=iso(oldest),
            raw=raw,
        )

    async def read_post(self, source: Source, url: str) -> Optional[Dict[str, Any]]:
        from insight_core.ingestion.kinds.page_watch import read_page_post   # page_watch imports this module

        return await read_page_post(self.http, source, url, adapter=self.name)

    def checkpoint_resumable(self, checkpoint: Any) -> bool:
        """An archive stopped in a ladder strategy, or in the sitemap's posts, continues there; one whose strategy
        ended continues with the next one it found more in."""
        if not isinstance(checkpoint, dict) or checkpoint.get("stopped"):
            return False   # an archive stopped for a reason (foreign_site, low_yield) starts afresh
        ladder = checkpoint.get("ladder") if isinstance(checkpoint.get("ladder"), dict) else None
        if ladder is not None and ladder.get("order"):
            return checkpoint.get("mode") in LADDER_MODES
        if checkpoint.get("mode") == SITEMAP_MODE:
            return int(checkpoint.get("next_index") or 0) < int(checkpoint.get("total_candidates") or 0)
        return checkpoint.get("mode") in LADDER_MODES and not checkpoint.get("end")

    async def archive_pages(self, source: Source, target: int, checkpoint: Optional[dict], rate: Any):
        """The feed's posts (one page), then each ladder strategy that found more, in its order. Each skips what
        was seen or is stored; the ladder stops once the seen addresses reach the site's estimate. Resumable from
        the checkpoint; a site holding nothing more is one page with no checkpoint."""
        url = str(source["handle_or_url"])
        hint: Optional[list] = None   # the sitemap's posts the plan read (the first strategy's, when it is the sitemap)
        if self.checkpoint_resumable(checkpoint):
            assert checkpoint is not None
            held: set = set()
            if self._foreign(source, checkpoint):
                # a checkpoint on another site than the source's own is not resumed; what it stored is kept
                logger.warning("Archive of %s: its checkpoint is on another site (%s); stopped", url,
                               checkpoint.get("site") or checkpoint.get("listing"))
                yield ArchivePage([], {**checkpoint, "end": True, "stopped": archive_ladder.FOREIGN_SITE})
                return
            if not isinstance(checkpoint.get("ladder"), dict):
                # an archive in the sitemap's posts without a ladder: the sitemap alone
                listed = (await self._sitemap_posts([], site=checkpoint.get("site"), prefix=checkpoint.get("prefix")))[2]
                async for page in self._sitemap_pages(source, checkpoint, listed, held, target, rate):
                    yield page
                    if _low_yield(page.checkpoint):
                        yield self._low_yield_stop(url, page.checkpoint)
                        return
                return
        else:
            feed_text, headers = await self.http.get_text(url)
            feed = parsing.parse_feed_posts(feed_text, url)
            posts = await self._read_again(source, await self._maybe_expand(source, feed[:target]))
            held = _addresses(feed)
            plan = self._planned(source) or await self._ladder(source, feed, feed_text, headers)
            found = plan.found
            if not found:
                yield ArchivePage(posts, None)
                return
            first = found[0]
            starts = {name: plan.probes[name].state for name in found}
            ladder = {"platform": plan.platform.platform, "order": found[1:], "estimate": plan.estimate,
                      # the source's own site the ladder read: a resume keeps to it
                      "site": archive_ladder.source_site(url, feed_text, [p["url"] for p in feed
                                                                           if isinstance(p.get("url"), str)]),
                      "items": [p["url"] for p in feed if isinstance(p.get("url"), str)][:LADDER_ITEMS],
                      "starts": {name: _public(state) for name, state in starts.items()}, "worked": {}}
            checkpoint = self._start(first, starts[first], ladder, pages_fetched=1, collected=len(posts))
            hint = starts[first].get("_listed")
            yield ArchivePage(posts, checkpoint)
        while True:
            mode = checkpoint["mode"]
            last = checkpoint
            got = 0
            if not checkpoint.get("end"):
                async for page in self._strategy_pages(source, checkpoint, held, hint, rate):
                    got += len(page.posts)
                    last = page.checkpoint or last
                    yield page
                    if _low_yield(last):
                        yield self._low_yield_stop(url, last)
                        return
                if not last.get("end"):
                    # The strategy ended without saying so (no more pages): its checkpoint says it now.
                    last = {**last, "end": True}
                    yield ArchivePage([], last)
            ladder = dict(last.get("ladder") or {})
            worked = {**(ladder.get("worked") or {}), mode: int((ladder.get("worked") or {}).get(mode) or 0) + got}
            ladder["worked"] = worked
            await self._learn(ladder.get("platform"), mode, got)
            estimate = ladder.get("estimate")
            if isinstance(estimate, int) and estimate > 0 and len(held) >= archive_ladder.COVERED_SHARE * estimate:
                return
            order = list(ladder.get("order") or [])
            if not order:
                return
            following = order.pop(0)
            ladder["order"] = order
            checkpoint = self._start(following, (ladder.get("starts") or {}).get(following) or {}, ladder,
                                     pages_fetched=int(last.get("pages_fetched") or 0),
                                     collected=int(last.get("collected_posts") or 0), skipped=last.get("skipped"))
            hint = None

    @staticmethod
    def _own(source: Source, checkpoint: Optional[dict]) -> Tuple[str, str]:
        """(the source's own site an archive keeps to, its feed): the site its ladder recorded, else the feed's
        (older ladders recorded none). Every address strategy asks archive_ladder.own_site of these two."""
        feed = str(source.get("handle_or_url") or "")
        ladder = (checkpoint or {}).get("ladder") if isinstance((checkpoint or {}).get("ladder"), dict) else {}
        return str(ladder.get("site") or feed), feed

    @classmethod
    def _foreign(cls, source: Source, checkpoint: dict) -> bool:
        """Whether a checkpoint reads another site than the source's own: its sitemap's site or its listing on
        neither the feed's site nor the site its ladder recorded (older ladders recorded none)."""
        site, feed = cls._own(source, checkpoint)
        ladder = checkpoint.get("ladder") if isinstance(checkpoint.get("ladder"), dict) else {}
        starts = ladder.get("starts") if isinstance(ladder.get("starts"), dict) else {}
        named = [checkpoint.get("site") if checkpoint.get("mode") == SITEMAP_MODE else None,
                 checkpoint.get("listing") if checkpoint.get("mode") == LISTING_MODE else None]
        for strategy, key in ((archive_ladder.SITEMAP, "site"), (archive_ladder.LISTING, "listing")):
            if strategy in (ladder.get("order") or []) and isinstance(starts.get(strategy), dict):
                named.append(starts[strategy].get(key))
        return any(isinstance(where, str) and where and not archive_ladder.own_site(where, site, feed)
                   for where in named)

    @staticmethod
    def _low_yield_stop(url: str, checkpoint: dict) -> ArchivePage:
        logger.warning("Archive of %s: %s posts in %s pages (under %s%%); stopped", url,
                       checkpoint.get("collected_posts"), checkpoint.get("pages_fetched"),
                       int(archive_ladder.LOW_YIELD_SHARE * 100))
        return ArchivePage([], {**checkpoint, "end": True, "stopped": archive_ladder.LOW_YIELD})

    async def _polite(self, rate: Any) -> None:
        """The least gap between two pages of an address crawl, beyond what the source's own page delay waits."""
        gap = self.min_page_delay - float(getattr(rate, "page_delay_s", 0) or 0)
        if gap > 0:
            await self.http.sleep(gap)

    async def _learn(self, platform: Optional[str], strategy: str, posts: int) -> None:
        """A strategy that gave posts is counted for its platform (system_settings archive_learned)."""
        if self.learned is None or not platform or posts <= 0:
            return
        try:
            await asyncio.to_thread(self.learned.add, platform, strategy, posts)
        except Exception as exc:  # noqa: BLE001 - learning never stops an archive
            logger.warning("Archive: could not record what worked for %s: %s", platform, exc)

    @staticmethod
    def _start(strategy: str, state: Dict[str, Any], ladder: Dict[str, Any], *, pages_fetched: int, collected: int,
               skipped: Optional[Dict[str, int]] = None) -> dict:
        """A strategy's first checkpoint: where its probe left off."""
        base = {"pages_fetched": pages_fetched, "collected_posts": collected, "skipped": dict(skipped or {}),
                "ladder": ladder}
        state = _public(state)
        if strategy == archive_ladder.SITEMAP:
            return {"mode": SITEMAP_MODE, "site": state.get("site", ""), "prefix": state.get("prefix", "/"),
                    "next_index": 0, "total_candidates": 0, **base}
        if strategy == archive_ladder.FEED_PAGES:
            return {"mode": FEED_PAGES_MODE, "next": state.get("next"), "page": int(state.get("page") or 2), **base}
        if strategy == archive_ladder.API:
            return {"mode": API_MODE, **{k: v for k, v in state.items()}, **base}
        if strategy == archive_ladder.LISTING:
            return {"mode": LISTING_MODE, "listing": state.get("listing"), "listing_page": 1, "urls": [],
                    "next_index": 0, **base}
        return {"mode": WEB_ARCHIVE_MODE, "urls": None, "next_index": 0, **base}

    def _strategy_pages(self, source: Source, checkpoint: dict, held: set, listed: Optional[list] = None,
                        rate: Any = None):
        mode = checkpoint["mode"]
        if mode == SITEMAP_MODE:
            return self._sitemap_pages(source, checkpoint, listed, held, UNBOUNDED, rate)
        if mode == FEED_PAGES_MODE:
            return self._feed_pages(source, checkpoint, held)
        if mode == API_MODE:
            return self._api_pages(source, checkpoint, held)
        if mode == LISTING_MODE:
            return self._listing_pages(source, checkpoint, held, rate)
        return self._web_archive_pages(source, checkpoint, held, rate)

    @staticmethod
    def _next(checkpoint: dict, **changes: Any) -> dict:
        return {**checkpoint, **changes}

    # ------------------------------------------------------------------ the strategies' pages

    async def _sitemap_pages(self, source: Source, checkpoint: dict, listed: Optional[list], held: set, target: int,
                             rate: Any = None):
        """The sitemap's posts one page each from next_index; a stored one is not read again."""
        site, prefix = str(checkpoint.get("site") or ""), str(checkpoint.get("prefix") or "/")
        if listed is None:
            listed = (await self._sitemap_posts([], site=site or None, prefix=prefix if site else None))[2]
        collected, pages_fetched = resume_counts(checkpoint)
        skipped = skipped_counts(checkpoint)
        start, start_pages = int(checkpoint.get("next_index") or 0), pages_fetched
        stored = (await asyncio.to_thread(self.stored_urls, [loc for loc, _ in listed[start:]])
                  if self.stored_urls and listed[start:] else set())
        index = start
        while index < len(listed) and collected < target:
            loc, lastmod = listed[index]
            index += 1
            key = normalize_url(loc)
            if loc in stored or key in held:
                skipped[SKIP_STORED] += 1
                held.add(key)
                continue
            held.add(key)
            if pages_fetched > start_pages:
                await self._polite(rate)
            post = await self._sitemap_post(source, loc, lastmod, site=self._own(source, checkpoint)[0])
            if not isinstance(post, dict):
                skipped[SKIP_UNREADABLE if post == UNREADABLE else SKIP_NO_POST] += 1
                post = None
            collected += 1 if post else 0
            pages_fetched += 1
            page_checkpoint = {**self._checkpoint(site, prefix, index, pages_fetched, collected, len(listed), skipped),
                               **({"ladder": checkpoint["ladder"], "end": index >= len(listed)}
                                  if "ladder" in checkpoint else {})}
            yield ArchivePage([post] if post else [], page_checkpoint)

    async def _addressed(self, source: Source, checkpoint: dict, urls: List[Any], held: set, rate: Any = None):
        """Pages read one each from an address list (listing, Web Archive) from the checkpoint's next_index. An
        address off the source's own site is never read."""
        site, feed = self._own(source, checkpoint)
        collected, pages_fetched = resume_counts(checkpoint)
        start_pages = pages_fetched
        skipped = skipped_counts(checkpoint)
        index = int(checkpoint.get("next_index") or 0)
        rest = [entry[0] if isinstance(entry, (list, tuple)) else entry for entry in urls[index:]]
        stored = await asyncio.to_thread(self.stored_urls, rest) if self.stored_urls and rest else set()
        while index < len(urls):
            entry = urls[index]
            loc, stamp = (entry[0], entry[1]) if isinstance(entry, (list, tuple)) else (entry, None)
            index += 1
            key = normalize_url(loc)
            if loc in stored or key in held:
                skipped[SKIP_STORED] += 1
                held.add(key)
                continue
            held.add(key)
            if not archive_ladder.own_site(loc, site, feed):
                skipped[SKIP_NO_POST] += 1
                continue
            if pages_fetched > start_pages:
                await self._polite(rate)
            post = await self._sitemap_post(source, loc, None, archived=stamp, site=site)
            if not isinstance(post, dict):
                skipped[SKIP_UNREADABLE if post == UNREADABLE else SKIP_NO_POST] += 1
                post = None
            if post is not None:
                post.setdefault("metadata", {})["archive_strategy"] = (
                    archive_ladder.WEB_ARCHIVE if checkpoint["mode"] == WEB_ARCHIVE_MODE else archive_ladder.LISTING)
            collected += 1 if post else 0
            pages_fetched += 1
            yield ArchivePage([post] if post else [], self._next(
                checkpoint, next_index=index, pages_fetched=pages_fetched, collected_posts=collected,
                skipped=dict(skipped), end=index >= len(urls)))

    async def _feed_pages(self, source: Source, checkpoint: dict, held: set):
        """The feed's next pages (RFC 5005's rel=next / prev-archive, the platform's page parameter), each one
        archive page of the feed's posts, until a page holds nothing new."""
        url = str(source["handle_or_url"])
        platform = archive_ladder.platform_named((checkpoint.get("ladder") or {}).get("platform"))
        collected, pages_fetched = resume_counts(checkpoint)
        page_url, number = checkpoint.get("next"), int(checkpoint.get("page") or 2)
        while page_url:
            try:
                text, _ = await self.http.get_text(page_url)
                feed = parsing.parse_feed_posts(text, url)
            except HttpError as exc:
                if exc.limiting:
                    raise
                feed, text = [], ""
            except Exception:  # noqa: BLE001 - a page that is no feed ends the paging
                feed, text = [], ""
            new = [post for post in feed if isinstance(post.get("url"), str) and normalize_url(post["url"]) not in held]
            held.update(_addresses(feed))
            following = None
            if new and number < archive_ladder.MAX_FEED_PAGES:
                following = (archive_ladder.feed_next(text, page_url)
                             or archive_ladder.feed_paged_url(url, platform, number + 1))
            posts = await self._maybe_expand(source, new)
            for post in posts:
                post[BACKLOG_KEY] = True
                post.setdefault("metadata", {})["archive_strategy"] = archive_ladder.FEED_PAGES
            collected += len(posts)
            pages_fetched += 1
            yield ArchivePage(posts, self._next(checkpoint, next=following, page=number + 1, pages_fetched=pages_fetched,
                                                collected_posts=collected, end=following is None))
            page_url, number = following, number + 1

    async def _api_pages(self, source: Source, checkpoint: dict, held: set):
        """The platform's archive API, a page at a time: WordPress REST, Blogger's JSON feed, the newsletter
        platform's archive (its own kind's paging, on the publication's domain)."""
        api = checkpoint.get("api")
        url = str(source["handle_or_url"])
        collected, pages_fetched = resume_counts(checkpoint)
        if api == "newsletter":
            async for page in self._newsletter_pages(source, checkpoint, held):
                yield page
            return
        while True:
            if api == "wordpress":
                number = int(checkpoint.get("page") or 1)
                request = archive_ladder.Ladder.wordpress_url(str(checkpoint.get("root")), number)
            else:
                number = int(checkpoint.get("start") or 1)
                request = archive_ladder.Ladder.blogger_url(parsing.origin_from_source(url, ""), number)
            try:
                text, headers = await self.http.get_text(request)
                data = json.loads(text)
            except HttpError as exc:
                if exc.limiting:
                    raise
                data, headers = None, {}      # WordPress answers a page past the last with HTTP 400
            except ValueError:
                data, headers = None, {}
            if api == "wordpress":
                items = data if isinstance(data, list) else []
                shaped = [archive_ladder.wordpress_post(item, url) for item in items if isinstance(item, dict)]
                pages = archive_ladder._int((headers or {}).get("x-wp-totalpages"))
                end = len(items) < archive_ladder.WP_PER_PAGE or (pages is not None and number >= pages)
                moved = {"page": number + 1}
            else:
                feed = (data or {}).get("feed") if isinstance(data, dict) else None
                items = (feed or {}).get("entry") or [] if isinstance(feed, dict) else []
                shaped = [archive_ladder.blogger_post(entry, url) for entry in items]
                end = len(items) < archive_ladder.BLOGGER_PER_PAGE
                moved = {"start": number + len(items)}
            new = [post for post in shaped if post and normalize_url(post["url"]) not in held]
            held.update(_addresses([post for post in shaped if post]))
            posts = await self._maybe_expand(source, new)
            collected += len(posts)
            pages_fetched += 1
            checkpoint = self._next(checkpoint, **moved, pages_fetched=pages_fetched, collected_posts=collected, end=end)
            yield ArchivePage(posts, checkpoint)
            if end:
                return

    async def _newsletter_pages(self, source: Source, checkpoint: dict, held: set):
        from insight_core.ingestion.kinds.substack import SubstackKind

        url = str(source["handle_or_url"])
        site = parsing.origin_from_source(url, "")
        # Never the owner's cookie: a publication on its own domain is read as anyone reads it.
        newsletter = SubstackKind(self.http, sid="", stored_urls=self.stored_urls)
        collected, pages_fetched = resume_counts(checkpoint)
        inner = checkpoint.get("inner") if isinstance(checkpoint.get("inner"), dict) else None
        rate = newsletter.profile.rate_limit()
        async for page in newsletter.archive_pages({**source, "handle_or_url": f"{site}/feed"}, UNBOUNDED, inner, rate):
            posts = []
            for post in page.posts:
                key = normalize_url(post.get("url"))
                if key in held:
                    continue
                held.add(key)
                post["source"] = url
                post[BACKLOG_KEY] = True
                post.setdefault("metadata", {})["archive_strategy"] = archive_ladder.API
                posts.append(post)
            collected += len(posts)
            pages_fetched += 1
            yield ArchivePage(posts, self._next(checkpoint, inner=page.checkpoint, pages_fetched=pages_fetched,
                                                collected_posts=collected))

    async def _listing_pages(self, source: Source, checkpoint: dict, held: set, rate: Any = None):
        """The blog's listing pages, one archive page each (their post links kept in the checkpoint, read by the
        shape the feed's items have), following rel=next or /page/N/; then each listed post one page each."""
        ladder = checkpoint.get("ladder") or {}
        # the shape of the feed's items on the source's own site (as the ladder's probe reads it): a link blog's
        # items link other sites, and a listing's links there are linked pages, never the source's posts
        site, feed = self._own(source, checkpoint)
        shape = archive_ladder.post_shape([item for item in ladder.get("items") or []
                                           if archive_ladder.own_site(item, site, feed)])
        urls: List[str] = list(checkpoint.get("urls") or [])
        walked = {normalize_url(url) for url in urls}
        listing, number = checkpoint.get("listing"), int(checkpoint.get("listing_page") or 1)
        pages_fetched = int(checkpoint.get("pages_fetched") or 0)
        start_pages = pages_fetched
        while listing and shape is not None:
            if pages_fetched > start_pages:
                await self._polite(rate)
            try:
                page, _ = await self.http.get_text(listing)
            except HttpError as exc:
                if exc.limiting:
                    raise
                page = ""
            listed = [url for url in archive_ladder.page_links(page, listing)
                      if url.rstrip("/") != listing.rstrip("/") and shape.matches(url)]
            fresh = [url for url in dict.fromkeys(listed) if normalize_url(url) not in walked]
            walked.update(normalize_url(url) for url in fresh)
            urls.extend(url for url in fresh if normalize_url(url) not in held)
            urls = urls[:archive_ladder.MAX_LISTED]
            following = (archive_ladder.next_page(page, listing, number)
                         if fresh and number < archive_ladder.MAX_LISTING_PAGES and len(urls) < archive_ladder.MAX_LISTED
                         else None)
            pages_fetched += 1
            checkpoint = self._next(checkpoint, listing=following, listing_page=number + 1, urls=urls,
                                    pages_fetched=pages_fetched, end=False)
            yield ArchivePage([], checkpoint)
            listing, number = following, number + 1
        checkpoint = self._next(checkpoint, listing=None, end=not urls)
        if not urls:
            yield ArchivePage([], checkpoint)
            return
        async for page in self._addressed(source, checkpoint, urls, held, rate):
            yield page

    async def _web_archive_pages(self, source: Source, checkpoint: dict, held: set, rate: Any = None):
        """The Web Archive's address index for the posts' section (opt-in): its list read once, then each address
        read from the live site, or its archived copy when the live one is gone."""
        urls = checkpoint.get("urls")
        if urls is None:
            ladder = checkpoint.get("ladder") or {}
            probe = archive_ladder.Ladder(self, source, [{"url": url} for url in ladder.get("items") or []], "",
                                          site=ladder.get("site") or None)
            try:
                urls = [[url, stamp] for url, stamp in await probe.cdx_entries()]
            except HttpError as exc:
                if exc.limiting:
                    raise
                urls = []
            except ValueError:
                urls = []
            urls = [entry for entry in urls if normalize_url(entry[0]) not in held][:archive_ladder.MAX_LISTED]
            checkpoint = self._next(checkpoint, urls=urls, pages_fetched=int(checkpoint.get("pages_fetched") or 0) + 1,
                                    end=not urls)
            yield ArchivePage([], checkpoint)
        if urls:
            async for page in self._addressed(source, checkpoint, urls, held, rate):
                yield page

    @staticmethod
    def _checkpoint(site: str, prefix: str, next_index: int, pages_fetched: int, collected: int, total: int,
                    skipped: Optional[Dict[str, int]] = None) -> dict:
        return {"mode": SITEMAP_MODE, "site": site, "prefix": prefix, "next_index": next_index,
                "pages_fetched": pages_fetched, "collected_posts": collected, "total_candidates": total,
                "skipped": dict(skipped or {})}

    async def _sitemap_read(self, posts: Sequence[Dict[str, Any]], *, site: Optional[str] = None, http: Any = None
                            ) -> Tuple[str, str, List[Tuple[str, Optional[datetime]]], int, Optional[str]]:
        """(the site, the feed's section, the sitemap's posts under it, how many entries the sitemap has, why it was
        refused): the source's own site (archive_ladder.source_site), the path its items there share (_section) and
        the sitemap's addresses there, newest lastmod first. No entries: no sitemap could be read. A sitemap of only
        another site's pages is refused (foreign_site)."""
        from insight_core.ingestion.kinds.page_watch import ARCHIVE_SITEMAPS, sitemap_entries   # page_watch imports this module

        if not site:
            return "", "/", [], 0, None
        links = [p["url"] for p in posts if isinstance(p.get("url"), str) and p["url"].startswith("http")]
        own = [link for link in links if archive_ladder.own_site(link, site)]
        prefix = feed_section(own) if own else "/"
        try:
            entries = await sitemap_entries(http or self.http, site + "/", prefix, posts_only=True, max_files=ARCHIVE_SITEMAPS)
        except Exception as exc:  # noqa: BLE001 - no sitemap: the feed is the archive
            logger.debug("Sitemap of %s not read: %s", site, exc)
            return site, prefix, [], 0, None
        if entries and not any(archive_ladder.own_site(loc, site) for loc, _ in entries):
            logger.info("Sitemap of %s lists another site's pages: refused", site)
            return site, prefix, [], len(entries), archive_ladder.FOREIGN_SITE
        return site, prefix, _under_section(entries, site, prefix), len(entries), None

    async def _sitemap_posts(self, posts: Sequence[Dict[str, Any]], *, site: Optional[str] = None,
                             prefix: Optional[str] = None) -> Tuple[str, str, List[Tuple[str, Optional[datetime]]]]:
        """(the site, the feed's section, the sitemap's posts under it), as _sitemap_read; no posts when the
        sitemap lists no more of them than the feed holds, or cannot be read."""
        from insight_core.ingestion.kinds.page_watch import ARCHIVE_SITEMAPS, sitemap_entries   # page_watch imports this module

        links = [p["url"] for p in posts if isinstance(p.get("url"), str) and p["url"].startswith("http")]
        if site is None or prefix is None:
            if not links:
                return "", "/", []
            site, prefix, listed, _, _ = await self._sitemap_read(posts, site=site)
        else:
            try:
                entries = await sitemap_entries(self.http, site + "/", prefix, posts_only=True, max_files=ARCHIVE_SITEMAPS)
            except Exception as exc:  # noqa: BLE001
                logger.debug("Sitemap of %s not read: %s", site, exc)
                return site, prefix, []
            listed = _under_section(entries, site, prefix)
        if len(listed) <= len(_addresses(links)) and links:
            return site, prefix, []
        return site, prefix, listed


    async def _sitemap_post(self, source: Source, url: str, lastmod: Optional[datetime], *,
                            archived: Optional[str] = None, site: Optional[str] = None) -> Any:
        """One older post from an address list, read from its page as page watch reads one; None when the page is
        no post, UNREADABLE when it cannot be read (a host limiting us stops the archive: it resumes). `archived`:
        the Web Archive's capture, read when the live page is gone (404 / 410). A page off the source's own site
        (`site`, its ladder's, else the feed's: archive_ladder.own_site) is never its post and is not read: an
        address strategy stores only the source's own pages; what it links elsewhere is a linked page."""
        from insight_core.ingestion.kinds.page_watch import article_post, not_post, page_dating, stated_precision

        feed = str(source.get("handle_or_url") or "")
        if not archive_ladder.own_site(url, site or feed, feed):
            return None
        try:
            page, _ = await self.http.get_text(url)
        except HttpError as exc:
            if exc.limiting:
                raise
            if archived and exc.status in (404, 410):
                try:
                    page, _ = await self.http.get_text(f"{archive_ladder.WAYBACK_URL}/{archived}id_/{url}")
                except (HttpError, ValueError) as again:
                    if isinstance(again, HttpError) and again.limiting:
                        raise
                    return UNREADABLE
            else:
                logger.info("Archive: %s could not be read (%s)", url, exc)
                return UNREADABLE
        except ValueError as exc:
            logger.info("Archive: %s could not be read (%s)", url, exc)
            return UNREADABLE
        # no date in its markup: its address's day before the sitemap's lastmod (often the last rebuild)
        date, how = page_dating(page, url)
        if date is None and parsing.meta_content(page, "og:type").lower() != "article":
            return None
        # then its address's month, else undated: the saver sorts it before the source's oldest post, never on top
        post = article_post(page, str(source["handle_or_url"]), url, date or address_hint(url) or lastmod,
                            adapter=self.name, precision=stated_precision(how))
        if post is None or not_post(page, url, post):
            return None
        post[BACKLOG_KEY] = True   # from the sitemap: never "new to you"
        return post

    async def _maybe_expand(self, source: Source, posts: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Read the article page of each new teaser post, one page at a time. A stored post is never re-read here
        (_read_again does); when the lookup fails nothing is read. A failed read is counted (full_text.with_page_try).
        """
        if not full_text.full_page_enabled(source):
            return posts
        teasers = [post for post in posts if full_text.page_is_article(post.get("url")) and full_text.is_teaser(post)]
        if not teasers:
            return posts
        try:
            stored = (await asyncio.to_thread(self.stored_urls, [post["url"] for post in teasers])
                      if self.stored_urls else set())
        except Exception as exc:  # noqa: BLE001 - the feed's own bodies are still saved
            logger.warning("Full-text lookup failed for %s: %s", source.get("handle_or_url"), exc)
            return posts
        expanded: Dict[str, Dict[str, Any]] = {}
        for index, post in enumerate(post for post in teasers if post["url"] not in stored):
            if index:
                await self.http.sleep(full_text.PAGE_DELAY_S)
            expanded[post["url"]] = await self._read(post, str(source.get("handle_or_url") or ""))
        return [expanded.get(post.get("url"), post) for post in posts]

    async def _read(self, post: Dict[str, Any], site: str) -> Dict[str, Any]:
        """The post read from its page, or its summary kept, with the read's outcome (why the page was not taken).
        A failed request (HttpError) is counted as a try, and so is nothing longer for a post with no body at all."""
        now = self.clock()
        try:
            read = await full_text.read_page(self.http, post["url"], full_text.body_text(post),
                                             title=post.get("title"), site=site)
        except HttpError as exc:
            logger.info("Full-text read failed for %s: %s", post["url"], str(exc)[:200])
            return full_text.with_outcome(full_text.with_page_try(post, now, failed=True), full_text.error_outcome(exc), now)
        except Exception as exc:  # noqa: BLE001 - the summary is kept
            logger.warning("Full-text read of %s went wrong (%s): %s", post["url"], type(exc).__name__, str(exc)[:200])
            return full_text.with_outcome(post, full_text.error_outcome(exc), now)
        if read.article is None:
            kept = full_text.with_page_try(post, now, failed=True) if full_text.read_failed(post, read) else post
            return full_text.with_outcome(kept, read.outcome, now, rendered=read.rendered)
        return full_text.with_outcome(full_text.with_full_text(post, *read.article, precision=read.precision),
                                     read.outcome, now, rendered=read.rendered)

    async def _read_again(self, source: Source, posts: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """The source's stored teasers whose page read failed, read again: a slice at a time, PAGE_DELAY_S apart.
        Each comes back as a post the saver writes in place, this try counted. A host limiting us (429, timeout)
        ends the slice; the rest wait for the next fetch."""
        if self.teasers_due is None or not full_text.full_page_enabled(source) or not source.get("id"):
            return posts
        try:
            due = await asyncio.to_thread(
                self.teasers_due, str(source["id"]), now=self.clock(), max_tries=full_text.MAX_PAGE_TRIES,
                apart=full_text.RETRY_APART, limit=full_text.RETRY_SLICE, waits=full_text.RETRY_WAITS)
        except Exception as exc:  # noqa: BLE001 - the fetch stands
            logger.warning("Teaser lookup failed for %s: %s", source.get("handle_or_url"), exc)
            return posts
        read_again: Dict[str, Dict[str, Any]] = {}
        for index, stored in enumerate(post for post in due if full_text.page_is_article(post.get("url"))):
            if index or posts:
                await self.http.sleep(full_text.PAGE_DELAY_S)
            now = self.clock()
            try:
                read = await full_text.read_page(self.http, stored["url"], full_text.body_text(stored),
                                                 title=stored.get("title"), site=str(source.get("handle_or_url") or ""))
            except HttpError as exc:
                read_again[stored["url"]] = full_text.with_outcome(
                    full_text.with_page_try(stored, now, failed=True), full_text.error_outcome(exc), now)
                if exc.limiting:
                    logger.info("%s is limiting us (%s): %s teasers left for the next fetch",
                                stored["url"], str(exc)[:200], len(due) - index - 1)
                    break
                continue
            except Exception as exc:  # noqa: BLE001 - not a failed request: no more tries
                logger.warning("Full-text read again of %s went wrong (%s): %s", stored["url"], type(exc).__name__,
                               str(exc)[:200])
                read = full_text.PageRead(full_text.error_outcome(exc))
            article = read.article
            # nothing longer ends it, unless the post has no body at all; a challenge is read again later
            counted = full_text.with_outcome(full_text.with_page_try(
                stored, now, failed=full_text.read_failed(stored, read)), read.outcome, now, rendered=read.rendered)
            read_again[stored["url"]] = (full_text.with_full_text(counted, *article, precision=read.precision)
                                         if article else counted)
        if read_again:
            logger.info("%s: %s teasers read again, %s in full", source.get("handle_or_url"), len(read_again),
                        sum(1 for post in read_again.values() if post["metadata"].get(full_text.FULL_TEXT_FLAG)))
        # A teaser still in the feed is the read-again post, once.
        return [post for post in posts if post.get("url") not in read_again] + list(read_again.values())


def _low_yield(checkpoint: Optional[dict]) -> bool:
    """An archive that read LOW_YIELD_PAGES pages and found a post in under LOW_YIELD_SHARE of them."""
    if not isinstance(checkpoint, dict):
        return False
    pages = int(checkpoint.get("pages_fetched") or 0)
    return pages >= archive_ladder.LOW_YIELD_PAGES and \
        int(checkpoint.get("collected_posts") or 0) < archive_ladder.LOW_YIELD_SHARE * pages


def _public(state: Dict[str, Any]) -> Dict[str, Any]:
    """A probe's state without what is kept in memory only (its "_" keys): what a checkpoint stores."""
    return {key: value for key, value in (state or {}).items() if not key.startswith("_")}


def _under_section(entries: Sequence[Tuple[str, Optional[str]]], site: str, prefix: str
                   ) -> List[Tuple[str, Optional[datetime]]]:
    """The sitemap's addresses on the site under the feed's section, newest lastmod first, once each; never a
    listing of other posts (page_watch.listing_address)."""
    from insight_core.ingestion.kinds.page_watch import listing_address   # page_watch imports this module

    publication = publication_of(host_of(site))
    found: Dict[str, Tuple[str, Optional[datetime]]] = {}
    for loc, lastmod in entries:
        path = urllib.parse.urlparse(loc).path or "/"
        key = normalize_url(loc)
        if (key and publication_of(host_of(loc)) == publication and path.startswith(prefix)
                and path.rstrip("/") + "/" != prefix and not listing_address(loc, prefix)):
            found.setdefault(key, (loc, parsing.parse_datetime_value(lastmod)))
    epoch = datetime.min.replace(tzinfo=timezone.utc)
    return sorted(found.values(), key=lambda entry: entry[1] or epoch, reverse=True)


def _addresses(posts_or_urls: Sequence[Any]) -> set:
    """The normalized addresses of posts (or of addresses)."""
    return {normalize_url(item["url"] if isinstance(item, dict) else item) for item in posts_or_urls} - {None}


def feed_section(links: Sequence[str]) -> str:
    """The path a feed's items share, their own last segment and date folders aside: "/posts/" for
    /posts/2021/03/a and /posts/2020/12/b, "/" for /a/ and /b/."""
    folders = [parsing.path_segments(link)[:-1] for link in links]
    shared: List[str] = []
    for parts in zip(*folders):
        if len(set(parts)) != 1:
            break
        shared.append(parts[0])
    while shared and shared[-1].isdigit():
        shared.pop()
    return "/" + "".join(f"{part}/" for part in shared)
