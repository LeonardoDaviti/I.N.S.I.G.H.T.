"""Discover's "main source missing" (0170): announced events (`events`) whose actor's own channel (`channel_of` of
its own pages, `_own_pages`) you don't follow, judged `missing` or `wrong_section` (`judge`); a channel a switched-off
source covers is never suggested (0200). Measured: plan/research/exp-2026-11-12/e5e7.

The jobs process builds and keeps the list (`keep`, 0206) and runs at most TESTS_PER_RUN follow tests
(`test_channel`); the API only sends the kept page (`MainSource.served`). Reads Mark X's tables, never writes them;
nothing is ever added here (Follow opens Add source).
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
import urllib.parse
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, FrozenSet, Iterable, List, Optional, Sequence, Set, Tuple

from insight_core.markx import event_types, reading5
from insight_core.utils.addresses import PLATFORM_SITES, host_of, is_tweet, publication_of, site_of, tweet_author
from insight_core.utils.discover_rules import CHECK_DAYS, PLACE_TESTS
from insight_core.utils.entity_originals import CODE_SITES, MODEL_HUBS, RELEASE, WORK
from insight_core.utils.post_links import LANGUAGE, LEGAL, NUMBERISH, REFERENCE, source_kind
from insight_core.utils.url_normalization import normalize_url

logger = logging.getLogger(__name__)

KEY = "discover_main_source"      # system_settings: {"tests": {channel key: {label, at, ...}}}
HIDE_PREFIX = "main:"             # a row's key in discover_hidden (Not interested), apart from Discover's own keys
WITHIN_DAYS = 30
MIN_VOICES = 2
ANNOUNCED = event_types.ANNOUNCED  # a happening its actor announces, never a lawsuit's
ACTOR_TYPES = ("org", "person")
ACTOR_ROLES = ("subject", "actor")
ADDRESS_KINDS = (RELEASE, WORK)
SHOWN = 20
POSTS_SHOWN = 5
TESTS_PER_RUN = 8
CACHE_SECONDS = 600
KINDS = ("missing", "wrong_section")
# platform, paper, code and model hosts: nobody's channel (X and Telegram posts are an account's)
_PLATFORM_SITES = frozenset().union(*PLATFORM_SITES.values()) | {"medium.com", "substack.com", "arxiv.org",
                                                                   "piped.video", "linkedin.com"}
_TELEGRAM_POST = re.compile(r"^[A-Za-z0-9_]{4,}$")


# ---- channels (pure) ----------------------------------------------------------------------------------

@dataclass(frozen=True)
class Channel:
    key: str                  # x.com/<user>, t.me/<channel>, or <publication><prefix> (example.com/blog/)
    kind: str
    platform: str
    url: str                  # what Follow opens Add source on
    prefix: Optional[str] = None      # a site's section ("/blog/", "/" for the site's root)
    site: str = ""


def _full(url: str) -> Optional[str]:
    return normalize_url(url if "://" in url else "https://" + url)


def _path(url: str) -> str:
    return urllib.parse.urlparse(url).path.rstrip("/") + "/"


def segments(url: str) -> List[str]:
    return [s for s in urllib.parse.urlparse(url).path.split("/") if s]


# a first segment that only groups (/c/<category>/): the section is one segment deeper (0196)
CONTAINER_SEGMENTS = frozenset({"c", "category", "categories", "tag", "tags"})
# a first segment that is one thread or item, never a section (/t/<slug>/<id>)
THREAD_SEGMENTS = frozenset({"t", "topic", "topics", "thread", "threads", "d", "discussion", "discussions"})
# help, docs, status or file hosts: never a channel (0196); a FAQ, jobs, learning, uptime or account host (0304)
NOT_CHANNEL_HOSTS = re.compile(r"^(help|support|docs|doc|developer-docs|cdn|static|assets|status|download|downloads|"
                               r"files|media|img|images|api|console|app|platform|dashboard|login|accounts|store|shop|"
                               r"faq|faqs|jobs|careers|learn|uptime|account|myaccount|myactivity|signin|auth)\.")
# a path segment of a page that publishes nothing (0304): an account's settings, a FAQ, jobs, a status or static file,
# an about, legal, sign-in, pricing, download or shop page. A vocabulary of page kinds, never a list of sites.
NOT_PUBLISHING_SEGMENTS = frozenset({
    "account", "accounts", "myaccount", "settings", "preferences", "permissions", "profile", "faq", "faqs", "help",
    "support", "jobs", "job", "careers", "career", "status", "static", "assets", "about", "about-us", "legal", "contact",
    "login", "signin", "sign-in", "signup", "sign-up", "register", "pricing", "plans", "download", "downloads",
    "waitlist", "store", "shop", "cart", "checkout"})
# a first segment that names a region before the language (/intl/en_us/, /global/en/)
REGION_SEGMENTS = frozenset({"intl", "global", "international", "worldwide", "ww", "world"})


def _locale(segs: Sequence[str]) -> int:
    """How many leading segments are a locale: up to two language-shaped or region segments (/us/en/, /global/en/,
    /intl/en_us/), each only when a section and a page still follow it."""
    n = 0
    while n < 2 and n < len(segs) - 2 and (LANGUAGE.match(segs[n]) or segs[n] in REGION_SEGMENTS):
        n += 1
    return n


def not_publishing(url: str) -> bool:
    """A page that publishes nothing by its host's first label or a path segment (settings, FAQ, jobs, status...)."""
    full = _full(url) or ""
    host = host_of(full).removeprefix("www.")
    return bool(NOT_CHANNEL_HOSTS.match(host)) or any(s.lower() in NOT_PUBLISHING_SEGMENTS for s in segments(full))


def section_of(url: str) -> str:
    """A page's section prefix: /blog/ of /blog/<slug> (no date or number), /en/blog/, /us/en/newsroom/,
    /c/announcements/; else "/"."""
    segs = [s.lower() for s in segments(url)]
    lang = segs[:_locale(segs)]
    rest = segs[len(lang):]
    if rest and rest[0] in CONTAINER_SEGMENTS:   # never the container alone
        return "/" + "/".join([*lang, rest[0], rest[1]]) + "/" if len(rest) >= 2 and not NUMBERISH.match(rest[1]) else "/"
    if len(rest) >= 2 and not NUMBERISH.match(rest[0]):
        return "/" + "/".join([*lang, rest[0]]) + "/"
    return "/"


# ---- the company's news section (0241: one rule for official channels and Discover's card lead) ----

# a path segment, or one of its words (news-events), that announces; segments starting with news or press too
ANNOUNCING_WORDS = frozenset({
    "news", "newsroom", "blog", "blogs", "press", "pressroom", "announcement", "announcements", "release", "releases",
    "update", "updates", "changelog", "changes", "whats", "research", "engineering", "stories", "posts", "articles",
    "insights", "media", "advisories", "alerts", "bulletins", "statements"})
# a host's first label that announces by itself (blog.<site>): its root is the section
ANNOUNCING_HOSTS = frozenset({"news", "newsroom", "press", "pressroom", "blog", "blogs", "stories", "engineering",
                              "updates", "changelog"})
# investor relations announces, but a newsroom beside it comes first
IR_WORDS = frozenset({"ir", "investor", "investors", "investorrelations", "investor-relations"})
NEWSROOM, INVESTORS, NOTHING = 2, 1, 0


def _seg_announces(seg: str) -> bool:
    s = seg.lower()
    words = [w for w in re.split(r"[-_.+]+", s) if w]
    return any(w in ANNOUNCING_WORDS for w in words) or s.startswith(("news", "press")) or s == "what-s-new"


def _says(url: str, *, whole: bool) -> Tuple[bool, bool]:
    """(announces, is investor relations) by host label and the whole path, or (not `whole`) the page's section."""
    full = _full(url) or ""
    host = host_of(full).removeprefix("www.")
    label = host.split(".")[0] if host and host != site_of(host) else ""   # a site called newsroom.<tld> is no section
    segs = [s.lower() for s in segments(full)]
    if not whole:
        prefix = section_of(full)
        segs = [s for s in prefix.split("/") if s] if prefix != "/" else []
    ir = label in IR_WORDS or any(s in IR_WORDS or s.startswith("investor") for s in segs)
    ann = label in ANNOUNCING_HOSTS or any(_seg_announces(s) for s in segs if not LANGUAGE.match(s))
    return ann, ir


def announcing(url: str, *, address: Optional[str] = None, items: Sequence[str] = (), via: Optional[str] = None) -> int:
    """NEWSROOM, INVESTORS or NOTHING for a site's section, by its path, else by its test read (`address` resolved,
    `items` its dated pages, `via`): the address's path, half the items in announcing sections, or a feed's items
    under the section itself. Pure."""
    ann, ir = _says(url, whole=True)
    if not ann and address:
        a_ann, a_ir = _says(address, whole=True)
        ann, ir = a_ann, ir or (a_ann and a_ir)
    if not ann and items:
        under = sum(1 for i in items if _says(i, whole=False)[0])
        ann = under * 2 >= len(items)
        if not ann and via == "feed":
            own = _full(url) or ""
            pre = host_of(own).removeprefix("www.") + _path(own)
            ann = sum(1 for i in items if (host_of(_full(i) or "").removeprefix("www.") + _path(_full(i) or "")
                                           ).startswith(pre)) * 2 >= len(items) and _path(own) != "/"
    if not ann:
        return NOTHING
    return INVESTORS if ir else NEWSROOM


def channel_of(url: str) -> Optional[Channel]:
    """The channel a page is published in, or None (a home page, platform, paper, code host, model hub, reference)."""
    full = _full(url)
    if not full:
        return None
    if is_tweet(full):
        user = tweet_author(full)
        return Channel(f"x.com/{user.lower()}", "account", "x", f"https://x.com/{user}", site="x.com") if user else None
    host = host_of(full)
    site = site_of(host)
    segs = segments(full)
    if site in PLATFORM_SITES["telegram"] and site != "telegram.org":
        if len(segs) == 2 and segs[1].isdigit() and _TELEGRAM_POST.match(segs[0]):
            return Channel(f"t.me/{segs[0].lower()}", "account", "telegram", f"https://t.me/{segs[0]}", site="t.me")
        return None
    if (not segs or site in _PLATFORM_SITES or site in CODE_SITES or site in MODEL_HUBS or host.endswith(".hf.space")
            or any(test(full) for _, test in PLACE_TESTS) or REFERENCE.search(_path(full)) or LEGAL.search(_path(full))
            or NOT_CHANNEL_HOSTS.match(host.removeprefix("www.")) or segs[0].lower() in THREAD_SEGMENTS):
        return None
    prefix = section_of(full)
    pub = publication_of(host)
    parsed = urllib.parse.urlparse(full)
    page = f"{parsed.scheme}://{parsed.netloc}{prefix.rstrip('/')}" if prefix != "/" else f"{parsed.scheme}://{parsed.netloc}/"
    return Channel(pub + prefix, "site", "site", page, prefix, site)


# ---- sources (pure) -----------------------------------------------------------------------------------

@dataclass(frozen=True)
class Src:
    id: str
    name: str
    enabled: bool
    kind: str                         # post_links.source_kind
    account: Optional[str] = None
    host: str = ""
    watch: Optional[str] = None       # a page watch's prefix (its listing page's path when unset); None: a feed
    sections: FrozenSet[Tuple[str, str]] = frozenset()   # (publication, section) of its stored posts


def page_section(url: str) -> Tuple[str, str]:
    full = _full(url) or url
    return publication_of(host_of(full)), section_of(full)


def on_channel(src: Src, ch: Channel) -> bool:
    """Whether a source is on the channel: its account, or a site source whose own address is on the channel's site."""
    if ch.kind == "account":
        return bool(src.account) and src.account == ch.key
    if src.kind != "site":                       # an aggregator (hn, saved) is never a site's channel
        return False
    return bool(src.host) and site_of(src.host) == ch.site


def covers(src: Src, ch: Channel, page: str) -> Optional[bool]:
    """Whether a source on the channel carries the page: an account always; a page watch when the page is under its
    prefix; a feed when it holds posts in the page's section (None: it holds nothing yet)."""
    if ch.kind == "account":
        return True
    pub, section = page_section(page)
    if src.watch is not None:
        path = urllib.parse.urlparse(_full(page) or page).path
        if not path.endswith("/"):
            path += "/"
        return publication_of(src.host) == pub and path.startswith(src.watch)
    if not src.sections:
        return None
    return (pub, section) in src.sections


# ---- events (pure) ------------------------------------------------------------------------------------

@dataclass
class OwnPage:
    url: str                          # as a member carries it
    how: str                          # held | linked | main_link | source_page
    held_by: List[str] = field(default_factory=list)   # the members holding it as their own address
    held_ids: List[str] = field(default_factory=list)  # their sources (a followed account reposting it carries it)


@dataclass
class Event:
    story: str
    headline: str
    event_type: str
    voices: int
    first_at: Optional[datetime]
    actor: str
    actor_name: str
    pages: List[OwnPage]
    member_sources: Set[str]
    actor_sources: Set[str]           # the sources whose name is the actor's
    posts: List[Dict[str, Any]]
    things: List[str] = field(default_factory=list)   # the products its members name as subject (most first)
    addresses: Dict[str, List[str]] = field(default_factory=dict)   # {thing or actor: its code addresses}
    mk: Any = field(default=None, repr=False, compare=False)          # the story's Makers


def _verdict(ch: Channel, pages: Sequence[str], sources: Sequence[Src]) -> Tuple[Optional[str], Optional[Src]]:
    """(kind, the source it is about) of one channel of an event, or (None, None) when its source is followed."""
    on = [s for s in sources if on_channel(s, ch)]
    if not on:
        return "missing", None
    covering = [s for s in on if any(covers(s, ch, p) is not False for p in pages)]
    if covering:   # followed, or switched off by the owner: never suggested again
        return None, None
    enabled = [s for s in on if s.enabled]
    if enabled:
        return "wrong_section", enabled[0]
    return "missing", None


# ---- the event's own page: is it the event's, and does its channel publish (0304) ----------------------

MATCH_DAYS = 14                   # a dated page this near the event's first post is the event's
_DATE = re.compile(r"(?<!\d)((?:19|2\d)\d\d)[/_-]?(0[1-9]|1[0-2])(?:[/_-]?(0[1-9]|[12]\d|3[01]))?(?!\d)")
_TOKENS = re.compile(r"[^0-9a-z]+")
STOP_WORDS = frozenset({"the", "and", "for", "with", "from", "into", "our", "its", "his", "her", "their", "your", "you",
                        "new", "now", "how", "what", "why", "who", "are", "was", "has", "have", "this", "that", "more",
                        "about", "after", "over", "out", "all", "any", "can", "will", "not", "but", "per", "via",
                        "html", "htm", "php", "aspx", "index", "page", "post", "blog", "news", "press", "release",
                        "releases", "announces", "announcing", "update", "updates", "introducing", "en", "us"})
TESTED_OK = ("feed", "page")      # a channel whose follow test found something to follow


def page_date(url: str) -> Optional[Tuple[datetime, bool]]:
    """The date a page's address carries (/2026/12/02/, 2026-12-02, 20261202, /2026/12/), with whether it has a day."""
    m = _DATE.search(urllib.parse.urlparse(_full(url) or url).path)
    if not m:
        return None
    y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3) or 1)
    try:
        return datetime(y, mo, d, tzinfo=timezone.utc), bool(m.group(3))
    except ValueError:
        return None


def _stems(text: str, skip: Iterable[str] = ()) -> Set[str]:
    """A text's words as compared: 2+ letters, not a number or a stop word, the first five letters of a long one."""
    no = set(skip)
    out = set()
    for w in _TOKENS.split((text or "").lower()):
        if len(w) < 2 or w.isdigit() or w in STOP_WORDS or w in no:
            continue
        out.add(w[:5])
    return out


def matches_event(url: str, headline: str, first_at: Optional[datetime], *, days: int = MATCH_DAYS) -> bool:
    """Whether a page is the event's by its address: a date in it near the event's first post, or (no date) a word
    of its last segments in the event's headline (the site's own name words aside). A page dated far from the
    event is another one's. Pure."""
    dated = page_date(url)
    if dated is not None and first_at is not None:
        at, day = dated
        return abs((first_at - at).total_seconds()) <= (days + (0 if day else 31)) * 86400
    full = _full(url) or url
    host = host_of(full).removeprefix("www.")
    segs = [s for s in segments(full) if not LANGUAGE.match(s)][-2:]
    words = _stems(" ".join(segs), skip=host.split("."))
    return bool(words & _stems(headline, skip=host.split(".")))


def fits(own: OwnPage, ch: Channel, ev: Event, sources: Dict[str, Src],
         tested: Optional[Dict[str, Any]] = None) -> bool:
    """Whether an own page may stand for its event's channel (0304): never one a followed account already carries
    (a repost: `held_ids`, not an aggregator's or Saved's); on a site, a publishing page (not_publishing) that is the
    event's (matches_event; a page a member post sits at, `held`, is the event's by itself) in an announcing section
    (announcing) or a channel whose follow test found a feed or a page."""
    for sid in own.held_ids:
        s = sources.get(sid)
        if s is not None and s.enabled and s.kind not in ("hn", "saved", "reddit"):
            return False
    if ch.kind == "account":
        return True
    if not_publishing(own.url) or (own.how != "held" and not matches_event(own.url, ev.headline, ev.first_at)):
        return False
    test = (tested or {}).get(ch.key) or {}
    return announcing(own.url) != NOTHING or test.get("label") in TESTED_OK


def judge(events: Sequence[Event], sources: Dict[str, Src], *, tested: Optional[Dict[str, Any]] = None,
          in_tracks: Iterable[str] = ()) -> List[Dict[str, Any]]:
    """The rows: one per (kind, channel), each with its events and its `fit` (announcing: an event's page is in an
    announcing section; tracks: its events' posts in a topic track), the most events first, then the latest
    (`page` ranks by fit). An event's channel is that of its best evidenced own page that `fits`. Pure."""
    groups: Dict[Tuple[str, str], Dict[str, Any]] = {}
    srcs = list(sources.values())
    tracked = set(in_tracks)

    def add(kind: str, ch: Channel, src: Optional[Src], ev: Event, own: Optional[OwnPage]) -> None:
        g = groups.setdefault((kind, ch.key), {
            "key": HIDE_PREFIX + ch.key, "kind": kind,
            "channel": {"key": ch.key, "kind": ch.kind, "platform": ch.platform, "url": ch.url, "prefix": ch.prefix},
            "source": None, "actors": Counter(), "events": [], "fit": {"announcing": False, "tracks": 0}})
        if src is not None and g["source"] is None:
            g["source"] = {"id": src.id, "name": src.name, "enabled": src.enabled, "watch": src.watch}
        g["actors"][(ev.actor, ev.actor_name)] += 1
        if any(e["story"] == ev.story for e in g["events"]):
            return
        if own is not None and (ch.kind == "account" or announcing(own.url) != NOTHING):
            g["fit"]["announcing"] = True
        if any(p.get("id") in tracked for p in ev.posts):
            g["fit"]["tracks"] += 1
        g["events"].append({"story": ev.story, "headline": ev.headline, "event_type": ev.event_type,
                            "voices": ev.voices, "first_at": ev.first_at.isoformat() if ev.first_at else None,
                            "own_page": ({"url": own.url, "how": own.how, "held_by": own.held_by} if own else None),
                            "posts": ev.posts})

    for ev in events:
        if ev.member_sources & ev.actor_sources:
            continue                                         # the actor's own post is in the story
        members = [sources[s] for s in ev.member_sources if s in sources]
        channels: Dict[str, Tuple[Channel, List[OwnPage]]] = {}
        for own in ev.pages:
            ch = channel_of(own.url)
            if ch is not None:
                channels.setdefault(ch.key, (ch, []))[1].append(own)
        if any(on_channel(m, ch) for m in members for ch, _ in channels.values()):
            continue                                         # a member is from the actor's channel
        verdicts = [(ch, owns, *_verdict(ch, [o.url for o in owns], srcs)) for ch, owns in channels.values()]
        if any(kind is None for _, _, kind, _ in verdicts):
            continue                                         # its source is followed
        for ch, owns, kind, src in verdicts:                 # the best evidenced own page's channel that fits
            fit = [o for o in owns if fits(o, ch, ev, sources, tested)]
            if fit:
                add(kind, ch, src, ev, fit[0])
                break
    rows = []
    for g in groups.values():
        (actor, name), _ = g.pop("actors").most_common(1)[0]
        g["actor"] = {"id": actor, "name": name}
        g["events"].sort(key=lambda e: e["first_at"] or "", reverse=True)
        g["latest"] = g["events"][0]["first_at"] if g["events"] else None
        rows.append(g)
    rows.sort(key=lambda g: g["key"])
    rows.sort(key=lambda g: g["latest"] or "", reverse=True)
    rows.sort(key=lambda g: -len(g["events"]))
    return rows


def due(test: Optional[Dict[str, Any]], now: datetime) -> bool:
    try:
        return test is None or now - datetime.fromisoformat(test["at"]) >= timedelta(days=CHECK_DAYS)
    except (KeyError, TypeError, ValueError):
        return True


# ---- from the database (reads only) -------------------------------------------------------------------

def _sources(cur: Any) -> Dict[str, Src]:
    from insight_core.db.repo_stories import source_account, switched_off
    from insight_core.ingestion.kinds.page_watch import normalise_prefix
    off = switched_off(cur)
    cur.execute("""SELECT id::text, platform, handle_or_url,
                          COALESCE(NULLIF(btrim(settings->>'display_name'), ''), handle_or_url),
                          settings ? 'page_watch', settings->'page_watch'->>'prefix'
                     FROM sources""")
    out = {}
    for sid, platform, handle, name, watched, prefix in cur.fetchall():
        enabled = sid not in off
        kind = source_kind(platform, handle)
        watch = None
        if watched and kind == "site":
            path = urllib.parse.urlparse(handle if "://" in handle else "https://" + handle).path
            watch = normalise_prefix(prefix) if prefix else normalise_prefix(path)
        out[sid] = Src(sid, name, bool(enabled), kind, source_account(platform, handle), host_of(_full(handle) or ""),
                       watch)
    return out


def _with_sections(cur: Any, sources: Dict[str, Src], sites: Set[str]) -> Dict[str, Src]:
    """The site sources on these sites, with their stored posts' (publication, section) on the source's own site."""
    ids = [s.id for s in sources.values() if s.kind == "site" and site_of(s.host) in sites]
    if not ids:
        return sources
    cur.execute("SELECT DISTINCT source_id::text, url FROM posts WHERE source_id = ANY(%s::uuid[])", (ids,))
    got: Dict[str, Set[Tuple[str, str]]] = defaultdict(set)
    for sid, url in cur.fetchall():
        sec = page_section(url) if url else None
        if sec and site_of(sec[0]) == site_of(sources[sid].host):
            got[sid].add(sec)
    out = dict(sources)
    for sid, secs in got.items():
        s = out[sid]
        out[sid] = Src(s.id, s.name, s.enabled, s.kind, s.account, s.host, s.watch, frozenset(secs))
    return out


def _stories(cur: Any, since: datetime) -> Dict[str, Dict[str, Any]]:
    from insight_core.db.repo_stories import suggestable_sql
    from insight_core.markx import built, event_types
    from insight_core.utils.post_links import source_kind
    cur.execute(f"""SELECT sp.story_id::text, sp.post_id::text, p.source_id::text, {built.PUBLISHED}, s.headline,
                           s.first_at, so.platform, so.handle_or_url
                      FROM mx_story_posts sp JOIN mx_stories s ON s.id = sp.story_id AND s.merged_into IS NULL
                      JOIN posts p ON p.id = sp.post_id JOIN sources so ON so.id = p.source_id
                     WHERE sp.valid_to IS NULL AND sp.role = 'member' AND s.first_at >= %s
                       AND {suggestable_sql("p.source_id")}""", (since,))   # a switched-off source's are no voice
    rows = cur.fetchall()
    types = event_types.types_of(cur, [r[1] for r in rows])
    out: Dict[str, Dict[str, Any]] = {}
    for sid, pid, src, at, headline, first_at, platform, handle in rows:
        et, origin = types[pid]
        s = out.setdefault(sid, {"headline": headline or "", "first_at": first_at, "posts": {}})
        if pid not in s["posts"] or et is not None:
            s["posts"][pid] = built.Post(id=pid, source=src, at=at, event_type=et, origin=origin,
                                         kind=source_kind(platform, handle))   # a saved page is no voice
    return out


def _actor(st: Any, book: Any) -> Optional[str]:
    """The story's maker by identity, else the org or person half its members or more name as subject or actor."""
    from insight_core.markx import schemas
    if st.maker:
        return st.maker
    c: Counter = Counter()
    for i in st.ids:
        roots = set()
        for m in st.mk.mentions.get(i, ()):
            if m.get("role") not in ACTOR_ROLES or schemas.entity_type(m.get("type")) not in ACTOR_TYPES:
                continue
            r = book.root(m.get("entity_id")) if m.get("entity_id") else None
            e = book.ents.get(r) if r else None
            if e is not None and e.status != "not_entity" and schemas.entity_type(e.type) in ACTOR_TYPES:
                roots.add(r)
        c.update(roots)
    if not c:
        return None
    ranked = c.most_common(2)
    (r, n) = ranked[0]
    if len(ranked) > 1 and ranked[1][1] == n:
        return None
    return r if n * 2 >= len(st.ids) else None


def owner(u: str) -> Optional[str]:
    """Who a page belongs to: perspectives.owner, but a site by its registrable name's first label."""
    from insight_core.markx import perspectives as P
    host = u.split("/", 1)[0]
    site = site_of(host)
    if host in P.X_HOSTS or site in CODE_SITES or site in MODEL_HUBS or site in _PLATFORM_SITES:
        return P.owner(u)
    return site.split(".")[0] or None


def owned_by(mk: Any, o: Optional[str], actor: str) -> bool:
    """Whether an owner is the actor: one of its names, or a thing it makes (<product>.ai, @<product>ai)."""
    from insight_core.markx import names as N
    if not o:
        return False
    if mk.is_maker(o, actor):
        return True
    for f in N.handle_forms(o):
        r = mk.of_name(f)
        if r and (r == actor or actor in mk.ancestors(r)):
            return True
    return False


def named_actor(actors: Sequence[Sequence[str]], is_actor: Callable[[str], bool]) -> bool:
    """Whether the readings' main actors name the actor first in one or more and at all in half or more."""
    named = [any(is_actor(x) for x in xs) for xs in actors]
    return any(xs and is_actor(xs[0]) for xs in actors) and sum(named) * 2 >= len(actors) > 0


def _own_pages(st: Any, actor: str, addresses: Set[str]) -> List[OwnPage]:
    """The event's own posts of the actor's, as its members carry them (the module's rule), held ones first."""
    from insight_core.markx import perspectives as P

    def own(u: str) -> bool:
        return u in addresses or owned_by(st.mk, owner(u), actor)

    raw: Dict[str, str] = {}
    held: Dict[str, List[str]] = defaultdict(list)
    held_ids: Dict[str, List[str]] = defaultdict(list)
    linked: Dict[str, Set[str]] = defaultdict(set)
    main: Set[str] = set()
    for i in st.ids:
        m = st.by[i]
        for u in m.links:
            raw.setdefault(P.nurl(u), u)
        for u in (m.url, m.nurl):
            if u:
                raw.setdefault(P.nurl(u), u)
        for u in P.own_pages(m):
            if own(u):
                held[u].append(m.src_name)
                held_ids[u].append(m.src)
        for u in set(P.links(m)):
            if own(u):
                linked[u].add(i)
        ml = st.main_link(i)
        if ml and own(ml):
            main.add(ml)
    out: List[OwnPage] = []
    seen: Set[str] = set()
    src_page = st.src_page if st.src_page and own(st.src_page) else None
    for u in [*held, *sorted(linked, key=lambda u: (-len(linked[u]), u)), *sorted(main), *([src_page] if src_page else [])]:
        if u in seen:
            continue
        how = ("held" if u in held else "linked" if len(linked.get(u, ())) >= 2 else "main_link" if u in main
               else "source_page" if u == src_page else "linked" if is_tweet(_full(u) or "") else None)
        if how is None:
            continue
        seen.add(u)
        out.append(OwnPage(raw.get(u, "https://" + u), how, held.get(u, []), held_ids.get(u, [])))
    return out


def _named(cur: Any, mk: Any) -> Dict[str, Tuple[Set[str], Set[str]]]:
    """{source: (the entity roots its name names, with ancestors; its name's handle forms)}."""
    from insight_core.markx import names as N
    cur.execute("SELECT id::text, COALESCE(NULLIF(btrim(settings->>'display_name'), ''), handle_or_url) FROM sources")
    rows = cur.fetchall()
    mk.book.prime(keys=[N.key(name) for _sid, name in rows])   # every source's name in one read
    out = {}
    for sid, name in rows:
        r = mk.of_name(name)
        roots = {r, *mk.ancestors(r)} if r else set()
        out[sid] = (roots, set(N.handle_forms(re.sub(r"\s+", "", (name or "").lower()))))
    return out


Picked = Tuple[Dict[str, Tuple[Dict[str, Any], str, int]], int]


def pick(cur: Any, now: datetime, *, within: int = WITHIN_DAYS, min_voices: int = MIN_VOICES) -> Picked:
    """({story: (story, type, voices)} of the announced `min_voices`+ stories, how many such stories were checked)."""
    from insight_core.markx import built
    stories = _stories(cur, now - timedelta(days=within))
    picked: Dict[str, Tuple[Dict[str, Any], str, int]] = {}
    checked = 0
    for sid, s in stories.items():
        posts = list(s["posts"].values())
        voices = built.voices(posts)
        if voices < min_voices:
            continue
        checked += 1
        et = built.event_type(posts)
        if et in ANNOUNCED:
            picked[sid] = (s, et, voices)
    return picked, checked


PRODUCT_TYPES = ("model", "product", "software", "dataset", "project")


def _things(st: Any, book: Any) -> List[str]:
    """The products the members name as subject or actor, the most named first."""
    from insight_core.markx import schemas
    c: Counter = Counter()
    for i in st.ids:
        roots = set()
        for m in st.mk.mentions.get(i, ()):
            r = book.root(m.get("entity_id")) if m.get("entity_id") and m.get("role") in ACTOR_ROLES else None
            e = book.ents.get(r) if r else None
            if e is not None and e.status != "not_entity" and schemas.entity_type(e.type) in PRODUCT_TYPES:
                roots.add(r)
        c.update(roots)
    return [r for r, _ in sorted(c.items(), key=lambda x: (-x[1], x[0]))]


def events(cur: Any, now: datetime, *, within: int = WITHIN_DAYS, picked: Optional[Picked] = None,
           bare: bool = False) -> Tuple[List[Event], int]:
    """(the events to judge, stories checked). `bare` (official channels): also events with no named actor or no own
    page, with their things' code addresses."""
    from insight_core.markx import built, identity, schemas
    from insight_core.markx import entity_addresses as EA
    from insight_core.markx import perspectives as P
    picked, checked = picked if picked is not None else pick(cur, now, within=within)
    if not picked:
        return [], checked
    book = identity.lazy_book(cur)   # only what the stories ask, not the whole book
    sts = built.stories_of(cur, picked, book=book)
    actors: Dict[str, str] = {}
    for sid, st in sts.items():
        a = _actor(st, book)
        if a and a in book.ents and schemas.entity_type(book.ents[a].type) in ACTOR_TYPES:
            actors[sid] = a
    if actors:   # the readings' main actors decide (read-v3's where a post has one, else read-v2's)
        from insight_core.markx import names as N, tasks
        ids = sorted({i for sid in actors for i in sts[sid].ids})
        read = {**tasks.readings(cur, ids, "read-v2"), **tasks.readings(cur, ids, "read-v3")}
        if reading5.is_on(cur):   # ent-v5's main actors first while its switch is on
            read.update(tasks.readings(cur, ids, reading5.GUIDE))
        for sid, a in list(actors.items()):
            st = sts[sid]

            def is_actor(name: str, a: str = a, st: Any = st) -> bool:
                r = book.by_key(N.key(name)) if N.key(name) else None
                return (r is not None and book.root(r) == a) or st.mk.is_maker(name, a)

            mains = [((read[i].get("main") or {}).get("actors") or []) for i in st.ids if i in read]
            if not named_actor([[x for x in xs if isinstance(x, str)] for xs in mains], is_actor):
                del actors[sid]
    if not actors and not bare:
        return [], checked
    # the actor's and its things' own addresses, read through the merges
    things: Dict[str, Set[str]] = defaultdict(set)
    for sid, a in actors.items():
        st = sts[sid]
        for i in st.ids:
            for m in st.mk.mentions.get(i, ()):
                r = book.root(m.get("entity_id")) if m.get("entity_id") and m.get("role") in ACTOR_ROLES else None
                if r and r != a and a in st.mk.ancestors(r):
                    things[sid].add(r)
    named_things = {sid: _things(st, book) for sid, st in sts.items()} if bare else {}
    roots = set(actors.values()) | {r for rs in things.values() for r in rs} | {r for rs in named_things.values()
                                                                                for r in rs}
    found = EA.current(cur, book, roots)
    addr = {r: {P.nurl(u) for k, u, *_ in rows if k in ADDRESS_KINDS} for r, rows in found.items()}
    code = {r: sorted({u for k, u, *_ in rows if k == "code"}) for r, rows in found.items()} if bare else {}
    if not sts:
        return [], checked
    mk = next(iter(sts.values())).mk
    named = _named(cur, mk)
    out: List[Event] = []
    for sid in (sts if bare else actors):
        a = actors.get(sid, "")
        st = sts[sid]
        s, et, voices = picked[sid]
        addresses = set(addr.get(a, ())) | {u for r in things.get(sid, ()) for u in addr.get(r, ())}
        pages = _own_pages(st, a, addresses) if a else []
        forms = mk.forms(a) if a else set()
        mine = {src for src, (roots, fs) in named.items() if a in roots or fs & forms} if a else set()
        if not pages and not mine and not bare:
            continue
        posts = [{"id": i, "title": st.by[i].title, "source": st.by[i].src_name, "source_id": st.by[i].src,
                  "url": st.by[i].url, "at": P.pub(st.by[i]).isoformat()} for i in st.ids[:POSTS_SHOWN]]
        ts = sorted(set(things.get(sid, ())), key=lambda r: (r not in named_things.get(sid, ()), r))
        ts += [r for r in named_things.get(sid, ()) if r not in ts]
        out.append(Event(story=sid, headline=s["headline"] or (posts[0]["title"] if posts else ""), event_type=et,
                         voices=voices, first_at=s["first_at"], actor=a, actor_name=(book.label(a) or "") if a else "",
                         pages=pages, member_sources={p.source for p in s["posts"].values()}, actor_sources=mine,
                         posts=posts, things=ts,
                         addresses={r: code[r] for r in ([a] if a else []) + ts if code.get(r)}, mk=st.mk))
    return out, checked


def scan(cur: Any, now: datetime, *, within: int = WITHIN_DAYS, picked: Optional[Picked] = None) -> Dict[str, Any]:
    """{rows (every one, hidden ones too), checked, events}: read only. `picked`: `pick`'s answer, when kept."""
    evs, checked = events(cur, now, within=within, picked=picked)
    sources = _sources(cur)
    sites = {ch.site for ev in evs for o in ev.pages if (ch := channel_of(o.url)) is not None and ch.kind == "site"}
    sources = _with_sections(cur, sources, sites)
    return {"rows": judge(evs, sources, tested=tests(cur), in_tracks=_in_tracks(cur, evs)), "checked": checked,
            "events": len(evs)}


def _in_tracks(cur: Any, evs: Sequence[Event]) -> Set[str]:
    """The events' posts placed in a topic track (mx_track_places, place 'track'): a row your tracks care about."""
    ids = sorted({p["id"] for ev in evs for p in ev.posts if p.get("id")})
    if not ids:
        return set()
    cur.execute("SELECT DISTINCT post_id::text FROM mx_track_places WHERE place = 'track' AND post_id = ANY(%s::uuid[])",
                (ids,))
    return {pid for (pid,) in cur.fetchall()}


def tests(cur: Any) -> Dict[str, Any]:
    from insight_core.db.repo_operations import SystemSettingsRepository
    row = SystemSettingsRepository.get(cur, KEY)
    return ((row[0] if row else None) or {}).get("tests") or {}


def page(found: Dict[str, Any], tested: Dict[str, Any], hidden: Set[str], *, limit: int = SHOWN) -> Dict[str, Any]:
    """The answer: the rows not hidden (as this row, or as People's suggestion of the same account: 0304), each with
    its channel's test, ranked by fit (`fit_score`) then as `judge` ordered them, the first `limit`."""
    low = {h.lower() for h in hidden}
    rows = [dict(r, test=tested.get(r["channel"]["key"])) for r in found["rows"]
            if r["key"].lower() not in low and r["channel"]["key"].lower() not in low]
    rows.sort(key=lambda r: -fit_score(r))
    return {"rows": rows[:limit], "total": len(rows), "checked": found["checked"], "events": found["events"],
            "within_days": WITHIN_DAYS}


def fit_score(row: Dict[str, Any]) -> int:
    """How well a row fits (0304), besides its events: an event's page in an announcing section (or an account),
    its events' posts in a topic track, its follow test found a feed or a page; a test that found nothing counts
    against it."""
    fit = row.get("fit") or {}
    label = (row.get("test") or {}).get("label")
    return (int(bool(fit.get("announcing"))) + int(bool(fit.get("tracks"))) + int(label in TESTED_OK)
            - int(label is not None and label not in TESTED_OK and row["channel"].get("kind") != "account"))


# ---- the test (the web; background) -------------------------------------------------------------------

async def test_channel(http: Any, registry: Any, ch: Dict[str, Any], pages: Sequence[str], *, limiter: Any = None,
                       clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> Dict[str, Any]:
    """A channel's follow test: {label, holds (most of `pages` a found feed or page keeps), feeds, pages, preview}."""
    from insight_core.ingestion import where_linked
    from insight_core.ingestion.gates import HostLimiter
    from insight_core.ingestion.kinds import page_watch
    from insight_core.services import discover_reads as DR
    at = clock().isoformat()
    if ch["kind"] == "account":
        source = DR.kind_source(ch["key"], registry)
        label = await DR.kind_test(registry, source) if source else "headlines"
        return {"label": label, "at": at}
    polite = DR.Polite(http)
    out: Dict[str, Any] = {}
    async with (limiter or HostLimiter()).slot(DR.slot(ch["url"])):
        try:
            found = await where_linked.follow(polite, registry, ch["url"], list(pages))
        except Exception as exc:  # noqa: BLE001 - a site that can't be asked is labelled by what it answered
            logger.info("Discover main source: the finder on %s failed (%s)", ch["url"], type(exc).__name__)
            found = {}
        label = DR.label(found, polite)
        out["feeds"] = [{"url": f["url"], "title": f.get("title"), "holds": f.get("holds")}
                        for f in (found.get("feeds") or [])[:3]]
        out["pages"] = [{"url": p.get("url"), "prefix": p.get("prefix"), "found": p.get("found"), "holds": p.get("holds")}
                        for p in (found.get("pages") or [])[:3] if p.get("items")]
        if label not in ("feed", "page", "blocked"):
            try:
                prev = await page_watch.preview(polite, ch["url"], ch.get("prefix") if ch.get("prefix") != "/" else None)
            except Exception as exc:  # noqa: BLE001 - an unreadable section: nothing to watch
                logger.info("Discover main source: the preview of %s failed (%s)", ch["url"], type(exc).__name__)
                prev = None
            if prev is not None:
                items = [{"url": i["url"], "title": i.get("title")} for i in prev.get("items") or []][:3]
                out["preview"] = {"prefix": prev.get("prefix"), "found": prev.get("found"), "items": items}
                if prev.get("items"):
                    label = "page"
    held = [x.get("holds") for x in (*out["feeds"], *out["pages"]) if isinstance(x.get("holds"), int)]
    return {"label": label, "holds": max(held) if held else None, "of": len(pages), **out, "at": at}


def to_test(answer: Dict[str, Any], tested: Dict[str, Any], now: datetime, *, limit: int = TESTS_PER_RUN) -> List[Dict[str, Any]]:
    """The shown rows' channels without a test in CHECK_DAYS, the first `limit`."""
    out, seen = [], set()
    for r in answer["rows"]:
        ch = r["channel"]
        if r["kind"] == "disabled" or ch["key"] in seen or not due(tested.get(ch["key"]), now):
            continue
        seen.add(ch["key"])
        out.append({**ch, "pages": [e["own_page"]["url"] for e in r["events"] if e.get("own_page")]})
    return out[:limit]


class MainSource:
    """The list (`found`) and its web tests (`run_tests`); nothing kept in the process, the page is in kept_pages."""

    def __init__(self, db_url: str, *, clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> None:
        self.db_url, self.clock = db_url, clock

    def found(self) -> Dict[str, Any]:
        from insight_core.db import database as db
        with db.connection(self.db_url) as conn, conn.cursor() as cur:
            now = self.clock()
            got = scan(cur, now, picked=pick(cur, now))
            conn.rollback()
            return got

    def answer(self, *, limit: int = SHOWN, found: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        from insight_core.db import database as db
        from insight_core.db.repo_stories import StoriesRepository
        found = found if found is not None else self.found()
        with db.connection(self.db_url) as conn, conn.cursor() as cur:
            tested, hidden = tests(cur), StoriesRepository.hidden(cur)
        return page(found, tested, hidden, limit=limit)

    def kept_found(self) -> Dict[str, Any]:
        """The kept list (`found` with `built_at`): the one kept for its inputs within KEPT_FOR; else the newest kept,
        and the jobs process is asked to rebuild; else (before this code's first build) made here and kept."""
        import json
        from insight_core.db import database as db
        from insight_core.markx import jobs, kept_pages
        now = self.clock()
        key = kept_key()
        with db.transaction(self.db_url) as cur:
            got = kept_pages.get(cur, PAGE, key, kept_pages.NO_RUN, kept_pages.stamp(PAGE, key, page_inputs(cur)),
                                 now=now)
            if got is None:
                older = kept_pages.newest(cur, PAGE, key)
                if older is not None:
                    jobs.want(cur, "main_source")
                    got = older[0]
                else:
                    got = kept_pages.kept_or_build(cur, PAGE, key, lambda: page_inputs(cur),
                                                   lambda: {**self.found(), "built_at": now.isoformat()},
                                                   until=now + KEPT_FOR, now=now)
        return json.loads(got)

    def served(self, *, limit: int = SHOWN) -> Dict[str, Any]:
        """GET /api/discover/main-source: the kept list with the tests and hidden rows read now, and `built_at`."""
        found = self.kept_found()
        return {"success": True, **self.answer(limit=limit, found=found), "built_at": found.get("built_at")}

    async def run_tests(self, http: Any, registry: Any, answer: Dict[str, Any]) -> int:
        """The shown rows' channels due a test (`to_test`) tested over the web and stored with their date."""
        from insight_core.db import database as db
        from insight_core.ingestion.gates import HostLimiter
        with db.connection(self.db_url) as conn, conn.cursor() as cur:
            tested = tests(cur)
        todo = to_test(answer, tested, self.clock())
        if not todo:
            return 0
        limiter = HostLimiter()
        got = await asyncio.gather(*(test_channel(http, registry, ch, ch["pages"], limiter=limiter, clock=self.clock)
                                     for ch in todo))
        from insight_core.db.repo_operations import SystemSettingsRepository
        with db.transaction(self.db_url) as cur:
            cur.execute("SELECT pg_advisory_xact_lock(hashtext('insight.discover_main_source'))")
            row = SystemSettingsRepository.get(cur, KEY)
            value = (row[0] if row else None) or {}
            value["tests"] = {**(value.get("tests") or {}), **{ch["key"]: t for ch, t in zip(todo, got)}}
            SystemSettingsRepository.upsert(cur, KEY, value)
        logger.info("Discover main source: %d channels tested", len(todo))
        return len(todo)


# ---- the kept page ---------------------------------------------------------------------------------------------

PAGE = "main_source"
KEPT_FOR = timedelta(seconds=CACHE_SECONDS)   # bounds what the stamp leaves out (readings between runs, the clock)


def kept_key() -> str:
    """The kept list's key: the code stamp (a list another code made is never sent)."""
    from insight_core.markx import kept_pages
    return f"found@{kept_pages.code_stamp()[:16]}"


def page_inputs(cur: Any) -> List[Any]:
    """The list's inputs that change between builds: the newest decision run and the sources as the list reads them
    (never updated_at, which every fetch moves)."""
    from insight_core.markx import repo
    last = repo.last_run(cur)
    cur.execute("""SELECT (SELECT count(*) || ':' || md5(COALESCE(string_agg(
                                 concat_ws(' ', id::text, platform, handle_or_url,
                                           NULLIF(btrim(settings->>'display_name'), ''), enabled::text),
                                 E'\\n' ORDER BY id), '')) FROM sources)""")
    return [None if last is None else str(last["id"]), *cur.fetchone()]


def kept_missing(cur: Any, now: datetime) -> bool:
    """The jobs process's look: the list not kept for its inputs, or its KEPT_FOR ending within a minute."""
    from insight_core.markx import kept_pages
    key = kept_key()
    return not kept_pages.has(cur, PAGE, key, kept_pages.NO_RUN, kept_pages.stamp(PAGE, key, page_inputs(cur)),
                              until_after=now + timedelta(minutes=1))


def keep(db_url: str, *, http: Any = None, registry: Any = None,
         clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> Dict[str, Any]:
    """The jobs process's build: the list made and kept, then the shown channels due a test tested."""
    from insight_core.db import database as db
    from insight_core.markx import kept_pages
    from insight_core.services import discover_reads
    ms = MainSource(db_url, clock=clock)
    key = kept_key()
    t0 = time.monotonic()
    with db.connection(db_url) as conn, conn.cursor() as cur:
        parts = page_inputs(cur)
    now = clock()
    found = {**ms.found(), "built_at": now.isoformat()}
    body = kept_pages.encode(found)
    seconds = round(time.monotonic() - t0, 2)
    with db.transaction(db_url) as cur:
        kept_pages.put(cur, PAGE, key, kept_pages.NO_RUN, kept_pages.stamp(PAGE, key, parts), body, seconds=seconds,
                       until=now + KEPT_FOR)
        cur.execute("DELETE FROM mx_kept_pages WHERE page = %s AND key <> %s", (PAGE, key))   # other codes' lists
    out: Dict[str, Any] = {"built": [key], "bytes": len(body), "scan_seconds": seconds, "tested": 0}
    if discover_reads.enabled() and found["rows"]:
        if http is None:
            from concurrent.futures import ThreadPoolExecutor
            from insight_core.ingestion.http import KindHttp
            http = KindHttp(timeout=5, executor=ThreadPoolExecutor(max_workers=4, thread_name_prefix="main-source-http"))
        if registry is None:
            from insight_core.services.source_fetch_service import archive_service
            registry = archive_service(db_url).kinds
        out["tested"] = asyncio.run(ms.run_tests(http, registry, ms.answer(found=found)))
    return out


__all__ = ["ANNOUNCED", "Channel", "Event", "MainSource", "OwnPage", "keep", "kept_missing", "page_inputs", "Src", "channel_of", "covers", "due", "events",
           "judge", "on_channel", "page", "scan", "section_of", "test_channel", "to_test"]
