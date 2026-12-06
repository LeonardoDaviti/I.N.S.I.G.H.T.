"""Voice: who a post counts as, and how many voices a set of posts is. The one place that says so.

A voice is an independent source of a post (GLOSSARY.md). Two engines count them by rules that still differ, so each
rule is a policy and every caller says which one it counts by:
  - `Policy.MARKX`: a post's voice is its source, or, for a repost or forward, its author: the source following that
    account, else the account itself (`counted_source`). Posts of one voice are one; nothing else merges them.
  - `Policy.STORIES_IX`: its publication for a website, its poster on Reddit, else its source; a confirmed voice's
    channels are one voice. Copies of one text are one voice. A tweet another of your sources wrote counts as its
    author's source, whoever holds it; a source that only reposted it is no voice (owner 2026-11-29, 0286: "covered
    by 2" for Sholto Douglas's tweet that Elon Musk reposted; Mark X counted it once, as it always has).
  - `Policy.NEWS_IX`: STORIES_IX with every owner's channels one voice, not only the confirmed ones.
A saved post is no voice under any policy. Entry points: `voice_of`, `count`, `others_of`, `groups`.

Under every policy a link submission (a Hacker News item, a Reddit link post) or a citation of a page another source
owns is the page's publisher's voice, never its carrier's (0306: `stands_for`, `page_voice`). A post's own voice is
`own`. A repost of an account none of your sources follows is the reposting feed's voice unless STRANGER_REPOST_VOICE
(an open owner decision, 0306 1a).

The keys are this module's: no caller builds or reads one by hand. Mark IX's are stored (story_posts.voice,
news_posts.voice, the News owners, Discover's addresses), so their forms never change; the constructors and readers
here (and `key_sql`, `source_key_sql`, `site_key_sql`, `POSTER_LIKE` for SQL) are the only way in or out. Who wrote a
post is utils/byline.py's; this module only says which voice that makes.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple


class Policy(Enum):
    MARKX = "markx"
    STORIES_IX = "stories_ix"
    NEWS_IX = "news_ix"


# 0306 1a, an open owner decision. True: a repost (or forward) of an account no source follows is that account's voice
# (`author_key`; Mark X: its account), never the feed's. Measured on the 2026-12-05 rows it adds voices to 44 rows (one
# feed's reposts of 6 accounts: 1 voice -> 6) and drops 3 below 2. False, the rule before 0306: the reposting feed's
# voice. The review's other reading, no voice at all, would drop 87 rows (and real makers' announcements with them).
# Flipping it: add a stranger's repost to utils/stamps.py's sample, so the rules' stamp changes and stories are remade.
STRANGER_REPOST_VOICE = False

NOT_VOICE = frozenset({"saved"})      # a post the owner saved is no independent voice (both engines)

# ---- the keys (private forms; Mark IX's are stored, never change them) ---------------------------------------

_SITE, _POSTER, _SOURCE, _CONFIRMED, _AUTHOR = "site:", "reddit:", "source:", "voice:", "x:"
_CHANNEL_VOICE, _CHANNEL = "v:", "s:"        # source_stats' per-channel keys (in memory only)


def key(kind: Optional[str], source_id: str, site: str = "", author: Optional[str] = None) -> str:
    """A post's own voice in Mark IX's form (StoryPost.voice, stored as story_posts.voice): its publication for a
    website, its poster on Reddit, else its source."""
    if kind == "site":
        return _SITE + site
    if kind == "reddit" and author:
        return _POSTER + author
    return _SOURCE + source_id


def source_key(source_id: str, kind: Optional[str] = None, site: str = "") -> str:
    """A source's own voice (no poster): its publication for a website, else the source. A reposting source's
    voice, as StoryPost tells an X account's, is `source_key(id)`."""
    return _SITE + site if kind == "site" else _SOURCE + source_id


def site_key(publication: str) -> str:
    """A publication's voice (a website's)."""
    return _SITE + publication


def poster_key(name: str) -> str:
    """A Reddit poster's voice, by name as given (SourceFacts lowercases the names it keys owners by)."""
    return _POSTER + name


def author_key(handle: str) -> str:
    """An X account's voice when no source of yours follows it (0306): a repost of its tweet, or a link to one, is
    its voice, never the reposter's. Lower case, no "@"."""
    return _AUTHOR + handle.lstrip("@").lower()


def is_author(k: Optional[str]) -> bool:
    return bool(k) and k.startswith(_AUTHOR)


def page_voice(url: Optional[str]) -> Optional[str]:
    """The voice of an outside page a post stands for (0306): a tweet's author's (`author_key`), else its
    publication's (`site_key`). None when the address names no publisher: a page on Reddit, Hacker News, Telegram,
    YouTube or Bluesky (a platform's pages are its accounts'), or no address."""
    from insight_core.utils.addresses import PLATFORM_SITES, host_of, is_tweet, publication_of, site_of, tweet_author
    host = host_of(url)
    if not host:
        return None
    if is_tweet(url):
        return author_key(tweet_author(url) or "")
    if any(site_of(host) in sites for sites in PLATFORM_SITES.values()):
        return None
    return site_key(publication_of(host))


def stands_for(kind: Optional[str], url: Optional[str], shared: Optional[str] = None) -> Optional[str]:
    """The outside page a post only carries (0306), whose publisher is its voice: a citation's page (an address with
    CITATION_FRAGMENT: the holder stored a page another source owns), a Hacker News item's page, a Reddit link post's
    shared page (`shared`: post_parts.link_target). None for a post of its own words (a self post, an Ask HN)."""
    from insight_core.utils.post_fields import CITATION_FRAGMENT
    if url and CITATION_FRAGMENT in url:
        return url.split("#", 1)[0]
    if kind == "hn":
        return url
    if kind == "reddit":
        return shared
    return None


def own(kind: Optional[str], source_id: str, site: str = "", author: Optional[str] = None, *,
        reposted: bool = False, author_source: Optional[str] = None, page: Optional[str] = None) -> str:
    """A StoryPost's own voice (stored as story_posts.voice and news_posts.voice): the publisher of the page it stands
    for (`stands_for`, `page_voice`); with STRANGER_REPOST_VOICE, for a tweet of an account no source follows that its
    source reposted, that account (`author_key`; a followed author's is `others_of`'s); else `key`."""
    by_page = page_voice(page) if page else None
    if by_page:
        return by_page
    if STRANGER_REPOST_VOICE and kind == "x" and reposted and author and not author_source:
        return author_key(author)
    return key(kind, source_id, site, author)


def confirmed_key(voice_id: str) -> str:
    """A voice the owner confirmed (its channels are one voice in stories and News)."""
    return _CONFIRMED + voice_id


def is_confirmed(k: Optional[str]) -> bool:
    return bool(k) and k.startswith(_CONFIRMED)


def poster(k: Optional[str]) -> Optional[str]:
    """A Reddit poster's name, when the key is one."""
    return k.split(":", 1)[1] if k and k.startswith(_POSTER) else None


def is_poster(k: Optional[str]) -> bool:
    return bool(k) and k.startswith(_POSTER)


def source_of(k: Optional[str]) -> Optional[str]:
    """The source a source's key names (None for a publication, a poster or a confirmed voice)."""
    return k[len(_SOURCE):] if k and k.startswith(_SOURCE) else None


def is_site(k: Optional[str]) -> bool:
    return bool(k) and k.startswith(_SITE)


def site_of_key(k: str) -> str:
    """A publication's key's publication."""
    return k[len(_SITE):]


def owner_of(owners: Mapping[str, str], k: str) -> Optional[str]:
    """A voice's owner's voice in `owners` (SourceFacts.owners, as the story job keeps them), when another: a Reddit
    poster by its lowercased name."""
    return owners.get(k.lower() if k.startswith(_POSTER) else k)


def channel_key(source_id: str, voice_id: Optional[str] = None) -> str:
    """source_stats' voice of a channel: its confirmed voice's, else its own."""
    return f"{_CHANNEL_VOICE}{voice_id}" if voice_id else f"{_CHANNEL}{source_id}"


def channel_of(k: str) -> Tuple[str, str]:
    """("voice", voice id) or ("source", source id) of a channel key; ("", the rest) of any other (a Mark IX key)."""
    kind, _, rest = k.partition(":")
    return {"v": "voice", "s": "source"}.get(kind, ""), rest


def story_channel_key(stored: Optional[str], source_id: str, voice_id: Optional[str] = None) -> str:
    """source_stats' voice of a story member: its channel's (channel_key) when Mark IX keyed it by its source (or not
    at all), else Mark IX's stored key (a Reddit poster, a publication)."""
    if not stored or stored.startswith(_SOURCE):
        return channel_key(source_id, voice_id)
    return stored


def key_sql(kind: str, site: str, author: str, source_id: str) -> str:
    """`key` as SQL over these column expressions."""
    return (f"(CASE WHEN {kind} = 'site' THEN '{_SITE}' || {site} "
            f"WHEN {kind} = 'reddit' AND {author} IS NOT NULL THEN '{_POSTER}' || {author} "
            f"ELSE '{_SOURCE}' || {source_id}::text END)")


def source_key_sql(kind: str, site: str, source_id: str) -> str:
    """`source_key` as SQL over these column expressions."""
    return f"CASE WHEN {kind} = 'site' THEN '{_SITE}' || {site} ELSE '{_SOURCE}' || {source_id}::text END"


def site_key_sql(site: str) -> str:
    return f"'{_SITE}' || {site}"


POSTER_LIKE = _POSTER + "%%"        # a LIKE pattern (a query with parameters) for a poster's key


def count_sql(source: str, platform: Optional[str] = None) -> str:
    """MARKX's count in a query: the distinct sources (`source`, a column expression); with `platform` (its source's
    platform column) a saved page's none."""
    return f"count(DISTINCT {source})" + (f" FILTER (WHERE {platform} IS DISTINCT FROM 'saved')" if platform else "")


# ---- what a post counts as -------------------------------------------------------------------------------

@dataclass(frozen=True)
class Said:
    """What Mark X counts a post by: its source, its kind, and the source its original author is when one of your
    sources follows that author (`counts_as`, from `counted_source`)."""
    source_id: Any
    kind: Optional[str] = None
    counts_as: Optional[str] = None


def is_voice(kind: Optional[str]) -> bool:
    return kind not in NOT_VOICE


def independent(source_a: Any, kind_a: Optional[str], source_b: Any, kind_b: Optional[str]) -> bool:
    """Two posts are independent voices (Mark X): both voices, of different sources."""
    return is_voice(kind_a) and is_voice(kind_b) and source_a != source_b


def counted_source(source_id: str, author_account: Optional[str], of_account: Mapping[str, str]) -> str:
    """The source a post counts as under MARKX (Mark IX's rule, StoryPost.author_source): a post its feed
    carries but another account wrote (an X repost; a Telegram forward naming its channel) counts as that account's
    source when one of the sources follows that account (`of_account`: account -> the first source by id following
    it, `followed_accounts`); a stranger's post stays the feed's own voice, or with STRANGER_REPOST_VOICE is that
    account itself (0306 1a, an owner decision). A quote or a reply is the feed's own post: its quoted or replied-to
    account never adds a voice."""
    if not author_account:
        return source_id
    return of_account.get(author_account) or (author_account if STRANGER_REPOST_VOICE else source_id)


def feed_voice(source_id: str, account: str, of_account: Mapping[str, str]) -> str:
    """What a post of a feed of many voices counts as under MARKX (0293: the owner's Reddit home feed, posts of 22
    subreddits): the source following its community (`account`, "reddit.com/r/<sub>") when one does, else the
    community itself, so the feed never counts as one voice. A repost's is its author's (`counted_source`); a feed post
    is its community's, followed or not."""
    return of_account.get(account) or account


_FOLLOWED: Dict[str, Any] = {}   # {"stamp": the database and its sources' row versions, "map": the answer}


def followed_accounts(cur: Any) -> Dict[str, str]:
    """Every source's account -> the source following it, as Mark IX reads it (SourceFacts.of_account: its own rule
    over every source's platform and handle, the first by id). Worked out again only when a sources row changed (its
    row versions: one aggregate over a small table); v10.55: every post loader worked it out anew, 380 times and ~20 s
    of a full decision run's reading. A copy is returned (callers may keep it)."""
    from insight_core.db.repo_stories import SourceFacts
    cur.execute("""SELECT current_database(), count(*), max(xmin::text::bigint),
                          sum(hashtext(xmin::text || ctid::text)::bigint) FROM sources""")
    stamp = tuple(cur.fetchone())
    if _FOLLOWED.get("stamp") != stamp:
        cur.execute("SELECT id, platform, handle_or_url, COALESCE(NULLIF(btrim(settings->>'display_name'), ''), "
                    "handle_or_url) FROM sources")
        _FOLLOWED.update(stamp=stamp, map=dict(SourceFacts.of(cur.fetchall(), []).of_account))
    return dict(_FOLLOWED["map"])


def voice_of(post: Any, policy: Policy) -> str:
    """The key `post` counts as. MARKX reads .source_id, .counts_as (a Said, tasks.Post); the Mark IX policies read a
    StoryPost (.kind, .source_id, .own_site, .author, .reposted, .page, .owner)."""
    if policy is Policy.MARKX:
        return getattr(post, "counts_as", None) or post.source_id
    if getattr(post, "author_source", None):   # another source's tweet: its author's voice (`others_of`'s first)
        return others_of(post, policy)[0]
    plain = key(post.kind, post.source_id, post.own_site, post.author)
    mine = own(post.kind, post.source_id, post.own_site, post.author, reposted=getattr(post, "reposted", False),
               page=getattr(post, "page", None))   # a stranger's repost, a link post: whose words it carries (0306)
    if policy is Policy.NEWS_IX:
        return post.owner or mine
    # a Reddit poster's own post is never a confirmed voice's; the page a link post shares may be
    return post.owner if is_confirmed(post.owner) and (post.kind != "reddit" or mine != plain) else mine


def others_of(post: Any, policy: Policy) -> List[str]:
    """Mark IX: the keys of a StoryPost's other sources (its tweet's author's source, the sources that reposted it),
    in other_sources' order; under NEWS_IX each as its owner's, under STORIES_IX a confirmed voice's still. Only the
    author's counts (`voice_of`); a reposter is named, never counted."""
    owners = post.other_owners
    by_owner = policy is Policy.NEWS_IX
    return [(owners[k] if k < len(owners) and owners[k] and (by_owner or is_confirmed(owners[k])) else None)
            or source_key(s) for k, s in enumerate(post.other_sources)]


def count(posts: Iterable[Any], policy: Policy) -> int:
    """How many voices `posts` are, by `policy` (see the module). A saved post is none under every policy."""
    if policy is Policy.MARKX:
        return len({voice_of(p, policy) for p in posts if is_voice(p.kind)})
    posts = [p for p in posts if is_voice(p.kind)]
    return len(groups([(p.id, p.text_key, voice_of(p, policy)) for p in posts]))


def groups(items: Iterable[Tuple[Any, Optional[str], str]]) -> List[List[Any]]:
    """Mark IX's voices among `items` ((node, text key, voice key) each: a post, or a source that wrote or reposted
    the tweet a post holds): items of one voice, and copies of one text, are one voice. Each voice is its
    items' nodes in the order given, the voices in the order of their first."""
    from insight_core.utils.story_rules import _UnionFind   # story_rules imports this module
    uf = _UnionFind()
    keys: Dict[str, Any] = {}
    order = []
    for node, text, voice in items:
        order.append(node)
        uf.find(node)
        for k in (("text:" + text) if text else None, "voice:" + voice):
            if k is None:
                continue
            if k in keys:
                uf.union(node, keys[k])
            else:
                keys[k] = node
    out: Dict[Any, List[Any]] = {}
    for node in order:
        out.setdefault(uf.find(node), []).append(node)
    return list(out.values())


__all__ = ["Policy", "Said", "NOT_VOICE", "voice_of", "count", "others_of", "groups", "is_voice", "independent",
           "counted_source", "feed_voice", "followed_accounts", "key", "own", "stands_for", "page_voice", "author_key",
           "is_author", "source_key", "site_key", "poster_key", "confirmed_key",
           "is_confirmed", "poster", "is_poster", "source_of", "is_site", "site_of_key", "owner_of", "channel_key",
           "channel_of", "story_channel_key", "key_sql", "source_key_sql", "site_key_sql", "POSTER_LIKE", "count_sql"]
