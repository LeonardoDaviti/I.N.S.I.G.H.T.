"""
YouTube channel/video utilities: new videos from the channel's public feed, their details (transcript, chapters,
language) and the archive through yt-dlp (0300).
"""
from __future__ import annotations

import html
import json
import math
import os
import re
import signal
import subprocess
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from collections import Counter
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

from insight_core.db import database as db
from insight_core.ingestion.kinds.base import FetchedPosts, skip_reasons
from insight_core.ingestion.kinds.youtube import CHANNEL_ID_KEY, DETAILS_REFUSED_KEY, YOUTUBE_HOSTS

from insight_core.logs.core.logger_config import get_component_logger

# Why a video's details failed: the first of these found in yt-dlp's error, else "yt-dlp failed".
BOT_CHECK = "the bot check"
LIMITED = "limited"
SKIP_REASONS = (
    ("confirm your age", "age restricted"),   # "Sign in to confirm your age": not the bot check
    ("confirm you", BOT_CHECK),               # "Sign in to confirm you're not a bot"
    ("try again later", LIMITED),             # "This content isn't available, try again later"
    ("timed out", "timed out"),
    ("private video", "private"),
    ("members", "members only"),
    ("live event", "not live yet"),
    ("premiere", "not live yet"),
    ("unavailable", "unavailable"),
)
# YouTube refusing this server, not one video: no more details are asked in the fetch, and the source says so (0300).
BLOCKED = frozenset({BOT_CHECK, LIMITED})
# A video no reader can watch (yet): left out, as before the feed (0300). Any other details failure keeps the video.
UNWATCHABLE = frozenset({"private", "members only", "not live yet", "unavailable"})
# metadata key of a video stored from its channel's feed without its details: why (a skip reason). Its details are
# asked again while the feed still lists it.
DETAILS_MISSING_KEY = "details_missing"
FEED_URL = "https://www.youtube.com/feeds/videos.xml"
CHANNEL_ID_RE = re.compile(r"UC[A-Za-z0-9_-]{22}")
# Where a channel's page states its own id: its canonical address, its identifier meta, its page data.
CHANNEL_PAGE_ID_RES = (
    re.compile(r'<link rel="canonical" href="https://www\.youtube\.com/channel/(UC[A-Za-z0-9_-]{22})"'),
    re.compile(r'<meta itemprop="identifier" content="(UC[A-Za-z0-9_-]{22})"'),
    re.compile(r'"externalId":"(UC[A-Za-z0-9_-]{22})"'),
)
CHANNEL_PAGE_MAX_BYTES = 4_000_000   # a channel page is ~3 MB; its canonical address comes after ~1 MB
FEED_MAX_BYTES = 2_000_000
_ATOM = "{http://www.w3.org/2005/Atom}"
_YT = "{http://www.youtube.com/xml/schemas/2015}"
_MEDIA = "{http://search.yahoo.com/mrss/}"
ORIGINAL_SUFFIX = "-orig"   # yt-dlp's name for the untranslated automatic captions ("ru-orig")
TAG_RE = re.compile(r"<[^>]+>")
# WebVTT's marks, whatever the track's header says: a cue timing, an inline time or class tag, its header lines.
VTT_RE = re.compile(r"-->|<\d{2}:\d{2}:\d{2}\.\d{3}>|</c>|^(?:WEBVTT|Kind:\s|Language:\s)", re.MULTILINE)


def skip_reason(error: BaseException) -> str:
    """A skipped video's reason, short and countable: "the bot check", "timed out", ..."""
    text = str(error).lower()
    return next((reason for needle, reason in SKIP_REASONS if needle in text), "yt-dlp failed")


def video_url(video_id: str) -> str:
    """A video's stored address, whatever form it was listed in (a short's /shorts/ too): yt-dlp's webpage_url."""
    return f"https://www.youtube.com/watch?v={video_id}"


def _text(node: Optional[ET.Element], path: str) -> str:
    found = node.find(path) if node is not None else None
    return (found.text or "").strip() if found is not None else ""


def _feed_time(value: str) -> Optional[datetime]:
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def parse_feed(payload: str) -> List[Dict[str, Any]]:
    """A channel's or playlist's public feed (Atom, newest first) as its videos: video_id, title, published (exact,
    aware), description, thumbnail, channel_id, channel_title, views. An entry without a video id is left out;
    ValueError for a payload that is no feed."""
    try:
        root = ET.fromstring(payload)
    except ET.ParseError as exc:
        raise ValueError(f"the channel feed is not XML: {exc}") from exc
    if root.tag != f"{_ATOM}feed":
        raise ValueError("the channel feed is not an Atom feed")
    videos = []
    for entry in root.findall(f"{_ATOM}entry"):
        video_id = _text(entry, f"{_YT}videoId")
        if not video_id:
            continue
        group = entry.find(f"{_MEDIA}group")
        thumbnail = group.find(f"{_MEDIA}thumbnail") if group is not None else None
        statistics = group.find(f"{_MEDIA}community/{_MEDIA}statistics") if group is not None else None
        views = statistics.get("views") if statistics is not None else None
        videos.append({
            "video_id": video_id,
            "title": _text(entry, f"{_ATOM}title") or _text(group, f"{_MEDIA}title"),
            "published": _feed_time(_text(entry, f"{_ATOM}published")),
            "description": _text(group, f"{_MEDIA}description"),
            "thumbnail": thumbnail.get("url") if thumbnail is not None else None,
            "channel_id": _text(entry, f"{_YT}channelId") or None,
            "channel_title": _text(entry, f"{_ATOM}author/{_ATOM}name") or None,
            "views": int(views) if views and views.isdigit() else None,
        })
    return videos


def feed_post(video: Dict[str, Any], source_handle: str, missing: str) -> Dict[str, Any]:
    """A feed's video as a post without its details (transcript, chapters, language), keyed as a post built from
    yt-dlp's details is (url, external_id); `missing` says why its details are not there."""
    url = video_url(video["video_id"])
    description = video.get("description") or ""
    content = description or video.get("title") or url
    thumbnails = [video["thumbnail"]] if video.get("thumbnail") else []
    return {
        "platform": "youtube",
        "source": source_handle,
        "url": url,
        "external_id": video["video_id"],
        "title": video.get("title") or video["video_id"],
        "content": content,
        "content_html": f"<p>{html.escape(content, quote=False)}</p>",
        "date": video.get("published"),
        **({"date_precision": "exact"} if video.get("published") else {}),
        "media_urls": [url] + thumbnails,
        "categories": [video["channel_title"]] if video.get("channel_title") else [],
        "metadata": {
            "kind": "youtube_video",
            "description": description,
            "channel_id": video.get("channel_id"),
            "channel_title": video.get("channel_title"),
            "chapters": [],
            "thumbnails": thumbnails,
            "transcript_source": None,
            "tags": [],
            DETAILS_MISSING_KEY: missing,
        },
    }


def base_language(code: Optional[str]) -> str:
    """"en-US" -> "en", "ru-orig" -> "ru", "zh-Hans" -> "zh"; "" for none."""
    return re.split(r"[-_]", str(code or "").strip().lower(), maxsplit=1)[0]


def original_language(details: Dict[str, Any]) -> str:
    """The video's own language: its `language`, else its default audio track's, else the untranslated
    automatic captions' ("ru-orig"); "" when none says."""
    for value in (details.get("language"), details.get("_audio_language")):
        if base_language(value):
            return base_language(value)
    for key in (details.get("automatic_captions") or {}):
        if str(key).endswith(ORIGINAL_SUFFIX):
            return base_language(key)
    return ""


def audio_language(formats: Sequence[Dict[str, Any]]) -> str:
    """The default audio track's language: the format yt-dlp ranks first by language_preference
    (the original track is highest), among those naming a language; "" when none does."""
    named = [f for f in formats or [] if isinstance(f, dict) and base_language(f.get("language"))
             and f.get("acodec") not in (None, "none")]
    if not named:
        return ""
    return base_language(max(named, key=lambda f: f.get("language_preference") or -1).get("language"))


def transcript_tracks(details: Dict[str, Any], preferred: Sequence[str]) -> List[Tuple[str, str]]:
    """The caption tracks to try, in order, as (bucket, language key): the video's own language (subtitles, then
    automatic, untranslated first), the preferred languages, then any other subtitles. Any other automatic track is
    YouTube's machine translation: tried only when the video's language is unknown."""
    subtitles = details.get("subtitles") or {}
    automatic = details.get("automatic_captions") or {}
    original = original_language(details)
    order: List[Tuple[str, str]] = []

    def add(bucket: str, key: str) -> None:
        if (bucket, key) not in order:
            order.append((bucket, key))

    def keys(bucket: Dict[str, Any], language: str) -> List[str]:
        return [key for key in bucket if base_language(key) == language]

    if original:
        for key in keys(subtitles, original):
            add("subtitles", key)
        for key in sorted(keys(automatic, original), key=lambda k: (not str(k).endswith(ORIGINAL_SUFFIX), k)):
            add("automatic_captions", key)
    for language in preferred:
        if language in subtitles:
            add("subtitles", language)
        if language in automatic and (not original or base_language(language) == original):
            add("automatic_captions", language)
    for key in subtitles:
        add("subtitles", key)
    if not original:
        for key in automatic:
            add("automatic_captions", key)
    return order


def plain_transcript(text: Optional[str]) -> str:
    """Any caption payload (XML srv1-3/ttml, json3, WebVTT, plain) as plain text, never markup."""
    payload = (text or "").strip()
    if not payload:
        return ""
    if payload.startswith("{"):
        try:
            return _json3_text(json.loads(payload))
        except (ValueError, AttributeError):
            pass
    if payload.startswith("<"):
        try:
            return _xml_text(payload)
        except ET.ParseError:
            pass
    if VTT_RE.search(payload):
        return _vtt_text(payload)
    return payload


def _json3_text(data: Dict[str, Any]) -> str:
    chunks = []
    for event in data.get("events", []) or []:
        segments = event.get("segs") or []
        text = "".join(segment.get("utf8", "") for segment in segments).strip()
        if text:
            chunks.append(text)
    return "\n".join(chunks).strip()


def _vtt_text(payload: str) -> str:
    lines: List[str] = []
    for line in payload.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith(("WEBVTT", "Kind:", "Language:", "NOTE")):
            continue
        if "-->" in stripped or stripped.isdigit():
            continue
        cleaned = " ".join(html.unescape(TAG_RE.sub("", stripped)).split())
        if cleaned and (not lines or lines[-1] != cleaned):
            lines.append(cleaned)
    return "\n".join(lines).strip()


def _xml_text(payload: str) -> str:
    """The words of a caption XML document: each <text> (srv1), <p> (srv3, ttml) as one line, its
    inner tags' text included; the text's own escaped markup ("&amp;#39;") decoded."""
    root = ET.fromstring(payload)
    cues = [node for node in root.iter() if str(node.tag).split("}")[-1] in ("text", "p")]
    texts = ["".join(node.itertext()) for node in cues] if cues else [node.text or "" for node in root.iter()]
    lines = [" ".join(html.unescape(TAG_RE.sub("", html.unescape(text))).split()) for text in texts]
    return "\n".join(line for line in lines if line).strip()


class YouTubeService:
    """Shared YouTube backend for fetching, archive, channel listing and watch progress."""

    DEFAULT_PAGE_SIZE = 15
    DEFAULT_LANGUAGES = ("en", "en-US", "en-GB", "ru", "ka")

    # yt-dlp's default retries with exponential sleeps can spend minutes on one bot-checked video:
    # fewer retries, and a hard timeout on every call.
    YTDLP_HARDENING_ARGS = ("--retries", "2", "--extractor-retries", "1", "--socket-timeout", "15")
    DEFAULT_YTDLP_TIMEOUT_SECONDS = 90
    # the test read before a channel is added (one listing of its newest video), while the reader waits
    TEST_READ_TIMEOUT_SECONDS = 45
    DEFAULT_YTDLP_PLAYLIST_TIMEOUT_SECONDS = 180
    # a full channel scan lists every video (available_posts, first_post_date), so it gets a larger budget
    # rather than a --playlist-end limit, which would silently change both numbers
    DEFAULT_YTDLP_CHANNEL_SCAN_TIMEOUT_SECONDS = 900
    # total time for one video's subtitles, across every format of every language
    DEFAULT_TRANSCRIPT_BUDGET_SECONDS = 90

    def __init__(self, db_url: str):
        self.db_url = db_url
        self.logger = get_component_logger("youtube_service")
        self._channel_ids: Dict[str, str] = {}   # channel address -> its id, resolved once per process (feed_url)
        self.preferred_languages = tuple(
            item.strip()
            for item in os.environ.get("YOUTUBE_PREFERRED_LANGUAGES", ",".join(self.DEFAULT_LANGUAGES)).split(",")
            if item.strip()
        ) or self.DEFAULT_LANGUAGES
        self.ytdlp_timeout_seconds = int(
            os.environ.get("YTDLP_TIMEOUT_SECONDS", str(self.DEFAULT_YTDLP_TIMEOUT_SECONDS))
        )
        self.ytdlp_playlist_timeout_seconds = int(
            os.environ.get(
                "YTDLP_PLAYLIST_TIMEOUT_SECONDS", str(self.DEFAULT_YTDLP_PLAYLIST_TIMEOUT_SECONDS)
            )
        )
        self.ytdlp_channel_scan_timeout_seconds = int(
            os.environ.get(
                "YTDLP_CHANNEL_SCAN_TIMEOUT_SECONDS",
                str(self.DEFAULT_YTDLP_CHANNEL_SCAN_TIMEOUT_SECONDS),
            )
        )
        self.transcript_budget_seconds = int(
            os.environ.get(
                "YOUTUBE_TRANSCRIPT_BUDGET_SECONDS", str(self.DEFAULT_TRANSCRIPT_BUDGET_SECONDS)
            )
        )

    def inspect_channel(self, source_handle: str) -> Dict[str, Any]:
        channel_ref = self._normalize_channel_ref(source_handle)
        try:
            entries = self._list_channel_entries(
                channel_ref["channel_url"], timeout=self.ytdlp_channel_scan_timeout_seconds
            )
        except Exception as exc:
            # the archive plan (the only caller) fails with this error; the log names what was lost
            self.logger.error(
                "Channel scan failed for %s - archive metadata (available_posts, "
                "first_post_date) will stay stale: %s",
                channel_ref["channel_url"],
                exc,
            )
            raise
        oldest_details = self._get_video_details(entries[-1]["id"]) if entries else None
        first_post_date = self._parse_upload_date(oldest_details.get("upload_date")) if oldest_details else None

        return {
            "available_posts": len(entries),
            "page_size": self.DEFAULT_PAGE_SIZE,
            "first_post_date": first_post_date.isoformat() if first_post_date else None,
            "channel": {
                "channel_url": channel_ref["channel_url"],
                "rss_url": channel_ref["rss_url"],
                "channel_id": channel_ref.get("channel_id"),
            },
        }

    def fetch_live_posts(self, source_handle: str, limit: int, *, channel_id: Optional[str] = None,
                         stored: Optional[Any] = None) -> FetchedPosts:
        """The channel's new videos, found in its public feed (0300): the feed is not behind YouTube's bot check and
        dates each video to the second. yt-dlp only adds a new video's details (transcript, chapters, language);
        when they fail the video is stored from the feed all the same, unless no reader can watch it (UNWATCHABLE).

        - channel_id: the id the source's settings keep (CHANNEL_ID_KEY); resolved here when its address has none,
          and returned in `recognised` to be kept.
        - stored: PostsRepository.stored_metadata (blocking). A video stored with its details is not read again; one
          stored without them (DETAILS_MISSING_KEY) has its details asked again. None: every video is new.
        - YouTube refusing details (BLOCKED) stops asking for the rest of the fetch. The fetch still worked (the
          feed was read, its videos kept): a success for scheduling, never a failure or a backoff. Why is said in
          the run's `warning` and kept in the source's settings (DETAILS_REFUSED_KEY, through `recognised`; cleared
          by the next details answered), where the kind's notices show it on the source and once for the platform.
        - Only the feed itself failing (unreachable, 404, not a feed) raises: the fetch fails.
        """
        feed, learned = self.feed_url(source_handle, channel_id)
        videos = parse_feed(self._fetch_text(feed, max_bytes=FEED_MAX_BYTES))[:max(1, int(limit))]
        known = stored([video_url(v["video_id"]) for v in videos], ["kind", DETAILS_MISSING_KEY]) if stored else {}
        posts: List[Dict[str, Any]] = []
        missing: Counter = Counter()   # videos without their details after this fetch, by why
        left_out: Counter = Counter()  # videos not stored: no reader can watch them
        blocked: Optional[str] = None
        answered = False               # a details call worked: YouTube gives this server details again
        for video in videos:
            mark = known.get(video_url(video["video_id"]))
            if mark is not None and mark.get("kind") == "youtube_video" and DETAILS_MISSING_KEY not in mark:
                continue   # stored with its details
            if blocked:
                reason = blocked
            else:
                try:
                    post = self._post_from_details(video["video_id"], self._get_video_details(video["video_id"]),
                                                   source_handle, listed=video)
                    posts.append(post)
                    answered = True
                    continue
                except Exception as exc:  # noqa: BLE001 - the reason is counted and the video kept
                    reason = skip_reason(exc)
                    self.logger.warning("YouTube video %s without its details: %s", video["video_id"], exc)
                    if reason in BLOCKED:
                        blocked = reason
            if reason in UNWATCHABLE:
                left_out[reason] += 1
                continue
            missing[reason] += 1
            if mark is None or mark.get(DETAILS_MISSING_KEY) != reason:
                posts.append(feed_post(video, source_handle, reason))   # stored, or its stored why refreshed
        posts.sort(key=lambda item: item.get("date") or datetime.min.replace(tzinfo=timezone.utc), reverse=True)

        result = FetchedPosts(posts)
        learned_settings: Dict[str, Any] = {}
        if learned and learned != channel_id:
            learned_settings[CHANNEL_ID_KEY] = learned
        if blocked:
            learned_settings[DETAILS_REFUSED_KEY] = blocked
        elif answered:
            learned_settings[DETAILS_REFUSED_KEY] = None   # cleared (merged only when the settings say otherwise)
        result.recognised = learned_settings or None
        result.warning = "; ".join(filter(None, (
            blocked and (f"YouTube refuses this server the videos' details ({blocked}): {sum(missing.values())} "
                         f"video{'' if sum(missing.values()) == 1 else 's'} kept from the channel feed without "
                         f"transcript or chapters"),
            missing and f"{sum(missing.values())} videos kept without their details: {skip_reasons(missing)}",
            left_out and f"{sum(left_out.values())} videos left out: {skip_reasons(left_out)}"))) or None
        return result

    def feed_url(self, source_handle: str, channel_id: Optional[str] = None) -> Tuple[str, Optional[str]]:
        """(the source's public feed, the channel id resolved for it now or None): a feed address as it is, a
        playlist's feed, else its channel's feed by the id its address states, `channel_id`, the id this process
        resolved before, or the id resolved now (its channel page, else yt-dlp's listing). ValueError when none."""
        ref = self._normalize_channel_ref(source_handle)
        if ref.get("rss_url"):
            return ref["rss_url"], None
        if ref.get("playlist_id"):
            return f"{FEED_URL}?playlist_id={ref['playlist_id']}", None
        if channel_id and CHANNEL_ID_RE.fullmatch(channel_id):
            return f"{FEED_URL}?channel_id={channel_id}", None
        resolved = self._channel_ids.get(ref["channel_url"]) or self._resolve_channel_id(ref["channel_url"])
        self._channel_ids[ref["channel_url"]] = resolved
        return f"{FEED_URL}?channel_id={resolved}", resolved

    def _resolve_channel_id(self, channel_url: str) -> str:
        """The channel's id, stated by its own page; else by yt-dlp's listing of its newest video (that listing is
        not behind the bot check); ValueError when neither says."""
        parsed = urllib.parse.urlparse(channel_url)
        if (parsed.hostname or "").lower() in YOUTUBE_HOSTS:
            try:
                page = self._fetch_text(channel_url, max_bytes=CHANNEL_PAGE_MAX_BYTES)
                found = next((m.group(1) for pattern in CHANNEL_PAGE_ID_RES if (m := pattern.search(page))), None)
                if found:
                    return found
            except Exception as exc:  # noqa: BLE001 - a 404 is said by the listing below too
                self.logger.info("Channel page of %s did not say its id: %s", channel_url, exc)
        info = self._run_ytdlp_json(["--dump-single-json", "--flat-playlist", "--skip-download", "--no-warnings",
                                     "--playlist-end", "1", f"{channel_url.rstrip('/')}/videos"],
                                    timeout=self.TEST_READ_TIMEOUT_SECONDS)
        found = next((value for value in (info.get("channel_id"), info.get("uploader_id"), info.get("id"))
                      if isinstance(value, str) and CHANNEL_ID_RE.fullmatch(value)), None)
        if not found:
            raise ValueError(f"no channel id found for {channel_url}")
        return found

    def test_read_channel(self, source_handle: str) -> None:
        """Read the channel's feed (the test read before adding); raises why it can't (a 404 for a wrong handle)."""
        feed, _ = self.feed_url(source_handle)
        parse_feed(self._fetch_text(feed, timeout=self.TEST_READ_TIMEOUT_SECONDS, max_bytes=FEED_MAX_BYTES))

    def archive_channel_posts(self, source_handle: str, start: int = 1) -> Dict[str, Any]:
        """Every video from video number `start` to the channel's oldest, newest first."""
        channel_ref = self._normalize_channel_ref(source_handle)
        entries = self._list_channel_entries(channel_ref["channel_url"], start=start)
        posts = self._hydrate_entries_to_posts(entries, source_handle)
        return {
            "posts": posts,
            "pages_fetched": max(1, math.ceil(len(entries) / self.DEFAULT_PAGE_SIZE)) if entries else 0,
        }

    def get_watch_progress(self, video_id: str) -> Optional[Dict[str, Any]]:
        with db.connection(self.db_url) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT video_id, source_id, video_url, title, duration_seconds, progress_seconds,
                           progress_percent, notes_markdown, watch_sessions, completed,
                           last_watched_at, created_at, updated_at
                    FROM youtube_watch_progress
                    WHERE video_id = %s
                    """,
                    (video_id,),
                )
                row = cur.fetchone()
                if not row:
                    return None

        return {
            "video_id": row[0],
            "source_id": str(row[1]) if row[1] else None,
            "video_url": row[2],
            "title": row[3],
            "duration_seconds": row[4],
            "progress_seconds": row[5],
            "progress_percent": float(row[6]) if row[6] is not None else None,
            "notes_markdown": row[7],
            "watch_sessions": row[8],
            "completed": row[9],
            "last_watched_at": row[10].isoformat() if row[10] else None,
            "created_at": row[11].isoformat() if row[11] else None,
            "updated_at": row[12].isoformat() if row[12] else None,
        }

    def save_watch_progress(
        self,
        *,
        video_id: str,
        video_url: str,
        title: str,
        duration_seconds: Optional[int],
        progress_seconds: int,
        source_id: Optional[str] = None,
        notes_markdown: Optional[str] = None,
        completed: Optional[bool] = None,
    ) -> Dict[str, Any]:
        duration = max(duration_seconds or 0, 0)
        progress = max(progress_seconds, 0)
        percent = round((progress / duration) * 100, 2) if duration else None
        completed = completed if completed is not None else (bool(duration) and progress >= duration)

        with db.connection(self.db_url) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO youtube_watch_progress (
                        video_id,
                        source_id,
                        video_url,
                        title,
                        duration_seconds,
                        progress_seconds,
                        progress_percent,
                        notes_markdown,
                        watch_sessions,
                        completed,
                        last_watched_at
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 1, %s, now())
                    ON CONFLICT (video_id) DO UPDATE SET
                        source_id = COALESCE(EXCLUDED.source_id, youtube_watch_progress.source_id),
                        video_url = EXCLUDED.video_url,
                        title = EXCLUDED.title,
                        duration_seconds = EXCLUDED.duration_seconds,
                        progress_seconds = EXCLUDED.progress_seconds,
                        progress_percent = EXCLUDED.progress_percent,
                        notes_markdown = COALESCE(EXCLUDED.notes_markdown, youtube_watch_progress.notes_markdown),
                        watch_sessions = youtube_watch_progress.watch_sessions + 1,
                        completed = EXCLUDED.completed,
                        last_watched_at = now(),
                        updated_at = now()
                    """,
                    (
                        video_id,
                        source_id,
                        video_url,
                        title,
                        duration,
                        progress,
                        percent,
                        notes_markdown,
                        completed,
                    ),
                )
            conn.commit()

        return self.get_watch_progress(video_id) or {}

    def _normalize_channel_ref(self, source_handle: str) -> Dict[str, Any]:
        parsed = urllib.parse.urlparse(source_handle)
        if "youtube.com" in (parsed.netloc or "") and parsed.path == "/feeds/videos.xml":
            query = urllib.parse.parse_qs(parsed.query)
            channel_id = query.get("channel_id", [None])[-1]
            playlist_id = query.get("playlist_id", [None])[-1]
            if playlist_id and not channel_id:
                # a playlist's own feed (0286: Unbounce's "Unprompted" is a playlist of its channel): read the playlist
                return {
                    "source_handle": source_handle,
                    "channel_id": None,
                    "playlist_id": playlist_id,
                    "channel_url": f"https://www.youtube.com/playlist?list={playlist_id}",
                    "rss_url": source_handle,
                }
            if not channel_id:
                raise ValueError(f"Invalid YouTube RSS URL: {source_handle}")
            return {
                "source_handle": source_handle,
                "channel_id": channel_id,
                "channel_url": f"https://www.youtube.com/channel/{channel_id}",
                "rss_url": source_handle,
            }

        if source_handle.startswith("UC") and len(source_handle) >= 20:
            channel_id = source_handle
            return {
                "source_handle": source_handle,
                "channel_id": channel_id,
                "channel_url": f"https://www.youtube.com/channel/{channel_id}",
                "rss_url": f"https://www.youtube.com/feeds/videos.xml?channel_id={channel_id}",
            }

        if source_handle.startswith("@"):
            return {
                "source_handle": source_handle,
                "channel_id": None,
                "channel_url": f"https://www.youtube.com/{source_handle}",
                "rss_url": None,
            }

        if "youtube.com" in source_handle:
            channel_url = source_handle.rstrip("/")
            stated = re.match(r"/channel/(UC[A-Za-z0-9_-]{22})(?:/|$)", parsed.path or "")
            if stated:   # a channel address that states its id: its feed needs no resolving
                return {
                    "source_handle": source_handle,
                    "channel_id": stated.group(1),
                    "channel_url": f"https://www.youtube.com/channel/{stated.group(1)}",
                    "rss_url": f"{FEED_URL}?channel_id={stated.group(1)}",
                }
            listed = urllib.parse.parse_qs(parsed.query).get("list", [None])[-1]
            if parsed.path == "/playlist" and listed:
                return {
                    "source_handle": source_handle,
                    "channel_id": None,
                    "playlist_id": listed,
                    "channel_url": f"https://www.youtube.com/playlist?list={listed}",
                    "rss_url": None,
                }
            return {
                "source_handle": source_handle,
                "channel_id": None,
                "channel_url": channel_url,
                "rss_url": None,
            }

        return {
            "source_handle": source_handle,
            "channel_id": None,
            "channel_url": f"https://www.youtube.com/@{source_handle}",
            "rss_url": None,
        }

    def _list_channel_entries(
        self,
        channel_url: str,
        limit: Optional[int] = None,
        timeout: Optional[int] = None,
        start: int = 1,
    ) -> List[Dict[str, Any]]:
        args = [
            "--dump-single-json",
            "--flat-playlist",
            "--skip-download",
            "--no-warnings",
        ]
        if start > 1:
            args.extend(["--playlist-start", str(start)])
        if limit:
            # --playlist-end is a video number, not a count.
            args.extend(["--playlist-end", str(start + limit - 1)])

        if timeout is None:
            # no limit is a full channel scan: the page budget would break the largest channels
            timeout = (
                self.ytdlp_playlist_timeout_seconds
                if limit
                else self.ytdlp_channel_scan_timeout_seconds
            )

        # a channel's videos tab; a playlist is listed as it is
        listing = channel_url if "/playlist?" in channel_url else f"{channel_url.rstrip('/')}/videos"
        info = self._run_ytdlp_json(args + [listing], timeout=timeout)
        entries = info.get("entries") or []
        normalized = []
        for entry in entries:
            if not entry or not entry.get("id"):
                continue
            normalized.append(entry)
        return normalized

    def _build_video_post(self, video_ref: str, source_handle: str) -> Optional[Dict[str, Any]]:
        video_id = self._extract_video_id(video_ref)
        if not video_id:
            raise ValueError(f"Invalid YouTube video reference: {video_ref}")

        details = self._get_video_details(video_id)
        if not details:
            return None
        return self._post_from_details(video_id, details, source_handle)

    def _post_from_details(self, video_id: str, details: Dict[str, Any], source_handle: str, *,
                           listed: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """The video as a post from yt-dlp's details; `listed` (its feed entry, parse_feed) gives the exact time and
        what the details lack."""
        listed = listed or {}
        transcript, transcript_source = self._extract_transcript(details)
        # the stored text's language: the caption track's, else unset (detected later)
        transcript_language = base_language(transcript_source.split(":", 1)[1]) if transcript_source else ""
        description = details.get("description") or listed.get("description") or ""
        # to the second: the feed's time, else yt-dlp's timestamp; else the upload day (00:00, "date")
        stamp = details.get("timestamp")
        published_at = (listed.get("published")
                        or (datetime.fromtimestamp(stamp, timezone.utc) if isinstance(stamp, (int, float)) else None)
                        or self._parse_upload_date(details.get("upload_date")) or datetime.now(timezone.utc))
        precision = "exact" if listed.get("published") or isinstance(stamp, (int, float)) else None
        chapters = [
            {
                "title": chapter.get("title") or f"Chapter {index}",
                "start_seconds": int(chapter.get("start_time") or 0),
                "end_seconds": int(chapter.get("end_time") or 0),
            }
            for index, chapter in enumerate(details.get("chapters") or [], start=1)
        ]
        thumbnails = ([item.get("url") for item in details.get("thumbnails") or [] if item.get("url")]
                      or ([listed["thumbnail"]] if listed.get("thumbnail") else []))
        # the one key a video is stored by, from yt-dlp or the feed (yt-dlp's webpage_url is this same form)
        url = video_url(video_id)
        title = details.get("title") or listed.get("title") or video_id

        content = transcript or description or title or url
        metadata = {
            "kind": "youtube_video",
            "description": description,
            "channel_id": details.get("channel_id") or details.get("uploader_id") or listed.get("channel_id"),
            "channel_title": details.get("channel") or details.get("uploader") or listed.get("channel_title"),
            "duration_seconds": details.get("duration"),
            "view_count": details.get("view_count"),
            "like_count": details.get("like_count"),
            "chapters": chapters,
            "thumbnails": thumbnails,
            "transcript_source": transcript_source,
            "tags": details.get("tags") or [],
        }
        if original_language(details):
            metadata["video_language"] = original_language(details)

        return {
            **({"language_code": transcript_language} if transcript_language else {}),
            "platform": "youtube",
            "source": source_handle,
            "url": url,
            "external_id": video_id,
            "title": title,
            "content": content,
            "content_html": f"<p>{self._escape_html(content)}</p>",
            "date": published_at,
            **({"date_precision": precision} if precision else {}),
            "media_urls": [url] + thumbnails[:1],
            "categories": [item for item in [details.get("channel"), details.get("playlist_title")] if item],
            "metadata": metadata,
        }

    def _hydrate_entries_to_posts(self, entries: List[Dict[str, Any]], source_handle: str, *,
                                  skipped: Optional[Counter] = None) -> List[Dict[str, Any]]:
        """The entries as posts; each one skipped counted in `skipped` by its reason (skip_reason)."""
        posts = []
        for entry in entries:
            try:
                post = self._build_video_post(entry["id"], source_handle)
            except Exception as exc:
                self.logger.warning("Skipping YouTube video %s: %s", entry.get("id"), exc)
                if skipped is not None:
                    skipped[skip_reason(exc)] += 1
                continue
            if post:
                posts.append(post)
            elif skipped is not None:
                skipped["no details"] += 1
        posts.sort(key=lambda item: item.get("date") or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
        return posts

    # bulk keys of yt-dlp's per-video JSON nothing reads (`formats` is most of a 2-8MB dump); subtitles,
    # automatic_captions and thumbnails are read and must stay
    _YTDLP_DISCARD_KEYS = (
        "formats",
        "requested_formats",
        "heatmap",
    )

    def _get_video_details(self, video_id: str) -> Dict[str, Any]:
        details = self._run_ytdlp_json(
            [
                "--dump-single-json",
                "--skip-download",
                "--no-warnings",
                f"https://www.youtube.com/watch?v={video_id}",
            ]
        )
        # read before the formats are dropped
        details["_audio_language"] = audio_language(details.get("formats") or [])
        for key in self._YTDLP_DISCARD_KEYS:
            details.pop(key, None)
        return details

    def _run_ytdlp_json(self, args: List[str], timeout: Optional[int] = None) -> Dict[str, Any]:
        command = ["yt-dlp", *self.YTDLP_HARDENING_ARGS, *args]
        timeout = timeout or self.ytdlp_timeout_seconds
        started = time.monotonic()

        # a new session so the timeout kills the whole group: yt-dlp leaves grandchildren behind
        process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
        try:
            stdout, stderr = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            self._kill_process_group(process)
            process.communicate()
            # a ValueError like a failure, so callers skip the video instead of losing the channel
            raise ValueError(f"yt-dlp timed out after {timeout}s: {command[-1]}")

        if process.returncode != 0:
            message = (stderr or stdout or "").strip()
            raise ValueError(f"yt-dlp failed ({process.returncode}): {message[:500]}")

        output = (stdout or "").strip()
        if not output:
            raise ValueError("yt-dlp returned empty output")

        self.logger.debug("yt-dlp finished in %.1fs: %s", time.monotonic() - started, command[-1])
        return json.loads(output)

    def _kill_process_group(self, process: subprocess.Popen) -> None:
        try:
            os.killpg(os.getpgid(process.pid), signal.SIGKILL)
        except (ProcessLookupError, PermissionError, OSError):
            process.kill()

    def _extract_video_id(self, value: str) -> Optional[str]:
        if re.fullmatch(r"[A-Za-z0-9_-]{11}", value):
            return value

        parsed = urllib.parse.urlparse(value)
        if parsed.netloc == "youtu.be":
            return parsed.path.strip("/") or None

        if "youtube.com" in parsed.netloc:
            if parsed.path == "/watch":
                return urllib.parse.parse_qs(parsed.query).get("v", [None])[-1]
            if parsed.path.startswith("/shorts/"):
                return parsed.path.split("/", 2)[2]
            if parsed.path.startswith("/embed/"):
                return parsed.path.split("/", 2)[2]
        return None

    def _parse_upload_date(self, upload_date: Optional[str]) -> Optional[datetime]:
        if not upload_date:
            return None
        try:
            if len(upload_date) == 8:
                return datetime.strptime(upload_date, "%Y%m%d").replace(tzinfo=timezone.utc)
            return datetime.fromisoformat(upload_date.replace("Z", "+00:00"))
        except ValueError:
            return None

    def _extract_transcript(self, details: Dict[str, Any]) -> tuple[Optional[str], Optional[str]]:
        deadline = time.monotonic() + self.transcript_budget_seconds   # one deadline for the whole video

        for bucket_name, language in transcript_tracks(details, self.preferred_languages):
            formats = (details.get(bucket_name) or {}).get(language) or []
            transcript = self._fetch_transcript_from_formats(formats, deadline)
            if transcript:
                return transcript, f"{bucket_name}:{language}"

        return None, None

    def _fetch_transcript_from_formats(
        self, formats: List[Dict[str, Any]], deadline: Optional[float] = None
    ) -> Optional[str]:
        prioritized = sorted(
            formats,
            key=lambda item: {"json3": 0, "vtt": 1, "ttml": 2}.get(item.get("ext"), 9),
        )
        for format_info in prioritized:
            subtitle_url = format_info.get("url")
            if not subtitle_url:
                continue
            remaining = None if deadline is None else deadline - time.monotonic()
            if remaining is not None and remaining <= 0:
                self.logger.debug("Transcript budget exhausted, stopping subtitle fetches")
                return None
            try:
                payload = self._fetch_text(subtitle_url, timeout=remaining)
                transcript = self._parse_subtitle_payload(payload, format_info.get("ext"))
            except Exception as exc:
                self.logger.debug("Subtitle fetch failed for %s: %s", subtitle_url, exc)
                continue
            if transcript:
                return transcript
        return None

    def _fetch_text(self, url: str, timeout: Optional[float] = None, max_bytes: Optional[int] = None) -> str:
        effective_timeout = 60 if timeout is None else max(1.0, min(60.0, timeout))
        request = urllib.request.Request(url, headers={"User-Agent": "INSIGHT YouTube/1.0"})
        with urllib.request.urlopen(request, timeout=effective_timeout) as response:
            body = response.read(max_bytes) if max_bytes else response.read()
            return body.decode("utf-8", errors="replace")

    def _parse_subtitle_payload(self, payload: str, ext: Optional[str]) -> str:
        """Plain text from any caption format, told by its content, not its declared ext."""
        return plain_transcript(payload)

    def _escape_html(self, value: str) -> str:
        return (
            value.replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
        )
