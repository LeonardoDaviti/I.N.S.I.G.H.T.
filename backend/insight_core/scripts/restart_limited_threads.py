"""Read again the discussion threads a browser limit stopped (v10.62; services/data_repairs.py runs it after a deploy).

    python -m insight_core.scripts.restart_limited_threads [--dry-run]

Before v10.61 a limited answer of the browser service (Reddit paused after a 429, the day's budget spent) counted as
the thread's failure, and FAIL_STOP failures in a row ended the thread for good (next_at NULL): on 2026-12-01 two
Reddit pauses stopped threads that had never failed themselves. v10.61 defers them instead; this restarts those
already stopped: a thread with no next fetch whose last error is a browser limit gets its failures back to 0 and is
due at once. Nothing is deleted. Prints the totals as one JSON line.
"""
from __future__ import annotations

import argparse
import json
from typing import Any, Dict

from insight_core.db.migrate import get_conn
from insight_core.markx.discussions import FAIL_STOP

STOPPED = """FROM discussion_threads WHERE next_at IS NULL AND failures >= %s AND last_error LIKE 'Browser limited%%'"""


def run(conn, *, dry_run: bool) -> Dict[str, Any]:
    """{restarted, sample: [{post_id, url, error}]}; `dry_run`: rolled back."""
    with conn.cursor() as cur:
        cur.execute(f"SELECT post_id::text, url, last_error {STOPPED} ORDER BY wanted_at DESC LIMIT 10", (FAIL_STOP,))
        sample = [{"post_id": p, "url": u, "error": e} for p, u, e in cur.fetchall()]
        cur.execute(f"UPDATE discussion_threads SET failures = 0, next_at = now() WHERE post_id IN "
                    f"(SELECT post_id {STOPPED})", (FAIL_STOP,))
        restarted = cur.rowcount
    if dry_run:
        conn.rollback()
    else:
        conn.commit()
    return {"restarted": restarted, "sample": sample}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    with get_conn() as conn:
        out = run(conn, dry_run=args.dry_run)
    print(json.dumps({**out, "dry_run": args.dry_run}, ensure_ascii=False))


if __name__ == "__main__":
    main()
