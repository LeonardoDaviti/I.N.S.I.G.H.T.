"""One post for the reader: its detail and reader state (opens, reading time, favourite, position)."""
from __future__ import annotations

import html as html_lib
import json
from contextlib import contextmanager
from datetime import timedelta
import uuid
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple
from urllib.parse import urljoin

import psycopg

from insight_core.db import database as db
from insight_core.ingestion import full_text

from insight_core.logs.core.logger_config import get_component_logger
from insight_core.db.repo_interactions import SEEN_BATCH, SEEN_SURFACES, PostInteractionsRepository
from insight_core.db.repo_post_refs import PostRefsRepository
from insight_core.db.repo_reader import ReaderRepository, voice_sources
from insight_core.utils.byline import aggregators, repost_of
from insight_core.markx.discussions import header as discussion_header
from insight_core.utils.byline import of_row as byline_of
from insight_core.services.news_service import NewsService
from insight_core.db.repo_post_parts import body, shown_title
from insight_core.utils.media import post_media
from insight_core.utils.news_rules import NEWS_DAYS
from insight_core.utils.post_links import body_hrefs, public_html
from insight_core.utils.url_normalization import normalize_url
from insight_core.utils.post_fields import link_kind, quote_byline_linked


def _with_quoted(content_html: Optional[str], quoted: Optional[str]) -> Optional[str]:
    """The HTML whose links internal_links looks up, with the quoted tweet's x.com address the byline links (0126)."""
    return f'{content_html or ""}<a href="{html_lib.escape(quoted, quote=True)}"></a>' if quoted else content_html


class PostDetailService:
    """Serve the detail view of a single post."""

    def __init__(self, db_url: str):
        self.db_url = db_url
        self.logger = get_component_logger("post_detail_service")
        self.interactions = PostInteractionsRepository()
        self.reader_repo = ReaderRepository()
        self.news = NewsService(db_url)

    def get_post_by_id(self, post_id: str) -> Optional[Dict[str, Any]]:
        with db.connection(self.db_url) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT
                      p.id,
                      p.source_id,
                      p.url,
                      p.external_id,
                      p.published_at,
                      p.fetched_at,
                      p.title,
                      p.content,
                      p.content_html,
                      p.media_urls,
                      p.categories,
                      p.metadata,
                      p.lang,
                      p.language_code,
                      p.language_confidence,
                      p.normalized_url,
                      p.canonical_url,
                      p.url_host,
                      p.content_hash,
                      p.created_at,
                      p.updated_at,
                      s.platform,
                      s.handle_or_url,
                      s.settings,
                      p.author,
                      p.reposted_by,
                      -- A Telegram album's pictures (issue 0069): shown in its post's body.
                      (SELECT string_agg(a.content_html, '' ORDER BY a.published_at, length(a.url), a.url)
                         FROM posts a WHERE a.album_of = p.id),
                      -- Its parts (issue 0076: read once, when it was saved).
                      pp.title, pp.text_cut, pp.text_decode_entities, pp.text_cut_leaves_break, pp.text_copy, pp.html_cut, pp.html_decode_entities, pp.html_cut_leaves_break, pp.html_copy, pp.quoted, pp.quote_only, pp.folded, pp.counts, pp.link_target,
                      p.published_precision
                    FROM posts p
                    JOIN sources s ON s.id = p.source_id
                    LEFT JOIN post_parts pp ON pp.post_id = p.id
                    WHERE p.id = %s
                    """,
                    (post_id,),
                )
                row = cur.fetchone()
                # the classics this post builds on: at most 2
                background = self.news.background(cur, post_id) if row else []
                story = self.story(cur, post_id, str(row[1])) if row else None
                # keyed by the hrefs as the page gets them (public_html: absolute and public, 0307)
                internal = self.internal_links(cur, post_id, row[2], _with_quoted(public_html(row[8], row[2]), row[36]),
                                               row[7]) if row else {}
                link = self.link(cur, row[40], story, row[2]) if row else None
                news = self.news_row(cur, post_id, str(row[1])) if row else None
                # an aggregator's page names its own site (byline.aggregators), and its thread is linked (0280)
                aggregator = bool(row) and str(row[1]) in aggregators(cur, [row[1]])
                thread = discussion_header(cur, post_id, row[2], row[11]) if row else None

        if not row:
            return None

        source_settings = row[23] or {}
        media = post_media(row[9], row[2])
        # the parsed text: after a title taken from it, without a feed's own lines; a quote of a post of its own
        # thread is folded (the thread lists it)
        quoted = row[36] if story and story["thread"] and not row[37] else None
        if row[27] is None:   # not parsed yet: as it was stored
            title, content, html = row[6], row[7], row[8]
        elif quoted and quoted in {normalize_url(p["url"]) for p in story["posts"]}:
            title, content, html = row[27], row[38]["text"], row[38]["body"]   # its quote card folded
        else:
            title, content, html = row[27], body(row[7], row[28:32]), body(row[8], row[32:36])
        # the quote card's byline opens the quoted tweet (inside INSIGHT when it is stored)
        html = quote_byline_linked(html, row[36])
        counts ={"points": row[39]["points"], "comments": row[39]["comments"]} if row[39] else None
        return {
            "id": str(row[0]),
            "source_id": str(row[1]),
            "url": row[2],
            "external_id": row[3],
            "published_at": row[4].isoformat() if row[4] else None,
            "published_precision": row[41],   # "month": shown as its month alone (0180)
            "fetched_at": row[5].isoformat() if row[5] else None,
            "title": title,
            "counts": counts,
            "content": content,
            # its links public and absolute at output (the stored HTML as it came: 0307)
            "content_html": public_html(html + row[26] if html and row[26] else html, row[2]),
            "media_urls": row[9] or [],
            "images": media["images"],
            "video": media["video"],
            "categories": row[10] or [],
            "metadata": row[11] or {},
            "lang": row[12],
            "language_code": row[13],
            "language_confidence": float(row[14]) if row[14] is not None else None,
            "normalized_url": row[15],
            "canonical_url": row[16],
            "url_host": row[17],
            "content_hash": row[18],
            "created_at": row[19].isoformat() if row[19] else None,
            "updated_at": row[20].isoformat() if row[20] else None,
            "platform": row[21],
            "source": row[22],
            "source_display_name": source_settings.get("display_name") or row[22],
            "background": background,
            "story": story,
            "repost": repost_of(row[21], row[22], row[24], row[25]),
            "byline": byline_of(source_settings.get("display_name") or row[22], row[21], row[22], row[24],
                                ((row[11] or {}).get("forwarded_from") or {}).get("name"), row[36], url=row[2],
                                aggregator=aggregator),
            "discussion": thread,   # {name, url, total}: the post's thread on a discussion site, or None
            "internal_links": internal,
            "link": link,
            "news": news,
            # why it shows only its feed's summary, or None
            "teaser_reason": full_text.teaser_reason(row[11], url=row[2], title=row[6], content_html=row[8]),
        }

    def news_row(self, cur: psycopg.Cursor, post_id: str, source_id: str) -> Optional[Dict[str, Any]]:
        """The post's "In News" line: the row of the News the reader reads that holds it (Main's, else its
        source's), as News shows it, or None. While Mark X has News (NewsService.rows_of) it is the Mark X row of
        that run (0307: Mark IX's row named another headline in 21 of 25 rows and other counts):
        {id, row (the News item's story.id: `/?view=news&row=<row>` targets it), title (its headline), voices,
        lead_id, scope, mark "x", story (its main Mark X story)}; Mark IX's row (mark "ix", story None) only when
        News itself reads Mark IX."""
        run, _note = self.news.rows_of(cur)
        if run is None:
            got = self.news.row_of(cur, post_id, source_id)
            return {**got, "row": got["id"], "mark": "ix", "story": None} if got else None
        from insight_core.markx import news as mx_news
        cur.execute("""SELECT id::text, posts FROM mx_news WHERE run_id = %s AND first_at >= %s AND posts @> %s::jsonb
                        ORDER BY voices DESC, id LIMIT 1""",
                    (run, self.news.clock() - timedelta(days=NEWS_DAYS), json.dumps([{"post_id": str(post_id)}])))
        found = cur.fetchone()
        if not found:
            return None
        for scope in ("all", f"source:{source_id}"):
            for item in self.news.news_on(cur, scope, found[0], mx_run=run)["items"]:
                return {"id": item["story"]["id"], "row": item["story"]["id"], "title": item["title"],
                        "voices": item["story"]["voices"], "lead_id": item["id"], "scope": scope, "mark": "x",
                        "story": mx_news.main_story({"posts": found[1] or []})}
        return None

    @staticmethod
    def story(cur: psycopg.Cursor, post_id: str, source_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """The post's story as the feed row carries it (the same query), when it has 2+ voices, is a thread or
        another source shared it; else None."""
        item: Dict[str, Any] = {"id": str(post_id)}
        ReaderRepository.attach_stories(cur, [item])
        story = item.get("story")
        others = story and source_id and any(source["id"] != source_id for source in voice_sources(story["sources"]))
        if not story or not (story["voices"] >= 2 or story["thread"] or others):
            return None
        # a thread's replies carry their HTML and internal links, as the post does; a reply quoting a post of its own
        # story is folded (`quotes_above`)
        replies = {p["id"]: p for p in story["posts"] if p["parent_reason"] == "thread"}
        if replies:
            cur.execute("SELECT p.id, p.url, p.content_html, p.content, p.normalized_url, pp.quoted, pp.folded FROM posts p "
                        "LEFT JOIN post_parts pp ON pp.post_id = p.id WHERE p.id = ANY(%s::uuid[])",
                        ([post_id, *(p["id"] for p in story["posts"])],))
            rows = cur.fetchall()
            in_story = {row[4] for row in rows}
            for reply_id, url, content_html, content, _, quoted, folded in rows:
                reply = replies.get(str(reply_id))
                if reply is None:
                    continue
                reply["quotes_above"] = quoted is not None and quoted in in_story
                reply["html"] = public_html(folded["html"] if reply["quotes_above"]
                                            else quote_byline_linked(content_html, quoted), url)
                reply["internal_links"] = PostDetailService.internal_links(cur, str(reply_id), url,
                                                                           _with_quoted(public_html(content_html, url),
                                                                                        quoted), content)
        return story

    @staticmethod
    def link(cur: psycopg.Cursor, url: Optional[str], story: Optional[Dict[str, Any]],
             post_url: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """The page a link post shares: {url, title, post_id, kind}, titled by the stored post at its address, else
        by its story's outside origin. `kind`: a picture opens the picture; a Reddit video plays on `post_url`."""
        if not url:
            return None
        kind = link_kind(url)
        if kind == "video" and post_url:
            return {"url": post_url, "title": None, "post_id": None, "kind": kind}
        address = normalize_url(url)
        cur.execute(f"SELECT p.id, {shown_title()} FROM posts p WHERE p.normalized_url = %s ORDER BY p.fetched_at, p.id LIMIT 1",
                    (address,))
        stored = cur.fetchone()
        origin = (story or {}).get("origin") or {}
        title = stored[1] if stored else origin.get("title") if origin.get("url") == address else None
        return {"url": url, "title": title or None, "post_id": str(stored[0]) if stored else None, "kind": kind}

    @staticmethod
    def internal_links(cur: psycopg.Cursor, post_id: str, post_url: Optional[str],
                       content_html: Optional[str], content: Optional[str]) -> Dict[str, str]:
        """{href as the post's text has it: the id of the stored post at that address}: the exact url, else the
        first seen at its normalized address. Not the post itself."""
        hrefs: List[str] = []
        urls: List[str] = []
        normalized: List[str] = []
        for href in body_hrefs(content_html, content):
            try:   # a malformed address (a "port" that is a sentence) is skipped, never fatal
                absolute = urljoin(post_url or "", href)
                address = normalize_url(absolute) if absolute.lower().startswith(("http://", "https://")) else None
            except ValueError:
                continue
            if address:
                hrefs.append(href)
                urls.append(absolute)
                normalized.append(address)
        if not hrefs:
            return {}
        cur.execute(
            """
            SELECT k.href, t.id
            FROM unnest(%s::text[], %s::text[], %s::text[]) AS k(href, url, address)
            JOIN LATERAL (SELECT tp.id FROM posts tp
                          WHERE (tp.url = k.url OR tp.normalized_url = k.address) AND tp.id <> %s::uuid
                          ORDER BY tp.url = k.url DESC, tp.fetched_at, tp.created_at, tp.id LIMIT 1) t ON TRUE
            """,
            (hrefs, urls, normalized, str(post_id)),
        )
        return {href: str(target) for href, target in cur.fetchall()}

    def connected(self, post_id: str, *, full: bool = False) -> Optional[Dict[str, Any]]:
        """The post's Connected block {earlier, later, outside, more}, None for no such post; asked for apart from
        the post so the post never waits on it."""
        with db.connection(self.db_url) as conn:
            with conn.cursor() as cur:
                return PostRefsRepository.connected(cur, post_id, full=full)

    def get_post_reader_state(self, post_id: str) -> Dict[str, Any]:
        with db.connection(self.db_url) as conn:
            with conn.cursor() as cur:
                return self.interactions.get_post_reader_state(cur, post_id)

    def record_post_open(self, post_id: str, *, metadata: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Log the open and mark the post read (the first read time is kept), in one transaction."""
        with self._post_write(post_id) as cur:
            stored = self.interactions.record_post_interaction(cur, post_id, "opened", metadata or {})
            self.reader_repo.set_read(cur, [post_id], True)
        return stored

    @contextmanager
    def _post_write(self, post_id: str) -> Iterator[psycopg.Cursor]:
        """One transaction that writes about a post; LookupError (404) when there is no such post."""
        try:
            with db.transaction(self.db_url) as cur:
                yield cur
        except psycopg.errors.ForeignKeyViolation:
            raise LookupError(f"Post {post_id} not found") from None

    def record_reading_session(
        self,
        post_id: str,
        *,
        duration_seconds: int,
        metadata: Optional[Dict[str, Any]] = None,
        active_seconds: Optional[int] = None,
        depth: Optional[float] = None,
    ) -> Dict[str, Any]:
        """One reading session: duration_seconds the time the post was current and visible; active_seconds (never
        more than it) the time also focused with input or a scroll in the last minute; depth (0-1) the farthest the
        article body was read to. The last two only when the reader measured them."""
        duration = max(0, int(duration_seconds))
        payload: Dict[str, Any] = {**(metadata or {}), "duration_seconds": duration}
        if active_seconds is not None:
            payload["active_seconds"] = min(duration, max(0, int(active_seconds)))
        if depth is not None:
            payload["depth"] = round(min(1.0, max(0.0, float(depth))), 3)
        with self._post_write(post_id) as cur:
            stored = self.interactions.record_post_interaction(cur, post_id, "reading_session", payload)
        return stored

    def record_source_open(self, post_id: str, url: str) -> Dict[str, Any]:
        """The reader opened the post's original (or the page it reads on) from INSIGHT: one "opened_source"."""
        url = (url or "").strip()
        if not url.lower().startswith(("http://", "https://")):
            raise ValueError("url must be an http(s) address")
        with self._post_write(post_id) as cur:
            return self.interactions.record_post_interaction(cur, post_id, "opened_source", {"url": url[:2048]})

    def record_seen(self, items: Sequence[Tuple[str, str]]) -> int:
        """Rows the reader saw in a list (post_seen, one row a post, surface and day): each item a (post id,
        surface). A ValueError (400) for an unknown surface, a bad id or too many items."""
        if len(items) > SEEN_BATCH:
            raise ValueError(f"at most {SEEN_BATCH} items per request")
        clean = []
        for post, surface in items:
            if surface not in SEEN_SURFACES:
                raise ValueError(f"surface must be one of {', '.join(SEEN_SURFACES)}")
            try:
                clean.append((str(uuid.UUID(str(post))), surface))
            except ValueError:
                raise ValueError("post must be a post UUID") from None
        if not clean:
            return 0
        with db.transaction(self.db_url) as cur:
            return self.interactions.record_seen(cur, clean)

    def reading_summary(self, days: Optional[int]) -> Dict[str, Any]:
        """GET /api/reading/summary: what the reader opened and saw over the last `days` (None: all time)."""
        if days is not None and not 1 <= days <= 3660:
            raise ValueError("days must be 1 to 3660, or all")
        with db.connection(self.db_url) as conn:
            with conn.cursor() as cur:
                return self.interactions.reading_summary(cur, days)

    def save_position(self, post_id: str, block: Optional[int], blocks: Optional[int]) -> None:
        """Where a long post was left; block None clears it (the post was finished)."""
        with self._post_write(post_id) as cur:
            self.reader_repo.set_position(cur, post_id, block, blocks)

    def toggle_favorite(self, post_id: str, favorited: bool) -> Dict[str, Any]:
        interaction_type = "favorited" if favorited else "unfavorited"
        with self._post_write(post_id) as cur:
            stored = self.interactions.record_post_interaction(
                cur, post_id, interaction_type, {"favorited": favorited}
            )
            self.reader_repo.set_starred(cur, post_id, favorited)
        state = self.get_post_reader_state(post_id)
        return {
            "post_id": post_id,
            "favorited": state.get("is_favorited", False),
            "interaction": stored,
            "reader_state": state,
        }
