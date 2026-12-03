"""A track's brief: the weekly issue, the quick look and the tables, read from markx/track_things.py's things
(issue 0245, the general track briefer).

"What changed" is the `digest` kind under BRIEF_GUIDE (`plan`): asked over a period's rows numbered [1]..[n], 2-4
points about the things and practices only, each citing its rows (validated: only the question's rows, every figure
one of theirs); asked again only when the rows change. Code writes the rest (sections, counts, "also in the track").
`issue` is a Monday-Sunday week (UTC), kept per track and week by the jobs process (`keep_issues`), never deleted; a
closed issue built again with other things says `updated`. `quick_look` is read live since the track's last look.
`table` filters a kind's current things by their fields, words (`q`) and named entities. Behind entity_bands.json
`tracks.briefs` (track_things.on): off, nothing is planned or kept and every read is empty.
"""
from __future__ import annotations

import re
from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

from insight_core.db.repo_post_parts import shown_title
from insight_core.markx import track_things as TT

DIGEST_KIND, BRIEF_GUIDE = "digest", "digest-v3"
BRIEF_MIN = 2                 # a period with fewer rows has no "what changed"
BRIEF_ROWS = 60               # rows a brief question shows at most (new ones first)
BRIEF_EVERY = timedelta(hours=12)
ISSUE_WEEKS = 12              # closed weeks the jobs process keeps issues for, back from this one
PAGE = "track_brief"
KEPT_LAG = timedelta(minutes=15)
LINE_CHARS = 160
PRACTICE_HEADER = "Practices and claims"
QUIET_ROWS = 5        # a section with this many rows or more hides its quiet columns
QUIET_FILLED = 0.2    # a column filled in fewer rows than this share is quiet
QUIET_SAME = 0.6      # a choice column whose one value fills more rows than this share is quiet (most rows alike)
EMPTY_CHOICES = ("other", "unknown", "none", "n/a")


# ---- weeks -----------------------------------------------------------------------------------------------------

def monday(t: Any) -> date:
    d = t.astimezone(timezone.utc).date() if isinstance(t, datetime) else t
    return d - timedelta(days=d.weekday())


def bounds(week: date) -> Tuple[datetime, datetime]:
    start = datetime.combine(week, time.min, tzinfo=timezone.utc)
    return start, start + timedelta(days=7)


def parse_week(s: str) -> date:
    """A week as the API names it (any day of it, YYYY-MM-DD): its Monday. ValueError: not a date."""
    return monday(date.fromisoformat(s.strip()))


# ---- rows --------------------------------------------------------------------------------------------------------

def _order(kinds: Dict[str, Dict[str, Any]]) -> Dict[str, int]:
    order = {k: i for i, k in enumerate(kinds) if k != TT.PRACTICE_KIND}
    order[TT.PRACTICE_KIND] = len(order)
    return order


def track_rows(cur: Any, track_id: str) -> Tuple[Dict[str, Dict[str, Any]], List[Dict[str, Any]],
                                                Dict[str, List[Dict[str, Any]]]]:
    """(the track's kinds, its current things of those kinds, every thing's reports): what `rows_between` cuts a
    period from."""
    kinds = TT._kinds(cur, track_id)
    things = [t for t in TT.current(cur, track_id) if t["kind"] in kinds]
    return kinds, things, TT.reports(cur, track_id, [t["id"] for t in things])


def rows_between(cur: Any, track_id: str, start: Optional[datetime], end: Optional[datetime], *,
                 loaded: Optional[Tuple[Any, Any, Any]] = None
                 ) -> Tuple[List[Dict[str, Any]], Dict[str, List[Dict[str, Any]]]]:
    """(the current things with a report from a post dated in [start, end), each with `new` (its first report's post
    in the period) — kinds in schema order, new first, newest post first — and every thing's reports). `loaded`: the
    track's `track_rows`, read once by a caller that cuts many periods (v10.42: `plan`)."""
    kinds, things, rs = loaded or track_rows(cur, track_id)

    def inside(at: Optional[datetime]) -> bool:
        return at is not None and (start is None or at >= start) and (end is None or at < end)
    out = []
    for t in things:
        if any(inside(r["at"]) for r in rs.get(t["id"], [])):
            out.append(dict(t, new=inside(t["first_at"])))
    order = _order(kinds)
    epoch = datetime.min.replace(tzinfo=timezone.utc)
    out.sort(key=lambda t: (order.get(t["kind"], 99), not t["new"], -(t["last_at"] or epoch).timestamp(), t["id"]))
    return out, rs


def row_line(kind: Dict[str, Any], t: Dict[str, Any], n_posts: int) -> str:
    """A row as a brief question shows it: its kind, new or not, its posts, then each filled field."""
    got = t["fields"] or {}
    vals = " · ".join(f"{f['name']}: {TT.shown_value(f, got[f['name']]['value'])}" for f in kind["fields"]
                      if f["name"] in got)
    tag = ", ".join(x for x in ("new" if t.get("new") else "", f"{n_posts} posts" if n_posts > 1 else "") if x)
    return f"{t['kind']}" + (f" ({tag})" if tag else "") + f": {vals}"


def brief_input(track: Dict[str, Any], kinds: Dict[str, Dict[str, Any]], period: str, rows: Sequence[Dict[str, Any]],
                rs: Dict[str, List[Dict[str, Any]]]) -> Tuple[str, List[str]]:
    """A brief question: the track, the period, the kinds, the rows [1]..[n] (new ones first, BRIEF_ROWS at most):
    (the question, the thing ids in its order)."""
    shown = sorted(rows, key=lambda t: not t["new"])[:BRIEF_ROWS]
    lines = TT.header(track)[:2] + [f"PERIOD: {period}", "", "KINDS:"]
    lines += [f"- {k}: {d.get('about') or ''}" for k, d in kinds.items()]
    lines += ["", "ROWS:"]
    for n, t in enumerate(shown, 1):
        lines.append(f"[{n}] " + row_line(kinds[t["kind"]], t, len({r["post"] for r in rs.get(t["id"], [])})))
    return "\n".join(lines), [t["id"] for t in shown]


def _period(week: date) -> str:
    return f"the week of {week.isoformat()} to {(week + timedelta(days=6)).isoformat()}"


def _weeks(cur: Any, track_id: str, now: datetime) -> List[date]:
    """The weeks from the track's first thing's to this one, ISSUE_WEEKS + 1 at most (oldest first)."""
    cur.execute("SELECT min(first_at) FROM mx_track_things WHERE track_id = %s AND status = 'current'", (track_id,))
    first = cur.fetchone()[0]
    if first is None:
        return []
    this = monday(now)
    w = max(monday(first), this - timedelta(weeks=ISSUE_WEEKS))
    out = []
    while w <= this:
        out.append(w)
        w += timedelta(weeks=1)
    return out


def plan(cur: Any, *, now: Optional[datetime] = None, **_kw: Any) -> int:
    """The digest planner's part (tasks.PLANNERS["digest"]): a brief question for each week of each topic track with
    BRIEF_MIN+ rows whose rows differ from its last question's (the week in progress at most every BRIEF_EVERY; none
    while one is waiting): how many were added."""
    from insight_core.markx import schemas, tracks
    if not TT.on():
        return 0
    now = now or datetime.now(timezone.utc)
    schemas.ensure_guides(cur)
    added = 0
    for t in tracks.described(cur):
        tid = t["folder_id"]
        if TT.current_schema(cur, tid) is None:
            continue
        kinds = TT._kinds(cur, tid)
        cur.execute("""SELECT DISTINCT ON (a.week) a.week, a.thing_ids::text[], a.created_at, k.status
                         FROM mx_track_brief_asks a JOIN mx_tasks k ON k.id = a.task_id
                        WHERE a.track_id = %s ORDER BY a.week, a.created_at DESC, a.task_id DESC""", (tid,))
        last = {w: (ids, at, st) for w, ids, at, st in cur.fetchall()}
        this = monday(now)
        # v10.42: the track's rows and reports read once, each week cut from them (was: all of them read again for
        # each of its ISSUE_WEEKS + 1 weeks, on every digest lease); asking adds no row or report
        loaded = None
        for w in _weeks(cur, tid, now):
            was = last.get(w)
            if was is not None and was[2] in ("open", "leased"):
                continue
            loaded = loaded or track_rows(cur, tid)
            rows, rs = rows_between(cur, tid, *bounds(w), loaded=loaded)
            # the week in progress at most every BRIEF_EVERY, unless most rows its brief cites left it
            if was is not None and w == this and now - was[1] < BRIEF_EVERY and not _cites_left(cur, tid, w, rows):
                continue
            added += _ask(cur, t, kinds, w, _period(w), rows, rs)
    return added


def _ask(cur: Any, t: Dict[str, Any], kinds: Dict[str, Dict[str, Any]], week: date, period: str,
         rows: Sequence[Dict[str, Any]], rs: Dict[str, List[Dict[str, Any]]]) -> int:
    """One brief question over `rows` (BRIEF_MIN at least), kept with its week and rows: 1 when new."""
    from insight_core.markx import repo
    if len(rows) < BRIEF_MIN:
        return 0
    text, ids = brief_input(t, kinds, period, rows, rs)   # the same rows: the same task (one ask)
    task_id, new = repo.add_task(cur, kind=DIGEST_KIND, guide=BRIEF_GUIDE, subject_kind="track", input=text,
                                 a=t["folder_id"])
    cur.execute("""INSERT INTO mx_track_brief_asks (task_id, track_id, week, thing_ids)
                   VALUES (%s, %s, %s, %s::uuid[]) ON CONFLICT DO NOTHING""", (task_id, t["folder_id"], week, ids))
    return new


def plan_subject(cur: Any, t: Dict[str, Any], *, now: datetime, period: str) -> int:
    """One "what changed" over every row of a subject that is not a week's (an entity: entity_brief), asked again
    when its rows change, at most every BRIEF_EVERY, none while one waits (the asks keyed by this week)."""
    from insight_core.markx import schemas
    schemas.ensure_guides(cur)
    cur.execute("""SELECT a.created_at, k.status FROM mx_track_brief_asks a JOIN mx_tasks k ON k.id = a.task_id
                    WHERE a.track_id = %s ORDER BY a.created_at DESC, a.task_id DESC LIMIT 1""", (t["folder_id"],))
    was = cur.fetchone()
    if was is not None and (was[1] in ("open", "leased") or now - was[0] < BRIEF_EVERY):
        return 0
    return _ask(cur, t, TT._kinds(cur, t["folder_id"]), monday(now), period,
                *rows_between(cur, t["folder_id"], None, None))


def _answered(cur: Any, track_id: str, week: Optional[date]) -> Optional[Tuple[List[Dict[str, Any]], Any, date]]:
    """The newest valid brief of the week (None: of any week): ([{text, cites}], at, week), each cite its thing's
    current root (a cite of a thing dropped since stays, as its id)."""
    cur.execute("""SELECT a.thing_ids::text[], c.answer, c.created_at, a.week
                     FROM mx_track_brief_asks a JOIN mx_calls c ON c.task_id = a.task_id AND c.valid
                    WHERE a.track_id = %s AND (%s::date IS NULL OR a.week = %s::date)
                    ORDER BY c.created_at DESC LIMIT 1""", (track_id, week, week))
    r = cur.fetchone()
    if r is None:
        return None
    ids, answer, at, w = r
    root = TT.roots(cur, track_id)
    out = []
    for p in (answer or {}).get("points") or []:
        cites = [root.get(ids[n - 1], ids[n - 1]) for n in p.get("cites") or [] if isinstance(n, int) and 1 <= n <= len(ids)]
        if p.get("text"):
            out.append({"text": p["text"], "cites": list(dict.fromkeys(cites))})
    return out, at, w


def points(cur: Any, track_id: str, week: Optional[date] = None, *,
           within: Optional[Sequence[str]] = None) -> Optional[Dict[str, Any]]:
    """The newest valid brief of the week (None: of any week): {points: [{text, cites: [thing ids]}], at, week}, each
    cite its thing's current root; a point left with no cite is not shown. `within` (a week's issue's rows): a point
    is shown only when every row it cites is one of them."""
    got = _answered(cur, track_id, week)
    if got is None:
        return None
    pts, at, w = got
    cur.execute("SELECT id::text FROM mx_track_things WHERE track_id = %s AND status = 'current'", (track_id,))
    live = {i for (i,) in cur.fetchall()}
    keep = None if within is None else set(within)
    out = []
    for p in pts:
        if keep is not None and not (p["cites"] and set(p["cites"]) <= keep):
            continue
        cites = [c for c in p["cites"] if c in live]
        if cites:
            out.append({"text": p["text"], "cites": cites})
    return {"points": out, "at": at, "week": w} if out else None


def _cites_left(cur: Any, track_id: str, week: date, rows: Sequence[Dict[str, Any]]) -> bool:
    """Whether most of the rows the week's newest brief cites are no longer its rows: then it is asked again whatever
    BRIEF_EVERY says."""
    got = _answered(cur, track_id, week)
    cited = {c for p in (got[0] if got else []) for c in p["cites"]}
    if not cited:
        return False
    now_ids = {t["id"] for t in rows}
    return 2 * len(cited - now_ids) > len(cited)


# ---- shapes ----------------------------------------------------------------------------------------------------

def _posts(cur: Any, track_id: str, ids: Sequence[str]) -> Dict[str, Dict[str, Any]]:
    """{post: {id, title, url, at (its publication), why, source_id, image}} (the why: the track judge's newest line;
    the image: the feed row's picture, `feed_thumb`, read by `thing_view` and never shown on a post line)."""
    if not ids:
        return {}
    from insight_core.utils.media import feed_thumb
    cur.execute(f"""SELECT p.id::text, {shown_title()}, p.url, {TT.post_date()}, p.source_id::text, p.media_urls,
                           (SELECT i.why FROM mx_track_items i WHERE i.track_id = %s AND i.post_id = p.id
                             AND i.verdict IS NOT NULL ORDER BY i.version DESC LIMIT 1)
                      FROM posts p WHERE p.id = ANY(%s::uuid[])""", (track_id, list(ids)))
    return {i: {"id": i, "title": (" ".join((ti or "").split()))[:LINE_CHARS] or None, "url": u,
                "at": _iso(at), "why": why, "source_id": src, "image": feed_thumb(media, u)}
            for i, ti, u, at, src, media, why in cur.fetchall()}


def _post_line(p: Dict[str, Any]) -> Dict[str, Any]:
    """A post as a line under a thing or in "also": without its image."""
    return {k: v for k, v in p.items() if k != "image"}


def _image(fields: Dict[str, Any], seen: Sequence[str], posts: Dict[str, Dict[str, Any]]) -> Optional[Dict[str, str]]:
    """A thing's one picture {post, url}: the post its name was read from first, then its other posts newest first."""
    first = (next(iter(fields.values()), None) or {}).get("post")
    for p in ([first] if first else []) + list(seen):
        url = (posts.get(p) or {}).get("image")
        if url:
            return {"post": p, "url": url}
    return None


def sources_of(rs: Sequence[Dict[str, Any]], posts: Dict[str, Dict[str, Any]]) -> int:
    """How many independent sources reported a thing (a post not loaded counts as its own): the brief's rank."""
    return len({(posts.get(r["post"]) or {}).get("source_id") or r["post"] for r in rs})


def _iso(t: Optional[datetime]) -> Optional[str]:
    return t.isoformat() if t else None


def _digits(s: str) -> set:
    import re
    return set(re.findall(r"\d+(?:[.,]\d+)?", s or ""))


def _says_nothing(f: Dict[str, Any], v: Any) -> bool:
    """A value that tells the reader nothing: a choice of "other" (or like it)."""
    return f.get("type") == "enum" and TT.fold(v) in EMPTY_CHOICES


def thing_view(kind: Dict[str, Any], t: Dict[str, Any], rs: Sequence[Dict[str, Any]],
               posts: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    """A row: its fields in the schema's order (each value typed, in words, with its quote, its post and the linked
    `page` it was quoted from), every post that reported it (newest first), its one picture (`_image`), its dates. Not shown (kept in the row): a
    choice of "other", and a practice's evidence that only repeats its result's figures."""
    fields = {}
    for f in kind["fields"]:
        v = (t["fields"] or {}).get(f["name"])
        if v is not None and not _says_nothing(f, v["value"]):
            fields[f["name"]] = {"value": v["value"], "shown": TT.shown_value(f, v["value"]), "quote": v.get("quote"),
                                 "post": v.get("post"), **({"page": v["page"]} if v.get("page") else {})}
    if t["kind"] == TT.PRACTICE_KIND and "evidence" in fields and "result" in fields:
        ev = _digits(fields["evidence"]["shown"])
        if ev and ev <= _digits(fields["result"]["shown"]):
            del fields["evidence"]
    seen = list(dict.fromkeys(r["post"] for r in reversed(list(rs))))
    return {"id": t["id"], "kind": t["kind"], "fields": fields,
            "posts": [_post_line(posts[p]) for p in seen if p in posts], "image": _image(fields, seen, posts),
            "sources": sources_of(rs, posts),
            "first_at": _iso(t["first_at"]), "last_at": _iso(t["last_at"]), "found_at": _iso(t["found_at"]),
            **({"new": t["new"]} if "new" in t else {})}


def _quiet(fields: Sequence[Dict[str, Any]], views: Sequence[Dict[str, Any]]) -> set:
    """The columns that tell a section's rows apart too little to show: with QUIET_ROWS+ rows, a column (never the
    name) filled in under QUIET_FILLED of them, or a choice whose one value fills over QUIET_SAME. The brief and the
    tables (`table`, all its matching rows; a column filtered on is shown) leave them out; the values stay in each row
    (its page and the filters)."""
    from collections import Counter
    n = len(views)
    if n < QUIET_ROWS:
        return set()
    out = set()
    for f in fields[1:]:
        got = [v["fields"][f["name"]]["shown"] for v in views if f["name"] in v["fields"]]
        if len(got) < QUIET_FILLED * n:
            out.add(f["name"])
        elif f.get("type") == "enum" and got and Counter(got).most_common(1)[0][1] > QUIET_SAME * n:
            out.add(f["name"])
    return out


def _fold_practices(rows: Sequence[Dict[str, Any]], rs: Dict[str, List[Dict[str, Any]]]
                    ) -> Tuple[Dict[str, str], set]:
    """(practice -> the thing it is shown inside, the practices not shown). A practice every post of which also gave
    a thing of the track's own kinds is shown inside the newest such thing; one with only its `what` is not shown
    here (kept, and in the tables)."""
    by_post: Dict[str, str] = {}
    for t in rows:                      # rows: newest first within a kind, so the first thing a post gave is kept
        if t["kind"] != TT.PRACTICE_KIND:
            for r in rs.get(t["id"], []):
                by_post.setdefault(r["post"], t["id"])
    host, quiet = {}, set()
    for t in rows:
        if t["kind"] != TT.PRACTICE_KIND:
            continue
        ps = {r["post"] for r in rs.get(t["id"], [])}
        if ps and all(p in by_post for p in ps):
            host[t["id"]] = by_post[sorted(ps, key=lambda p: (p not in by_post, p))[0]]
        elif not ({"result", "evidence"} & set(t["fields"] or {})):
            quiet.add(t["id"])
    return host, quiet


def _sections(kinds: Dict[str, Dict[str, Any]], rows: Sequence[Dict[str, Any]], rs: Dict[str, List[Dict[str, Any]]],
              posts: Dict[str, Dict[str, Any]]) -> List[Dict[str, Any]]:
    """One section a kind that has rows (schema order, the practices last): its header and count written by code;
    its quiet columns left out (`_quiet`); the practices folded into their things or not shown (`_fold_practices`:
    the section's `inside` and `quiet` count them; each thing carries its folded practices)."""
    host, quiet = _fold_practices(rows, rs)
    views = {t["id"]: thing_view(kinds[t["kind"]], t, rs.get(t["id"], []), posts) for t in rows}
    inside: Dict[str, List[Dict[str, Any]]] = {}
    for p, h in host.items():
        inside.setdefault(h, []).append(views[p])
    out = []
    for k in sorted(kinds, key=lambda k: _order(kinds).get(k, 99)):
        its = [t for t in rows if t["kind"] == k]
        shown = [t for t in its if t["id"] not in host and t["id"] not in quiet]
        # ranked: more independent sources first, then the rows' own order (new first, newest post first)
        shown = [t for _, t in sorted(enumerate(shown), key=lambda x: (-sources_of(rs.get(x[1]["id"], []), posts), x[0]))]
        if not shown:
            continue
        d = kinds[k]
        things = [dict(views[t["id"]], **({"practices": inside[t["id"]]} if t["id"] in inside else {})) for t in shown]
        hide = _quiet(d["fields"], things)
        header = PRACTICE_HEADER if k == TT.PRACTICE_KIND else k.replace("_", " ").capitalize()
        out.append({"kind": k, "header": f"{header} ({len(shown)})", "about": d.get("about") or "",
                    "count": len(shown), "new": sum(1 for t in shown if t.get("new")),
                    "inside": sum(1 for t in its if t["id"] in host), "quiet": sum(1 for t in its if t["id"] in quiet),
                    "fields": [{"name": f["name"], "type": f["type"], **({"unit": f["unit"]} if f.get("unit") else {}),
                                **({"values": f["values"]} if f.get("values") else {})}
                               for f in d["fields"] if f["name"] not in hide],
                    "things": things})
    return out


def _hosts(sections: Sequence[Dict[str, Any]]) -> Dict[str, str]:
    """{folded practice: the thing it is shown inside}: a point citing it cites its thing."""
    return {p["id"]: t["id"] for s in sections for t in s["things"] for p in t.get("practices") or []}


def _also(cur: Any, track: Dict[str, Any], start: Optional[datetime], end: Optional[datetime], *,
          joined: bool = False, fresh: Optional[datetime] = None) -> List[str]:
    """The posts in the track published in [start, end) that gave no row; `joined`: joined in [start, end) and
    published since `fresh` (by publication, as the things are), newest published first."""
    from insight_core.markx import track_subtopics
    items = track_subtopics.in_track(cur, track)
    ids = [it["post_id"] for it in items]
    if not ids:
        return []
    cur.execute(f"SELECT p.id::text, {TT.post_date()} FROM posts p WHERE p.id = ANY(%s::uuid[])", (ids,))
    pub = dict(cur.fetchall())

    def inside(t: Optional[datetime], lo: Optional[datetime], hi: Optional[datetime]) -> bool:
        return t is not None and (lo is None or t >= lo) and (hi is None or t < hi)
    if joined:
        ids = [it["post_id"] for it in items if inside(track_subtopics.joined_at(it), start, end)
               and inside(pub.get(it["post_id"]), fresh, None)]
    else:
        ids = [p for p in ids if inside(pub.get(p), start, end)]
    if not ids:
        return []
    cur.execute("""SELECT DISTINCT r.post_id::text FROM mx_track_thing_reports r JOIN mx_track_things t ON t.id = r.thing_id
                    WHERE t.track_id = %s AND r.post_id = ANY(%s::uuid[])""", (track["folder_id"], ids))
    gave = {p for (p,) in cur.fetchall()}
    epoch = datetime.min.replace(tzinfo=timezone.utc)
    return sorted((p for p in dict.fromkeys(ids) if p not in gave), key=lambda p: (pub.get(p) or epoch, p), reverse=True)


def _point_views(got: Optional[Dict[str, Any]], shown: Sequence[str], host: Optional[Dict[str, str]] = None
                 ) -> List[Dict[str, Any]]:
    """The points, each cite as its row (its thing id and its number among the rows shown, for the superscripts)."""
    if not got:
        return []
    n = {t: i for i, t in enumerate(shown, 1)}
    host = host or {}
    return [{"text": p["text"], "cites": [{"thing": c, "n": n.get(c)}
                                          for c in dict.fromkeys(host.get(c, c) for c in p["cites"])]}
            for p in got["points"]]


def _track(cur: Any, folder_id: Any) -> Dict[str, Any]:
    from insight_core.markx import tracks
    t = tracks.get(cur, folder_id)
    if not tracks.is_topic(t):
        raise KeyError(folder_id)
    return t


# ---- the weekly issue ----------------------------------------------------------------------------------------

def _key(track_id: str, week: date) -> str:
    return f"{track_id}:{week.isoformat()}"


def issue(cur: Any, folder_id: Any, week: date, *, now: Optional[datetime] = None) -> Dict[str, Any]:
    """The week's issue: {on, track, week {start, end, closed}, points, points_at, sections, also, counts, built_at,
    updated}. KeyError: not a topic track."""
    from insight_core.markx import kept_pages
    import json
    now = now or datetime.now(timezone.utc)
    t = _track(cur, folder_id)
    tid = t["folder_id"]
    start, end = bounds(week)
    base = {"on": TT.on(), "track": {"id": tid, "name": t["name"]},
            "week": {"start": week.isoformat(), "end": (week + timedelta(days=6)).isoformat(), "closed": now >= end}}
    if not TT.on():
        return {**base, "points": [], "points_at": None, "sections": [], "also": [],
                "counts": {"things": 0, "new": 0, "posts": 0, "also": 0}, "built_at": now.isoformat(), "updated": False}
    kinds = TT._kinds(cur, tid)
    rows, rs = rows_between(cur, tid, start, end)
    also = _also(cur, t, start, end)
    posts = _posts(cur, tid, sorted({r["post"] for x in rows for r in rs.get(x["id"], [])} | set(also)))
    sections = _sections(kinds, rows, rs, posts)
    shown = [x["id"] for s in sections for x in s["things"]]
    got = points(cur, tid, week, within=shown + list(_hosts(sections)))   # only points about the week's rows
    body = {**base, "points": _point_views(got, shown, _hosts(sections)), "points_at": _iso(got["at"]) if got else None,
            "sections": sections, "also": [_post_line(posts[p]) for p in also if p in posts],
            "counts": {"things": len(rows), "new": sum(1 for x in rows if x["new"]),
                       "posts": len({r["post"] for x in rows for r in rs.get(x["id"], []) if r["at"] and start <= r["at"] < end}),
                       "also": len(also)},
            "built_at": now.isoformat(), "updated": False}
    old = kept_pages.newest(cur, PAGE, _key(tid, week))
    if old is not None:   # keep everything: a closed issue built again with other things or points says so
        prev = json.loads(old[0])
        if prev.get("week", {}).get("closed") and (_unpictured(prev.get("sections"))
                                                   != _unpictured(json.loads(kept_pages.encode(sections)))
                                                   or prev.get("points") != json.loads(kept_pages.encode(body["points"]))):
            body["updated"] = True
        elif prev.get("updated"):
            body["updated"] = True
        body["first_built_at"] = prev.get("first_built_at") or prev.get("built_at")
    return body


def _unpictured(sections: Any) -> Any:
    """Sections without the things' pictures: a picture is no correction (an issue kept before pictures stays not
    updated)."""
    def bare(t: Dict[str, Any]) -> Dict[str, Any]:
        out = {k: v for k, v in t.items() if k != "image"}
        if out.get("practices"):
            out["practices"] = [bare(p) for p in out["practices"]]
        return out
    return [dict(s, things=[bare(t) for t in s.get("things") or []]) for s in sections or []]


def inputs(cur: Any, folder_id: Any, week: date, *, now: Optional[datetime] = None, loose: Optional[str] = None) -> Any:
    """What a week's issue reads (kept_pages' stamp): the track, its schema, whether the week is closed, the week's
    reports and the things they report (their state), the merges, the week's brief answers; the loose part: the
    track's placements (its "also" posts: tracks.placement_part of tracks.page_inputs' loose part, `loose` when read
    already; never the planner's history scan nor its counts, v10.60)."""
    return inputs_weeks(cur, folder_id, [week], now=now, loose=loose)[week]


def inputs_weeks(cur: Any, folder_id: Any, weeks: Sequence[date], *, now: Optional[datetime] = None,
                 loose: Optional[str] = None) -> Dict[date, Any]:
    """`inputs` of several weeks of one track in three reads, whatever the number of weeks (the jobs process's look
    reads every closed week each POLL: a read a week was 11.6% of insight-db's time, v10.55): the reports are grouped
    by their post's UTC Monday, each group read as `inputs` reads one week (a week with none: [0, null, null])."""
    from insight_core.markx import kept_pages, tracks
    now = now or datetime.now(timezone.utc)
    tid = str(folder_id)
    weeks = list(weeks)
    cur.execute("""SELECT (SELECT json_build_array(f.name, t.description, t.version) FROM mx_tracks t
                              JOIN folders f ON f.id = t.folder_id WHERE t.folder_id = %(t)s::uuid),
                           (SELECT max(version) FROM mx_track_schemas WHERE track_id = %(t)s::uuid),
                           (SELECT md5(string_agg(concat_ws(':', id, status, merged_into, updated_at), ',' ORDER BY id))
                              FROM mx_track_things WHERE track_id = %(t)s::uuid AND status = 'merged')""", {"t": tid})
    track, schema, merged = cur.fetchone()
    reports: Dict[date, Any] = {}
    asks: Dict[date, Any] = {}
    if weeks:
        pd = TT.post_date()
        cur.execute(f"""SELECT w, json_build_array(count(*), max(created_at),
                                                   md5(string_agg(concat_ws(':', id, status, updated_at), ','
                                                                  ORDER BY id)))
                          FROM (SELECT (date_trunc('week', ({pd}) AT TIME ZONE 'UTC'))::date AS w, r.created_at,
                                       x.id, x.status, x.updated_at
                                  FROM mx_track_thing_reports r JOIN mx_track_things x ON x.id = r.thing_id
                                  JOIN posts p ON p.id = r.post_id
                                 WHERE x.track_id = %(t)s::uuid AND {pd} >= %(s)s AND {pd} < %(e)s
                                   AND p.filtered_by IS NULL) g   -- v10.44: a post hidden leaves the issue
                         WHERE w = ANY(%(ws)s::date[])
                         GROUP BY w""",
                    {"t": tid, "s": bounds(min(weeks))[0], "e": bounds(max(weeks))[1], "ws": weeks})
        reports = dict(cur.fetchall())
        cur.execute("""SELECT a.week, json_build_array(count(*), max(c.created_at)) FROM mx_track_brief_asks a
                         JOIN mx_calls c ON c.task_id = a.task_id
                        WHERE a.track_id = %(t)s::uuid AND a.week = ANY(%(ws)s::date[])
                        GROUP BY a.week""", {"t": tid, "ws": weeks})
        asks = dict(cur.fetchall())
    loose = tracks.placement_part(tracks.page_inputs(cur, tid)[1] if loose is None else loose)
    return {w: kept_pages.Inputs([tid, w.isoformat(), TT.on(), now >= bounds(w)[1], track, schema,
                                  reports.get(w, [0, None, None]), merged, asks.get(w, [0, None])], loose)
            for w in weeks}


def kept_issue(cur: Any, folder_id: Any, week: date, *, now: Optional[datetime] = None, keep: bool = True) -> bytes:
    """GET .../brief?week=: the kept issue's bytes, else built (`issue`) and kept (`keep` False: not kept). KeyError:
    not a topic track."""
    from insight_core.markx import kept_pages
    now = now or datetime.now(timezone.utc)
    t = _track(cur, folder_id)
    return kept_pages.kept_or_build(cur, PAGE, _key(t["folder_id"], week),
                                    lambda: inputs(cur, t["folder_id"], week, now=now),
                                    lambda: issue(cur, t["folder_id"], week, now=now), until=now + KEPT_LAG, now=now,
                                    keep=keep)


def due(cur: Any, now: datetime) -> List[Tuple[str, date, str, Any]]:
    """The closed weeks (ISSUE_WEEKS back) of each topic track whose issue is not kept for its inputs: [(track,
    week, stamp, loose)]; none while off."""
    from insight_core.markx import kept_pages, tracks
    out: List[Tuple[str, date, str, Any]] = []
    if not TT.on():
        return out
    for t in tracks.described(cur):
        tid = t["folder_id"]
        weeks = [w for w in _weeks(cur, tid, now) if bounds(w)[1] <= now]
        if not weeks:
            continue
        loose = tracks.page_inputs(cur, tid)[1]
        many = inputs_weeks(cur, tid, weeks, now=now, loose=loose)
        for w in weeks:
            got = many[w]
            st = kept_pages.stamp(PAGE, _key(tid, w), got.strict)
            if not kept_pages.has(cur, PAGE, _key(tid, w), kept_pages.NO_RUN, st, loose=got.loose):
                out.append((tid, w, st, got.loose))
    return out


def missing(cur: Any, now: Optional[datetime] = None) -> bool:
    """The jobs process's look (its "tracks" view): an issue of a closed week is not kept for its inputs."""
    return bool(due(cur, now or datetime.now(timezone.utc)))


def keep_issues(cur: Any, *, now: Optional[datetime] = None) -> Dict[str, Any]:
    """In the jobs process (jobs.Jobs.tracks): each `due` issue built and kept (a closed week's issue has no
    `until`: frozen until its inputs change; then built again, `updated` when its things or points differ).
    {built: [keys]}"""
    from insight_core.markx import kept_pages
    now = now or datetime.now(timezone.utc)
    out: Dict[str, Any] = {"built": []}
    for tid, w, st, loose in due(cur, now):
        kept_pages.put(cur, PAGE, _key(tid, w), kept_pages.NO_RUN, st, kept_pages.encode(issue(cur, tid, w, now=now)),
                       loose=loose)
        out["built"].append(_key(tid, w))
    return out


def issues(cur: Any, folder_id: Any, *, now: Optional[datetime] = None) -> List[str]:
    """The weeks a track has an issue for (Mondays, newest first): the issue strip."""
    now = now or datetime.now(timezone.utc)
    t = _track(cur, folder_id)
    return [w.isoformat() for w in reversed(_weeks(cur, t["folder_id"], now))] if TT.on() else []


# ---- the quick look --------------------------------------------------------------------------------------------

def fresh_from(since: datetime, now: datetime) -> datetime:
    """New since a look: a thing found since it whose first post is dated since it or in the week in progress (a
    thing re-read from an older post is in its week's issue, not news)."""
    return min(since, bounds(monday(now))[0])


def quick_look(cur: Any, folder_id: Any, since: Optional[datetime] = None, *, now: Optional[datetime] = None
               ) -> Dict[str, Any]:
    """What is new since `since` (None: the week in progress): {on, track, since, sections (new things by kind),
    points (the newest brief's that cite a new thing; as_of, stale), also (posts joined since with no row), counts,
    nothing_new, last_issue, weeks (the issue strip: its Mondays, newest first)}. KeyError: not a topic track."""
    now = now or datetime.now(timezone.utc)
    t = _track(cur, folder_id)
    tid = t["folder_id"]
    since = since or bounds(monday(now))[0]
    base = {"on": TT.on(), "track": {"id": tid, "name": t["name"]}, "since": since.isoformat()}
    weeks = issues(cur, tid, now=now)
    closed = [w for w in weeks if bounds(date.fromisoformat(w))[1] <= now]
    if not TT.on():
        return {**base, "sections": [], "points": [], "as_of": None, "stale": False, "also": [],
                "counts": {"things": 0, "also": 0}, "nothing_new": True, "last_issue": None, "weeks": []}
    kinds = TT._kinds(cur, tid)
    fresh = fresh_from(since, now)
    rows = [dict(x, new=True) for x in TT.current(cur, tid)
            if x["found_at"] > since and x["kind"] in kinds and x["first_at"] is not None and x["first_at"] >= fresh]
    rs = TT.reports(cur, tid, [x["id"] for x in rows])
    rows = TT.reported(rows, rs)
    also = _also(cur, t, since, None, joined=True, fresh=fresh)
    posts = _posts(cur, tid, sorted({r["post"] for x in rows for r in rs.get(x["id"], [])} | set(also)))
    order = _order(kinds)
    rows.sort(key=lambda x: (order.get(x["kind"], 99), -x["found_at"].timestamp(), x["id"]))
    sections = _sections(kinds, rows, rs, posts)
    got = points(cur, tid)
    new_ids = {x["id"] for x in rows}
    if got:   # the newest brief's points about a new thing; none new: this week's points still lead the look
        cited = [p for p in got["points"] if set(p["cites"]) & new_ids]
        got = dict(got, points=cited or ([] if rows or got["week"] != monday(now) else got["points"]))
    shown = [x["id"] for s in sections for x in s["things"]]
    pts = _point_views(got, shown, _hosts(sections)) if got and got["points"] else []
    return {**base, "sections": sections, "points": pts, "as_of": _iso(got["at"]) if pts else None,
            "stale": bool(pts) and any(x["found_at"] > got["at"] for x in rows),
            "also": [_post_line(posts[p]) for p in also if p in posts], "counts": {"things": len(rows), "also": len(also)},
            "nothing_new": not rows and not also and not pts, "last_issue": closed[0] if closed else None, "weeks": weeks}


SINCE_LINES = 3   # a track's top lines in "Since you looked"


def since_lines(cur: Any, folder_id: Any, since: datetime, *, now: Optional[datetime] = None,
                n: int = SINCE_LINES) -> Dict[str, Any]:
    """A track in "Since you looked", read from its quick look since `since`: {id, name, since, new, also, lines: the
    top `n` (things first reported after the look first, then by independent sources; each {text, kind, sources,
    post}), then the joined posts}. KeyError: not a topic track."""
    q = quick_look(cur, folder_id, since, now=now)
    # first reported after the look first (a thing re-read from an older post is not new to the reader), then by
    # sources; stable
    things = sorted((t for s in q["sections"] for t in s["things"]),
                    key=lambda t: (not (t["first_at"] and datetime.fromisoformat(t["first_at"]) > since), -t["sources"]))
    lines: List[Dict[str, Any]] = []
    for t in things[:n]:
        name = next(iter(t["fields"].values()), None)
        post = t["posts"][0]["id"] if t["posts"] else (name or {}).get("post")
        lines.append({"text": name["shown"] if name else t["kind"].replace("_", " "), "kind": t["kind"],
                      "sources": t["sources"], "post": post})
    for p in q["also"][:max(0, n - len(lines))]:
        lines.append({"text": p["title"] or p["url"], "kind": None, "sources": 1, "post": p["id"]})
    return {"id": q["track"]["id"], "name": q["track"]["name"], "since": q["since"], "new": q["counts"]["things"],
            "also": q["counts"]["also"], "lines": lines}


# ---- the tables ------------------------------------------------------------------------------------------------

def _match(f: Dict[str, Any], v: Any, op: str, want: str) -> bool:
    t = f.get("type")
    if t in ("number", "money"):
        if not isinstance(v, dict) or "number" not in v:
            return False
        if op == "currency":
            return str(v.get("currency") or "").upper() == want.strip().upper()
        x = float(want)
        lo, hi = float(v["number"]), float(v.get("range_to") if v.get("range_to") is not None else v["number"])
        return lo >= x if op == "min" else hi <= x if op == "max" else lo <= x <= hi
    if t == "enum":
        return TT.fold(v) in {TT.fold(w) for w in want.split(",") if w.strip()}
    if t == "link":
        return bool(v)
    return has_words(words(want), words(TT.shown_value(f, v)))   # the field's words, numbers whole


# ---- search inside a track's table -------------------------------------------------------------------------------

_THOUSANDS = re.compile(r"(?<=\d)[,\u00a0\u202f'](?=\d{3}(?!\d))")   # not a space: "Qwen3 235B" is two figures
_GLUED = re.compile(r"(?<=\d)(?=[^\W\d_])|(?<=[^\W\d_])(?=\d)")
_TOKEN = re.compile(r"[^\W_]+(?:[.,]\d+)*")
WORD_PREFIX = 3     # a word of letters this long or longer matches a word it starts ("quant": "quantised"); shorter, whole
ENTITY_CHIPS = 12   # the entities a table offers as filters at most (the most rows first, two rows or more)
SEARCH_PARAMS = ("q", "entity", "entity_type")   # a table's own params, never a field's filter


def words(s: Any) -> List[str]:
    """Text as search compares it: folded words, a figure's thousands groups joined ("1,500" is 1500), letters and
    digits glued apart ("i5-2400" is i 5 2400, "24GB" is 24 gb, "Qwen3.8-27B" is qwen 3.8 27 b)."""
    s = _THOUSANDS.sub("", TT.fold(s))
    return _TOKEN.findall(_GLUED.sub(" ", s))


def _whole(w: str) -> bool:
    return any(c.isdigit() for c in w) or len(w) < WORD_PREFIX


def has_words(want: Sequence[str], have: Sequence[str]) -> bool:
    """Every wanted word is one of `have`: a number (or a short word) as a whole word ("24" is not "2400", "pi" is not
    "pipeline"), a longer word as the start of one ("llm": "llms")."""
    hs = set(have)
    return all(w in hs if _whole(w) else any(h.startswith(w) for h in hs) for w in want)


def row_words(view: Dict[str, Any]) -> List[str]:
    """What a search reads of a row: every field's value in words and the titles of the posts that gave it."""
    return words(" ".join([x["shown"] for x in view["fields"].values()] + [p.get("title") or "" for p in view["posts"]]))


def _entities(cur: Any, rows: Sequence[Dict[str, Any]], rs: Dict[str, List[Dict[str, Any]]]
              ) -> Dict[str, Dict[str, Dict[str, Any]]]:
    """{row: {entity root: {name, type, words}}}: the entities the posts that gave each row name (their current
    mentions, pins and redirects read: track_things._mentions); `words` its name's, the mention's name and span's."""
    ments = TT._mentions(cur, sorted({r["post"] for x in rows for r in rs.get(x["id"], [])}))
    ids = sorted({root for ms in ments.values() for root, _nk, _span in ms})
    names: Dict[str, Tuple[str, str]] = {}
    if ids:
        cur.execute("""SELECT id::text, COALESCE(shown_name, name), COALESCE(shown_type, type) FROM mx_entities
                        WHERE id = ANY(%s::uuid[])""", (ids,))
        names = {i: (n, ty or "other") for i, n, ty in cur.fetchall()}
    out: Dict[str, Dict[str, Dict[str, Any]]] = {}
    for x in rows:
        got: Dict[str, Dict[str, Any]] = {}
        for r in rs.get(x["id"], []):
            for root, nk, span in ments.get(r["post"], []):
                if root in names:
                    e = got.setdefault(root, {"name": names[root][0], "type": names[root][1],
                                              "words": {tuple(words(names[root][0]))}})
                    e["words"].update(tuple(words(k)) for k in (nk, span) if k)
        out[x["id"]] = got
    return out


def names_entity(want: Sequence[str], e: Dict[str, Any]) -> bool:
    """The wanted words run, in order, inside one of the entity's names ("raspberry pi" is in "Raspberry Pi 5")."""
    n, w = len(want), tuple(want)
    return n > 0 and any(ws[i:i + n] == w for ws in e["words"] for i in range(len(ws) - n + 1))


def entity_chips(ents: Dict[str, Dict[str, Dict[str, Any]]], rows: Sequence[str]) -> Dict[str, List[Dict[str, Any]]]:
    """The table's entity filters over these rows: the entities the most rows' posts name (ENTITY_CHIPS at most, two
    rows or more) and the types they have, each with its count of rows."""
    by: Dict[str, Dict[str, Any]] = {}
    types: Dict[str, int] = defaultdict(int)
    for x in rows:
        for root, e in ents.get(x, {}).items():
            by.setdefault(root, {"id": root, "name": e["name"], "type": e["type"], "rows": 0})["rows"] += 1
        for ty in {e["type"] for e in ents.get(x, {}).values()}:
            types[ty] += 1
    top = sorted((e for e in by.values() if e["rows"] >= 2), key=lambda e: (-e["rows"], e["name"].casefold()))
    return {"entities": top[:ENTITY_CHIPS],
            "types": [{"type": t, "rows": n} for t, n in sorted(types.items(), key=lambda kv: (-kv[1], kv[0]))]}


def table(cur: Any, folder_id: Any, kind: str, filters: Dict[str, str], *, limit: int = 100, offset: int = 0,
          q: str = "", entity: str = "", entity_type: str = "") -> Dict[str, Any]:
    """GET .../things?kind=&filters: every current thing of `kind`, newest first, filtered by its fields (see the
    module); `q` words ANDed across a row's fields and its posts' titles (`has_words`), `entity` a name the row's
    posts name, `entity_type` a type of one they name; `chips` the entities and types the rows' posts name (before the
    entity filters). ValueError: an unknown kind, field or operator, or a bad number; KeyError: not a topic track."""
    t = _track(cur, folder_id)
    tid = t["folder_id"]
    kinds = TT._kinds(cur, tid) if TT.on() else {}
    if not TT.on():
        return {"on": False, "track": {"id": tid, "name": t["name"]}, "kind": kind, "kinds": [], "fields": [],
                "filters": {}, "count": 0, "things": []}
    if kind not in kinds:
        raise ValueError(f"kind: one of {', '.join(kinds)}")
    d = kinds[kind]
    defs = {f["name"]: f for f in d["fields"]}
    tests = []
    for raw, want in filters.items():
        name, _, op = raw.partition(".")
        f = defs.get(name)
        if f is None:
            raise ValueError(f"no field {name!r} in {kind}")
        allowed = {"number": ("min", "max", "eq"), "money": ("min", "max", "eq", "currency")}.get(f["type"], ("",))
        if op not in allowed:
            raise ValueError(f"{raw}: {f['type']} filters are {', '.join(name + ('.' + a if a else '') for a in allowed)}")
        if f["type"] in ("number", "money") and op != "currency":
            try:
                float(want)
            except ValueError:
                raise ValueError(f"{raw}: not a number") from None
        tests.append((f, op or "eq", want))
    def passes(x: Dict[str, Any]) -> bool:
        for f, op, want in tests:
            got = (x["fields"] or {}).get(f["name"])
            if got is None or not _match(f, got["value"], op, want):
                return False
        return True
    kept = [x for x in TT.current(cur, tid, kind) if passes(x)]
    rs = TT.reports(cur, tid, [x["id"] for x in kept])
    kept = TT.reported(kept, rs)
    posts = _posts(cur, tid, sorted({r["post"] for x in kept for r in rs.get(x["id"], [])}))
    views = {x["id"]: thing_view(d, x, rs.get(x["id"], []), posts) for x in kept}
    want = words(q)
    if want:   # the rows whose own fields hold every word first (newest first in each): a title only places a row
        kept = [x for x in kept if has_words(want, row_words(views[x["id"]]))]
        kept.sort(key=lambda x: not has_words(want, row_words(dict(views[x["id"]], posts=[]))))
    ents = _entities(cur, kept, rs)
    chips = entity_chips(ents, [x["id"] for x in kept])
    named, typed = words(entity), TT.fold(entity_type)
    if named or typed:
        kept = [x for x in kept if (not named or any(names_entity(named, e) for e in ents[x["id"]].values()))
                and (not typed or any(TT.fold(e["type"]) == typed for e in ents[x["id"]].values()))]
    page = kept[offset:offset + limit]
    hide = _quiet(d["fields"], [views[x["id"]] for x in kept]) - {f["name"] for f, _, _ in tests}
    return {"on": True, "track": {"id": tid, "name": t["name"]}, "kind": kind, "kinds": list(kinds),
            "about": d.get("about") or "", "fields": [{k: f[k] for k in ("name", "type", "unit", "values") if f.get(k)}
                                                     for f in d["fields"] if f["name"] not in hide],
            "filters": filters, "search": {"q": q, "entity": entity, "entity_type": entity_type}, "chips": chips,
            "count": len(kept), "things": [views[x["id"]] for x in page]}
