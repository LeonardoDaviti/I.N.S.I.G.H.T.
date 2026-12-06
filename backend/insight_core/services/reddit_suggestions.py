"""Discover's subreddits from your Reddit (0293 slice 5, option C): suggestions only, nothing is added here.

Two reasons, read from what INSIGHT keeps (no request):
  - `joined`: a subreddit the account subscribes to on Reddit (the home feed's daily read of the subscriptions page,
    db/repo_browser_sessions.subscriptions) that no source follows, and whose posts in "Your Reddit feed" reached News
    or a track at least JOINED_POSTS times in FEED_DAYS days (0304): joined alone is no reason, since an account
    is joined to Reddit's own default and admin subreddits it never reads;
  - `feed`: a subreddit no source follows whose posts in "Your Reddit feed" reached News (the newest News run's rows)
    or a track at least FEED_POSTS times among the posts of the last FEED_DAYS days. The bar is NOT measured: a
    starting point, to be set from the counters once the feed has run for a while.
A subreddit any source follows (switched off too: it stays followed) is never suggested, nor one hidden ("Not
interested": discover_hidden, key HIDE_PREFIX + name). Follow opens Add source with the subreddit's address.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from psycopg import Cursor

FEED_POSTS = 3          # unmeasured (see the module)
JOINED_POSTS = 1        # a joined subreddit: this many of its feed posts in News or a track (0304)
FEED_DAYS = 14
HIDE_PREFIX = "reddit:"
SITE = "reddit"
SHOWN = 20


def _feed_hits(cur: Cursor, since: datetime) -> Dict[str, List[Dict[str, Any]]]:
    """{subreddit lower case: [{id, title, where}]}: the feed source's posts since `since` in News or a track."""
    from insight_core.ingestion.kinds.reddit import FEED_SETTING
    from insight_core.markx import news, pairing
    run = news.last_written(cur)
    cur.execute(f"""
        WITH feed AS (SELECT p.id, p.title, lower(p.metadata -> 'reddit' ->> 'subreddit') AS sub
                        FROM posts p JOIN sources s ON s.id = p.source_id
                       WHERE s.settings ->> %(setting)s = 'home' AND {pairing.ordinary_date('p')} >= %(since)s
                         AND p.metadata -> 'reddit' ? 'subreddit'),
             in_news AS (SELECT DISTINCT (e ->> 'post_id')::uuid AS id FROM mx_news n
                           CROSS JOIN LATERAL jsonb_array_elements(n.posts) e WHERE n.run_id = %(run)s),
             in_track AS (SELECT DISTINCT post_id AS id FROM mx_track_places WHERE place = 'track')
        SELECT f.sub, f.id::text, f.title,
               CASE WHEN f.id IN (SELECT id FROM in_news) THEN 'news' ELSE 'track' END
          FROM feed f
         WHERE f.id IN (SELECT id FROM in_news) OR f.id IN (SELECT id FROM in_track)
         ORDER BY f.sub, f.id""", {"setting": FEED_SETTING, "since": since, "run": run})
    out: Dict[str, List[Dict[str, Any]]] = {}
    for sub, pid, title, where in cur.fetchall():
        out.setdefault(sub, []).append({"id": pid, "title": title, "where": where})
    return out


def suggestions(cur: Cursor, *, now: Optional[datetime] = None, limit: int = SHOWN) -> Dict[str, Any]:
    from insight_core.db.repo_browser_sessions import SUBSCRIPTIONS_KEY
    from insight_core.db.repo_operations import SystemSettingsRepository
    from insight_core.db.repo_stories import StoriesRepository
    now = now or datetime.now(timezone.utc)
    from insight_core.db.repo_sources import SourcesRepository
    followed = SourcesRepository.followed_subreddits_in(cur)
    hidden = {k.lower() for k in StoriesRepository.hidden(cur)}
    kept = SystemSettingsRepository.get(cur, SUBSCRIPTIONS_KEY + SITE)
    joined = [n for n in ((kept[0] or {}).get("names") or [])] if kept and isinstance(kept[0], dict) else []
    hits = _feed_hits(cur, now - timedelta(days=FEED_DAYS))
    rows: Dict[str, Dict[str, Any]] = {}

    def row(name: str) -> Dict[str, Any]:
        return rows.setdefault(name.lower(), {"key": HIDE_PREFIX + "r/" + name.lower(), "subreddit": f"r/{name}",
                                              "address": f"https://www.reddit.com/r/{name}/", "reasons": [],
                                              "posts": []})

    for name in joined:
        if name.lower() not in followed and len(hits.get(name.lower()) or []) >= JOINED_POSTS:
            found = row(name)
            found["reasons"].append("joined")
            found["posts"] = (hits.get(name.lower()) or [])[:5]
            found["feed_posts"] = len(hits.get(name.lower()) or [])
    for sub, posts in hits.items():
        if sub and sub not in followed and len(posts) >= FEED_POSTS:
            found = row(sub)
            found["reasons"].append("feed")
            found["posts"] = posts[:5]
            found["feed_posts"] = len(posts)
    out = []
    for found in rows.values():
        if found["key"] in hidden:
            continue
        why = []
        if "joined" in found["reasons"]:
            why.append("You joined it on Reddit")
            if "feed" not in found["reasons"]:
                why.append(f"{found['feed_posts']} of its posts in your Reddit feed reached News or a track in "
                           f"{FEED_DAYS} days")
        if "feed" in found["reasons"]:
            why.append(f"{found['feed_posts']} of its posts in your Reddit feed reached News or a track in "
                       f"{FEED_DAYS} days")
        found["why"] = " · ".join(why)
        out.append(found)
    out.sort(key=lambda r: (-int(r.get("feed_posts") or 0), "joined" not in r["reasons"], r["subreddit"].lower()))
    return {"rows": out[:limit], "total": len(out), "feed_posts_bar": FEED_POSTS, "feed_days": FEED_DAYS}
