"""Ask again the track `out`s a mixed call may have judged against another track (0302; services/data_repairs.py runs
it after a deploy).

    python -m insight_core.scripts.reask_track_outs [--dry-run] [--limit N]

Until v10.67 the worker asked up to 10 track questions a call, of up to 7 tracks, and Haiku judged some posts against
a neighbour's TRACK header (a security track's post "not a DIY or local AI build for the 3D projects track"). Every
judge `out` and blind-check `out` answered since 2026-11-23, of every track, is asked again under the guides that name
their track (track-v4, track-check-v3): markx/tracks.reask_outs. The old verdicts stay until the new answers come;
nothing is deleted. Prints the totals as one JSON line.
"""
from __future__ import annotations

import argparse
import json
from typing import Any, Dict

from insight_core.db.migrate import get_conn


def run(conn, *, dry_run: bool, limit: int = 0) -> Dict[str, Any]:
    """tracks.reask_outs' {judge, checks, added, held, sample}; `dry_run`: rolled back. `limit` 0: REASK_OUTS_MAX."""
    from insight_core.markx import tracks
    with conn.cursor() as cur:
        out = tracks.reask_outs(cur, limit=limit or tracks.REASK_OUTS_MAX)
    if dry_run:
        conn.rollback()
    else:
        conn.commit()
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()
    with get_conn() as conn:
        out = run(conn, dry_run=args.dry_run, limit=args.limit)
    print(json.dumps({**out, "dry_run": args.dry_run}, ensure_ascii=False, default=str))


if __name__ == "__main__":
    main()
