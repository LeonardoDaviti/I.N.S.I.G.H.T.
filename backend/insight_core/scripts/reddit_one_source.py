"""One subreddit, one Reddit source (v10.62; services/data_repairs.py runs it after a deploy).

    python -m insight_core.scripts.reddit_one_source [--dry-run]

Before v10.62 the add dialog kept a pasted subreddit address (https://www.reddit.com/r/x/) as an RSS feed: no
points, no comments, no thread, and nothing told it from the browser's Reddit source r/x added the same minute. Every
source naming a subreddit (kinds/reddit.subreddit_of: any platform, any address form) is grouped by the subreddit:

- a group with no Reddit source: its first source (most posts) becomes the Reddit source r/<name> in place: its id,
  name, folders, read state and posts stay; its failures clear; the old address is remembered as removed (an import
  never adds it back);
- the group's other sources are merged into the kept one: their posts, folders, series, watched pages and story
  originals move to it, then the emptied source row goes (an import never adds its address back; the subreddit is
  not hidden from Discover: it is still followed).

No post is deleted. Prints the totals as one JSON line.
"""
from __future__ import annotations

import argparse
import json
from typing import Any, Dict, List

from insight_core.db.migrate import get_conn
from insight_core.db.repo_fetch_state import FetchStateRepository
from insight_core.db.repo_sources import SourcesRepository
from insight_core.ingestion.kinds.reddit import subreddit_of

# the rows that are the owner's, moved with a merged source's posts (the rest is derived and rebuilt from posts)
MOVED = ("UPDATE posts SET source_id = %(keep)s WHERE source_id = %(gone)s",
         """INSERT INTO source_folders (source_id, folder_id, created_at)
            SELECT %(keep)s, folder_id, created_at FROM source_folders WHERE source_id = %(gone)s
            ON CONFLICT DO NOTHING""",
         "UPDATE series SET source_id = %(keep)s WHERE source_id = %(gone)s",
         "UPDATE post_watch SET source_id = %(keep)s WHERE source_id = %(gone)s",
         "UPDATE story_originals SET source_id = %(keep)s WHERE source_id = %(gone)s")


def _groups(cur) -> Dict[str, List[Dict[str, Any]]]:
    cur.execute("""SELECT s.id::text, s.platform, s.handle_or_url, s.enabled, s.settings->>'display_name',
                          (SELECT count(*) FROM posts p WHERE p.source_id = s.id)
                     FROM sources s WHERE s.handle_or_url ILIKE '%%r/%%' ORDER BY s.created_at""")
    groups: Dict[str, List[Dict[str, Any]]] = {}
    for sid, platform, handle, enabled, name, posts in cur.fetchall():
        sub = subreddit_of(handle)
        if sub:
            groups.setdefault(sub.lower(), []).append({"id": sid, "platform": platform, "handle": handle,
                                                       "enabled": enabled, "name": name, "posts": posts, "sub": sub})
    return groups


def _kept(group: List[Dict[str, Any]]) -> Dict[str, Any]:
    """The Reddit source if there is one (the most posts among several), else the source with the most posts."""
    reddit = [s for s in group if s["platform"] == "reddit"]
    return max(reddit or group, key=lambda s: (s["posts"], s["enabled"]))


def run(conn, *, dry_run: bool) -> Dict[str, Any]:
    """{converted, merged, posts_moved, sample: [{label, source_id}]}; `dry_run`: rolled back."""
    repo = SourcesRepository("")   # its address helpers only (static), on this connection
    out: Dict[str, Any] = {"converted": 0, "merged": 0, "posts_moved": 0, "sample": []}
    with conn.cursor() as cur:
        for group in _groups(cur).values():
            keep = _kept(group)
            if keep["platform"] != "reddit":
                handle = f"r/{keep['sub']}"
                cur.execute("UPDATE sources SET platform = 'reddit', handle_or_url = %s, updated_at = now() "
                            "WHERE id = %s", (handle, keep["id"]))
                FetchStateRepository().clear_failures(cur, keep["id"], new_address=True)
                repo.remember_removed(cur, keep["platform"], keep["handle"])
                repo.forget_removed(cur, "reddit", handle)
                out["converted"] += 1
                out["sample"].append({"label": f"{keep['handle']} ({keep['platform']}, {keep['posts']} posts) "
                                               f"→ the Reddit source {handle}", "source_id": keep["id"]})
            for gone in (s for s in group if s["id"] != keep["id"]):
                for sql in MOVED:
                    cur.execute(sql, {"keep": keep["id"], "gone": gone["id"]})
                cur.execute("DELETE FROM sources WHERE id = %s", (gone["id"],))
                repo.remember_removed(cur, gone["platform"], gone["handle"])
                out["merged"] += 1
                out["posts_moved"] += gone["posts"]
                out["sample"].append({"label": f"{gone['handle']} ({gone['platform']}, {gone['posts']} posts) "
                                               f"merged into r/{keep['sub']}", "source_id": keep["id"]})
    if dry_run:
        conn.rollback()
    else:
        conn.commit()
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    with get_conn() as conn:
        out = run(conn, dry_run=args.dry_run)
    print(json.dumps({**out, "dry_run": args.dry_run}, ensure_ascii=False))


if __name__ == "__main__":
    main()
