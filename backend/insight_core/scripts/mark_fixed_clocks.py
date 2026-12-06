"""Mark as dates the stored times that are a source's fixed clock time, once (v10.68, 0305; services/data_repairs.py
runs it after a deploy).

    python -m insight_core.scripts.mark_fixed_clocks [--dry-run]

A source whose newest dated posts nearly all share one clock time ("08:00" every day: story_rules.fixed_clock) gives
dates, not times. Each of its posts stored "exact" at that clock time becomes published_precision "date"; its time is
kept as it is (the old precision goes to metadata `precision_was`, until a re-fetch brings the feed's metadata). New posts are told so as they are saved
(PostsRepository.fixed_clocks). Nothing is deleted. Prints each source and the totals as JSON lines.
"""
from __future__ import annotations

import argparse
import json
from typing import Any, Dict, List

from insight_core.db.migrate import get_conn
from insight_core.db.repo_posts import NEWEST_DATED_SQL
from insight_core.utils.story_rules import fixed_clock

SOURCES_BATCH = 200
SAMPLE_POSTS = 3


def _clock_text(c) -> str:
    h, m, s, us = c
    return f"{h:02d}:{m:02d}:{s:02d}.{us:06d}"


def run(conn, *, dry_run: bool) -> Dict[str, Any]:
    """{sources: [{source, name, clocks, posts, sample}], posts: n, dry_run}; `dry_run`: rolled back."""
    out: List[Dict[str, Any]] = []
    with conn.cursor() as cur:
        cur.execute("SELECT id::text FROM sources ORDER BY id")
        ids = [r[0] for r in cur.fetchall()]
        for n in range(0, len(ids), SOURCES_BATCH):
            cur.execute(NEWEST_DATED_SQL, {"ids": ids[n:n + SOURCES_BATCH]})
            times: Dict[str, list] = {}
            for sid, at in cur.fetchall():
                times.setdefault(sid, []).append(at)
            for sid, got in sorted(times.items()):
                clocks = fixed_clock(got)
                if not clocks:
                    continue
                cur.execute("""UPDATE posts SET published_precision = 'date',
                                      metadata = metadata || jsonb_build_object('precision_was', published_precision)
                                WHERE source_id = %s::uuid AND published_precision = 'exact'
                                  AND to_char(published_at AT TIME ZONE 'UTC', 'HH24:MI:SS.US') = ANY(%s)
                            RETURNING id::text, url""", (sid, [_clock_text(c) for c in sorted(clocks)]))
                changed = cur.fetchall()
                if not changed:
                    continue
                cur.execute("SELECT COALESCE(NULLIF(btrim(settings->>'display_name'), ''), handle_or_url) FROM sources"
                            " WHERE id = %s::uuid", (sid,))
                out.append({"source": sid, "name": cur.fetchone()[0], "clocks": [_clock_text(c)[:8] for c in sorted(clocks)],
                            "posts": len(changed), "sample": [{"post_id": p, "url": u} for p, u in changed[:SAMPLE_POSTS]]})
    conn.rollback() if dry_run else conn.commit()
    return {"sources": out, "posts": sum(s["posts"] for s in out), "dry_run": dry_run}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--dry-run", action="store_true", help="print the changes, write nothing")
    args = ap.parse_args()
    with get_conn() as conn:
        got = run(conn, dry_run=args.dry_run)
    for source in got["sources"]:
        print(json.dumps(source, ensure_ascii=False))
    print(json.dumps({"posts": got["posts"], "sources": len(got["sources"]), "dry_run": args.dry_run}))


if __name__ == "__main__":
    main()
