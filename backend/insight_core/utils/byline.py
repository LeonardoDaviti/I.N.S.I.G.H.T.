"""Byline: who wrote a post, and via whom. The one place every view asks; display only.

A post's feed is not always its writer: an X feed carries reposts and quotes of other accounts, a Telegram channel
forwards other channels' messages, and Hacker News, a link blog or Saved may carry a followed maker's page. The
byline, from stored fields only (`byline`, `of_row`, `bylines`): `author`, the original writer when the feed did not
write it (`original_author`, or the page's owning source: `page_owner`), else None; `via`, the feed that carried it,
always; `quoting`, the account whose post it quotes. The other "who wrote it" questions are here too
(`author_account`, `tweet_account`, `repost_of`, `is_repost`, `retold` and their SQL; `RT_BY`, Nitter's "RT by @user: "
pattern). Who a post COUNTS as (a voice) is utils/voice.py's rule; nothing here changes it.
"""
from __future__ import annotations

import re
from functools import lru_cache
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from insight_core.markx import pairing

# The stored fields a byline reads, for a query joining posts p, sources s and (LEFT) post_parts pp, in `of_row`'s
# order after the source name: platform, handle, author, forward's name, quoted tweet.
COLUMNS = ("s.platform, s.handle_or_url, p.author, NULLIF(btrim(p.metadata->'forwarded_from'->>'name'), ''), "
           "pp.quoted")
# Nitter's title of a repost: "RT by @user: <text>". RT_BY_PREFIX is the pattern's text, for a pattern that adds to
# it; RT_BY_TAG is the tag alone, for a reader that cuts it with whatever space follows.
RT_BY_TAG = r"RT by @(\w+):"
RT_BY_PREFIX = RT_BY_TAG + " "
RT_BY = re.compile("^" + RT_BY_PREFIX)
SOURCE_NAME = ("COALESCE(NULLIF(btrim(s.settings->>'display_name'), ''), NULLIF(btrim(s.settings->>'name'), ''), "
               "s.handle_or_url)")


@lru_cache(maxsize=1024)
def own_account(platform: Optional[str], handle: Optional[str]) -> str:
    """The X account a source follows ("oddlogic_games"), else ""."""
    from insight_core.db.repo_stories import source_account
    account = source_account(platform, handle) or ""
    return account[len("x.com/"):] if account.startswith("x.com/") else ""


def original_author(kind: str, platform: Optional[str], handle: Optional[str], author: Optional[str],
                    forwarded: Optional[str], owns: Optional[Dict[Tuple[Any, Any], str]] = None) -> Optional[str]:
    """The original author of a post its feed carries but did not write: on X a row whose author is not the feed's
    own account ("@acme", a repost); a Telegram forward's channel as its header names it. None: the feed's own post
    (or unknown)."""
    if kind == "x" and author:
        key = (platform, handle)
        own = owns.get(key) if owns is not None and key in owns else own_account(platform, handle)
        if owns is not None:
            owns[key] = own
        a = author.strip().lstrip("@")
        return "@" + a if own and a and a.casefold() != own.casefold() else None
    if kind == "telegram" and forwarded:
        return forwarded.strip() or None
    return None


def quoting(quoted: Optional[str], *, besides: Iterable[Optional[str]] = ()) -> Optional[str]:
    """"@other": the account whose tweet a post quotes (post_parts.quoted, a tweet's address), None when it quotes
    none or quotes the writer itself (a thread's self-quote is no credit)."""
    from insight_core.utils.addresses import tweet_author
    address = quoted if not quoted or "://" in quoted else "https://" + quoted   # stored normalized; a bare one too
    who = tweet_author(address) if address else None
    if not who:
        return None
    mine = {(b or "").strip().lstrip("@").casefold() for b in besides}
    return None if who.casefold() in mine else "@" + who


# A followed website source, as `page_owner` reads it: (its name, platform, handle_or_url).
Owner = Tuple[str, Optional[str], Optional[str]]
# The kinds whose post addresses are their platform's (a tweet, a Telegram or Reddit post, a video): never a site's page.
_PLATFORM_KINDS = frozenset({"x", "telegram", "reddit", "youtube", "arxiv"})


def _section(url: Optional[str]) -> str:
    """The first path segment of an address ("research" of anthropic.com/research/x), lower case; "" for none."""
    from insight_core.utils.url_normalization import normalize_url
    rest = (normalize_url(url) or url or "").split("://", 1)[-1].split("#", 1)[0].split("?", 1)[0]
    parts = [p for p in rest.split("/")[1:] if p]
    return parts[0].lower() if parts else ""


def site_owners(cur: Any) -> Dict[str, List[Owner]]:
    """{page site: the enabled website sources on it} (own_pages.page_site of each source's own address), one query."""
    from insight_core.utils import own_pages
    from insight_core.utils.post_links import source_kind
    cur.execute(f"SELECT {SOURCE_NAME}, s.platform, s.handle_or_url FROM sources s WHERE s.enabled")
    out: Dict[str, List[Owner]] = {}
    for name, platform, handle in cur.fetchall():
        site = own_pages.page_site(handle) if source_kind(platform, handle) == own_pages.OWNER_KIND else ""
        if site and (platform or "").lower() != "saved":
            out.setdefault(site, []).append((name or handle or "", platform, handle))
    return out


def page_owner(url: Optional[str], platform: Optional[str], handle: Optional[str],
               sites: Dict[str, List[Owner]], kind: Optional[str] = None) -> Optional[str]:
    """The name of the followed source a page belongs to when the feed holding it doesn't own it (an aggregator, a
    link blog, Saved: own_pages.owns' rule), else None. Of several sources on the page's site, the one whose own
    address's first path segment the page's is; with none of them, the site's only source; else None. A platform
    post's address is never a site's page."""
    from insight_core.utils import own_pages
    from insight_core.utils.post_links import source_kind
    if not url or not sites or (kind or source_kind(platform, handle)) in _PLATFORM_KINDS:
        return None
    if own_pages.owns(platform, handle, url):
        return None
    on_site = [o for o in sites.get(own_pages.page_site(url)) or () if own_pages.owns(o[1], o[2], url)]
    section = _section(url)
    under = {o[0] for o in on_site if section and _section(o[2]) == section}
    names = under or {o[0] for o in on_site}
    return next(iter(names)) if len(names) == 1 else None


# An aggregator: a website feed whose items are other sites' pages (Hacker News, Lobsters, a link blog's feed). Told
# from its newest AGGREGATOR_POSTS posts: pages on at least AGGREGATOR_SITES hosts, none holding half of them (a feed
# re-hosted elsewhere, feedburner's or a newsroom's, has its pages on one or two hosts: not an aggregator).
AGGREGATOR_POSTS = 30
AGGREGATOR_SITES = 3


def aggregators(cur: Any, source_ids: Iterable[Any]) -> set:
    """The aggregators among `source_ids` (ids as text): one query, the newest AGGREGATOR_POSTS posts of each read
    through the feed-order index."""
    ids = sorted({str(i) for i in source_ids if i})
    if not ids:
        return set()
    cur.execute("""SELECT s.id::text FROM unnest(%s::uuid[]) AS s(id) CROSS JOIN LATERAL (
                     SELECT count(*) AS hosts, max(n) AS top, sum(n) AS posts FROM (
                       SELECT h, count(*) AS n FROM (
                         SELECT regexp_replace(lower(COALESCE(p.url_host, '')), '^www\\.', '') AS h FROM posts p
                          WHERE p.source_id = s.id
                          ORDER BY """ + pairing.ordinary_date("p") + """ DESC, p.id DESC
                          LIMIT %s) newest GROUP BY h) by_host) z
                   WHERE z.hosts >= %s AND z.top * 2 < z.posts""", (ids, AGGREGATOR_POSTS, AGGREGATOR_SITES))
    return {r[0] for r in cur.fetchall()}


def page_name(url: Optional[str]) -> Optional[str]:
    """The site a page is on, as a byline names it ("curiousbits.nl"), else None."""
    from insight_core.utils.addresses import host_of
    host = host_of(url or "")
    host = host[4:] if host.startswith("www.") else host
    return host or None


def byline(source: Optional[str], platform: Optional[str], handle: Optional[str], author: Optional[str] = None,
           forwarded: Optional[str] = None, quoted: Optional[str] = None, *, kind: Optional[str] = None,
           owns: Optional[Dict[Tuple[Any, Any], str]] = None, url: Optional[str] = None,
           sites: Optional[Dict[str, List[Owner]]] = None, aggregator: bool = False) -> Dict[str, Optional[str]]:
    """{author, via, quoting} of a post from its stored fields (see the module). With its `url` and `site_owners`
    (`sites`), a page its feed carried from another followed site names that site's source as `author`; an
    `aggregator`'s page on a site no source follows names that site ("curiousbits.nl via Hacker News")."""
    from insight_core.utils import own_pages
    from insight_core.utils.post_links import source_kind
    kind = kind or source_kind(platform, handle)
    by = original_author(kind, platform, handle, author, forwarded, owns)
    if by is None and sites:
        maker = page_owner(url, platform, handle, sites, kind)
        by = maker if maker and maker != source else None
    if (by is None and aggregator and url and kind not in _PLATFORM_KINDS
            and not own_pages.owns(platform, handle, url) and own_pages.page_site(url) != own_pages.page_site(handle)):
        by = page_name(url)
    own = own_account(platform, handle) if kind == "x" else ""
    return {"author": by, "via": source or "", "quoting": quoting(quoted, besides=(by, own, author if not by else None))}


def of_row(source: Optional[str], platform: Optional[str], handle: Optional[str], author: Optional[str],
           forwarded: Optional[str], quoted: Optional[str],
           owns: Optional[Dict[Tuple[Any, Any], str]] = None, url: Optional[str] = None,
           sites: Optional[Dict[str, List[Owner]]] = None, aggregator: bool = False) -> Dict[str, Optional[str]]:
    """The byline of a row read with SOURCE_NAME, COLUMNS (and its url, with `sites`; `aggregator`: its feed is one)."""
    return byline(source, platform, handle, author, forwarded, quoted, owns=owns, url=url, sites=sites,
                  aggregator=aggregator)


def who(b: Dict[str, Optional[str]]) -> str:
    """A render's one line: the feed, or "a post by @X shared by <feed>"."""
    return f"a post by {b['author']} shared by {b['via']}" if b.get("author") else (b.get("via") or "")


def bylines(cur: Any, ids: Iterable[Any]) -> Dict[str, Dict[str, Optional[str]]]:
    """{post id: byline} for the posts that exist: one query over stored fields, one for the followed sites, one for
    the aggregators among their feeds."""
    ids = sorted({str(i) for i in ids})
    if not ids:
        return {}
    cur.execute(f"""SELECT p.id::text, p.url, p.source_id::text, {SOURCE_NAME}, {COLUMNS}
                      FROM posts p JOIN sources s ON s.id = p.source_id LEFT JOIN post_parts pp ON pp.post_id = p.id
                     WHERE p.id = ANY(%s::uuid[])""", (ids,))
    rows = cur.fetchall()
    owns: Dict[Tuple[Any, Any], str] = {}
    sites = site_owners(cur)
    many = aggregators(cur, {r[2] for r in rows})
    return {pid: of_row(*row, owns=owns, url=url, sites=sites, aggregator=sid in many) for pid, url, sid, *row in rows}


# ---- who wrote it, as the other modules ask -------------------------------------------------------

def author_account(kind: str, by: Optional[str], forwarded_user: Optional[str] = None) -> Optional[str]:
    """The account (Mark IX's form, repo_stories.source_account's) of a repost's original author (`by`:
    original_author's "@acme"): x.com/<user> for an X repost, t.me/<channel> for a Telegram forward whose header names
    the channel; None otherwise (a forward by name alone names no account)."""
    from insight_core.utils.addresses import x_account
    if kind == "x" and by:
        return x_account(by.lstrip("@"))
    if kind == "telegram" and by and forwarded_user:
        return "t.me/" + forwarded_user.lstrip("@").lower()
    return None


def tweet_account(author: Optional[str]) -> Optional[str]:
    """Mark IX's account of a tweet's stored author (x.com/<author> as stored, whoever wrote it: the feed's own account
    too), else None. The story job reads a tweet's author's source and its reposters' sources through it; unlike
    `author_account` it reads X only (a Telegram forward's channel is no author here) and never asks whether the
    feed wrote it."""
    from insight_core.utils.addresses import x_account
    return x_account(author) if author is not None else None


def repost_of(platform: Optional[str], handle: Optional[str], author: Optional[str],
              reposted_by: Optional[Sequence[str]]) -> Optional[Dict[str, Any]]:
    """A row its source reposted: {by, author}, `by` the other accounts of yours that reposted it, never the row's
    own source. None when the row's source didn't repost it. Who wrote it is `original_author`."""
    own = own_account(platform, handle)
    if not original_author("x", platform, handle, author, None) or own not in [a.lower() for a in reposted_by or ()]:
        return None
    return {"by": [a for a in reposted_by or () if a.lower() != own], "author": author}


def reposted_by_others(platform: Optional[str], handle: Optional[str], author: Optional[str],
                       reposted_by: Optional[Sequence[str]]) -> List[str]:
    """The other accounts of yours that reposted a row its own source did not repost (its author's own tweet): said on
    the row ("↻ reposted by @…"), since they are no voice of its story (0286). [] for a row its source reposted (its
    `repost_of` says who else did)."""
    if not reposted_by or repost_of(platform, handle, author, reposted_by) is not None:
        return []
    own = own_account(platform, handle).lower()
    return [a for a in reposted_by if a.lower() != own]


def is_retweet(title: Optional[str]) -> bool:
    """Nitter's "RT by @" title."""
    return (title or "").startswith("RT by @")


def is_repost(kind: Optional[str], platform: Optional[str], handle: Optional[str], own: Optional[str],
              title: Optional[str], author: Optional[str], reposted_by: Any, forwarded: Any = False) -> bool:
    """Not the source's own post (source stats): a Telegram forward, a retweet ("RT by @", or a row its source
    reposted), or on X a post another account wrote. `own`: the source's account (x.com/<user>)."""
    if forwarded or is_retweet(title):
        return True
    if repost_of(platform, handle, author, reposted_by) is not None:
        return True
    if kind == "x" and author and own:
        return author.lower().lstrip("@") != own.split("/", 1)[-1]
    return False


def retold(kind: Optional[str], own_handle: Optional[str], author: Optional[str], reposted: bool,
           retweet: bool) -> bool:
    """The Voices suggestions' test of a row that is not its source's own post: any account of yours reposted it
    (reposted_sql), a retweet (retweet_sql), or on X another account wrote it. Unlike `is_repost` it never reads a
    Telegram forward, and a row anyone reposted is one whoever wrote it."""
    return bool(reposted or retweet or (kind == "x" and author and author.lower().lstrip("@") != own_handle))


def retweet_sql(alias: str = "p") -> str:
    """A row whose title is Nitter's "RT by @" (SQL; for a query with parameters)."""
    return f"COALESCE({alias}.title, '') LIKE 'RT by @%%'"


def forwarded_sql(alias: str = "p") -> str:
    """A Telegram forward (SQL)."""
    return f"({alias}.metadata ? 'forwarded_from')"


def reposted_sql(alias: str = "p") -> str:
    """A row an account of yours reposted (posts.reposted_by not empty; SQL)."""
    return f"COALESCE(cardinality({alias}.reposted_by), 0) > 0"


def not_retold_sql(alias: str = "p") -> str:
    """Neither a retweet nor a Telegram forward (SQL): the stance count's filter, which reads no author."""
    return f"NOT {retweet_sql(alias)} AND NOT {forwarded_sql(alias)}"
