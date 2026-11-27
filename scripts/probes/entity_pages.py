"""realdata-compare probe: the 20 most opened entity pages, as the jobs build them, at a fixed clock."""
import json
from datetime import datetime, timezone


def probe(cur):
    from insight_core.markx import entity_views as EV, kept_pages
    now = datetime(2026, 11, 27, 21, 7, tzinfo=timezone.utc)
    out = {}
    for eid, replies in EV._hot(cur):
        page, _until = EV._full(cur, eid, now=now, replies=replies)
        out[f"{eid}?replies={int(replies)}"] = json.loads(kept_pages.encode(page))
    return out
