"""realdata-compare probe: the kept pages as the jobs build them, at a fixed clock: News (all, differences), the entity
list and queue's first page, every topic track's page and its closed weeks' brief issues, the main subjects."""
import json
from datetime import datetime, timezone

NOW = datetime(2026, 11, 27, 21, 7, tzinfo=timezone.utc)


def _j(x):
    from insight_core.markx import kept_pages
    return json.loads(kept_pages.encode(x))


def probe(cur):
    from insight_core.markx import entity_views as EV, news, track_brief as TB, tracks
    out = {"news:all": _j(news.page(cur, only_differences=False, now=NOW)),
           "news:differences": _j(news.page(cur, only_differences=True, now=NOW)),
           "entities:list": _j(EV.entity_list(cur, now=NOW)),
           "entities:queue": _j(EV.queue(cur, **EV.QUEUE_KEPT))}
    out["news:main_subjects"] = _j(news.entities(cur, now=NOW))
    for t in tracks.described(cur):
        tid = t["folder_id"]
        for w in TB._weeks(cur, tid, NOW):
            if TB.bounds(w)[1] <= NOW:
                out[f"brief:{t['name']}:{w}"] = _j(TB.issue(cur, tid, w, now=NOW))
    return out
