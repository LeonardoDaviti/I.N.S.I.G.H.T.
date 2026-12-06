"""The outside links inside a post (`links`), and the small facts about an address the story rules read: whether it
is a home page, whether it reads like an article, its section. What an address's host, site and publication are:
utils/addresses.py.

A post's links are read from its HTML, made absolute against the post's own address and normalized as posts are
(`url_normalization`). Not kept: links to the post's own publication, media files, and links back into the platform
the post came from (Reddit's `[comments]`, t.me, x.com), except a link to a tweet: on X, another post is a
connection. A source's signature links can only be told over all of its posts: the story job marks those.
"""
from __future__ import annotations

import dataclasses
import html
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qsl, unquote, urljoin, urlparse

from insight_core.utils.addresses import PLATFORM_SITES, bare, host_of, is_tweet, publication_of, site_of, tweet_author
from insight_core.utils.url_normalization import has_query_mark, normalize_url

HREF = re.compile(r'<a\b[^>]*?href=["\']([^"\']+)["\']', re.I)
# The rest of the opening tag, then the link's own text up to its closing tag.
LINK_TEXT = re.compile(r'[^>]*>(.*?)</a\s*>', re.I | re.S)
TAG = re.compile(r'<[^>]+>')
MEDIA = re.compile(r'\.(jpe?g|png|gif|webp|svg|mp4|webm|mp3|m4a|pdf)$', re.I)
LINK_TEXT_MAX = 300   # not measured

# The kinds of source whose posts are a platform's, not articles: their HTML says who and what (a Reddit author, a
# quoted tweet, a link preview), and a post of 3+ links among them can be about one story (story_rules.group).
PLATFORM_KINDS = ("x", "telegram", "reddit", "hn")
# The kind of place a source is, as the voice and share rules need it (not the fetch kind).
_KIND_PATTERNS = (
    ("reddit", re.compile(r"reddit", re.I)),
    ("telegram", re.compile(r"tg\.|(^|//|\.)t\.me/|telegram", re.I)),
    ("x", re.compile(r"nitter|//(www\.)?(x|twitter)\.com/", re.I)),
    ("arxiv", re.compile(r"arxiv", re.I)),
    ("hn", re.compile(r"hnrss|ycombinator", re.I)),
)
# A Reddit post's author, as its feed writes it: "submitted by <a href=".../user/name">".
REDDIT_AUTHOR = re.compile(r'submitted by\s*(?:&#32;)?\s*<a href="https://www\.reddit\.com/user/([^"/]+)')
# A quoted tweet, as Nitter writes it: the quote's address in the <cite> of its <blockquote>.
QUOTED = re.compile(r'<blockquote>.*?<cite>\s*<a\b[^>]*?href=["\']([^"\']+)["\']', re.I | re.S)
# A page's own words in a post: Nitter's quote of a tweet (its author in bold, its text, then a <footer> citing it),
# and a link preview as the Telegram bridge writes one (a <blockquote> citing the page: its site in <cite>, then its
# title in bold and its description).
QUOTE_TEXT = re.compile(r'<blockquote>\s*<b>[^<]*</b>(.*?)<footer>\W*<cite>\s*<a\b[^>]*?href=["\']([^"\']+)["\']', re.I | re.S)
PREVIEW = re.compile(r'<blockquote cite=["\']([^"\']+)["\']>\s*<cite>\s*<b>([^<]*)</b>\s*</cite>\s*</br>'
                     r'(?:\s*<b>([^<]*)</b>\s*</br>)?([^<]*)', re.I)
LINE_END = re.compile(r'<br\s*/?>|</br>|</p\s*>', re.I)
# A preview titled by an account ("Claude (@claudeai) on X", "name (@name@mastodon.social)") is a post's:
# its description is the post's text.
BY_ACCOUNT = re.compile(r'\(@[^)\s]+\)')
# An article-like address: a date in the path, or a slug of 4+ words.
ARTICLE = re.compile(r'(/(19|20)\d\d[/-]|[a-z0-9]+(-[a-z0-9]+){3,})')
# A site's section: the first path segment SECTION_SHARE of its articles share, at least SECTION_MIN of them, never
# one that orders by time or by number (/2026/, /10/). Follow starts there; Discover suggests it.
SECTION_SHARE = 0.6   # measured: plan/issues/0060
SECTION_MIN = 2       # not measured
NUMBERISH = re.compile(r"^\d[\d_.-]*$")
# A language tag's shape: en, ru-RU, zh-hans, en_US, es-419. Many sections share it (/ai/, /us/), so a first segment
# of this shape is read as a language only when a section and a page follow it, never a date or a number.
LANGUAGE = re.compile(r"^[a-z]{2}(?:[-_](?:[a-z]{2}|[a-z]{4}|\d{3}))?$", re.I)


@dataclass(frozen=True)
class PostLink:
    url: str              # normalized
    site: str             # site_of(its host)
    position: int         # 0: the post's first outside link
    text: Optional[str]   # the link's own words
    # The address as the post wrote it, when its compared form dropped an access token or a share mark: a gift link
    # opens the article with it. None otherwise.
    shared: Optional[str] = None
    # "reference": every place it is linked is inside the text's references or bibliography; "mention": an @handle in
    # an X or Bluesky post's text, as the account's address. Both stored as boilerplate, so no story or News rule
    # reads them (Discover and the scout read mentions). "link" otherwise.
    kind: str = "link"


def source_kind(platform: Optional[str], handle_or_url: Optional[str]) -> str:
    """reddit, telegram, x, arxiv, hn, youtube, saved (the pages you save, from any site) or site."""
    platform = (platform or "").lower()
    if platform in ("reddit", "telegram", "youtube", "saved"):
        return platform
    handle = handle_or_url or ""
    for kind, pattern in _KIND_PATTERNS:
        if pattern.search(handle):
            return kind
    return "site"


def is_home(url: str) -> bool:
    """A site root or a one-segment path (a profile): it says who, not what."""
    _, _, rest = bare(url).partition("/")
    return "/" not in rest and "?" not in rest and "#" not in rest


# A reference page's path segment: a vocabulary of page kinds, not a list of sites.
REFERENCE = re.compile(r"/(docs?|documentation|products?|pricing|support|help|api|reference|release-notes"
                       r"|changelog|wiki|articles|collections|download|login|signup)(/|$)")


# A licence or a legal page: a licences section or a LICENSE file, and a page whose last segment names terms,
# privacy or the like. Wider shapes took news sites' legal sections (measured: plan/issues/0111).
LEGAL = re.compile(r"/licen[cs]es?(/|$)|/(licen[cs]e|copying)([.\-][^/]*)?$|/(terms|terms-of-service|terms-of-use|tos"
                   r"|privacy|privacy-policy|consumer-terms|commercial-terms|usage-polic(y|ies)|acceptable-use(-policy)?"
                   r"|cookie-policy|cookies|copyright|dmca|imprint|impressum|eula)/?$", re.I)


def is_reference(url: str) -> bool:
    """A docs, product, pricing, help, licence, terms ... page, or a home page: a page you look things up in."""
    if is_home(url):
        return True
    _, _, rest = bare(url).partition("/")
    path = "/" + rest.split("?", 1)[0].split("#", 1)[0]
    return bool(REFERENCE.search("/" + rest) or LEGAL.search(path))


def titled_link_text(text: Optional[str]) -> bool:
    """Link words that name a page: 3+ words starting with a capital or a digit, not an address and not cut
    mid-sentence (link words mid-sentence named pages badly; measured: plan/issues/0051)."""
    if not text or re.match(r"https?://", text) or len(text.split()) < 3:
        return False
    return (text[0].isupper() or text[0].isdigit()) and not text.rstrip().endswith((",", ";", ":"))


def section_of(url: str) -> str:
    """The section an address is in: its first path segment when a page sits under it, "" for a
    page at the site's root or under a date or a number (/2026/10/x). A language before it is skipped
    (LANGUAGE): openai.com/ru-RU/index/x is in /index."""
    _, _, rest = bare(url).partition("/")
    segments = [segment for segment in rest.split("?", 1)[0].split("#", 1)[0].split("/") if segment]
    if len(segments) >= 3 and LANGUAGE.match(segments[0]) and not NUMBERISH.match(segments[1]):
        segments = segments[1:]
    return segments[0] if len(segments) >= 2 and not NUMBERISH.match(segments[0]) else ""


def is_article(url: str) -> bool:
    _, _, rest = bare(url).partition("/")
    return bool(ARTICLE.search("/" + rest.lower()))


def quoted_tweet(content_html: Optional[str]) -> Optional[str]:
    """The tweet a tweet quotes, normalized: the address Nitter cites in the quote's <blockquote>."""
    match = QUOTED.search(content_html or "")
    url = normalize_url(html.unescape(match.group(1))) if match else None
    return url if is_tweet(url) else None


def quoted_words(content_html: Optional[str]) -> Dict[str, str]:
    """The pages a post quotes, normalized, each with its own words as quoted, plain text a line a line: a quoted
    tweet's text; a link preview's title, not one that only repeats the site's name, or for a post's preview (titled
    by its account, BY_ACCOUNT) its description."""
    found: Dict[str, str] = {}
    for text, url in QUOTE_TEXT.findall(content_html or ""):
        found.setdefault(normalize_url(html.unescape(url)) or "", text)
    for url, site, title, description in PREVIEW.findall(content_html or ""):
        url = normalize_url(html.unescape(url)) or ""
        words = description if BY_ACCOUNT.search(title) else title if title.strip().casefold() != site.strip().casefold() else ""
        if words.strip():
            found.setdefault(url, words)
    plain = {url: html.unescape(TAG.sub("", LINE_END.sub("\n", text))).strip() for url, text in found.items()}
    return {url: text for url, text in plain.items() if url and text}


def reddit_author(content_html: Optional[str]) -> Optional[str]:
    match = REDDIT_AUTHOR.search(content_html or "")
    return match.group(1).lower() if match else None


def _link_text(content_html: str, start: int) -> Optional[str]:
    match = LINK_TEXT.match(content_html, start)
    if not match:
        return None
    text = " ".join(html.unescape(TAG.sub(" ", match.group(1))).split())
    return text[:LINK_TEXT_MAX] or None


# A bare address in stored plain text (a post with no HTML body), as the reader links it.
BARE_URL = re.compile(r'https?://[^\s<>"\'`\]\[(){}]+', re.I)
BODY_HREFS_MAX = 500


def decoded_html(content_html: Optional[str]) -> Optional[str]:
    """A post's HTML as the reader renders it: escaped HTML (Reddit's feed: no raw `<a href`, `&lt;a`
    instead) decoded once, any other HTML as it is."""
    if content_html and not HREF.search(content_html) and "&lt;a" in content_html:
        return html.unescape(content_html)
    return content_html


def body_hrefs(content_html: Optional[str], content: Optional[str] = None) -> List[str]:
    """Every link target of a post's text as the reader gets it: the HTML's hrefs, entities decoded; with no HTML,
    the bare addresses of the plain text (without trailing punctuation). Each once, first seen first; any platform,
    the post's own site included."""
    content_html = decoded_html(content_html)   # escaped HTML (Reddit's): the reader decodes it too
    if content_html:
        found = (html.unescape(m.group(1)).strip() for m in HREF.finditer(content_html))
    else:
        found = (m.group(0).rstrip(".,;:!?'\"") for m in BARE_URL.finditer(content or ""))
    out: List[str] = []
    for href in found:
        if href and href not in out:
            out.append(href)
            if len(out) >= BODY_HREFS_MAX:
                break
    return out


# A full text's reference list: a heading so named, up to the next heading of its level or higher, or an element
# whose class or id says so, to its end. Its links are references, not ordinary links.
REFERENCE_HEADINGS = frozenset({
    "references", "reference", "reference list", "bibliography", "works cited", "cited works", "literature",
    "literature cited", "references cited", "notes and references", "references and notes", "sources and references",
    "список литературы", "литература", "библиография", "источники и литература",
})
HEADING = re.compile(r"(?is)<h([1-6])\b[^>]*>(.*?)</h\1\s*>")
HEADING_START = re.compile(r"(?is)<h([1-6])\b")
HEADING_NUMBER = re.compile(r"^(?:\d+(?:\.\d+)*\.?|[ivxlc]+\.)\s+", re.I)
REFERENCE_BLOCK = re.compile(
    r"""(?is)<(ol|ul|section|div|aside)\b[^>]*?\b(?:class|id)\s*=\s*["'][^"']*?"""
    r"""(?:references|bibliography|citations|ref-list|reflist|bibliographie)[^"']*["'][^>]*>""")


def _heading_words(inner: str) -> str:
    text = " ".join(html.unescape(TAG.sub(" ", inner)).split()).lower().rstrip(":. ")
    return HEADING_NUMBER.sub("", text)


def _block_end(content_html: str, tag: str, start: int) -> int:
    """Where the element opened just before `start` closes (its nesting counted); the text's end if never."""
    depth = 1
    for match in re.finditer(rf"(?is)<(/?){tag}\b[^>]*>", content_html[start:]):
        depth += -1 if match.group(1) else 1
        if depth == 0:
            return start + match.end()
    return len(content_html)


def reference_spans(content_html: Optional[str]) -> List[tuple]:
    """The (start, end) character spans of the text's references or bibliography sections."""
    if not content_html:
        return []
    spans = []
    for match in HEADING.finditer(content_html):
        if _heading_words(match.group(2)) not in REFERENCE_HEADINGS:
            continue
        level, end = int(match.group(1)), len(content_html)
        for later in HEADING_START.finditer(content_html, match.end()):
            if int(later.group(1)) <= level:
                end = later.start()
                break
        spans.append((match.end(), end))
    for match in REFERENCE_BLOCK.finditer(content_html):
        spans.append((match.end(), _block_end(content_html, match.group(1), match.end())))
    return spans


# A search engine's or a site's search page: a query, not a page; never kept.
SEARCH_PARAMS = frozenset({"q", "query", "term", "terms", "search", "as_q", "keyword", "keywords", "text"})
SEARCH_SEGMENTS = frozenset({"search", "results", "scholar", "find"})


def is_search_link(url: str) -> bool:
    """scholar.* (Google Scholar's lookups and profiles), or a search address: a search parameter on a search
    path (/search?q=, /search/results?query=) or on a site's root (/?term=)."""
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    host = (parsed.hostname or "").lower()
    if host.startswith("scholar."):
        return True
    params = {key.lower() for key, value in parse_qsl(parsed.query) if value}
    if not params & SEARCH_PARAMS:
        return False
    segments = [segment.lower() for segment in parsed.path.split("/") if segment]
    return not segments or bool(set(segments) & SEARCH_SEGMENTS)


# ---- @mentions: an account named in an X or Bluesky post's text is a link to that account -----------------
# An X handle: 1-15 letters, digits or _; a Bluesky handle: a domain (alice.bsky.social, example.com). Never one
# running on into more of a handle, an address or a second @ (an email's, a fediverse handle's).
X_HANDLE = re.compile(r"@([A-Za-z0-9_]{1,15})(?![A-Za-z0-9_@]|\.[A-Za-z0-9])")
BSKY_HANDLE = re.compile(r"@((?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z][A-Za-z0-9-]*[A-Za-z0-9])"
                         r"(?![A-Za-z0-9_@-]|\.[A-Za-z0-9])")
BSKY_HOSTS = frozenset({"bsky.app", "www.bsky.app"})
# What may stand right before a mention in its word: nothing, or an opening mark (X's ".@name" is a public mention).
MENTION_LEAD = re.compile(r"^[.(\[{\"'\u201c\u2018\u00ab]*$")
LEADING_MENTIONS = re.compile(r"^\s*(?:@[\w.-]+[\s,:]*)+")   # a reply's run of @handles at its start
_BLOCK = re.compile(r"<(?:br|/?p|/?div|/?blockquote|/?li|/?ul|/?ol|/?h[1-6])\b[^>]*>", re.I)


def mention_platform(kind: str, post_url: Optional[str]) -> Optional[str]:
    """"x" for an X post, "bluesky" for a Bluesky post (by its address: the kind reads it as a site), else None."""
    if kind == "x":
        return "x"
    return "bluesky" if host_of(post_url) in BSKY_HOSTS else None


def plain_text(content_html: Optional[str], content: Optional[str] = None) -> str:
    """A post's words as the reader reads them: its HTML without tags (a block ends a word), else its plain text."""
    if content_html:
        return html.unescape(TAG.sub("", _BLOCK.sub(" ", content_html)))
    return content or ""


def mentions(text: str, platform: str, author: Optional[str] = None) -> List[str]:
    """The accounts a post's text @mentions, as their addresses (x.com/<handle>, bsky.app/profile/<handle>), first seen
    first, each once, lower case. Not the reply's leading run of @handles (who it answers), not the post's own author,
    not an @ inside an address or an email (only an opening mark may stand before it in its word: `.@name` counts)."""
    pattern = X_HANDLE if platform == "x" else BSKY_HANDLE if platform == "bluesky" else None
    if pattern is None or "@" not in (text or ""):
        return []
    lead = LEADING_MENTIONS.match(text)
    start = lead.end() if lead else 0
    own = (author or "").lower().lstrip("@")
    out: List[str] = []
    for m in pattern.finditer(text, start):
        word_start = max(text.rfind(c, 0, m.start()) for c in " \t\n\r\u00a0") + 1
        if not MENTION_LEAD.match(text[word_start:m.start()]):
            continue
        handle = m.group(1).lower()
        if handle == own:
            continue
        if platform == "x":
            from insight_core.utils.discover_rules import NOT_ACCOUNT   # discover_rules reads this module
            if handle in NOT_ACCOUNT:
                continue
            url = "https://x.com/" + handle
        else:
            url = "https://bsky.app/profile/" + handle
        if url not in out:
            out.append(url)
    return out


def post_author(platform: str, post_url: Optional[str]) -> Optional[str]:
    """The handle a post's own address names (a tweet's /<user>/status/<id>, a Bluesky /profile/<handle>/post/<rkey>)."""
    if platform == "x":
        return tweet_author(normalize_url(post_url) if post_url else None)
    parts = bare(post_url or "").split("/")
    return parts[2] if len(parts) > 2 and parts[1] == "profile" else None


def extract_links(content_html: Optional[str], post_url: Optional[str], kind: str,
                  content: Optional[str] = None) -> List[PostLink]:
    """The outside links of one post, first seen first, each address once (its gift link kept), then the accounts an
    X or Bluesky post @mentions (`mentions`; from `content` when it has no HTML). Escaped HTML is decoded first, as
    the reader does."""
    content_html = decoded_html(content_html)
    mentioning = mention_platform(kind, post_url)
    if not content_html:
        return _with_mentions([], plain_text(None, content), mentioning, post_url)
    own = normalize_url(post_url) or ""
    # Its own publication (another publication on its site is cited), and where it was read from too: a tweet's
    # address is x.com, but your Nitter's profiles are its own.
    mine = {publication_of(host_of(own)), publication_of(host_of(post_url))}
    platform = PLATFORM_SITES.get(kind, frozenset())
    seen = set()
    out: List[PostLink] = []
    at: Dict[str, int] = {}   # a kept link's place in `out`
    spans = reference_spans(content_html)
    cited = lambda offset: any(start <= offset < end for start, end in spans)  # noqa: E731
    for match in HREF.finditer(content_html):
        href = html.unescape(match.group(1)).strip()
        try:
            absolute = urljoin(post_url or "", href)
            parsed = urlparse(absolute)
            if parsed.scheme not in ("http", "https") or not parsed.hostname:
                continue
        except ValueError:
            continue
        if is_search_link(absolute):
            continue
        url = normalize_url(absolute)
        if url in at and out[at[url]].kind == "reference" and not cited(match.start()):
            out[at[url]] = dataclasses.replace(out[at[url]], kind="link")   # linked in the text too: a link
        if url in at and out[at[url]].shared is None and has_query_mark(absolute):
            # A later link to the page by a gift link: the one kept for clicking.
            out[at[url]] = dataclasses.replace(out[at[url]], shared=absolute)
        if not url or url in seen or url == own:
            continue
        seen.add(url)
        site = site_of(host_of(url))
        if ((site in platform or publication_of(host_of(url)) in mine) and not is_tweet(url)) or MEDIA.search(urlparse(url).path):
            continue
        at[url] = len(out)
        out.append(PostLink(url, site, len(out), _link_text(content_html, match.end()),
                            absolute if has_query_mark(absolute) else None,
                            "reference" if cited(match.start()) else "link"))
    return _with_mentions(out, plain_text(content_html), mentioning, post_url)


def _with_mentions(out: List[PostLink], text: str, platform: Optional[str], post_url: Optional[str]) -> List[PostLink]:
    """The links, then each account the text mentions that no link already points to (kind "mention")."""
    if platform is None:
        return out
    seen = {link.url for link in out}
    for address in mentions(text, platform, post_author(platform, post_url)):
        url = normalize_url(address) or address
        if url in seen:
            continue
        seen.add(url)
        out.append(PostLink(url, site_of(host_of(url)), len(out), "@" + url.rsplit("/", 1)[1], None, "mention"))
    return out


# ---- a post's links as the reader opens them (0307) -----------------------------------------------------------
#
# The stored HTML keeps the links as the feed wrote them; the post page gets them public and absolute
# (`public_html`, at output, never stored): a link into your Nitter or the Telegram bridge (LAN hosts the reader's
# browser may not reach) is its x.com or t.me address; a relative link or picture is resolved against the post's own
# public address, not INSIGHT's host; a scheme-less address ("t.me/…", "habr.com/…", "Sand.ai") is https.

LINK_ATTR = re.compile(r'(<a\b[^>]*?\bhref\s*=\s*)(["\'])(.*?)\2', re.I | re.S)
IMG_ATTR = re.compile(r'(<img\b[^>]*?\bsrc\s*=\s*)(["\'])(.*?)\2', re.I | re.S)
# hrefs left as they are: an anchor in the page, mail, phone, inline data, a script
KEPT_HREF = re.compile(r'^(#|mailto:|tel:|data:|javascript:|sms:|magnet:)', re.I)
HAS_SCHEME = re.compile(r'^[a-z][a-z0-9+.-]*:', re.I)
# a scheme-less address: a host of 2+ labels whose last is a word (a top-level domain), then a path, query or end
HOST_LIKE = re.compile(r'^(?:www\.)?(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+([a-z]{2,24})(?::\d{1,5})?(?=[/?#]|$)', re.I)
# a relative file name is no host: "index.html", "notes.md", "logo.png"
FILE_ENDINGS = frozenset({"html", "htm", "php", "asp", "aspx", "jsp", "cgi", "md", "txt", "xml", "json", "css", "js",
                          "png", "jpg", "jpeg", "gif", "webp", "svg", "pdf", "mp4", "webm", "mp3", "zip", "gz", "tar",
                          "rss", "atom", "ipynb", "py", "csv", "doc", "docx", "ppt", "pptx", "xls", "xlsx"})
TELEGRAM_CHANNEL = re.compile(r'^[A-Za-z][A-Za-z0-9_]{3,}$')


def _bridge_hosts() -> tuple:
    """(your Nitter hosts, the Telegram bridge hosts): the ingestion's own lists, IP addresses left out."""
    global _BRIDGES
    if _BRIDGES is None:
        from insight_core.ingestion.kinds.nitter_rss import NITTER_HOSTS
        from insight_core.ingestion.kinds.telegram_rss import TELEGRAM_RSS_HOSTS
        named = lambda hosts: frozenset(h for h in hosts if h and not re.match(r'^[\d.:]+$', h))
        _BRIDGES = (named(NITTER_HOSTS), named(TELEGRAM_RSS_HOSTS))
    return _BRIDGES


_BRIDGES: Optional[tuple] = None


def public_address(url: Optional[str]) -> Optional[str]:
    """An absolute address as anyone opens it: your Nitter's is its x.com address (a `/pic/…` picture its
    pbs.twimg.com one, the `#m` anchor dropped), the Telegram bridge's its t.me address (`/media/<channel>/<id>/…`,
    `/rss/<channel>`, `/<channel>/<id>`, `/<channel>`); any other as it is."""
    if not url:
        return url
    try:
        parts = urlparse(url)
    except ValueError:
        return url
    host = (parts.hostname or "").lower()
    if parts.scheme not in ("http", "https") or not host:
        return url
    nitters, bridges = _bridge_hosts()
    query = f"?{parts.query}" if parts.query else ""
    if host in nitters:
        if parts.path.startswith("/pic/"):
            rest = unquote(parts.path[len("/pic/"):])
            rest = rest[len("orig/"):] if rest.startswith("orig/") else rest
            return f"https://pbs.twimg.com/{rest.lstrip('/')}{query}"
        anchor = f"#{parts.fragment}" if parts.fragment and parts.fragment != "m" else ""
        return f"https://x.com{parts.path or '/'}{query}{anchor}"
    if host in bridges:
        seg = [s for s in parts.path.split("/") if s]
        if len(seg) >= 3 and seg[0] == "media" and TELEGRAM_CHANNEL.match(seg[1]) and seg[2].isdigit():
            return f"https://t.me/{seg[1]}/{seg[2]}"
        if len(seg) == 2 and seg[0] == "rss" and TELEGRAM_CHANNEL.match(seg[1]):
            return f"https://t.me/{seg[1]}"
        if 1 <= len(seg) <= 2 and TELEGRAM_CHANNEL.match(seg[0]) and seg[0] not in ("rss", "media") \
                and (len(seg) == 1 or seg[1].isdigit()):
            return "https://t.me/" + "/".join(seg)
    return url


def public_href(href: str, base: Optional[str], *, picture: bool = False) -> str:
    """One href (or a picture's src) as the reader opens it, `base` the post's own public address: see
    `public_address`; a relative one resolved against `base`; `//host/…` and a scheme-less address https. A picture
    on a bridge stays (the reader reads pictures through /api/media), and a picture's src is never read as a host."""
    raw = href
    href = href.strip()
    if not href or KEPT_HREF.match(href):
        return raw
    if href.startswith("//"):
        href = "https:" + href
    elif not HAS_SCHEME.match(href):
        host = None if picture or href.startswith((".", "/", "?")) else HOST_LIKE.match(href)
        if host and host.group(1).lower() not in FILE_ENDINGS:
            href = "https://" + href
        elif base:
            try:
                href = urljoin(base, href)
            except ValueError:
                return raw
        else:
            return raw
    if picture:
        return href
    return public_address(href) or href


def public_html(content_html: Optional[str], post_url: Optional[str]) -> Optional[str]:
    """A post's HTML for the reader (0307): every link public and absolute (`public_href`), every picture's src
    absolute, against the post's own public address. Escaped HTML (Reddit's) is left as it is."""
    if not content_html or ("<a" not in content_html.lower() and "<img" not in content_html.lower()):
        return content_html
    base = public_address(post_url) if post_url else None   # a picture resolves against the post's own address:
                                                              # the reader reads it through /api/media
    def swap(picture: bool) -> Any:
        def one(m: "re.Match[str]") -> str:
            old = html.unescape(m.group(3))
            new = public_href(old, post_url if picture else base, picture=picture)
            if new == old:
                return m.group(0)
            return f"{m.group(1)}{m.group(2)}{html.escape(new, quote=True)}{m.group(2)}"
        return one
    return IMG_ATTR.sub(swap(True), LINK_ATTR.sub(swap(False), content_html))
