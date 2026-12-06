"""reddit_subreddit: a subreddit given as a bare r/<sub> handle or any /r/<sub> address (its old .rss feed too).

Two transports, one kind:

- the owner's browser session (0293), whenever the browser service is configured (ingestion/browser.py): a round
  first checks the session (logged out: the round stops, and the site until the owner logs in again; paused: nothing
  is asked), then reads the subreddit's "new" page as a reader scrolls it, stopping at the first post already stored
  (a new subreddit's first round scrolls FIRST_ROUND_SCROLLS: a few days). Each record is a post as every kind's:
  title, address = its permalink, author (Reddit's own "submitted by" footer, as its feed wrote it), published time,
  body HTML made safe (parsing.safe_fragment), media; metadata.reddit {points, comments, flair, type, domain, ...}
  and one sighting in metadata.sightings, which a later save adds to (repo_posts), never a second post. The session's
  state is kept in browser_sessions (db/repo_browser_sessions.py).
- else Reddit's OAuth API with the owner's registered "script" app (client_credentials) and a User-Agent naming the
  owner's account (0242): live reads /r/<sub>/new, archive pages /r/<sub>/top?t=all by `after`. Credentials come
  from Connections (provider "reddit"); without them, or refused, the kind is unavailable, never backoff. The token is
  kept per process and renewed TOKEN_MARGIN_S before expiry or once on a 401.

Spacing is a host floor (gates.HOST_FLOORS); the browser service keeps the reader's pace on top of it.
"""
from __future__ import annotations

import asyncio
import base64
import html as html_lib
import json
import re
import time
import urllib.parse
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from insight_core.ingestion import browser as browser_mod
from insight_core.ingestion.credentials import CONNECTIONS_HINT, CredentialProvider
from insight_core.ingestion.http import HttpError, KindHttp
from insight_core.ingestion.kinds import parsing
from insight_core.utils.post_fields import SIGHTINGS_KEY
from insight_core.ingestion.kinds.base import (
    ArchivePage,
    BaseKind,
    Inspection,
    KindUnavailable,
    PolitenessProfile,
    RateLimit,
    Source,
    resume_counts,
)

PROVIDER = "reddit"
OAUTH_BASE = "https://oauth.reddit.com"
TOKEN_URL = "https://www.reddit.com/api/v1/access_token"
REDDIT_HOSTS = frozenset({"www.reddit.com", "reddit.com", "old.reddit.com", "new.reddit.com"})
LISTING_LIMIT = 100          # Reddit's listing page cap
TOKEN_MARGIN_S = 60          # a token is asked again this long before it expires

NO_CREDENTIALS = f"Reddit closed its feeds: add Reddit credentials in {CONNECTIONS_HINT}"
REFUSED_CREDENTIALS = (f"Reddit refused the app's credentials: check the client id and secret in "
                       f"{CONNECTIONS_HINT}")

# A subreddit's round follows its own post rate (the schedule's tiers over mean_gap_seconds), bounded 1-12 h: never more
# often than the ingestion tick, never so rarely that a busy subreddit's "new" page scrolls past unread (0293).
REDDIT_PROFILE = PolitenessProfile(concurrency_pool="host-lock", page_delay_s=2, requires="reddit_creds",
                                   cadence_floor=timedelta(hours=1), cadence_ceiling=timedelta(hours=12))

# The browser session (0293)
SESSION_SITE = "reddit"
PAGE_ORIGIN = "https://www.reddit.com"
FIRST_ROUND_SCROLLS = 8      # a never-read subreddit: 8 scrolls = 77 posts = 3.5 days of r/selfhosted (lab)
ROUND_SCROLLS = 8            # a round scrolls only while every post is new, at most this far
KNOWN_IDS = 100              # the stored posts a round may stop at
LOGGED_OUT_RECHECK = timedelta(hours=6)   # a logged-out site is asked again at most this often (or after a login)
LOG_IN_AGAIN = f"Reddit's session is logged out: log in again in {CONNECTIONS_HINT}"
READER_RESTING = "Reddit's reader is resting (its pace allows so many actions in 10 minutes): next read from"
READER_HOUR = "Reddit's reading is spread across the day and this hour's share is read: next read from"
RESTS = {"window": READER_RESTING, "hour": READER_HOUR}   # the pace's own rests (0303): a skip, nothing limited us
LOGIN_OPEN = "Reddit's login window is open: read after the login"
SELF_TYPES = frozenset({"text", "multi_media"})
# The home feed (option C, slice 5): one source per account, settings.reddit_feed = "home", read 1-2 times a day
FEED_SETTING = "reddit_feed"
HOME_FEED = f"{PAGE_ORIGIN}/"
FEED_NAME = "Your Reddit feed"
FEED_SCROLLS = 2             # owner 2026-11-30: ~75 posts a read (77 measured), twice a day
FEED_INTERVAL_HOURS = 12
SUBSCRIPTIONS_EVERY = timedelta(hours=20)


def is_feed(source: Mapping[str, Any]) -> bool:
    """The account's home feed source (not a subreddit)."""
    return (source.get("settings") or {}).get(FEED_SETTING) == "home"

_POST_URL_PREFIXES = ("https://reddit.com", "https://www.reddit.com", "http://reddit.com", "http://www.reddit.com")


_SUBREDDIT = re.compile(
    r"^(?:(?:https?://)?(?:(?:www|old|new|np|m|sh)\.)?reddit\.com)?/?r/([A-Za-z0-9_]{2,21})"
    r"(?:\.rss|/(?:\.rss|(?:new|hot|top|rising)/?(?:\.rss)?)?)?(?:[?#].*)?$", re.IGNORECASE)


def subreddit_of(address: str) -> Optional[str]:
    """The subreddit an address names, in any form a person pastes (r/x, /r/x/, reddit.com/r/x, its new/top pages,
    its .rss feed), else None: a post, a user, the home page or another site is no subreddit. Every add path and the
    v10.62 repair use it, so one subreddit is one source whatever its address looked like."""
    m = _SUBREDDIT.match((address or "").strip())
    return m.group(1) if m else None


def subreddit_name(source_handle: str) -> str:
    if "reddit.com" in source_handle:
        segments = parsing.path_segments(source_handle)
        if len(segments) >= 2 and segments[0] == "r":
            return segments[1]
    return source_handle.replace("r/", "").strip("/")


def reddit_credentials(credentials: Optional[CredentialProvider]) -> Tuple[Optional[str], Optional[str],
                                                                           Optional[str], Optional[str]]:
    """(client_id, client_secret, username, reason): reason None when all three are set, else NO_CREDENTIALS."""
    if credentials is None:
        from insight_core.ingestion.credentials import default_credentials

        credentials = default_credentials()
    client_id, secret, username = (credentials.get(PROVIDER, key) for key in ("client_id", "client_secret", "username"))
    return client_id, secret, username, (None if client_id and secret and username else NO_CREDENTIALS)


def user_agent(username: str) -> str:
    """Reddit's asked form: <platform>:<app id>:<version> (by /u/<username>)."""
    return f"server:insight-reader:1.0 (by /u/{username.removeprefix('/u/').removeprefix('u/')})"


def listing_posts(subreddit: str, body: Any) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    """A listing answer's posts (its t3 children) and its `after`, the live read's and the archive's."""
    data = (body or {}).get("data", {}) if isinstance(body, dict) else {}
    posts: List[Dict[str, Any]] = []
    for child in data.get("children", []):
        if child.get("kind") != "t3":
            continue
        post_data = child.get("data", {})
        permalink = post_data.get("permalink", "")
        media_urls = []
        if post_data.get("url") and not str(post_data["url"]).startswith(_POST_URL_PREFIXES):
            media_urls.append(post_data["url"])
        posts.append({
            "platform": "reddit",
            "source": f"r/{subreddit}",
            "url": f"https://reddit.com{permalink}" if permalink else post_data.get("url"),
            "external_id": post_data.get("id"),
            "title": post_data.get("title", ""),
            "content": post_data.get("selftext", "") or post_data.get("title", ""),
            "content_html": post_data.get("selftext_html"),
            "date": datetime.fromtimestamp(post_data.get("created_utc", 0), tz=timezone.utc),
            "media_urls": media_urls,
            "categories": [subreddit] + ([post_data["link_flair_text"]] if post_data.get("link_flair_text") else []),
            "metadata": {},
        })
    return posts, data.get("after")


def _count(value: Any) -> Optional[int]:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _created(value: Any) -> Optional[datetime]:
    """A record's created-timestamp ("2026-11-29T16:16:52.052000+0000")."""
    text = str(value or "").strip()
    if not text:
        return None
    if len(text) > 5 and text[-5] in "+-" and text[-3] != ":":
        text = f"{text[:-2]}:{text[-2:]}"
    try:
        found = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return found if found.tzinfo else found.replace(tzinfo=timezone.utc)


def _footer(author: Optional[str], target: str, thread: str) -> str:
    """Reddit's own item footer, as its feed wrote it: whose post (post_parts reads the author from it) and the page
    it shares (link_post_target); the reader never shows it (post_fields.body_without_feed_lines)."""
    who = html_lib.escape(author or "[deleted]", quote=True)
    return (f' submitted by <a href="https://www.reddit.com/user/{who}"> /u/{who} </a> <br/>'
            f' <span><a href="{html_lib.escape(target, quote=True)}">[link]</a></span>'
            f' <span><a href="{html_lib.escape(thread, quote=True)}">[comments]</a></span>')


def record_post(record: Mapping[str, Any], *, seen_at: datetime, seen_on: str) -> Optional[Dict[str, Any]]:
    """A listing record (the browser service's reddit_listing.js) as a post, with its sighting; None for an ad or a
    record with no permalink."""
    permalink = str(record.get("permalink") or "")
    if record.get("promoted") or not permalink.startswith("/r/"):
        return None
    subreddit = str(record.get("subreddit") or "").removeprefix("r/")
    thread = f"{PAGE_ORIGIN}{permalink}"
    kind = str(record.get("type") or "")
    link = str(record.get("link") or "")
    target = thread if kind in SELF_TYPES or not link.startswith(("http://", "https://")) else link
    author = record.get("author") or None
    body = parsing.safe_fragment(record.get("body_html"), base_url=PAGE_ORIGIN)
    points, comments = _count(record.get("score")), _count(record.get("comments"))
    flair = record.get("flair") or None
    media = [m for m in record.get("media") or [] if isinstance(m, str) and m.startswith("https://")
             and ".m3u8" not in m.split("?", 1)[0]]
    return {
        "platform": "reddit",
        "source": f"r/{subreddit}",
        "url": f"https://reddit.com{permalink}",          # the address the feed and the API stored: one post
        "external_id": str(record.get("id") or "").removeprefix("t3_") or None,
        "title": record.get("title") or "",
        "content": record.get("body_text") or record.get("title") or "",
        "content_html": f"{body}{_footer(author, target, thread)}",
        "date": _created(record.get("created")),
        "media_urls": media,
        "categories": [subreddit] + ([flair] if flair else []),
        "metadata": {
            "reddit": {"points": points, "comments": comments, "flair": flair, "type": kind or None,
                       "domain": record.get("domain") or None, "link": link or None, "author": author,
                       "subreddit": subreddit, "nsfw": bool(record.get("nsfw"))},
            SIGHTINGS_KEY: [{"points": points, "comments": comments, "seen_at": seen_at.isoformat(),
                             "seen_on": seen_on}],
        },
    }


class RedditKind(BaseKind):
    name = "reddit_subreddit"
    available_basis = "listing_cap"
    profile = REDDIT_PROFILE

    def __init__(self, http: KindHttp, *, credentials: Optional[CredentialProvider] = None,
                 clock: Callable[[], float] = time.monotonic, browser: Any = browser_mod.CONFIGURED,
                 sessions: Any = None, known_ids: Optional[Callable[[str, int], Sequence[str]]] = None,
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
                 followed_subreddits: Optional[Callable[[], set]] = None,
                 stored_urls: Optional[Callable[[Sequence[str]], set]] = None) -> None:
        self.http = http
        self.credentials = credentials
        self.clock = clock
        self._token: Optional[Tuple[str, float, str]] = None   # (token, expires at on clock, the client id it is for)
        self.browser = browser          # the browser service's client (default: the configured one, else none)
        self.sessions = sessions        # BrowserSessionsRepository: the session's kept state
        self.known_ids = known_ids      # (source id, limit) -> the source's newest stored posts' ids
        self.now = now
        self.followed_subreddits = followed_subreddits   # () -> the followed subreddits' names, lower case
        self.stored_urls = stored_urls                   # (urls) -> those stored

    def _provider(self) -> CredentialProvider:
        if self.credentials is None:
            from insight_core.ingestion.credentials import default_credentials

            self.credentials = default_credentials()
        return self.credentials

    @property
    def archive_refused(self) -> Optional[str]:   # type: ignore[override]
        """Without credentials nothing is read, an archive neither (the same reason)."""
        return reddit_credentials(self._provider())[3]

    def matches(self, source: Source) -> bool:
        if source.get("platform") == "reddit":
            return True
        parsed = urllib.parse.urlparse(str(source.get("handle_or_url") or ""))
        segments = [segment for segment in parsed.path.split("/") if segment]
        # any /r/<sub> address, its old .rss feed too; not one thread's page
        return ((parsed.hostname or "").lower() in REDDIT_HOSTS and len(segments) >= 2 and segments[0] == "r"
                and "comments" not in segments)

    def checkpoint_resumable(self, checkpoint: Any) -> bool:
        return isinstance(checkpoint, dict) and checkpoint.get("mode") == "reddit_after" and checkpoint.get(
            "after"
        ) is not None

    # ------------------------------------------------------------------ the OAuth client

    async def _bearer(self, *, fresh: bool = False) -> Tuple[str, str]:
        """(the access token, the User-Agent). Raises KindUnavailable without credentials or when Reddit refuses them."""
        client_id, secret, username, reason = reddit_credentials(self._provider())
        if reason:
            raise KindUnavailable(reason)
        agent = user_agent(str(username))
        held = self._token
        if not fresh and held and held[2] == client_id and self.clock() < held[1] - TOKEN_MARGIN_S:
            return held[0], agent
        basic = base64.b64encode(f"{client_id}:{secret}".encode("utf-8")).decode("ascii")
        try:
            answer = await self.http.post_form(TOKEN_URL, {"grant_type": "client_credentials"}, user_agent=agent,
                                               extra_headers={"Authorization": f"Basic {basic}"})
        except HttpError as exc:
            if exc.status in (400, 401, 403):
                raise KindUnavailable(REFUSED_CREDENTIALS) from None
            raise
        token = answer.get("access_token") if isinstance(answer, dict) else None
        if not token:
            raise KindUnavailable(REFUSED_CREDENTIALS)
        self._token = (str(token), self.clock() + float(answer.get("expires_in") or 3600), str(client_id))
        return self._token[0], agent

    async def _get(self, path: str, params: Dict[str, str]) -> Any:
        """One OAuth read: GET oauth.reddit.com<path>?<params>&raw_json=1, a 401 asks a new token once."""
        url = f"{OAUTH_BASE}{path}?{urllib.parse.urlencode({**params, 'raw_json': '1'})}"
        token, agent = await self._bearer()
        try:
            body, _ = await self.http.get_text(url, user_agent=agent, headers={"Authorization": f"bearer {token}"})
        except HttpError as exc:
            if exc.status != 401:
                raise
            token, agent = await self._bearer(fresh=True)
            body, _ = await self.http.get_text(url, user_agent=agent, headers={"Authorization": f"bearer {token}"})
        return json.loads(body)

    # ------------------------------------------------------------------ reads

    async def fetch_latest(self, source: Source, limit: int) -> List[Dict[str, Any]]:
        browser = browser_mod.resolve(self.browser)
        if browser is not None:
            return await self._session_round(browser, source)
        subreddit = subreddit_name(str(source["handle_or_url"]))
        posts, _ = listing_posts(subreddit, await self._get(f"/r/{subreddit}/new",
                                                            {"limit": str(max(1, min(limit, LISTING_LIMIT)))}))
        return posts[:limit]

    # ------------------------------------------------------------------ the browser session (0293)

    async def _record(self, **fields: Any) -> None:
        if self.sessions is not None:
            await asyncio.to_thread(self.sessions.record, SESSION_SITE, **fields)

    async def _stopped(self, answer: Mapping[str, Any], browser: Any, what: str) -> None:
        """A round's answer that is no reading: a pause kept and the limiting error raised; logged out kept and
        the round stopped (unavailable, never backoff)."""
        state = answer.get("state")
        now = self.now()
        if state == "busy":   # the owner is logging in: this round waits, nothing failed
            raise KindUnavailable(LOGIN_OPEN)
        if state in ("limited", "challenged"):
            until = datetime.fromtimestamp(float(answer.get("until") or now.timestamp()), timezone.utc)
            reason = str(answer.get("reason") or state)
            if reason in RESTS:   # the 10 minutes or the hour's share are full: the round waits, nothing limited us
                raise KindUnavailable(f"{RESTS[reason]} {until.strftime('%H:%M')} UTC")
            await self._record(paused_until=until, pause_reason=reason, last_error=f"{what}: {reason}")
            raise browser_mod.BrowserLimited(f"Reddit paused until {until.isoformat()} ({reason})",
                                             until=until.timestamp(), reason=reason, now=now.timestamp())
        if state == "logged_out" or answer.get("logged_in") is False:
            await self._record(logged_in=False, checked_at=now, last_error=f"{what}: logged out")
            raise KindUnavailable(LOG_IN_AGAIN)
        if state != "ok":
            await self._record(last_error=f"{what}: {state} {answer.get('error') or ''}".strip())
            raise HttpError(f"Reddit's browser session: {state} ({answer.get('error') or what})")

    async def _session_round(self, browser: Any, source: Source) -> List[Dict[str, Any]]:
        now = self.now()
        kept = await asyncio.to_thread(self.sessions.get, SESSION_SITE) if self.sessions is not None else None
        if kept is not None and kept.paused_until is not None and kept.paused_until > now:
            raise KindUnavailable(f"Reddit is paused until {kept.paused_until.isoformat()} ({kept.pause_reason})")
        if (kept is not None and not kept.logged_in and kept.checked_at is not None
                and now - kept.checked_at < LOGGED_OUT_RECHECK):
            raise KindUnavailable(LOG_IN_AGAIN)
        status = await browser.session_status(SESSION_SITE)
        await self._stopped(status, browser, "session")
        await self._record(logged_in=True, account=status.get("as"), checked_at=now,
                           cookie_days_left=status.get("cookie_days_left"), last_error=None, paused_until=None,
                           pause_reason=None)
        if is_feed(source):
            return await self._feed_round(browser, source, now)
        subreddit = subreddit_name(str(source["handle_or_url"]))
        known: Sequence[str] = []
        if self.known_ids is not None and source.get("id"):
            known = await asyncio.to_thread(self.known_ids, str(source["id"]), KNOWN_IDS)
        page = f"{PAGE_ORIGIN}/r/{subreddit}/new/"
        answer = await browser.listing(SESSION_SITE, page, [f"t3_{k}" for k in known],
                                       ROUND_SCROLLS if known else FIRST_ROUND_SCROLLS)
        await self._stopped(answer, browser, "listing")
        seen_on = f"r/{subreddit}/new"
        posts = [post for record in answer.get("records") or []
                 if (post := record_post(record, seen_at=now, seen_on=seen_on)) is not None]
        return posts

    async def _feed_round(self, browser: Any, source: Source, now: datetime) -> List[Dict[str, Any]]:
        """The account's home feed (slice 5): ranked, so no stop at a known post; FEED_SCROLLS read. A post of a
        followed subreddit only adds its sighting to that subreddit's stored post (one address, one row; one not stored
        yet is left to its subreddit's round); any other is the feed source's post. Once SUBSCRIPTIONS_EVERY the
        account's subscriptions are read too (Discover's suggestions)."""
        if self.sessions is not None and hasattr(self.sessions, "subscriptions"):
            kept = await asyncio.to_thread(self.sessions.subscriptions, SESSION_SITE)
            if kept is None or now - kept[1] >= SUBSCRIPTIONS_EVERY:
                subs = await browser.subscriptions(SESSION_SITE)
                if subs.get("state") == "ok":
                    await asyncio.to_thread(self.sessions.keep_subscriptions, SESSION_SITE, subs.get("names") or [], now)
                elif subs.get("state") in ("limited", "logged_out", "busy"):
                    await self._stopped(subs, browser, "subscriptions")
        answer = await browser.listing(SESSION_SITE, HOME_FEED, [], FEED_SCROLLS)
        await self._stopped(answer, browser, "home feed")
        followed = (await asyncio.to_thread(self.followed_subreddits)) if self.followed_subreddits else set()
        posts = []
        for rank, record in enumerate(answer.get("records") or [], start=1):
            post = record_post(record, seen_at=now, seen_on="home")
            if post is None:
                continue
            post["metadata"][SIGHTINGS_KEY][0]["rank"] = rank
            post["metadata"]["reddit"]["feed_rank"] = rank
            posts.append(post)
        mine = [p for p in posts if p["metadata"]["reddit"]["subreddit"].lower() in followed]
        stored = (await asyncio.to_thread(self.stored_urls, [p["url"] for p in mine])) if mine and self.stored_urls else set()
        return [p for p in posts if p not in mine or p["url"] in stored]

    async def inspect(self, source: Source) -> Inspection:
        # The listing endpoints stop at ~250 items regardless of the subreddit's real size.
        return Inspection(available_posts=250, page_size=LISTING_LIMIT, first_post_date=None)

    async def archive_pages(self, source: Source, target: int, checkpoint: Optional[dict], rate: RateLimit):
        subreddit = subreddit_name(str(source["handle_or_url"]))
        collected, pages_fetched = resume_counts(checkpoint)
        current_after: Optional[str] = (checkpoint or {}).get("after")

        while collected < target:
            page_limit = min(LISTING_LIMIT, target - collected)
            page_posts, next_after = await self._fetch_listing(subreddit, after=current_after, limit=page_limit)
            if not page_posts:
                break

            pages_fetched += 1
            collected += len(page_posts)
            yield ArchivePage(page_posts, {
                "mode": "reddit_after",
                "after": next_after,
                "last_after": current_after,
                "pages_fetched": pages_fetched,
                "collected_posts": collected,
            })

            if not next_after:
                break
            current_after = next_after

    async def _fetch_listing(
        self,
        subreddit: str,
        after: Optional[str] = None,
        limit: int = LISTING_LIMIT,
        sort_method: str = "top",
        time_filter: Optional[str] = "all",
    ) -> Tuple[List[Dict[str, Any]], Optional[str]]:
        params = {"limit": str(limit)}
        if sort_method == "top" and time_filter:
            params["t"] = time_filter
        if after:
            params["after"] = after
        return listing_posts(subreddit, await self._get(f"/r/{subreddit}/{sort_method}", params))
