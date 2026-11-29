"""News and Classics (0051): what many of your sources cover now, and what they keep citing.

News joins the stories by the names surging in titles and scores them (utils/news_rules.py); Classics are the pages
your sources keep linking over months. The job part (`refresh`, `update`) runs inside the story job's transaction and
rewrites only its own window (every News row is kept). The reads (`news`, `classics`, `since`) serve the pages; the
Main feed is never reordered. No AI.
"""
from __future__ import annotations

import re
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from typing import Any, Callable, Dict, FrozenSet, Iterable, List, NamedTuple, Optional, Sequence, Set, Tuple

from insight_core.db import database as db
from insight_core.db.repo_discover import DiscoverRepository
from insight_core.db.repo_news import NewsRepository
from insight_core.db.repo_reader import FeedScope, ReaderRepository, story_voices
from insight_core.db.repo_stories import SourceFacts
from insight_core.services import page_titles
from insight_core.utils import voice
from insight_core.utils.addresses import paper_id
from insight_core.utils.paging import page_of
from insight_core.utils.classic_rules import Citation, Classic, cited_again, classic_order, classics
from insight_core.utils.story_rules import page_key, paper_aliases
from insight_core.utils.news_rules import (NAME_MIN_POSTS, NAME_SKIP_KINDS, NEWS_DAYS, NEWS_EDGE, NEWS_KEEP, NEWS_RECENT, SCOPE_ROLES,
                                          Surge, heads_of, lead, longest, main_story, name_surges, names, news, phrases,
                                          phrases_among)
from insight_core.utils.story_rules import Story, StoryPost


class Titled(NamedTuple):
    """What the name rule (news_rules.name_surges) reads of a titled post: StoryPost's id, source_id, kind, t, title
    and place (an author is never read: a title row's place is its source's), in a tuple (0283: ~100 B, not ~1 kB)."""
    id: str
    source_id: str
    kind: str
    t: datetime
    title: str
    place: str


PARTS = ("recent", "earlier")    # "Last 48 hours", the rest (the reader splits it by week)
WORDS = re.compile(r"\w+")




_EXTRAS: Dict[str, Any] = {"key": None, "value": ({}, None)}   # the kept Mark X view's extras, parsed once per view


def markx_extras(cur: Any) -> Tuple[Dict[str, Dict[str, Any]], Optional[Dict[str, Any]]]:
    """What Mark X's News page shows of a row, for the reader's News (0286: one News): {row id: {tag, story, chain,
    built, folded, surging, headline_from}} and Haiku's sections, from the "all" view the jobs process keeps
    (markx/news.kept_page: never built in a request), parsed once per kept view. ({}, None) when none is kept."""
    import hashlib
    import json
    from insight_core.markx import news as mx_news
    kept = mx_news.kept_page(cur, only_differences=False)
    if not kept:
        return {}, None
    key = hashlib.sha1(kept).hexdigest()
    if _EXTRAS["key"] != key:
        view = mx_news.reader_view(json.loads(kept))
        rows = {}
        for r in view.get("items") or []:
            rows[str(r.get("id"))] = {
                "tag": r.get("tag"), "story": r.get("story"), "chain": r.get("chain"), "built": r.get("built"),
                "folded": r.get("folded") or 0,
                "surging": [s["name"] for s in r.get("surging") or [] if isinstance(s, dict) and s.get("name")],
                "headline_from": (r.get("headline") or {}).get("from")}
        _EXTRAS.update(key=key, value=(rows, view.get("sections")))
    return _EXTRAS["value"]

def saved_page_named(row: Dict[str, Any]) -> None:
    """A page you saved is named in News by whose page it is, not by your saved pages' source (0286: rows read "Saved"
    over Edwin Arbus's statement on x.com): a tweet by its account (@user), else its publication; it says it was saved
    by you. It still leads when it is the story's origin: often the original article, the best page to read."""
    if row.get("platform") != "saved":
        return
    from insight_core.utils.addresses import host_of, is_tweet, publication_of, tweet_author
    url = row.get("url") or ""
    user = tweet_author(url) if is_tweet(url) or host_of(url) in ("twitter.com", "x.com") else None
    name = f"@{user}" if user else publication_of(host_of(url))
    if name:
        row["source_display_name"] = name
        if isinstance(row.get("byline"), dict):
            row["byline"] = {**row["byline"], "via": name}
    row["saved_by_you"] = True

class NewsService:
    def __init__(self, db_url: str, *, repo: NewsRepository | None = None,
                 clock: Callable[[], datetime] | None = None):
        self.db_url = db_url
        self.repo = repo or NewsRepository()
        self.clock = clock or (lambda: datetime.now(timezone.utc))

    # ---- the job ------------------------------------------------------------------------

    keep = NEWS_KEEP

    def refresh(self, cur: Any, *, posts: Sequence[StoryPost], stories: Sequence[Story],
                sources: SourceFacts) -> Dict[str, Any]:
        """News, surges and every classic of a full story run, on the caller's transaction. Returns counts."""
        raw = name_surges(self._titled(sources, self.repo.load_titles(cur, None)), self.repo.followed_since(cur))
        surges_changed = self.repo.write_surges(cur, raw)
        found = sorted(longest(raw), key=lambda s: (s.at, s.name))
        since = self.clock() - NEWS_KEEP
        stories_now = self.rows(posts=posts, stories=stories, found=found, since=since)
        news_changed, news_removed = self.repo.write_news(cur, stories_now, since=since)
        self.repo.write_owners(cur, getattr(sources, "owners", {}))
        found_classics = self._classics(cur, sources)
        classics_changed = self.repo.write_classics(cur, found_classics)
        return {"names": len(found), "surges_changed": surges_changed, "news": len(stories_now),
                "news_changed": news_changed, "news_removed": news_removed, "classics": len(found_classics),
                "classics_changed": classics_changed}

    @staticmethod
    def rows(*, posts: Sequence[StoryPost], stories: Sequence[Story], found: Sequence[Surge],
             since: datetime, judged: Optional[Iterable[FrozenSet[str]]] = None) -> List[Any]:
        """A full run's News rows since `since` (not written here); a row is in the window by its first post.
        `judged`: Mark X's connected story pairs (news_rules.news)."""
        edge = since - NEWS_EDGE
        shown = [s for s in stories if s.first_at >= edge]
        in_story = {p.id for s in stories for p in s.posts}
        ids = {p.id for s in shown for p in s.posts} | {p.id for p in posts if p.id not in in_story and p.t >= edge}
        return [s for s in news([p for p in posts if p.id in ids], shown, found, judged=judged)
                if s.first_at >= since]

    def update(self, cur: Any, *, sources: SourceFacts, posts: Dict[str, StoryPost],
               load: Callable[[Iterable[str]], None], touched: Set[str], titles: Sequence[Optional[str]],
               urls: Sequence[str], since: datetime, before: Optional[datetime]) -> Dict[str, int]:
        """News and Classics after an incremental batch, on its transaction, as a full run makes them (around
        `touched`, `titles`' names, `urls` and the window's move since `before`)."""
        old = {(s.name, s.at, tuple(s.posts)) for s in longest(self.repo.stored_surges(cur))}
        surges_changed = self.judge_names(cur, sources, titles)
        raw = self.repo.stored_surges(cur)
        found = sorted(longest(raw), key=lambda s: (s.at, s.name))
        seeds = set(touched) | {p for name, at, ps in old ^ {(s.name, s.at, tuple(s.posts)) for s in found} for p in ps}
        edge = since - NEWS_EDGE   # a row is in the window by its first post: read from the edge before it
        if before is not None and before != since:
            lo, hi = min(before, since) - NEWS_EDGE, max(before, since)
            seeds |= set(self.repo.window_posts(cur, lo, hi))
        surges_of: Dict[str, List[Surge]] = defaultdict(list)
        for s in found:
            for pid in s.posts:
                surges_of[pid].append(s)
        # grow the seeds by their stories, the roundups mentioning those and their surges until nothing joins
        group, frontier, stories = set(seeds), set(seeds), {}
        while frontier:
            held = self.repo.stories_of(cur, sorted(frontier), edge)
            stories.update(held)
            more = self.repo.news_mates(cur, sorted(frontier))
            more |= {pid for story in held.values() for pid in (*story["posts"], *story["mentions"])}
            more |= {pid for f in frontier for s in surges_of.get(f, ()) for pid in s.posts}
            frontier = more - group
            group |= frontier
        shown = set(self.repo.window_posts(cur, edge, ids=sorted(group)))
        load(shown)
        window = [posts[pid] for pid in sorted(shown) if pid in posts]
        held = [Story(id=sid, first_at=edge, posts=[posts[pid] for pid in story["posts"] if pid in posts], voices=0,
                      roles={}, reasons={}, mentions=story["mentions"]) for sid, story in sorted(stories.items())]
        stories_now = [s for s in news(window, held, found) if s.first_at >= since]   # a row begun before is left whole
        news_changed, news_removed = self.repo.write_news(cur, stories_now, since=since, post_ids=sorted(group))
        self.repo.write_owners(cur, getattr(sources, "owners", {}))
        # A classic no link points to any more goes, as in a full run.
        urls = sorted(set(urls) | set(self.repo.unlinked_classics(cur)))
        urls = self.repo.paper_paths(cur, urls)   # a paper's every path is one classic
        urls = self.repo.moved_paths(cur, urls)
        found_classics = self._classics(cur, sources, urls)
        classics_changed = self.repo.write_classics(cur, found_classics, urls)
        return {"surges_changed": surges_changed, "news_posts": len(group), "news_changed": news_changed,
                "news_removed": news_removed, "classics_changed": classics_changed}

    def judge_names(self, cur: Any, sources: SourceFacts, titles: Optional[Sequence[Optional[str]]]) -> int:
        """Judge again the surges of the names these titles say (every name when None). Returns rows changed."""
        followed = self.repo.followed_since(cur)
        if titles is None:
            raw = name_surges(self._titled(sources, self.repo.load_titles(cur, None)), followed)
            return self.repo.write_surges(cur, raw)
        said = set().union(*(phrases(t) for t in titles if t))
        if not said:
            return 0
        judged = self.repo.named(cur, sorted(said), NAME_MIN_POSTS) | self.repo.surging(cur, sorted(said))
        if not judged:
            return 0
        named_by = self.repo.naming(cur, sorted(judged))
        naming = set().union(*named_by.values())
        # name_surges reads, of the loose matches, only the posts that name one (`named_by`) or say one: the rest
        # are left on the cursor (0283: ~100k rows a batch, a few thousand kept)
        heads = heads_of(judged)
        titled = self._titler(sources)
        rows = {pid: titled(pid, source_id, t, title)
                for pid, source_id, t, title in self.repo.titles_saying(cur, sorted({"%".join(WORDS.findall(n)) for n in judged}))
                if pid in naming or phrases_among(title, judged, heads)}
        rows.update((r["id"], titled(r["id"], r["source_id"], r["t"], r["title"]))
                    for r in self.repo.titles_of(cur, sorted(naming - rows.keys())))
        raw = name_surges(list(rows.values()), followed, only=judged, named_by=named_by)
        return self.repo.write_surges(cur, raw, judged)

    @staticmethod
    def names_of(post: StoryPost) -> Set[str]:
        """The names in a post's title (or its opening, as load_titles), none for NAME_SKIP_KINDS."""
        said = post.opening or post.title
        return names(said) if said and post.kind not in NAME_SKIP_KINDS else set()

    @staticmethod
    def _titled(sources: SourceFacts, rows: Iterable[Dict[str, Any]]) -> List[Titled]:
        titled = NewsService._titler(sources)
        return [titled(row["id"], row["source_id"], row["t"], row["title"]) for row in rows]

    @staticmethod
    def _titler(sources: SourceFacts) -> Callable[[str, str, datetime, str], Titled]:
        """A title row as name_surges reads it (`Titled`), each source's facts told once."""
        of: Dict[str, Tuple[str, str, str]] = {}

        def titled(pid: str, source_id: str, t: datetime, title: str) -> Titled:
            got = of.get(source_id)
            if got is None:
                kind = sources.kind.get(source_id, "site")
                place = (voice.source_key(source_id) if kind == "reddit"
                         else voice.key(kind, source_id, sources.publication(source_id)))
                got = of[source_id] = (source_id, kind, place)
            return Titled(pid, got[0], got[1], t, title, got[2])
        return titled

    def _classics(self, cur: Any, sources: SourceFacts, targets: Optional[Sequence[str]] = None) -> List[Classic]:
        """The classics among the kept links (to `targets`, when given), titled as page_titles.evidence titles them."""
        citations, stored, aliases = self._cited(cur, sources, targets)
        found = classics(citations, stored)
        outside = [c.target for c in found if c.post_id is None]
        titles = page_titles.evidence(cur, sources, outside, aliases=aliases) if outside else {}
        for c in found:
            if c.post_id is None:
                c.title = titles.get(c.target) or c.title
        return found

    def _citations(self, cur: Any, sources: SourceFacts, targets: Optional[Sequence[str]] = None):
        """`_cited`'s citations and stored posts."""
        return self._cited(cur, sources, targets)[:2]

    def _cited(self, cur: Any, sources: SourceFacts, targets: Optional[Sequence[str]] = None):
        """(the kept links as citations, the stored posts they are, aliases: a paper's paths or a moved page as one)."""
        rows = self.repo.citations(cur, reddit=sources.of_kind("reddit"), saved=sources.of_kind("saved"), targets=targets)
        papers: Dict[str, Set[str]] = defaultdict(set)
        at: Dict[str, Optional[str]] = {}
        for row in rows:
            at.setdefault(row["target"], row["stored"])
            if paper_id(row["target"]):
                papers[page_key(row["target"]) or row["target"]].add(row["target"])
        aliases = paper_aliases(papers.values(), stored=[t for t, sid in at.items() if sid])
        for old, (new, post_id) in self.repo.moved_pages(cur, sorted(at) if targets is not None else None).items():
            if old in at:
                aliases[old] = new
                at.setdefault(new, post_id)
        authors: Dict[str, Optional[str]] = {}
        out = []
        for row in rows:
            if row["post_id"] not in authors:
                authors[row["post_id"]] = row["author"]
            key = self._voice(sources, row["source_id"], authors[row["post_id"]])
            target = aliases.get(row["target"], row["target"])
            out.append(Citation(voice=key, name=sources.voice_name(key, row["source_id"]),
                                source_id=row["source_id"], t=row["t"], target=target,
                                stored=row["stored"] if target == row["target"] else at.get(target), text=row["text"]))
        stored = {}
        for row in self.repo.stored_posts(cur, sorted({c.stored for c in out if c.stored})):
            stored[row["id"]] = (self._voice(sources, row["source_id"], None), row["t"], row["title"])
        return out, stored, aliases

    @staticmethod
    def _voice(sources: SourceFacts, source_id: str, author: Optional[str]) -> str:
        return voice.key(sources.kind.get(source_id, "site"), source_id, sources.publication(source_id), author)

    # ---- News ---------------------------------------------------------------------------

    def news(self, scope: str | None = None, *, limit: Optional[int] = None,
             cursor: Optional[str] = None, mark: str = "main", order: Optional[str] = None,
             unread: bool = False) -> Dict[str, Any]:
        """The News of a scope: its 2+ voice stories of the last NEWS_DAYS, each its lead as a feed row with `story`
        and `news`. `mark`: "main" reads Mark X's rows when it has some (`rows_of`), else Mark IX's with a `note`; "ix"
        Mark IX's. With `unread`, only unread rows."""
        with db.connection(self.db_url) as conn, conn.cursor() as cur:
            run, note = self.rows_of(cur, mark)
            answer = {**self.news_on(cur, scope, mx_run=run, order=order), "mark": "x" if run else "ix",
                      "fallback": note is not None, "note": note}
            if run:
                extras, sections = markx_extras(cur)
                for i in answer["items"]:
                    got = extras.get(i["story"]["id"])
                    if got:
                        i["news"]["markx"] = got
                answer["sections"] = sections
        answer = read_state(answer, unread)
        if limit is None:
            return answer
        items, next_cursor = page_of(answer["items"], limit, cursor)
        return {**answer, "items": items, "next_cursor": next_cursor}

    MARKX_EMPTY = "Mark X has no News yet (a new install, or its worker has not run): this is the older News."
    MARKX_OFF = "Mark X is off on this install: this is the older News."

    def since(self, at: Optional[datetime] = None) -> Dict[str, Any]:
        """The "Since you looked" view, read only (`look` sets the look): {look, first, news (`since_rows` of Main's
        News), tracks (each topic track's `track_brief.since_lines`, Mark X on only)}; never looked: SINCE_FIRST."""
        from insight_core.markx import api as mx_api, track_brief, track_subtopics, tracks
        with db.connection(self.db_url) as conn, conn.cursor() as cur:
            stored = track_subtopics.reader_look(cur)
            look = at or stored or self.clock() - SINCE_FIRST
            run, _ = self.rows_of(cur)
            news = since_rows(self.news_on(cur, "all", mx_run=run)["items"], look)
            shown = []
            if mx_api.enabled():
                for t in tracks.described(cur):
                    own = track_subtopics.seen(cur, t["folder_id"])["track"]
                    since = look if at or not own else max(look, datetime.fromisoformat(own))
                    try:
                        shown.append(track_brief.since_lines(cur, t["folder_id"], since, now=self.clock()))
                    except KeyError:
                        continue
        return {"look": look.isoformat(), "first": at is None and stored is None, "news": news,
                "tracks": [t for t in shown if t["new"] or t["also"]]}

    def look(self) -> Dict[str, Optional[str]]:
        """The reader opened "Since you looked" now: {before, now} (track_subtopics.look_all)."""
        from insight_core.markx import track_subtopics
        with db.transaction(self.db_url) as cur:
            return track_subtopics.look_all(cur, now=self.clock())

    def post_ids(self, scope: str | None = None, mark: str = "main") -> List[str]:
        """Every post of every News row the scope lists, for "Mark all News read"."""
        with db.connection(self.db_url) as conn, conn.cursor() as cur:
            run, _ = self.rows_of(cur, mark)
            return row_post_ids(self.news_on(cur, scope, mx_run=run)["items"])

    def rows_of(self, cur: Any, mark: str = "main") -> Tuple[Optional[str], Optional[str]]:
        """(the Mark X run whose rows News reads, or None for Mark IX's; the note when main fell back to Mark IX)."""
        if mark == "ix":
            return None, None
        from insight_core.markx import api as mx_api, news as mx_news
        if not mx_api.enabled():
            return None, self.MARKX_OFF
        run = mx_news.last_written(cur)
        if run is not None:
            cur.execute("SELECT EXISTS (SELECT 1 FROM mx_news WHERE run_id = %s AND first_at >= %s)",
                        (run, self.clock() - timedelta(days=NEWS_DAYS)))
            if cur.fetchone()[0]:
                return run, None
        return None, self.MARKX_EMPTY

    def news_on(self, cur: Any, scope: str | None = None, news_id: Optional[str] = None,
                mx_run: Optional[str] = None, order: Optional[str] = None) -> Dict[str, Any]:
        """`news` on the caller's cursor; `news_id`: that row only; `mx_run`: Mark X's rows of that run (`ranked`)."""
        feed_scope = FeedScope.parse(scope)
        one_source = feed_scope.kind in ("source", "voice")
        now = self.clock()
        rows = self.repo.news_posts(cur, feed_scope, now - timedelta(days=NEWS_DAYS), news_id, mx_run=mx_run)
        for row in rows:
            saved_page_named(row)
        followed = lru_cache(maxsize=1)(lambda: ReaderRepository.followed_accounts(cur))
        owners = self.repo.owners(cur)
        by_story: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        for row in rows:
            by_story[row["_news"]].append(row)
        items = []
        for posts in by_story.values():
            shown = [p for p in posts if p["_in_scope"]]
            origins = [p["id"] for p in posts if p["_origin"]]
            roundups = [p["id"] for p in posts if p["_roundup"]]   # without an origin, never the lead
            # Without an origin, the first share of a story's outside origin page leads.
            sharers = [p["id"] for p in posts if p["_shares_origin"]]
            # The lead comes from the row's main story, or what its own name joined, in the scope first.
            may = main_story([(p["id"], p["_story"], p["_story_voices"], p["_name"]) for p in posts])
            main = posts if may is None else [p for p in posts if p["id"] in may]

            def first(of: Sequence[Dict[str, Any]]) -> Optional[str]:
                return lead([(p["id"], p["role"]) for p in of], origins, roundups, sharers)
            in_main = {p["id"] for p in main}
            lead_id = (first([p for p in shown if p["id"] in in_main]) or first(shown) or first(main) or first(posts))
            first_report = first(main) or first(posts)
            head = next(p for p in posts if p["id"] == lead_id)
            covered = sorted(posts, key=lambda p: p["id"] != first_report)   # stable: time order after
            sources = story_voices([p["_voiced"] for p in covered], followed, owners)
            item = {k: v for k, v in head.items() if not k.startswith("_") and k != "role"}
            item["title"] = head["_subject"] or item["title"]
            item["story"] = {"id": head["_news"], "voices": head["_voices"], "sources": sources,
                             "posts": NewsRepository.lines(posts, lead_id)}
            item["news"] = {
                "part": "recent" if head["_first_at"] >= now - NEWS_RECENT else "earlier",
                "first_at": head["_first_at"], "reports": head["_reports"], "shares": head["_shares"],
                "mentions": head["_mentions"], "score": head["_score"],
                "unread": len(unread_posts(item)),
            }
            if one_source:
                # "Started it" only when the row's first post is its story's origin
                origin = posts[0]["id"] if posts[0]["_origin"] else None
                item["news"]["scope_role"] = min(
                    (("origin" if p["id"] == origin else p["role"]) for p in shown),
                    key=SCOPE_ROLES.index, default="mention")
            items.append(item)
        items.sort(key=lambda i: (PARTS.index(i["news"]["part"]), -i["news"]["score"],
                                  -i["news"]["first_at"].timestamp(), i["id"]))
        if mx_run is None:
            return {"success": True, "items": items, "next_cursor": None}
        self.titled(cur, mx_run, items)
        return {"success": True, **self.ranked(cur, items, order), "next_cursor": None}

    @staticmethod
    def titled(cur: Any, mx_run: str, items: List[Dict[str, Any]]) -> None:
        """Mark X's rows titled by their own headline (markx/news.headlines: the row's main story's, else the row's
        own answer), not by whichever post leads (0280 K2: a Habr title over a row of WIRED, Fortune and Daring
        Fireball); a lead's title that is only an address or a file name gives way to any other title the row has
        (K3: "alpo.ge/remark.pdf")."""
        from insight_core.markx import news as mx_news
        named = mx_news.row_titles(cur, mx_run, [i["story"]["id"] for i in items])
        for i in items:
            h = named.get(i["story"]["id"]) or {}
            text = (h.get("text") or "").strip()
            if text and not mx_news.address_title(text) and (h.get("from") == "haiku"
                                                              or mx_news.address_title(i["title"])):
                i["title"] = text

    @staticmethod
    def ranked(cur: Any, items: List[Dict[str, Any]], order: Optional[str] = None) -> Dict[str, Any]:
        """Mark X's rows with their kept rank (markx/news_rank), ordered by `order` or the switch ("personal": the
        rank score times the row's personal factor, markx/personal.py; "ranked": Notable first, then rank score;
        "coverage": the score's order). Every ranked row carries `news.personal` in any order. {items, order}."""
        from insight_core.markx import news_rank, personal
        want = order if order in news_rank.ORDERS else news_rank.mode(cur)
        shown = news_rank.analysis_mode(cur) == "shown"
        ranks = news_rank.read(cur, [i["story"]["id"] for i in items])
        facts = {}
        for i in items:
            r = ranks.get(i["story"]["id"])
            if r is not None:
                lead = (str(i["source_id"]), i.get("source_display_name")) if i.get("source_id") else None
                facts[i["story"]["id"]] = ((r["why"] or {}).get("personal"), lead)
        mine = personal.for_items(cur, facts)
        for i in items:
            if i["story"]["id"] in mine:
                i["news"]["personal"] = mine[i["story"]["id"]]
            r = ranks.get(i["story"]["id"])
            if r is not None:
                why = r["why"] or {}
                i["news"]["rank"] = {"significance": r["significance"], "coverage": r["coverage"], "fit": r["fit"],
                                     "score": r["score"], "event": why.get("event"), "effect": why.get("effect"),
                                     "usable": why.get("usable"), "why": why.get("why")}
            i["news"]["notable"] = bool(want != "coverage" and r is not None and r["notable"])
            if shown and r is not None:
                lines = {p["id"]: p for p in i["story"].get("posts") or []}
                i["news"]["analysis"] = [
                    {"id": pid, "title": lines[pid]["title"], "source": lines[pid]["source_display_name"],
                     "author": ((lines[pid].get("repost") or {}).get("author") or lines[pid]["source_display_name"])}
                    for pid in ((r["why"] or {}).get("analysis") or []) if pid in lines][:news_rank.ANALYSIS_MAX]
        if want != "coverage":
            def score(i: Dict[str, Any]) -> float:
                r = i["news"].get("rank")
                s = r["score"] if r else news_rank.combine(None, news_rank.coverage(i["news"]["score"]))
                return news_rank.personal_score(s, (i["news"].get("personal") or {}).get("factor")
                                                if want == "personal" else None)
            # the last 48 hours first, then the notable lane (significant rows of the week coverage would bury), then
            # the rest by part (0286: the lane above everything put five rows of Nov 23-25 over all of Nov 27-28);
            # stable: the score's order breaks ties
            items.sort(key=lambda i: (0 if i["news"]["part"] == "recent" and not i["news"]["notable"]
                                      else 1 if i["news"]["notable"] else 2, PARTS.index(i["news"]["part"]), -score(i)))
        return {"items": items, "order": want}

    def row_of(self, cur: Any, post_id: str, source_id: str) -> Optional[Dict[str, Any]]:
        """The News row a post is in (Main's, else its source's): {id, title, voices, lead_id, scope}, or None."""
        cur.execute("SELECT np.news_id FROM news_posts np JOIN news_stories ns ON ns.id = np.news_id "
                    "WHERE np.post_id = %s AND ns.first_at >= %s", (post_id, self.clock() - timedelta(days=NEWS_DAYS)))
        found = cur.fetchone()
        if not found:
            return None
        for scope in ("all", f"source:{source_id}"):
            for item in self.news_on(cur, scope, str(found[0]))["items"]:
                return {"id": item["story"]["id"], "title": item["title"], "voices": item["story"]["voices"],
                        "lead_id": item["id"], "scope": scope}
        return None

    # ---- Classics -----------------------------------------------------------------------

    def classics(self, scope: str | None = None, *, limit: Optional[int] = None,
                 cursor: Optional[str] = None) -> Dict[str, Any]:
        """The classics the scope's sources cited and you did not hide, cited again this week first; on one source
        also its own posts that are classics, with `scope_role`."""
        with db.connection(self.db_url) as conn, conn.cursor() as cur:
            return self.classics_on(cur, scope, limit=limit, cursor=cursor)

    def classics_on(self, cur: Any, scope: str | None = None, *, limit: Optional[int] = None,
                    cursor: Optional[str] = None) -> Dict[str, Any]:
        """`classics` on the caller's cursor; with `limit`, one page from `cursor` (an offset) and `next_cursor`."""
        feed_scope = FeedScope.parse(scope)
        now = self.clock()
        rows = sorted(self.repo.classics(cur, feed_scope),
                      key=lambda r: classic_order(r["last_at"], r["voices"], r["days"], r["url"], now))
        next_cursor = None
        if limit is not None:
            rows, next_cursor = page_of(rows, limit, cursor)
        named = self.repo.source_name(cur, feed_scope.id) if feed_scope.kind == "source" else None
        read = self._read_titles(cur, rows)
        out = []
        for row in rows:
            title = row["post_title"] if row["post_id"] else row["title"] or read.get(row["url"])
            out.append({
                "url": row["url"], "post_id": row["post_id"], "title": title or None, "voices": row["voices"],
                "days": row["days"], "first_at": row["first_at"], "last_at": row["last_at"],
                "cited_again": cited_again(row["last_at"], now),
                "citers": self._citers(row["citers"], feed_scope.id if named is not None else None, named),
                "read_at": row["read_at"], "later_at": row["later_at"],
            })
            if feed_scope.kind in ("source", "voice"):
                out[-1]["scope_role"] = "origin" if row["own"] else "report"
        return {"success": True, "classics": out, **({} if limit is None else {"next_cursor": next_cursor})}

    @staticmethod
    def _citers(citers: Sequence[Dict[str, Any]], source_id: Optional[str], name: Optional[str]) -> List[Dict[str, Any]]:
        """A classic's citers ({name, at}), first citation first; on one source's page its own voices first."""
        if source_id is None:
            return [{"name": c["name"], "at": c["at"]} for c in citers]
        own = [c for c in citers if source_id in (c.get("source_ids") or ())]
        out = []
        for c in own:
            out.append({"name": c["name"], "at": c["at"]})
            if name and voice.is_poster(str(c.get("voice", ""))):
                out[-1]["place"] = name
        return out + [{"name": c["name"], "at": c["at"]} for c in citers if c not in own]

    def hide(self, url: str) -> Dict[str, Any]:
        """Hide a classic ("I know it", "not for me"): it never comes back."""
        url = (url or "").strip()
        if not url or len(url) > 2000:
            raise ValueError("url must be a classic's address")
        with db.transaction(self.db_url) as cur:
            self.repo.hide_classic(cur, url)
        return {"success": True, "url": url}

    def background(self, cur: Any, post_id: str) -> List[Dict[str, Any]]:
        """The classics a post links, on the caller's cursor: [{url, post_id, title, voices}]."""
        rows = self.repo.background(cur, post_id)
        read = self._read_titles(cur, rows)
        return [{
            "url": row["url"], "post_id": row["post_id"], "voices": row["voices"],
            "title": (row["post_title"] if row["post_id"] else row["title"] or read.get(row["url"])) or None,
        } for row in rows]

    @staticmethod
    def _read_titles(cur: Any, rows: Sequence[Dict[str, Any]]) -> Dict[str, str]:
        """The page titles read (discover_reads) of the classics the stored data leaves untitled."""
        untitled = [row["url"] for row in rows if not row["post_id"] and not row["title"]]
        return DiscoverRepository.read_titles(cur, untitled) if untitled else {}

    def untitled_classics(self, cur: Any) -> List[str]:
        """The classics whose page's own title Discover's reads read: no stored post, no title."""
        return self.repo.untitled_classics(cur)

    def classic_urls(self, cur: Any) -> List[str]:
        return self.repo.classic_urls(cur)


# ---- the answer the reader's News page reads ------------------------------------------------------

# What GET /api/news leaves out of each row: the fields no page reads (FeedItem.tsx, lib/news.ts, lib/story.ts)
STORY_POST_DROPPED = ("url", "source_id", "published_at", "platform", "repost")
RANK_KEPT = ("event", "usable")


def row_posts(item: Dict[str, Any]) -> List[Dict[str, Any]]:
    """A News row's posts: its lead and its lines; a row is read when every one is read."""
    return [item, *((item.get("story") or {}).get("posts") or [])]


def unread_posts(item: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [p for p in row_posts(item) if not p.get("read_at")]


def row_post_ids(items: Iterable[Dict[str, Any]]) -> List[str]:
    """Every post id of these rows, each once, in the rows' order."""
    return list(dict.fromkeys(p["id"] for item in items for p in row_posts(item)))


def read_state(answer: Dict[str, Any], unread: bool = False) -> Dict[str, Any]:
    """News's answer with `rows` and `unread_rows`; with `unread`, only the rows with an unread post."""
    items = answer.get("items") or []
    unread_rows = sum(1 for item in items if item["news"]["unread"])
    if unread:
        items = [item for item in items if item["news"]["unread"]]
    return {**answer, "items": items, "rows": len(answer.get("items") or []), "unread_rows": unread_rows}


SINCE_FIRST = timedelta(hours=24)   # never looked: "Since you looked" shows the last day
SINCE_SHOWN = 20


def _at(value: Any) -> datetime:
    return value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))


def since_rows(items: Sequence[Dict[str, Any]], at: datetime, shown: int = SINCE_SHOWN) -> Dict[str, Any]:
    """News since a look, in News's order: `new` (rows begun after `at`) and `changed` (older rows a new voice joined
    after it, with `since` {voices, lines}, most voices first). {counts {new, changed}, new, changed}, `shown` each."""
    new: List[Dict[str, Any]] = []
    changed: List[Dict[str, Any]] = []
    for item in items:
        if _at(item["news"]["first_at"]) > at:
            new.append(item)
            continue
        posts = row_posts(item)
        before = {p["source_display_name"] for p in posts if _at(p["sort_at"]) <= at}
        joined = [p for p in posts if _at(p["sort_at"]) > at and p["source_display_name"] not in before]
        if joined:
            voices = list(dict.fromkeys(p["source_display_name"] for p in joined))
            changed.append({**item, "since": {"voices": voices, "lines": [
                {"id": p["id"], "title": p["title"], "source": p["source_display_name"]} for p in joined]}})
    changed.sort(key=lambda i: -len(i["since"]["voices"]))
    return {"counts": {"new": len(new), "changed": len(changed)}, "new": new[:shown], "changed": changed[:shown]}


def reader_view(answer: Dict[str, Any]) -> Dict[str, Any]:
    """`news()`'s answer as the route sends it, without the fields no page reads; the service's answer is unchanged."""
    items = []
    for item in answer.get("items") or []:
        item = dict(item)
        story = item.get("story")
        if isinstance(story, dict):
            story = dict(story)
            story["posts"] = [{k: v for k, v in p.items() if k not in STORY_POST_DROPPED}
                              for p in story.get("posts") or []]
            story["sources"] = [{k: v for k, v in s.items() if k != "with"} for s in story.get("sources") or []]
            item["story"] = story
        news = item.get("news")
        if isinstance(news, dict) and isinstance(news.get("rank"), dict):
            item["news"] = {**{k: v for k, v in news.items() if k not in ("reports", "score")},
                            "rank": {k: v for k, v in news["rank"].items() if k in RANK_KEPT}}
        items.append(item)
    return {**answer, "items": items}
