"""realdata-compare probe (--temp): which kinds the lane's planners ask the copy's newest fresh posts, as if they were
new, in each side's planner order (v10.60: `reading` before read, entities and read3, reading5.old_kinds_sql).

The newest N fresh posts (fresh_sql at the copy's last fetch) lose their reading/read/entities/read3 tasks behind a
temp view named mx_tasks (it shadows the real table; the planners read it unqualified); a planner's new task goes to
a temp table under the view, and its passed-over marks are dropped. Then one lane pass at that time: the fresh pass
(tasks.FRESH_PLANNERS, in its order), then the general pass's same four kinds (tasks.PLANNERS, in its order; in
production each runs only while its queue is low, here always). Nothing real is written (the role may not)."""
import time
from collections import Counter

N = 200
KINDS = ("reading", "read", "entities", "read3")


def probe(cur):
    from insight_core.markx import consumers, plan_marks, repo, schemas, tasks
    from insight_core.markx.repo import sha256_hex
    schemas.ensure_guides = lambda cur: None          # the guides are on the copy already; never written here
    cur.execute("SELECT max(GREATEST(fetched_at, surfaced_at)) FROM posts")
    now = cur.fetchone()[0]
    cur.execute(f"""SELECT p.id::text FROM posts p WHERE {tasks.fresh_sql()}
                     ORDER BY GREATEST(p.fetched_at, p.surfaced_at) DESC, p.id DESC LIMIT %(n)s""",
                {"fresh": tasks.fresh_since(now), "n": N})
    sim = [r[0] for r in cur.fetchall()]
    cur.execute("CREATE TEMP TABLE sim_tasks (LIKE public.mx_tasks INCLUDING DEFAULTS)")
    cur.execute("CREATE TEMP TABLE sim_posts (id uuid PRIMARY KEY)")
    cur.execute("INSERT INTO sim_posts SELECT unnest(%s::uuid[])", (sim,))
    cur.execute("""CREATE TEMP VIEW mx_tasks AS
                     SELECT * FROM public.mx_tasks t
                      WHERE NOT (t.kind IN ('reading', 'read', 'entities', 'read3')
                                 AND t.a IS NOT NULL AND t.a IN (SELECT id FROM sim_posts))
                     UNION ALL SELECT * FROM sim_tasks""")
    cur.execute("""CREATE TEMP VIEW mx_plan_marks AS
                     SELECT * FROM public.mx_plan_marks m WHERE m.post_id NOT IN (SELECT id FROM sim_posts)""")

    def add_task(cur, *, kind, guide, subject_kind, input, a=None, b=None, day=None, priority=0):
        h = sha256_hex(input)
        cur.execute("SELECT id FROM mx_tasks WHERE kind = %s AND guide = %s AND input_hash = %s", (kind, guide, h))
        row = cur.fetchone()
        if row:
            return row[0], False
        closed = consumers.born_closed(cur, kind)
        status, error = closed or ("open", None)
        cur.execute("""INSERT INTO sim_tasks (kind, guide, subject_kind, a, b, day, input, input_hash, priority,
                                              status, last_error)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
                    (kind, guide, subject_kind, a, b, day, input, h, priority, status, error))
        return cur.fetchone()[0], not closed
    repo.add_task = add_task
    plan_marks.mark = lambda cur, kind, guide, rows: 0

    added, seconds = {}, {}
    passes = (("fresh", tasks.FRESH_PLANNERS, {"now": now}), ("general", tasks.PLANNERS, {"now": now}))
    for name, table, kw in passes:
        for kind in [k for k in table if k in KINDS]:
            t0 = time.monotonic()
            added[f"{name}:{kind}"] = table[kind](cur, **kw)
            seconds[f"{name}:{kind}"] = round(time.monotonic() - t0, 1)
    cur.execute("""SELECT a::text, array_agg(DISTINCT kind ORDER BY kind) FROM sim_tasks
                    WHERE a = ANY(%s::uuid[]) GROUP BY a""", (sim,))
    got = {pid: tuple(k) for pid, k in cur.fetchall()}
    old = [pid for pid in sim if set(got.get(pid, ())) & {"read", "entities", "read3"}]
    cur.execute("""SELECT count(*) FILTER (WHERE kind = 'reading' AND a = ANY(%(sim)s::uuid[])),
                          count(*) FILTER (WHERE kind <> 'reading' AND a = ANY(%(sim)s::uuid[])),
                          count(*) FILTER (WHERE NOT a = ANY(%(sim)s::uuid[]))
                     FROM sim_tasks""", {"sim": sim})
    reading_tasks, old_tasks, other_posts = cur.fetchone()
    return {"order": {"fresh": [k for k in tasks.FRESH_PLANNERS if k in KINDS],
                      "general": [k for k in tasks.PLANNERS if k in KINDS]},
            "at": str(now), "posts": len(sim),
            "kinds_per_post": dict(sorted(Counter("+".join(got.get(p, ())) or "none" for p in sim).items())),
            "posts_with_old_kinds": len(old),
            "tasks": {"reading": reading_tasks, "old_kinds": old_tasks, "other_posts": other_posts},
            "added": added,
            "posts_old_kinds_ids": sorted(old),
            "__seconds__": seconds}
