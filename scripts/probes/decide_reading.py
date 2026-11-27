"""realdata-compare probe (--temp): the decision run's reading ("questions and decisions"), dry and full, at the copy's
last call: its stories (posts, earliest first), what it would ask and answer (counts), and its seconds. A dry reading
adds and asks nothing (decide._reading dry=True); load() makes temp tables (hence --temp)."""
import time
from dataclasses import replace


def probe(cur):
    from insight_core.markx import decide as D, incremental, schemas, story_window
    schemas.ensure_guides = lambda cur: None          # the guides are on the copy already; never written here
    cur.execute("SELECT max(created_at) FROM mx_calls")
    now = cur.fetchone()[0]
    config = D.Config()
    if config.story_window:
        config = replace(config, days=story_window.days_for_run(cur, now))
    memo, _warm = incremental.open_state(cur, "realdata-compare: a full reading")   # never warm: full on both sides
    memo.dry = True
    t0, c0 = time.monotonic(), time.process_time()
    world, ask, out, counts = D._reading(cur, memo, now, config, dry=True)
    seconds, cpu = time.monotonic() - t0, time.process_time() - c0
    stories = sorted(tuple(s["posts"]) for s in out.stories(world.posts))
    return {"stories": [list(s) for s in stories],
            "asks": {k: dict(sorted(getattr(ask, k).items())) for k in ("added", "answered", "settled", "waiting")},
            "counts": {k: v for k, v in counts.items() if isinstance(v, (int, float, str, dict, list))},
            "__seconds__": {"reading": round(seconds, 1), "cpu": round(cpu, 1)}}
