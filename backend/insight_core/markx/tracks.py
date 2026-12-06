"""Topic tracks: a folder described in the owner's words (mx_tracks), judged post by post by Haiku, organised into
sub-topics and sharpened by the owner's ✓ / ✗ labels (mx_labels, item kind `track`; the newest counts).

A track's active sources are its folder's; every other source is passive. `plan` (tasks.PLANNERS["track"], at most
TASKS_PER_RUN open) asks the active posts of the reading window, then the passive recent ones the prefilter passes,
then a resumable history pass over older posts, then re-asks verdicts made under an older guide (`_reask`). The
prefilter is the cosine to the track's profile (`combine`: description vector + ✓ mean - NEG_PULL x ✗ mean) at the
track's threshold (leave-one-out over the ✓ examples, `share_threshold` until MIN_EXAMPLES). Where a judged post goes
is read when the page is built (`placed`): owner labels first, an active `in` in the track, a passive `in` in
Discover by calibrated band (`discover_order`, `review_lane`), joined once its blind check (`plan_checks`) or the
labels' precision says so. Sub-topics are markx/track_subtopics.py's. Pages and suggestions are kept by the jobs
process (`keep_pages`). Only mx_* tables are written, except the owner's "make it active" (the folder's sources).
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
import unicodedata
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from psycopg import Cursor

from insight_core.db.repo_post_parts import shown_title
from insight_core.markx import finders, pairing, repo, schemas, tasks

log = logging.getLogger(__name__)

KIND = "track"
SUB_KIND = "subtopics"
DIGEST_KIND = "digest"
PLACE_KIND = "subtopic_place"
EMBED_KIND = "embed"
ITEM_KIND = "track"            # mx_labels.item_kind
MODEL = "bge-m3"
DEFAULT_THRESHOLD = 0.55       # the prefilter's bar until MIN_EXAMPLES ✓ exist, at most (and with too few posts to measure)
DEFAULT_PASS_SHARE = 0.30      # ... else the cosine that passes this share of the last SHARE_DAYS' posts, when lower
SHARE_DAYS = 30
SHARE_MIN_POSTS = 100
MIN_EXAMPLES = 5
PASS_SHARE = 0.98              # the share of the ✓ examples the threshold keeps passing
NEG_PULL = 0.5                 # how far the ✗ examples' mean pulls the profile away
TASKS_PER_RUN_ENV = "INSIGHT_TRACK_TASKS_PER_RUN"
TASKS_PER_RUN = 300            # at most this many track tasks open at once, across tracks (the history pass shares it)
HISTORY_PAGE = 2000            # posts the history pass reads a page ...
HISTORY_PAGES = 10             # ... and at most this many pages a call
MAX_UUID = "ffffffff-ffff-ffff-ffff-ffffffffffff"
HISTORY_PRIORITY = 1000        # history tasks come after the new posts' (priority = this + age in days)
REASK_DAYS = 90                # a guide change re-asks the verdicts of posts this recent ...
REASK_PER_DAY = 300            # ... at most this many a track a day (the re-ask's tasks: HISTORY_PRIORITY + age)
CHECK_GUIDE = "track-check-v3"   # the blind check of a passive `in` (the `track` kind's second guide)
CHECK_GUIDES = ("track-check-v1", "track-check-v2", CHECK_GUIDE)   # every check guide: an older one's open questions
                                                                    # are still answered, and filled as checks
# 0302: the outs a call of several tracks' questions may have judged against another track, asked again under the
# guides that name their track (track-v4, track-check-v3) by the data repair reask_track_outs (`reask_outs`)
REASK_OUTS_SINCE = datetime(2026, 11, 23, tzinfo=timezone.utc)   # when posts began to be asked for every track at once
REASK_OUTS_MAX = 20000         # questions a run of the repair adds at most (a second run takes the rest)
# The repair's tasks are ranked REPAIR_PRIORITY + their post's age (at most REPAIR_BAND - 1 days): after new posts'
# questions, before the history pass (HISTORY_PRIORITY). The planners' open-task caps (TASKS_PER_RUN, CHECK_OPEN)
# leave that band out, so a repair of thousands never stops new posts being asked, and is not held to their cap.
REPAIR_PRIORITY = 500
REPAIR_BAND = 500
EXAMPLE_SUBJECT = "post_track"   # a ✓ example asked against the description alone (`plan_examples`); no
                                 # mx_track_items row names it (its input tells it apart)
EXAMPLES_ASKED = 20            # ... the newest this many ✓ examples (the page's)
CHECK_SUBJECT = "post_track_check"
CHECK_JOIN = 0.85              # a passive `in` the check says in at this confidence or more joins the track
CHECK_RUNS = 2                 # the check is asked this many times; in only when every run says so (0256)
CHECK_OPEN = 300               # check tasks open at once, across tracks (their own cap)
CHECK_SWITCH = ("tracks", "checked_join")
RECENT_DAYS = 7                # the passive scan of new posts reads this far back each call
TEXT_CHARS = 1200              # the post's text a question shows
LINKS = 3
EXAMPLE_CHARS = 140            # an example's title (or text) as the header shows it
POS_SHOTS, NEG_SHOTS = 4, 2
CONF_EDGES = (0.9, 0.8, 0.7, 0.6, 0.5, 0.0)   # the confidence bands (their lower edges)
RANK_MIN_LABELS = 10
JOIN_MIN_LABELS = 20
JOIN_PRECISION = 0.90
JOIN_LOWER = 0.85
SUGGEST_MIN = 3
SUGGEST_SHARE = 0.10           # a suggested source's posts in the track's sphere: this share at least (lower bound)
SUGGEST_DAYS = 30
LABELS = ("in", "out")
ANSWERS = LABELS + ("undo",)
SECTION_ITEMS = 60             # items a section shows (newest first; its count says how many)
DISCOVER_ITEMS = 100
# Discover's order: confidence bands, newest first within a band (by confidence alone, old posts filled it)
DISCOVER_BANDS = (0.8, 0.6, 0.0)
# Discover is sized to review: each of the last DISCOVER_WEEKS weeks shows its DISCOVER_PER_WEEK best passive `in`s;
# the rest is the blind check's to decide (`review_lane`), so Discover holds at most DISCOVER_ITEMS, all shown.
DISCOVER_PER_WEEK = 25
DISCOVER_WEEKS = 4
def _date(p: str = "p") -> str:
    """A folder's post date: the post's own (Pairing's ordinary date), as the feed shows it."""
    return pairing.ordinary_date(p)


def tasks_per_run() -> int:
    try:
        return max(0, int(os.environ.get(TASKS_PER_RUN_ENV, TASKS_PER_RUN)))
    except ValueError:
        return TASKS_PER_RUN


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def fold_key(s: Optional[str]) -> str:
    from insight_core.markx import track_subtopics
    return track_subtopics.fold_key(s)


# ---- the track ---------------------------------------------------------------------------------------

_COLS = ("folder_id", "name", "kind", "description", "excludes", "version", "version_at", "v_hash", "has_v",
         "history_at", "history_id", "history_done_at", "stats", "created_at", "updated_at", "parent_id", "stack", "rest",
         "sort")


def _select(where: str) -> str:
    return f"""SELECT t.folder_id::text, f.name, f.kind, t.description, t.excludes, t.version, t.version_at, t.v_hash,
                      t.v IS NOT NULL, t.history_at, t.history_id::text, t.history_done_at, t.stats, t.created_at,
                      t.updated_at, t.parent_id::text, t.stack::text[], t.rest, t.sort
                 FROM mx_tracks t JOIN folders f ON f.id = t.folder_id WHERE {where}"""


def get(cur: Cursor, folder_id: Any) -> Optional[Dict[str, Any]]:
    """The track's topic row with its folder's name, or None (a plain folder, or none)."""
    cur.execute(_select("t.folder_id = %s"), (str(folder_id),))
    row = cur.fetchone()
    return dict(zip(_COLS, row)) if row else None


def described(cur: Cursor) -> List[Dict[str, Any]]:
    cur.execute(_select("t.description IS NOT NULL AND btrim(t.description) <> ''") + " ORDER BY t.created_at, t.folder_id")
    return [dict(zip(_COLS, r)) for r in cur.fetchall()]


def _clean(s: Optional[str], limit: int = 2000) -> Optional[str]:
    s = re.sub(r"[ \t]+", " ", (s or "")).strip()
    return s[:limit] or None


def material(text: Optional[str]) -> str:
    """What a description says, for "did it change": its words, folded (NFKC, case), without punctuation or spacing."""
    return " ".join(re.findall(r"\w+", unicodedata.normalize("NFKC", text or "").casefold()))


def set_topic(cur: Cursor, folder_id: Any, *, description: Optional[str], excludes: Optional[str] = None
              ) -> Dict[str, Any]:
    """Describe a track (or change it): a new description or excludes is a new version (its posts judged again, the
    history pass restarted, the description embedded again; old verdicts kept). An empty description makes it a plain
    folder again (rows kept). An edit that changes no word (`material`) keeps the version. KeyError: no such folder."""
    cur.execute("SELECT 1 FROM folders WHERE id = %s", (str(folder_id),))
    if cur.fetchone() is None:
        raise KeyError(folder_id)
    description, excludes = _clean(description), _clean(excludes)
    cur.execute("SELECT description, excludes FROM mx_tracks WHERE folder_id = %s", (str(folder_id),))
    was = cur.fetchone()
    if (was is not None and description and was[0] and (was[0], was[1]) != (description, excludes)
            and (material(was[0]), material(was[1])) == (material(description), material(excludes))):
        cur.execute("UPDATE mx_tracks SET description = %s, excludes = %s, updated_at = now() WHERE folder_id = %s",
                    (description, excludes, str(folder_id)))
        return get(cur, folder_id)
    cur.execute("""INSERT INTO mx_tracks (folder_id, description, excludes) VALUES (%s, %s, %s)
                   ON CONFLICT (folder_id) DO UPDATE
                      SET description = EXCLUDED.description, excludes = EXCLUDED.excludes,
                          version = mx_tracks.version + 1, version_at = now(), updated_at = now(),
                          history_at = NULL, history_id = NULL, history_done_at = NULL
                    WHERE (mx_tracks.description, mx_tracks.excludes)
                          IS DISTINCT FROM (EXCLUDED.description, EXCLUDED.excludes)""",
                (str(folder_id), description, excludes))
    return get(cur, folder_id)


def is_topic(track: Optional[Dict[str, Any]]) -> bool:
    return bool(track and (track.get("description") or "").strip())


# ---- the description's vector ------------------------------------------------------------------------

def embed_text(track: Dict[str, Any]) -> str:
    """What the description's `embed` task asks: the track's name and what belongs, on one line."""
    return re.sub(r"\s+", " ", f"{track['name']}: {track.get('description') or ''}").strip()


def plan_vectors(cur: Cursor, **_kw: Any) -> int:
    """An `embed` task (subject 'track', a = the folder, leased first) for each described track whose description
    has no vector yet: how many were added. A text another task already embedded gets its vector copied."""
    schemas.ensure_guides(cur)
    guide = schemas.KINDS[EMBED_KIND].guide
    added = 0
    for t in described(cur):
        text = embed_text(t)
        h = _sha(text)
        if t["has_v"] and t["v_hash"] == h:
            continue
        task_id, new = repo.add_task(cur, kind=EMBED_KIND, guide=guide, subject_kind="track", input=text,
                                     a=t["folder_id"], priority=-1)
        if new:
            added += 1
            continue
        task = repo.get_task(cur, task_id)
        if task["status"] != "answered":
            continue
        if task["subject_kind"] == "track":     # another track with the same words
            cur.execute("""UPDATE mx_tracks SET v = s.v, v_hash = s.v_hash FROM mx_tracks s
                            WHERE mx_tracks.folder_id = %s AND s.v_hash = %s AND s.v IS NOT NULL""", (t["folder_id"], h))
        else:                                   # a post with the same text
            cur.execute("""UPDATE mx_tracks SET v = e.v, v_hash = %s FROM mx_embeddings e
                            WHERE mx_tracks.folder_id = %s AND e.post_id = %s AND e.model = %s""",
                        (h, t["folder_id"], task["a"], MODEL))
    return added


MEMBER_VECTORS = 500   # posts in topic tracks with no vector, embedded at most this many a planner call


def plan_member_vectors(cur: Cursor, *, limit: int = MEMBER_VECTORS) -> int:
    """An `embed` task for each post in a topic track (placed or joined) with no vector and none asked, whatever the
    reading window (track_subtopics clusters the vectors). How many were added."""
    from insight_core.markx import embed
    cur.execute("""SELECT DISTINCT k.post_id::text FROM mx_track_places k JOIN posts p ON p.id = k.post_id
                    WHERE k.place IN ('track', 'joined')
                      AND NOT EXISTS (SELECT 1 FROM mx_embeddings e WHERE e.post_id = k.post_id AND e.model = %(m)s)
                      AND NOT EXISTS (SELECT 1 FROM mx_tasks t WHERE t.kind = 'embed' AND t.a = k.post_id
                                         AND t.status <> 'answered')
                      AND NOT EXISTS (SELECT 1 FROM mx_embed_skips s WHERE s.post_id = k.post_id
                                         AND s.text_version = %(v)s)
                    LIMIT %(limit)s""", {"m": MODEL, "v": embed.TEXT_VERSION, "limit": limit})
    added = 0
    for (pid,) in cur.fetchall():
        added += bool(embed.embed_task(cur, pid, priority=-1)[1])
    return added


def store_vector(cur: Cursor, task: Dict[str, Any], vector: Sequence[float]) -> None:
    """An embed task of subject 'track' answered (embed.store): the description's vector, for the text it asked."""
    cur.execute("UPDATE mx_tracks SET v = %s::halfvec, v_hash = %s WHERE folder_id = %s",
                (repo.vector_text(vector), task["input_hash"], task["a"]))


# ---- vectors (plain Python: a profile reads a few vectors) ---------------------------------------------

def _parse(text: Optional[str]) -> Optional[List[float]]:
    if not text:
        return None
    return [float(x) for x in text.strip("[]").split(",")]


def _norm(v: Sequence[float]) -> float:
    return math.sqrt(sum(x * x for x in v))


def _unit(v: Sequence[float]) -> Optional[List[float]]:
    n = _norm(v)
    return [x / n for x in v] if n > 1e-9 else None


def _dot(a: Sequence[float], b: Sequence[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


def _mean(vs: Sequence[Sequence[float]]) -> List[float]:
    n = len(vs)
    return [sum(col) / n for col in zip(*vs)]


def combine(desc: Optional[Sequence[float]], pos: Sequence[Sequence[float]], neg: Sequence[Sequence[float]]
            ) -> Optional[List[float]]:
    """The profile: the description's vector + the ✓ mean - NEG_PULL x the ✗ mean, scaled to length 1 (None when
    there is neither a description vector nor a ✓ example)."""
    if desc is None and not pos:
        return None
    dims = len(desc) if desc is not None else len(pos[0])
    u = list(desc) if desc is not None else [0.0] * dims
    if pos:
        u = [a + b for a, b in zip(u, _mean(pos))]
    if neg:
        u = [a - NEG_PULL * b for a, b in zip(u, _mean(neg))]
    return _unit(u)


def threshold_for(scores: Sequence[float], default: float = DEFAULT_THRESHOLD) -> float:
    """The bar that keeps PASS_SHARE of the ✓ examples' scores passing (default until MIN_EXAMPLES)."""
    if len(scores) < MIN_EXAMPLES:
        return default
    s = sorted(scores)
    k = int(math.floor((1 - PASS_SHARE) * len(s) + 1e-9))
    return math.floor(s[k] * 10000) / 10000


def loo_scores(desc: Optional[Sequence[float]], pos: Sequence[Sequence[float]], neg: Sequence[Sequence[float]]
               ) -> List[float]:
    """Each ✓ example's cosine to the profile made without it."""
    out = []
    for i, p in enumerate(pos):
        prof = combine(desc, [q for j, q in enumerate(pos) if j != i], neg)
        if prof is not None:
            out.append(_dot(_unit(p) or p, prof))
    return out


# ---- the owner's labels (the examples) ---------------------------------------------------------------

def labels(cur: Cursor, folder_id: Any) -> Dict[str, Tuple[str, datetime]]:
    """{post id: (in | out, when)}: the owner's newest label per post for this track (an undo takes it back)."""
    cur.execute("""SELECT DISTINCT ON (a) a::text, answer, created_at FROM mx_labels
                    WHERE item_kind = %s AND labeller = 'owner' AND b = %s
                    ORDER BY a, created_at DESC, ctid DESC""", (ITEM_KIND, str(folder_id)))
    return {a: (ans, at) for a, ans, at in cur.fetchall() if ans in LABELS}


def examples(cur: Cursor, folder_id: Any) -> Dict[str, List[str]]:
    """{"in": [post ids], "out": [post ids]}, newest label first."""
    got = sorted(labels(cur, folder_id).items(), key=lambda kv: kv[1][1], reverse=True)
    return {"in": [p for p, (a, _) in got if a == "in"], "out": [p for p, (a, _) in got if a == "out"]}


# A ✓ example that clashes with the track's description misleads the judge: each of the newest EXAMPLES_ASKED is asked
# once per description against the description alone; one that does not fit is flagged on the page, never removed.

def example_questions(cur: Cursor, track: Dict[str, Any], ids: Sequence[str],
                      posts: Dict[str, tasks.Post]) -> Dict[str, str]:
    """{example post: its question}: the track's header without examples, and the post."""
    head = header(cur, track, {"in": [], "out": []})
    return {pid: track_input(head, posts[pid]) for pid in ids if pid in posts}


def plan_examples(cur: Cursor, ts: Sequence[Dict[str, Any]]) -> int:
    """An example-fit question for each ✓ example not asked under the track's current description yet (read first: a
    plan with nothing new writes nothing). Tasks added."""
    schemas.ensure_guides(cur)
    guide = schemas.KINDS[KIND].guide
    added = 0
    for t in ts:
        ids = examples(cur, t["folder_id"])["in"][:EXAMPLES_ASKED]
        if not ids:
            continue
        posts = tasks.load_posts(cur, ids)
        qs = example_questions(cur, t, ids, posts)
        asked = repo.tasks_for(cur, kind=KIND, guide=guide, inputs=qs.values())
        for pid, q in qs.items():
            if q not in asked:
                _, new = repo.add_task(cur, kind=KIND, guide=guide, subject_kind=EXAMPLE_SUBJECT, input=q,
                                       a=pid, b=t["folder_id"], priority=0)
                added += new
    return added


def misleading_examples(cur: Cursor, track: Dict[str, Any], ids: Sequence[str],
                        posts: Dict[str, tasks.Post]) -> List[Dict[str, Any]]:
    """The ✓ examples (of `ids`) the judge, asked against the description alone, says do not fit: [{post_id, title,
    why, subject}], in `ids`' order. An example not answered yet is not flagged."""
    qs = example_questions(cur, track, ids, posts)
    got = repo.tasks_for(cur, kind=KIND, guide=schemas.KINDS[KIND].guide, inputs=qs.values())
    out = []
    for pid, q in qs.items():
        task = got.get(q)
        ans = _answered_verdict(cur, task["id"]) if task else None
        if ans and not (ans[1].get("in") and ans[1].get("fits", True)):
            p = posts[pid]
            out.append({"post_id": pid, "title": p.title or p.text[:EXAMPLE_CHARS], "why": ans[1].get("why"),
                        "subject": ans[1].get("subject")})
    return out


def _vectors(cur: Cursor, ids: Sequence[str]) -> Dict[str, List[float]]:
    if not ids:
        return {}
    cur.execute("SELECT post_id::text, v::text FROM mx_embeddings WHERE model = %s AND post_id = ANY(%s::uuid[])",
                (MODEL, list(ids)))
    return {p: _parse(v) for p, v in cur.fetchall()}


def profile(cur: Cursor, track: Dict[str, Any], ex: Optional[Dict[str, List[str]]] = None) -> Dict[str, Any]:
    """{vector (None: no profile yet), threshold, pos, neg, description (whether its vector is in)}."""
    ex = ex if ex is not None else examples(cur, track["folder_id"])
    desc = None
    if track.get("has_v") and track.get("v_hash") == _sha(embed_text(track)):
        cur.execute("SELECT v::text FROM mx_tracks WHERE folder_id = %s", (track["folder_id"],))
        desc = _parse(cur.fetchone()[0])
    vs = _vectors(cur, ex["in"] + ex["out"])
    pos = [vs[p] for p in ex["in"] if p in vs]
    neg = [vs[p] for p in ex["out"] if p in vs]
    vec = combine(desc, pos, neg)
    thr = DEFAULT_THRESHOLD
    if vec is not None:
        default = share_threshold(cur, vec) if len(pos) < MIN_EXAMPLES else DEFAULT_THRESHOLD
        thr = threshold_for(loo_scores(desc, pos, neg), default=default)
    return {"vector": vec, "threshold": thr, "pos": len(pos), "neg": len(neg), "description": desc is not None}


def share_threshold(cur: Cursor, vec: Sequence[float], *, share: float = DEFAULT_PASS_SHARE,
                    now: Optional[datetime] = None) -> float:
    """The default bar: the cosine at which `share` of the last SHARE_DAYS' embedded posts pass, at most
    DEFAULT_THRESHOLD; DEFAULT_THRESHOLD with fewer than SHARE_MIN_POSTS posts (measured: plan/issues/0145)."""
    cur.execute(f"""SELECT count(*), percentile_disc(%s) WITHIN GROUP (ORDER BY 1 - (e.v <=> %s::halfvec))
                      FROM posts p JOIN mx_embeddings e ON e.post_id = p.id AND e.model = %s
                     WHERE {_date()} >= COALESCE(%s, now()) - make_interval(days => %s)""",
                (1 - share, repo.vector_text(vec), MODEL, now, SHARE_DAYS))
    n, cut = cur.fetchone()
    if n < SHARE_MIN_POSTS or cut is None:
        return DEFAULT_THRESHOLD
    return min(DEFAULT_THRESHOLD, math.floor(float(cut) * 10000) / 10000)


# ---- the question ------------------------------------------------------------------------------------

def _example_line(p: tasks.Post) -> str:
    t = p.title or p.text
    t = re.sub(r"\s+", " ", t or "").strip()
    return "- " + (t[:EXAMPLE_CHARS] + ("…" if len(t) > EXAMPLE_CHARS else ""))


def locked_names(cur: Cursor, folder_id: Any) -> List[str]:
    from insight_core.markx import track_subtopics
    return track_subtopics.locked_names(cur, folder_id)


def header(cur: Cursor, track: Dict[str, Any], ex: Optional[Dict[str, List[str]]] = None) -> str:
    """The track's part of a question: name, what belongs, what doesn't, the locked sub-topics, the newest examples."""
    ex = ex if ex is not None else examples(cur, track["folder_id"])
    pos, neg = ex["in"][:POS_SHOTS], ex["out"][:NEG_SHOTS]
    posts = tasks.load_posts(cur, pos + neg)
    lines = [f"TRACK: {track['name']}", f"Belongs: {track['description']}"]
    if track.get("excludes"):
        lines.append(f"Not: {track['excludes']}")
    from insight_core.markx import track_subtracks
    lines += track_subtracks.header_lines(cur, track)   # v10.42: a sub-track's parent, the reader's stack
    subs = locked_names(cur, track["folder_id"])
    if subs:
        lines.append("Sub-topics: " + "; ".join(subs))
    shown_pos = [posts[p] for p in pos if p in posts]
    shown_neg = [posts[p] for p in neg if p in posts]
    if shown_pos:
        lines.append("Marked in by the reader:")
        lines += [_example_line(p) for p in shown_pos]
    if shown_neg:
        lines.append("Marked out by the reader:")
        lines += [_example_line(p) for p in shown_neg]
    return "\n".join(lines)


def track_input(head: str, p: tasks.Post) -> str:
    return head + "\n\nPOST\n" + tasks.post_block(p, LINKS, TEXT_CHARS)


# ---- planning ----------------------------------------------------------------------------------------

def _age(at: Optional[datetime], now: datetime) -> int:
    if at is None:
        return 0
    return max(0, int((now - at).total_seconds() // 86400))


def _answered_verdict(cur: Cursor, task_id: Any) -> Optional[Tuple[Any, Dict[str, Any]]]:
    cur.execute("""SELECT id, answer FROM mx_calls WHERE task_id = %s AND valid ORDER BY created_at, ctid LIMIT 1""",
                (task_id,))
    row = cur.fetchone()
    return (row[0], row[1] or {}) if row else None


# a row takes its task's first valid answer: a row with no verdict, or one whose verdict is an earlier task's (`_reask`)
_NOT_ITS_TASKS = """(verdict IS NULL OR call_id IS NULL
                     OR NOT EXISTS (SELECT 1 FROM mx_calls c WHERE c.id = mx_track_items.call_id
                                       AND c.task_id = mx_track_items.task_id))"""


def _fill(cur: Cursor, where: str, params: Sequence[Any], call_id: Any, answer: Dict[str, Any]) -> int:
    cur.execute(f"""UPDATE mx_track_items SET verdict = %s, confidence = %s, subtopic = %s, why = %s, call_id = %s,
                                             answered_at = now()
                     WHERE {_NOT_ITS_TASKS} AND {where}""",
                (bool(answer.get("in")), float(answer.get("confidence") or 0), _clean(answer.get("subtopic"), 80),
                 _clean(answer.get("why"), schemas.TRACK_WHY_CHARS), call_id, *params))
    return cur.rowcount


def _ask(cur: Cursor, track: Dict[str, Any], head: str, p: tasks.Post, *, origin: str, cos: Optional[float],
         priority: int, found_by: Optional[Sequence[str]] = None, score: Optional[float] = None) -> bool:
    """One post's question for the track, and its row (a passive one with the finders that found it): whether a task
    was added."""
    schemas.ensure_guides(cur)
    task_id, new = repo.add_task(cur, kind=KIND, guide=schemas.KINDS[KIND].guide, subject_kind="post_track",
                                 input=track_input(head, p), a=p.id, b=track["folder_id"], priority=priority)
    cur.execute("""INSERT INTO mx_track_items (track_id, post_id, version, task_id, origin, cos, found_by, score)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING""",
                (track["folder_id"], p.id, track["version"], task_id, origin, cos,
                 list(found_by) if found_by else None, score))
    if not new:
        got = _answered_verdict(cur, task_id)
        if got:
            _fill(cur, "track_id = %s AND post_id = %s AND version = %s", (track["folder_id"], p.id, track["version"]),
                  got[0], got[1])
    return new


def open_tasks(cur: Cursor) -> int:
    # a scout's test-read items (subject 'scout_item') have their own budget, never this cap's
    cur.execute(f"""SELECT count(*) FROM mx_tasks WHERE kind = %s AND status IN ('open', 'leased')
                        AND subject_kind = 'post_track' AND {_NOT_REPAIR}""", (KIND,))
    return cur.fetchone()[0]


# a planner's cap counts its own tasks, never the repair's (REPAIR_PRIORITY's band)
_NOT_REPAIR = f"NOT (priority >= {REPAIR_PRIORITY} AND priority < {REPAIR_PRIORITY + REPAIR_BAND})"


def _active_rows(cur: Cursor, track: Dict[str, Any], *, days: Optional[int], limit: int, now: datetime):
    cur.execute(f"""SELECT p.id::text, {_date()} FROM posts p
                     WHERE p.source_id IN (SELECT source_id FROM source_folders WHERE folder_id = %(t)s)
                       AND (%(days)s::int IS NULL OR {_date()} >= %(now)s - make_interval(days => %(days)s))
                       AND NOT EXISTS (SELECT 1 FROM mx_track_items i
                                        WHERE i.track_id = %(t)s AND i.post_id = p.id AND i.version = %(v)s)
                     ORDER BY {_date()} DESC, p.id DESC LIMIT %(limit)s""",
                {"t": track["folder_id"], "days": days, "now": now, "v": track["version"], "limit": limit})
    return cur.fetchall()


def _recent(cur: Cursor, track: Dict[str, Any], prep: Dict[str, Any], *, limit: int, now: datetime):
    """The passive posts of the last RECENT_DAYS: (scanned, passed, [scored post] to ask, in finders.order_key's
    order). It overlaps the history pass on purpose: a post dated before the version but stored after is still read.
    The pages the owner saved and the track never asked are read too, whatever their date (finders.saved_unasked)."""
    rows = finders.score(cur, track, prep, since=now - timedelta(days=RECENT_DAYS), until=now)
    if "saved" in set(prep.get("on") or finders.FINDERS):
        seen = {d["post_id"] for d in rows}
        extra = [p for p in finders.saved_unasked(cur, track) if p not in seen]
        rows += finders.score(cur, track, prep, ids=extra) if extra else []
    hits = [d for d in rows if d["fired"]]
    have = _has_item(cur, track, [d["post_id"] for d in hits]) | finders.labelled(prep)
    todo = sorted((d for d in hits if d["post_id"] not in have), key=finders.order_key, reverse=True)
    return len(rows), len(hits), todo[:max(0, limit)]


def _history_page(cur: Cursor, track: Dict[str, Any]):
    """The history pass's next page: [(id, at, has a vector, active)], newest first, before the cursor (or the
    version's start)."""
    at, pid = track.get("history_at"), track.get("history_id")
    cur.execute(f"""SELECT p.id::text, {_date()}, e.post_id IS NOT NULL,
                           p.source_id IN (SELECT source_id FROM source_folders WHERE folder_id = %(t)s)
                      FROM posts p LEFT JOIN mx_embeddings e ON e.post_id = p.id AND e.model = %(model)s
                     WHERE {_date()} IS NOT NULL
                       AND ({_date()}, p.id) < (%(at)s::timestamptz, %(id)s::uuid)
                     ORDER BY {_date()} DESC, p.id DESC LIMIT %(limit)s""",
                {"t": track["folder_id"], "model": MODEL, "at": at or track["version_at"],
                 "id": pid if at else MAX_UUID, "limit": HISTORY_PAGE})
    return cur.fetchall()


def _has_item(cur: Cursor, track: Dict[str, Any], ids: Sequence[str]) -> set:
    if not ids:
        return set()
    cur.execute("SELECT post_id::text FROM mx_track_items WHERE track_id = %s AND version = %s AND post_id = ANY(%s::uuid[])",
                (track["folder_id"], track["version"], list(ids)))
    return {r[0] for r in cur.fetchall()}


def _history(cur: Cursor, t: Dict[str, Any], prep: Dict[str, Any], head: str, *, budget: int, now: datetime
             ) -> Tuple[int, int, int, int]:
    """The history pass's next stretch: at most `budget` tasks and HISTORY_PAGES pages, the cursor kept after each
    post read (a stop at the cap resumes there); done when a page comes back short. A post is asked when a finder
    fires for it. (planned, scanned, passed, posts with no vector yet)."""
    n = scanned = passed = unembedded = 0
    for _page in range(HISTORY_PAGES):
        page = _history_page(cur, t)
        # a passive post with no vector is scored too (an ALWAYS finder may put it up)
        scored = {d["post_id"]: d for d in finders.score(cur, t, prep, ids=[r[0] for r in page if not r[3]])}
        hits = [pid for pid, d in scored.items() if d["fired"]]
        have = _has_item(cur, t, hits) | finders.labelled(prep)
        posts = tasks.load_posts(cur, [p for p in hits if p not in have])
        last, full = None, False
        for pid, at, embedded, active in page:
            if n >= budget:
                full = True
                break
            scanned += 1
            unembedded += not embedded
            d = scored.get(pid)
            if d is not None and d["fired"]:
                passed += 1
                p = posts.get(pid)
                if pid not in have and p is not None and _ask(
                        cur, t, head, p, origin="passive", cos=d["desc"], priority=HISTORY_PRIORITY + _age(at, now),
                        found_by=d["fired"], score=d["probe"]):
                    n += 1
            last = (at, pid)
        if last:
            t["history_at"], t["history_id"] = last
            cur.execute("UPDATE mx_tracks SET history_at = %s, history_id = %s WHERE folder_id = %s",
                        (last[0], last[1], t["folder_id"]))
        if full:
            break
        if len(page) < HISTORY_PAGE:
            cur.execute("UPDATE mx_tracks SET history_done_at = now() WHERE folder_id = %s", (t["folder_id"],))
            t["history_done_at"] = now
            break
    return n, scanned, passed, unembedded


def _reask(cur: Cursor, t: Dict[str, Any], head: str, skip: set, *, budget: int, now: datetime) -> int:
    """The current description's verdicts answered under an older guide, of posts of the last REASK_DAYS, asked once
    more under the current guide (`in`s first, then newest; at most `budget` and what is left of REASK_PER_DAY). The
    row's task becomes the new one, the old goes to `asked_before`; the old verdict stays until the new task's first
    valid answer (`_fill`). A post the owner labelled (`skip`) is not asked. How many tasks were added."""
    schemas.ensure_guides(cur)
    guide = schemas.KINDS[KIND].guide
    cur.execute("SELECT count(*) FROM mx_track_items WHERE track_id = %s AND reasked_at >= %s",
                (t["folder_id"], now - timedelta(days=1)))
    left = min(budget, REASK_PER_DAY - cur.fetchone()[0])
    if left <= 0:
        return 0
    cur.execute(f"""SELECT i.post_id::text, {_date()}, i.task_id FROM mx_track_items i
                      JOIN mx_tasks k ON k.id = i.task_id JOIN posts p ON p.id = i.post_id
                     WHERE i.track_id = %(t)s AND i.version = %(v)s AND i.verdict IS NOT NULL AND k.guide <> %(g)s
                       AND {_date()} >= %(since)s AND NOT (i.post_id = ANY(%(skip)s::uuid[]))
                     ORDER BY i.verdict DESC, {_date()} DESC, p.id DESC LIMIT %(limit)s""",
                {"t": t["folder_id"], "v": t["version"], "g": guide, "since": now - timedelta(days=REASK_DAYS),
                 "skip": sorted(skip), "limit": left})
    rows = cur.fetchall()
    posts = tasks.load_posts(cur, [r[0] for r in rows])
    n = 0
    for pid, at, old in rows:
        p = posts.get(pid)
        if p is None:
            continue
        task_id, new = repo.add_task(cur, kind=KIND, guide=guide, subject_kind="post_track", input=track_input(head, p),
                                     a=p.id, b=t["folder_id"], priority=HISTORY_PRIORITY + _age(at, now))
        cur.execute("""UPDATE mx_track_items
                          SET task_id = %s, asked_before = array_append(COALESCE(asked_before, '{}'), %s), reasked_at = %s
                        WHERE track_id = %s AND post_id = %s AND version = %s""",
                    (task_id, old, now, t["folder_id"], pid, t["version"]))
        n += new
        if not new:   # the same question already asked under the new guide (a repost's): its answer, when it has one
            got = _answered_verdict(cur, task_id)
            if got:
                _fill(cur, "track_id = %s AND post_id = %s AND version = %s", (t["folder_id"], pid, t["version"]),
                      got[0], got[1])
    return n


def _repair_priority(at: Optional[datetime], now: datetime) -> int:
    return REPAIR_PRIORITY + min(_age(at, now), REPAIR_BAND - 1)


# the rows the repair asks again: the current description's, of a judged track (a rest sub-track asks nothing), not
# labelled by the owner (the label decides), newest answer first
_REASK_OUTS_FROM = """FROM mx_track_items i
                      JOIN mx_tracks t ON t.folder_id = i.track_id AND t.version = i.version AND NOT COALESCE(t.rest, false)
                       AND t.description IS NOT NULL AND btrim(t.description) <> ''
                      JOIN posts p ON p.id = i.post_id"""
_NOT_LABELLED = """NOT EXISTS (SELECT 1 FROM mx_labels l WHERE l.item_kind = %(k)s AND l.labeller = 'owner'
                                  AND l.b = i.track_id AND l.a = i.post_id)"""


def reask_outs(cur: Cursor, *, since: datetime = REASK_OUTS_SINCE, limit: int = REASK_OUTS_MAX,
               now: Optional[datetime] = None) -> Dict[str, Any]:
    """0302 (the data repair reask_track_outs): every `out` answered since `since`, of every track, asked again under
    the guides that name their track: the judge's under KINDS["track"].guide (track-v4), the blind check's under
    CHECK_GUIDE (track-check-v3). Outs only, newest first, at most `limit` in all (judge outs first); `_reask`'s order
    (ins first) and its cap a track a day do not apply, and neither do the planners' open-task caps (REPAIR_PRIORITY).

    Nothing is deleted and no verdict is cleared: a judge row's task becomes the new one (the old goes to
    `asked_before`) and its old verdict stays until the new task's first valid answer (`_fill`); a check row's
    check_task_id becomes the new one and its old check stays until the new task settles (`_fill_check`). A row
    already asked under the new guide is not asked again, so a second run takes only what the first left. A question
    already answered under the new guide gives its answer at once. {judge, checks, added, held, sample}."""
    now = now or datetime.now(timezone.utc)
    schemas.ensure_guides(cur)
    guide = schemas.KINDS[KIND].guide
    cur.execute(f"""SELECT i.track_id::text, i.post_id::text, {_date()}, i.task_id, i.why
                      {_REASK_OUTS_FROM} JOIN mx_tasks k ON k.id = i.task_id
                     WHERE i.verdict = false AND i.answered_at >= %(since)s AND k.kind = %(kind)s AND k.guide <> %(g)s
                       AND {_NOT_LABELLED}
                     ORDER BY i.answered_at DESC, i.post_id LIMIT %(n)s""",
                {"since": since, "kind": KIND, "g": guide, "k": ITEM_KIND, "n": max(0, limit)})
    judged = cur.fetchall()
    cur.execute(f"""SELECT i.track_id::text, i.post_id::text, {_date()}, i.check_task_id, i.check_why
                      {_REASK_OUTS_FROM} JOIN mx_tasks ck ON ck.id = i.check_task_id
                     WHERE i.verdict AND i.check_in = false AND i.checked_at >= %(since)s AND ck.guide <> %(g)s
                       AND p.source_id NOT IN (SELECT source_id FROM source_folders WHERE folder_id = i.track_id)
                       AND {_NOT_LABELLED}
                     ORDER BY i.checked_at DESC, i.post_id LIMIT %(n)s""",
                {"since": since, "g": CHECK_GUIDE, "k": ITEM_KIND, "n": max(0, limit - len(judged))})
    checked = cur.fetchall()
    heads: Dict[str, Optional[Tuple[Dict[str, Any], str]]] = {}

    def head_of(track_id: str) -> Optional[Tuple[Dict[str, Any], str]]:
        if track_id not in heads:
            t = get(cur, track_id)
            heads[track_id] = (t, header(cur, t)) if t else None
        return heads[track_id]

    posts = tasks.load_posts(cur, sorted({r[1] for r in judged} | {r[1] for r in checked}))
    out: Dict[str, Any] = {"judge": 0, "checks": 0, "added": 0, "held": 0, "sample": []}
    ids: List[Any] = []
    for track_id, pid, at, old, why in judged:
        th, p = head_of(track_id), posts.get(pid)
        if th is None or p is None:
            continue
        t, head = th
        task_id, new = repo.add_task(cur, kind=KIND, guide=guide, subject_kind="post_track", input=track_input(head, p),
                                     a=p.id, b=track_id, priority=_repair_priority(at, now))
        cur.execute("""UPDATE mx_track_items
                          SET task_id = %s, asked_before = array_append(COALESCE(asked_before, '{}'), %s), reasked_at = %s
                        WHERE track_id = %s AND post_id = %s AND version = %s""",
                    (task_id, old, now, track_id, pid, t["version"]))
        out["judge"] += 1
        out["added"] += new
        ids.append(task_id)
        if len(out["sample"]) < 10:
            out["sample"].append({"track_id": track_id, "post_id": pid, "kind": "judge", "why": why})
        if not new:
            got = _answered_verdict(cur, task_id)
            if got:
                _fill(cur, "track_id = %s AND post_id = %s AND version = %s", (track_id, pid, t["version"]),
                      got[0], got[1])
    for track_id, pid, at, _old, why in checked:
        th, p = head_of(track_id), posts.get(pid)
        if th is None or p is None:
            continue
        t, head = th
        task_id, new = repo.add_task(cur, kind=KIND, guide=CHECK_GUIDE, subject_kind=CHECK_SUBJECT,
                                     input=track_input(head, p), a=p.id, b=track_id, priority=_repair_priority(at, now))
        cur.execute("UPDATE mx_track_items SET check_task_id = %s WHERE track_id = %s AND post_id = %s AND version = %s",
                    (task_id, track_id, pid, t["version"]))
        out["checks"] += 1
        out["added"] += new
        ids.append(task_id)
        if len(out["sample"]) < 10:
            out["sample"].append({"track_id": track_id, "post_id": pid, "kind": "check", "why": why})
        if not new:
            got = _answered_verdict(cur, task_id)
            if got:
                _fill_check(cur, task_id, got[1])
    if ids:
        cur.execute("SELECT count(*) FROM mx_tasks WHERE id = ANY(%s) AND hold IS NOT NULL", (ids,))
        out["held"] = cur.fetchone()[0]
    return out


def _stat(acc: Dict[str, Any], phase: str, **counts: int) -> None:
    d = acc.setdefault(phase, {})
    for k, v in counts.items():
        d[k] = d.get(k, 0) + v


def plan(cur: Cursor, *, cap: Optional[int] = None, now: Optional[datetime] = None, days: Any = tasks.SETTING,
         **_kw: Any) -> int:
    """The track tasks to ask (tasks.PLANNERS["track"]): active posts, then passive recent ones, the history pass and
    the re-ask, while fewer than `cap` (TASKS_PER_RUN) are open; each phase shares what is left among the tracks. How
    many tasks were added. Each track's counts go to mx_tracks.stats."""
    now = now or datetime.now(timezone.utc)
    cap = tasks_per_run() if cap is None else cap
    room = cap - open_tasks(cur)
    ts = described(cur)
    checked = plan_checks(cur, ts, now=now) if ts else 0   # its own cap, never the judge's
    checked += plan_examples(cur, ts) if ts else 0
    if room <= 0 or not ts:
        return checked
    if days is tasks.SETTING:
        days = tasks.reading_window(cur)
    added = 0
    stats: Dict[str, Dict[str, Any]] = {t["folder_id"]: {} for t in ts}
    heads: Dict[str, str] = {}
    profs: Dict[str, Dict[str, Any]] = {}
    exs = {t["folder_id"]: examples(cur, t["folder_id"]) for t in ts}
    cache: Dict[Any, int] = {}   # the window's counts, read once for every track's ✓ items
    finders.prefetch(cur, {p for ex in exs.values() for p in ex.get("in") or []}, now=now, cache=cache)
    for t in ts:
        ex = exs[t["folder_id"]]
        heads[t["folder_id"]] = header(cur, t, ex)
        profs[t["folder_id"]] = finders.prepare(cur, t, ex, now=now, cache=cache)   # the finders, their bar, the classifier

    def share(left: int, k: int) -> int:
        return max(1, -(-left // max(1, k)))

    # v10.42: a sub-track's posts are its parent's (track_subtracks): its own phase, after the top tracks' active one
    from insight_core.markx import track_subtracks
    subs = [t for t in ts if track_subtracks.is_sub(t)]
    ts = [t for t in ts if not track_subtracks.is_sub(t)]
    # 1. active: the reading window, newest first
    for k, t in enumerate(ts):
        left = room - added
        if left <= 0:
            break
        rows = _active_rows(cur, t, days=days, limit=share(left, len(ts) - k), now=now)
        posts = tasks.load_posts(cur, [r[0] for r in rows])
        n = 0
        for pid, at in rows:
            p = posts.get(pid)
            if p is not None and _ask(cur, t, heads[t["folder_id"]], p, origin="active", cos=None, priority=_age(at, now)):
                n += 1
        added += n
        _stat(stats[t["folder_id"]], "active", planned=n)
    # 1b. v10.42: sub-tracks: a judged one asks its parent's posts (with a stack: those touching it); a rest one
    # copies its parent's verdicts (no question)
    for k, t in enumerate(subs):
        if t.get("rest"):
            _stat(stats[t["folder_id"]], "sub", copied=track_subtracks.plan_rest(cur, t))
            continue
        left = room - added
        rows = track_subtracks.candidates(cur, t, limit=share(left, len(subs) - k) if left > 0 else 0)
        posts = tasks.load_posts(cur, [r[0] for r in rows])
        n = 0
        for pid, at in rows:
            p = posts.get(pid)
            if p is not None and _ask(cur, t, heads[t["folder_id"]], p, origin="active", cos=None, priority=_age(at, now)):
                n += 1
        added += n
        _stat(stats[t["folder_id"]], "sub", planned=n)
    # 2. passive, recent
    for k, t in enumerate(ts):
        prof = profs[t["folder_id"]]
        if not prof["ready"]:
            continue
        left = room - added
        scanned, passed, rows = _recent(cur, t, prof, limit=max(0, share(left, len(ts) - k)) if left > 0 else 0, now=now)
        posts = tasks.load_posts(cur, [d["post_id"] for d in rows])
        n = 0
        for d in rows:
            p = posts.get(d["post_id"])
            if p is not None and _ask(cur, t, heads[t["folder_id"]], p, origin="passive", cos=d["desc"],
                                      priority=_age(d["at"], now), found_by=d["fired"], score=d["probe"]):
                n += 1
        added += n
        _stat(stats[t["folder_id"]], "recent", scanned=scanned, passed=passed, planned=n)
    # 3. passive, history (once a version, resumable)
    for k, t in enumerate(ts):
        prof = profs[t["folder_id"]]
        if not prof["ready"] or t.get("history_done_at") is not None:
            continue
        budget = share(room - added, len(ts) - k) if room - added > 0 else 0
        if budget <= 0:
            break
        n, scanned, passed, unembedded = _history(cur, t, prof, heads[t["folder_id"]], budget=budget, now=now)
        added += n
        _stat(stats[t["folder_id"]], "history", scanned=scanned, passed=passed, planned=n, unembedded=unembedded)
    # 4. the verdicts made under an older guide, asked once more (newest first, a cap a day)
    for k, t in enumerate(ts):
        budget = share(room - added, len(ts) - k) if room - added > 0 else 0
        if budget <= 0:
            break
        ex = exs[t["folder_id"]]
        n = _reask(cur, t, heads[t["folder_id"]], set(ex["in"]) | set(ex["out"]), budget=budget, now=now)
        added += n
        if n:
            _stat(stats[t["folder_id"]], "reask", planned=n)
    for t in ts + subs:
        s = stats[t["folder_id"]]
        if not s:
            continue
        cur.execute("SELECT stats FROM mx_tracks WHERE folder_id = %s", (t["folder_id"],))
        old = cur.fetchone()[0] or {}
        totals = old.get("totals") or {}
        for phase, d in s.items():
            for key, v in d.items():
                totals[f"{phase}_{key}"] = totals.get(f"{phase}_{key}", 0) + v
        new = {"last": {"at": now.isoformat(), "threshold": profs[t["folder_id"]]["bar"], **s}, "totals": totals}
        cur.execute("UPDATE mx_tracks SET stats = %s::jsonb WHERE folder_id = %s",
                    (json.dumps(new), t["folder_id"]))
        log.info("track %s: %s", t["folder_id"], s)
    return added + checked


# ---- answers -----------------------------------------------------------------------------------------

def after_answer(cur: Cursor, task: Dict[str, Any], call_id: Any, answer: Dict[str, Any]) -> None:
    """tasks.record's part: a track verdict fills its items (every post sharing the task); a sub-topics naming answer
    goes to track_subtopics."""
    if task["kind"] == KIND and task.get("guide") in CHECK_GUIDES:   # a blind check's answer
        _fill_check(cur, task["id"], answer)
    elif task["kind"] == KIND:
        _fill(cur, "task_id = %s", (task["id"],), call_id, answer)
    elif task["kind"] in (SUB_KIND, DIGEST_KIND, PLACE_KIND):
        from insight_core.markx import track_subtopics
        track_subtopics.after_answer(cur, task, call_id, answer)


# ---- sub-topics: markx/track_subtopics.py ------------------------------------------------------------

def subtopics(cur: Cursor, folder_id: Any) -> List[Dict[str, Any]]:
    from insight_core.markx import track_subtopics
    return track_subtopics.current(cur, folder_id)


def edit_subtopics(cur: Cursor, folder_id: Any, **edit: Any) -> List[Dict[str, Any]]:
    from insight_core.markx import track_subtopics
    return track_subtopics.edit(cur, folder_id, **edit)


# ---- where each item goes: precision, ranking, auto-join -----------------------------------------------

def checks_on() -> bool:
    """entity_bands.json `tracks.checked_join`: a passive `in` joins on its blind check (default on)."""
    from insight_core.markx import identity
    return bool((identity.bands().get(CHECK_SWITCH[0]) or {}).get(CHECK_SWITCH[1], True))


def checked_in(it: Dict[str, Any]) -> bool:
    """The blind check said in at CHECK_JOIN or more (and the switch is on)."""
    return bool(it.get("check_in")) and (it.get("check_confidence") or 0) >= CHECK_JOIN - 1e-9 and checks_on()


def plan_checks(cur: Cursor, ts: Sequence[Dict[str, Any]], *, now: Optional[datetime] = None) -> int:
    """A blind check (guide CHECK_GUIDE) for each passive `in` of the current description not checked yet and not
    labelled by the owner, newest first, while fewer than CHECK_OPEN are open (shared among the tracks); a question
    asked before gives its answer at once. How many tasks were added."""
    if not checks_on():
        return 0
    now = now or datetime.now(timezone.utc)
    cur.execute(f"""SELECT count(*) FROM mx_tasks WHERE kind = %s AND subject_kind = %s AND status IN ('open', 'leased')
                        AND {_NOT_REPAIR}""", (KIND, CHECK_SUBJECT))
    room = CHECK_OPEN - cur.fetchone()[0]
    added = 0
    for k, t in enumerate(ts):
        budget = -(-(room - added) // max(1, len(ts) - k)) if room - added > 0 else 0
        if budget <= 0:
            break
        # then a join an older check guide let in is checked again under CHECK_GUIDE; it keeps its old check until the
        # new one is settled (`_fill_check`)
        cur.execute(f"""SELECT i.post_id::text, {_date()} FROM mx_track_items i JOIN posts p ON p.id = i.post_id
                          LEFT JOIN mx_tasks ck ON ck.id = i.check_task_id
                         WHERE i.track_id = %(t)s AND i.version = %(v)s AND i.verdict
                           AND (i.check_task_id IS NULL OR (i.check_in AND ck.guide <> %(g)s))
                           AND p.source_id NOT IN (SELECT source_id FROM source_folders WHERE folder_id = %(t)s)
                           AND NOT EXISTS (SELECT 1 FROM mx_labels l WHERE l.item_kind = %(k)s AND l.labeller = 'owner'
                                              AND l.b = %(t)s AND l.a = i.post_id)
                         ORDER BY i.check_task_id IS NOT NULL, {_date()} DESC, p.id DESC LIMIT %(n)s""",
                    {"t": t["folder_id"], "v": t["version"], "k": ITEM_KIND, "n": budget, "g": CHECK_GUIDE})
        rows = cur.fetchall()
        if not rows:
            continue
        head = header(cur, t)
        posts = tasks.load_posts(cur, [r[0] for r in rows])
        for pid, at in rows:
            p = posts.get(pid)
            if p is None:
                continue
            task_id, new = repo.add_task(cur, kind=KIND, guide=CHECK_GUIDE, subject_kind=CHECK_SUBJECT,
                                         input=track_input(head, p), a=p.id, b=t["folder_id"], priority=_age(at, now))
            cur.execute("""UPDATE mx_track_items SET check_task_id = %s
                            WHERE track_id = %s AND post_id = %s AND version = %s""",
                        (task_id, t["folder_id"], pid, t["version"]))
            added += new
            if not new:
                got = _answered_verdict(cur, task_id)
                if got:
                    _fill_check(cur, task_id, got[1])
    return added


def _fill_check(cur: Cursor, task_id: Any, answer: Dict[str, Any]) -> int:
    """A check task's answers (CHECK_RUNS of them; the task is reopened until they came): in only when every run says
    in, at the weakest run's confidence; a first `out` settles it alone. Before that the row keeps no check."""
    cur.execute("SELECT answer FROM mx_calls WHERE task_id = %s AND valid ORDER BY created_at, ctid", (task_id,))
    runs = [r[0] or {} for r in cur.fetchall()][:CHECK_RUNS] or [answer]
    settled = len(runs) >= CHECK_RUNS or not all(bool(r.get("in")) for r in runs)
    if not settled:
        cur.execute("""UPDATE mx_tasks SET status = 'open', lease_until = NULL, leased_by = NULL
                        WHERE id = %s AND status <> 'open'""", (task_id,))
        return 0
    ok = all(bool(r.get("in")) for r in runs)
    conf = min(float(r.get("confidence") or 0) for r in runs) if ok else \
        max(float(r.get("confidence") or 0) for r in runs if not r.get("in"))
    why = next((r.get("why") for r in runs if bool(r.get("in")) == ok), answer.get("why"))
    # a row checked again (plan_checks) takes its new task's settled answer over its old check's
    cur.execute("""UPDATE mx_track_items SET check_in = %s, check_confidence = %s, check_why = %s, checked_at = now()
                    WHERE check_task_id = %s
                      AND (check_in, check_confidence, check_why) IS DISTINCT FROM (%s, %s::real, %s)""",
                (ok, conf, _clean(why, schemas.TRACK_WHY_CHARS), task_id, ok, conf,
                 _clean(why, schemas.TRACK_WHY_CHARS)))
    return cur.rowcount


def wilson(k: int, n: int) -> float:
    from insight_core.markx.labels import wilson as _w
    return _w(k, n)[0]


def band(conf: Optional[float]) -> float:
    c = conf or 0.0
    return next(e for e in CONF_EDGES if c >= e - 1e-9)


def calibrate(labelled: Sequence[Tuple[float, bool]]) -> Dict[str, Any]:
    """From the owner's labels on passive `in`s, [(confidence, ✓)]: {labels, right, precision, lower, bands: [{edge,
    labels, right, precision, lower}] (at or above each edge), join_edge (the lowest edge that passes the auto-join
    bar, or None)}."""
    n, k = len(labelled), sum(1 for _, ok in labelled if ok)
    bands, join_edge, above = [], None, 0
    for e in CONF_EDGES:
        got = [ok for c, ok in labelled if (c or 0) >= e - 1e-9]
        bn, bk = len(got), sum(got)
        lo = wilson(bk, bn) if bn else 0.0
        bands.append({"edge": e, "labels": bn, "right": bk, "precision": round(bk / bn, 4) if bn else None,
                      "lower": round(lo, 4)})
        # a band joins only on labels of its own: one with none would borrow the bands above's precision
        if bn > above and bn >= JOIN_MIN_LABELS and bk / bn >= JOIN_PRECISION and lo >= JOIN_LOWER:
            join_edge = e
        above = bn
    return {"labels": n, "right": k, "precision": round(k / n, 4) if n else None,
            "lower": round(wilson(k, n), 4) if n else None, "bands": bands, "join_edge": join_edge,
            "bar": {"precision": JOIN_PRECISION, "lower": JOIN_LOWER, "labels": JOIN_MIN_LABELS}}


def rank_of(cal: Dict[str, Any], conf: Optional[float]) -> float:
    """A Discover suggestion's rank: its band's calibrated precision (Wilson lower bound at or above the band), or its
    confidence until RANK_MIN_LABELS labels."""
    if cal["labels"] < RANK_MIN_LABELS:
        return float(conf or 0)
    e = band(conf)
    b = next(b for b in cal["bands"] if b["edge"] == e)
    return float(b["lower"])


def discover_order(cal: Dict[str, Any]):
    """Discover's order, a sort key (ascending): the week (`week_of`, newest first), then the DISCOVER_BANDS band
    ranked by `rank_of` its edge, then the surer, then the newest, then the post. Each week's first DISCOVER_PER_WEEK
    are its review lane (`review_lane`); the page, the kept page and the why's position all read it."""
    tiers = {e: rank_of(cal, e) for e in DISCOVER_BANDS}

    def key(it: Dict[str, Any]) -> Tuple[float, float, float, float, str]:
        c = float(it.get("confidence") or 0)
        edge = next(e for e in DISCOVER_BANDS if c >= e - 1e-9)
        at = it.get("at")
        return (-week_of(at), -tiers[edge], -c, -(at.timestamp() if at else float("-inf")), it["post_id"])
    return key


def _items(cur: Cursor, folder_id: Any, *, shown: bool = True) -> List[Dict[str, Any]]:
    """The track's judged posts: each post's newest verdict (any version); a hidden post (posts.filtered_by: its source's
    item filter or a repair hid it) is none (v10.44: it leaves every placement, section, Discover, count and kept page).
    `shown` False reads only what a place needs (post, verdict, confidence, source, date), for the sidebar's counts."""
    if not shown:
        cur.execute(f"""SELECT DISTINCT ON (i.post_id) i.post_id::text, i.verdict, i.confidence, p.source_id::text,
                               {_date()}, i.check_in, i.check_confidence
                          FROM mx_track_items i JOIN posts p ON p.id = i.post_id
                         WHERE i.track_id = %s AND i.verdict IS NOT NULL AND p.filtered_by IS NULL
                         ORDER BY i.post_id, i.version DESC""", (str(folder_id),))
        return [dict(zip(("post_id", "verdict", "confidence", "source_id", "at", "check_in", "check_confidence"), r))
                for r in cur.fetchall()]
    cur.execute(f"""SELECT DISTINCT ON (i.post_id) i.post_id::text, i.verdict, i.confidence, i.subtopic, i.why, i.origin,
                           i.cos, i.answered_at, i.version, i.found_by, {shown_title()}, p.url, {_date()}, p.source_id::text,
                           COALESCE(NULLIF(btrim(s.settings->>'display_name'), ''), NULLIF(btrim(s.settings->>'name'), ''),
                                    s.handle_or_url), i.check_in, i.check_confidence
                      FROM mx_track_items i JOIN posts p ON p.id = i.post_id JOIN sources s ON s.id = p.source_id
                     WHERE i.track_id = %s AND i.verdict IS NOT NULL AND p.filtered_by IS NULL
                     ORDER BY i.post_id, i.version DESC""", (str(folder_id),))
    cols = ("post_id", "verdict", "confidence", "subtopic", "why", "origin", "cos", "answered_at", "version", "found_by",
            "title", "url", "at", "source_id", "source", "check_in", "check_confidence")
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def active_sources(cur: Cursor, folder_id: Any) -> List[Dict[str, Any]]:
    cur.execute("""SELECT s.id::text, COALESCE(NULLIF(btrim(s.settings->>'display_name'), ''),
                                               NULLIF(btrim(s.settings->>'name'), ''), s.handle_or_url)
                     FROM source_folders sf JOIN sources s ON s.id = sf.source_id WHERE sf.folder_id = %s
                    ORDER BY 2""", (str(folder_id),))
    return [{"id": i, "name": n} for i, n in cur.fetchall()]


def placed(cur: Cursor, track: Dict[str, Any], *, shown: bool = True) -> Dict[str, Any]:
    """Every judged post of the track with its place (track, joined, discover, off, out) and rank: {items, calibration}.
    `off`: a passive `in` from a source the owner switched off, never suggested. The calibration counts the owner's
    labels as they are. `shown` False: the items carry only their post, verdict, confidence, source and place."""
    from insight_core.db.repo_stories import switched_off
    folder = track["folder_id"]
    off = switched_off(cur)
    active = {s["id"] for s in active_sources(cur, folder)}
    marks = labels(cur, folder)
    items = _items(cur, folder, shown=shown)
    sub = bool(track.get("parent_id"))   # v10.42: a sub-track's posts all came from its parent (active)
    for it in items:
        it["active"] = sub or it["source_id"] in active
        it["label"] = marks.get(it["post_id"], (None,))[0]
    cal = calibrate([(it["confidence"], it["label"] == "in") for it in items
                     if it["verdict"] and not it["active"] and it["label"]])
    for it in items:
        if it["label"] == "out":
            it["place"] = "out"
        elif it["label"] == "in" or (it["verdict"] and it["active"]):
            it["place"] = "track"
        elif it["verdict"] and it["source_id"] in off:
            it["place"] = "off"
        elif it["verdict"]:
            joins = (cal["join_edge"] is not None and (it["confidence"] or 0) >= cal["join_edge"] - 1e-9) \
                or checked_in(it)
            it["place"] = "joined" if joins else "discover"
        else:
            it["place"] = "out"
        it["rank"] = rank_of(cal, it["confidence"])
        it["calibrated"] = cal["labels"] >= RANK_MIN_LABELS
    from insight_core.markx import track_subtracks
    got = track_subtracks.scope(cur, track)   # v10.42: a sub-track holds only its parent's posts
    if got is not None:
        track_subtracks.place(items, track, got)
    review_lane(items, cal)
    return {"items": items, "calibration": cal}


def week_of(at: Optional[datetime]) -> float:
    """The week a post is in (its Monday 00:00 UTC, epoch seconds; -inf undated)."""
    if at is None:
        return float("-inf")
    d = at.astimezone(timezone.utc)
    return datetime(d.year, d.month, d.day, tzinfo=timezone.utc).timestamp() - d.weekday() * 86400


def review_lane(items: Sequence[Dict[str, Any]], cal: Dict[str, Any], *, now: Optional[datetime] = None) -> None:
    """Discover sized to review: of the passive `in`s placed in Discover, the check's settled `out` is `checked_out`
    (counted, not shown); of the others, each of the last DISCOVER_WEEKS weeks' first DISCOVER_PER_WEEK in
    `discover_order` stay, and the rest are `checking` (the check decides them). With the checks off, Discover is
    unchanged."""
    if not checks_on():
        return
    now = now or datetime.now(timezone.utc)
    first = week_of(now) - (DISCOVER_WEEKS - 1) * 7 * 86400
    lane = []
    for it in items:
        if it["place"] != "discover":
            continue
        if it.get("check_in") is False:
            it["place"] = "checked_out"
        else:
            lane.append(it)
    per: Counter = Counter()
    for it in sorted(lane, key=discover_order(cal)):
        w = week_of(it.get("at"))
        per[w] += 1
        if w < first - 1e-6 or per[w] > DISCOVER_PER_WEEK:
            it["place"] = "checking"


def _iso(t: Optional[datetime]) -> Optional[str]:
    return t.isoformat() if t else None


def _shown(it: Dict[str, Any]) -> Dict[str, Any]:
    return {"post_id": it["post_id"], "title": it["title"], "url": it["url"], "at": _iso(it["at"]),
            "source": it["source"], "source_id": it["source_id"],
            "confidence": None if it["confidence"] is None else round(it["confidence"], 3),
            "subtopic": it["subtopic"], "why": it["why"], "origin": "active" if it["active"] else "passive",
            "place": it["place"], "label": it["label"], "rank": round(it["rank"], 4), "calibrated": it["calibrated"],
            "found_by": list(it.get("found_by") or []),
            "joined_at": _iso(it.get("answered_at") or it.get("at"))}   # when it joined (new since a look)


def suggestions(cur: Cursor, folder_id: Optional[Any] = None, *, now: Optional[datetime] = None) -> List[Dict[str, Any]]:
    """Passive sources with SUGGEST_MIN+ items judged `in` (not ✗ by the owner, not `checked_out` by the blind
    check: Mark X Sources' count) in SUGGEST_DAYS days whose share of their posts in that window has a Wilson lower
    bound of SUGGEST_SHARE or more (0304), per track: [{track, track_name, source_id, source, n, of, share, lower}],
    the highest lower bound first. Never a source switched off."""
    from insight_core.db.repo_stories import switched_off
    now = now or datetime.now(timezone.utc)
    off = switched_off(cur)
    out = []
    for t in described(cur):
        if folder_id is not None and t["folder_id"] != str(folder_id):
            continue
        from insight_core.markx import track_kept
        kept = track_kept.suggestible(cur, t)   # the kept placement's suggestible items, else placed live
        got = kept if kept is not None else [it for it in placed(cur, t)["items"]
                                             if (it["verdict"] or it["label"] == "in") and it["label"] != "out"
                                             and it.get("place") != "checked_out"
                                             and not it["active"] and it["source_id"] not in off]
        c: Counter = Counter()
        names = {}
        for it in got:
            if it["at"] and it["at"] >= now - timedelta(days=SUGGEST_DAYS):
                c[it["source_id"]] += 1
                names[it["source_id"]] = it["source"]
        cands = [sid for sid, n in c.items() if n >= SUGGEST_MIN]
        # the fit is the share of the source's posts that are in the track's sphere, not how many (a general source
        # matches by volume)
        total = _posts_since(cur, cands, now - timedelta(days=SUGGEST_DAYS))
        for sid in cands:
            n, of = c[sid], max(total.get(sid, 0), c[sid])
            if wilson(n, of) >= SUGGEST_SHARE - 1e-9:   # the lower bound, as SUGGEST_SHARE says (0304)
                out.append({"track": t["folder_id"], "track_name": t["name"], "source_id": sid, "source": names[sid],
                            "n": n, "of": of, "share": round(n / of, 3), "lower": round(wilson(n, of), 3)})
    return sorted(out, key=lambda x: (-x["lower"], -x["n"], x["source_id"]))


def _posts_since(cur: Cursor, sources: Sequence[str], since: datetime) -> Dict[str, int]:
    """{source: its posts since `since`} (the posts' own dates, as the track's items are dated)."""
    if not sources:
        return {}
    cur.execute(f"""SELECT p.source_id::text, count(*) FROM posts p
                     WHERE p.source_id = ANY(%s::uuid[]) AND {_date()} >= %s GROUP BY 1""", (list(sources), since))
    return dict(cur.fetchall())


def activate(cur: Cursor, folder_id: Any, source_id: Any) -> bool:
    """The owner's "make it active": the source joins the folder (as Sources adds one). Whether it was added."""
    from insight_core.db.repo_folders import FoldersRepository
    cur.execute("SELECT 1 FROM sources WHERE id = %s", (str(source_id),))
    if cur.fetchone() is None or get(cur, folder_id) is None:
        raise KeyError(source_id)
    return FoldersRepository("").add_source_to_folder(cur, str(folder_id), str(source_id))


def footer(cur: Cursor, folder_id: Any, items: Sequence[Dict[str, Any]], *, now: Optional[datetime] = None) -> Dict[str, Any]:
    """What the track costs and brings: {cost_usd (all), cost_per_day and items_per_day (the last 7 days), tasks}."""
    now = now or datetime.now(timezone.utc)
    cur.execute("""WITH t AS (SELECT DISTINCT task_id FROM mx_track_items WHERE track_id = %(f)s
                              UNION SELECT id FROM mx_tasks WHERE kind = ANY(%(sub)s) AND a = %(f)s)
                   SELECT COALESCE(sum(c.cost_usd), 0), COALESCE(sum(c.cost_usd) FILTER (WHERE c.created_at >= %(since)s), 0),
                          (SELECT count(*) FROM t)
                     FROM mx_calls c WHERE c.task_id IN (SELECT task_id FROM t)""",
                {"f": str(folder_id), "sub": [SUB_KIND, DIGEST_KIND, PLACE_KIND], "since": now - timedelta(days=7)})
    total, week, n = cur.fetchone()
    recent = sum(1 for it in items if it["place"] in ("track", "joined") and it["answered_at"]
                 and it["answered_at"] >= now - timedelta(days=7))
    return {"cost_usd": round(float(total), 4), "cost_per_day": round(float(week) / 7, 4),
            "items_per_day": round(recent / 7, 2), "tasks": n}


def page(cur: Cursor, folder_id: Any, *, now: Optional[datetime] = None) -> Dict[str, Any]:
    """The track page (GET /api/markx/tracks/{id}). KeyError: no such folder."""
    cur.execute("SELECT name, kind FROM folders WHERE id = %s", (str(folder_id),))
    f = cur.fetchone()
    if f is None:
        raise KeyError(folder_id)
    t = get(cur, folder_id)
    base = {"id": str(folder_id), "name": f[0], "kind": f[1], "topic": is_topic(t),
            "description": t["description"] if t else None, "excludes": t["excludes"] if t else None,
            "sources": active_sources(cur, folder_id)}
    if not is_topic(t):
        return {"track": base, "sections": [], "discover": [], "counts": {}, "calibration": None, "suggestions": [],
                "examples": {"in": [], "out": [], "misleading": []}, "subtopics": [], "tools": [], "footer": None,
                "prefilter": None}
    from insight_core.markx import track_kept
    got = track_kept.placed(cur, t)   # the kept placement (its shown items filled below), else live
    kept = got is not None
    got = got if kept else placed(cur, t)
    items, cal = got["items"], got["calibration"]
    from insight_core.markx import track_subtopics, track_tools
    now = now or datetime.now(timezone.utc)
    subs, groups = track_subtopics.sections(cur, t, items, now=now)
    from insight_core.markx import track_subtracks
    by = track_subtracks.sorter(cur, t, [it for g in groups.values() for it in g])   # newest, or News' rank
    if kept:   # the items the page shows get their title, address, source and why
        track_kept.fill(cur, t, [it for g in groups.values()
                                 for it in sorted(g, key=by, reverse=True)[:SECTION_ITEMS]]
                        + sorted((it for it in items if it["place"] == "discover"),
                                 key=discover_order(cal))[:DISCOVER_ITEMS])

    def joined(its: Sequence[Dict[str, Any]]) -> List[int]:
        """When each member joined the track (epoch seconds, newest first), for what is new since a look."""
        return sorted((int(j.timestamp()) for j in (track_subtopics.joined_at(it) for it in its) if j), reverse=True)

    order = {"new": 0, "active": 0, "quiet": 1}
    sections = []
    for s in sorted(subs, key=lambda s: (order.get(s["state"], 0), -len(groups.get(s["id"], [])))):
        its = sorted(groups.get(s["id"], []), key=by, reverse=True)
        sections.append({"id": s["id"], "name": s["name"], "definition": s["definition"], "locked": s["locked"],
                         "made_by": s["made_by"], "named_by": s["named_by"], "keys": s["keys"], "count": len(its),
                         "state": s["state"], "last_member_at": _iso(s["last_member_at"]),
                         "digest": None if s["digest"] is None else {**s["digest"], "at": _iso(s["digest"]["at"])},
                         "joined": joined(its), "items": [_shown(it) for it in its[:SECTION_ITEMS]]})
    other = sorted(groups.get(None, []), key=by, reverse=True)
    if other:
        sections.append({"id": None, "name": "Other" if subs else "In this track", "definition": None, "locked": False,
                         "made_by": None, "named_by": None, "keys": [], "count": len(other), "state": "active",
                         "last_member_at": None, "digest": None, "joined": joined(other),
                         "items": [_shown(it) for it in other[:SECTION_ITEMS]]})
    disc = sorted((it for it in items if it["place"] == "discover"), key=discover_order(cal))
    counts = Counter(it["place"] for it in items)
    # a question whose answers were no verdict (validate.track_verdict_error, twice) failed: invalid, not waiting
    cur.execute("""SELECT count(*) FILTER (WHERE k.status <> 'failed'), count(*) FILTER (WHERE k.status = 'failed')
                     FROM mx_track_items i JOIN mx_tasks k ON k.id = i.task_id
                    WHERE i.track_id = %s AND i.version = %s AND i.verdict IS NULL""", (t["folder_id"], t["version"]))
    counts["waiting"], counts["invalid"] = cur.fetchone()
    counts["judged"] = len(items)
    ex = examples(cur, folder_id)
    shown_ex = tasks.load_posts(cur, ex["in"][:20] + ex["out"][:20])
    prof = profile(cur, t, ex)
    probes = finders.probe_rows(cur, folder_id, t["version"])
    return {"track": {**base, "version": t["version"], "version_at": _iso(t["version_at"]),
                      **track_subtracks.shape(cur, t)},   # v10.42: its parent, rest, order and stack
            "subtracks": track_subtracks.listing(cur, t),
            "sections": sections, "discover": [_shown(it) for it in disc[:DISCOVER_ITEMS]],
            "discover_per_week": DISCOVER_PER_WEEK, "discover_weeks": DISCOVER_WEEKS,
            "counts": dict(counts), "calibration": cal, "suggestions": suggestions(cur, folder_id, now=now),
            "examples": {**{k: [{"post_id": p, "title": shown_ex[p].title or shown_ex[p].text[:EXAMPLE_CHARS]}
                                for p in ex[k][:20] if p in shown_ex] for k in ("in", "out")},
                         # the ✓ examples that clash with the description (flagged, never removed)
                         "misleading": misleading_examples(cur, t, ex["in"][:EXAMPLES_ASKED], shown_ex)},
            "subtopics": [{**{k: s[k] for k in ("id", "name", "definition", "keys", "locked", "made_by", "named_by",
                                                "state")},
                           "created_at": _iso(s["created_at"]), "count": len(groups.get(s["id"], []))} for s in subs],
            "tools": track_tools.panel(cur, items, now=now),
            # what is Shadow and its measure (each shown labelled until it passes the bar)
            "shadow": {**{k: {**v, "on": False} for k, v in track_subtopics.MEASURED.items()},
                       "tools": {**track_tools.MEASURED, "on": False}, "bar": track_subtopics.BAR,
                       "lower_bar": track_subtopics.LOWER},
            "footer": footer(cur, folder_id, items, now=now),
            "prefilter": {"threshold": prof["threshold"], "ready": prof["vector"] is not None, "pos": prof["pos"],
                          "neg": prof["neg"], "description": prof["description"],
                          # v10.60: the planner's own counts (mx_tracks.stats: last, totals) are not shown: no reader
                          # read them, and the stamp no longer follows them (each plan pass made every page stale)
                          "history": {"done": _iso(t["history_done_at"]), "at": _iso(t["history_at"])},
                          # the example posts of this version and how many items each finder found
                          "probes": sum(1 for r in probes if not r["near"]), "near_misses": sum(1 for r in probes if r["near"]),
                          "found_by": dict(Counter(f for it in items for f in (it.get("found_by") or [])))}}


def shown_page(cur: Cursor, folder_id: Any, *, now: Optional[datetime] = None) -> Dict[str, Any]:
    """The track page as the routes answer it: `page`, each item with its byline, read in one query.
    KeyError: no such folder."""
    from insight_core.utils.byline import bylines
    got = page(cur, folder_id, now=now)
    items = [it for s in got.get("sections") or [] for it in s["items"]] + list(got.get("discover") or [])
    bys = bylines(cur, [it["post_id"] for it in items])
    for it in items:
        it["byline"] = bys.get(it["post_id"])
    return got


# ---- the kept pages ----------------------------------------------------------------------------------------------
# Built by the jobs process (jobs.KEPT_VIEWS "tracks") so an open does not group ~25k placements in the API (0206).
# Sent while the strict stamp (what the owner set: topic, version, sources, sub-topics, labels, examples, placement)
# is the same; the loose part (verdicts since, the history scan, the clock) may lag at most KEPT_LAG. The planner's
# own counts (mx_tracks.stats) are in neither: the page does not show them (v10.60).

KEPT_LAG = timedelta(minutes=15)   # a kept track page or the suggestions are sent at most this old
KEPT_GAP = 120.0                   # the jobs process builds the pages whose loose part moved at most this often
_SUGGESTIONS = "suggestions"


def page_inputs(cur: Cursor, folder_id: Optional[Any]) -> Tuple[List[Any], str]:
    """(the strict stamp parts, the loose part) of a track page (or of the suggestions, `folder_id` None: every topic
    track's), a few indexed reads."""
    f = None if folder_id is None else str(folder_id)
    cur.execute("""SELECT json_agg(json_build_array(t.folder_id, fo.name, fo.kind, t.description, t.excludes, t.version,
                                                    t.version_at, t.v_hash, t.v IS NOT NULL, t.parent_id, t.stack,
                                                    t.rest, t.sort) ORDER BY t.folder_id),
                          json_agg(json_build_array(t.folder_id, t.history_at, t.history_id,
                                                    t.history_done_at) ORDER BY t.folder_id),
                          array_agg(t.folder_id::text)
                     FROM mx_tracks t JOIN folders fo ON fo.id = t.folder_id
                    -- v10.42: a track's page shows its parent, its sub-tracks and (a sub-track's) its siblings' posts:
                    -- their settings, labels and placements are its own
                    WHERE (%(f)s::uuid IS NULL OR t.folder_id = %(f)s::uuid OR t.parent_id = %(f)s::uuid
                           OR t.folder_id = (SELECT parent_id FROM mx_tracks WHERE folder_id = %(f)s::uuid)
                           OR t.parent_id = (SELECT parent_id FROM mx_tracks WHERE folder_id = %(f)s::uuid))""",
                {"f": f})
    topic, planner, fam = cur.fetchone()
    fam = sorted(set(fam or []) | ({f} if f else set()))
    cur.execute("""SELECT (SELECT json_build_array(f.name, f.kind) FROM folders f WHERE f.id = %(f)s::uuid),
                          -- 0207: what the owner sets of the sub-topics (the clustering's and the worker's changes are
                          -- the loose part's)
                          (SELECT json_build_array(count(*), md5(string_agg(concat_ws(':', s.id, s.locked, s.made_by,
                                      s.named_by, CASE WHEN s.named_by = 'owner' OR s.locked THEN s.name END,
                                      CASE WHEN s.locked THEN s.keys::text END, s.valid_to IS NULL),
                                      ',' ORDER BY s.id)))
                             FROM mx_track_subtopics s WHERE (%(f)s::uuid IS NULL OR s.track_id = %(f)s::uuid)
                              AND (s.made_by = 'owner' OR s.named_by = 'owner' OR s.locked)),
                          (SELECT json_build_array(count(*), max(created_at)) FROM mx_labels
                            WHERE item_kind = %(k)s AND (%(f)s::uuid IS NULL OR b = ANY(%(fam)s::uuid[]))),
                          (SELECT json_build_array(count(*), count(v), max(created_at)) FROM mx_track_probes
                            WHERE %(f)s::uuid IS NULL OR track_id = %(f)s::uuid),
                          (SELECT md5(string_agg(concat_ws(':', sf.folder_id, s.id, s.enabled, s.handle_or_url,
                                                           s.settings->>'display_name', s.settings->>'name'),
                                                 ',' ORDER BY sf.folder_id, s.id))
                             FROM source_folders sf JOIN sources s ON s.id = sf.source_id
                            WHERE %(f)s::uuid IS NULL OR sf.folder_id = %(f)s::uuid),
                          (SELECT md5(string_agg(id::text, ',' ORDER BY id)) FROM sources WHERE NOT enabled)""",
                {"f": f, "k": ITEM_KIND, "fam": fam})
    strict = [f, topic, *cur.fetchone()]
    # when the track's placement last moved is strict too: a page kept from an older placement is never sent (0269);
    # a placement that changed nothing keeps it (moved_at, 0188)
    cur.execute("""SELECT (SELECT json_agg(json_build_array(track_id, moved_at) ORDER BY track_id)
                             FROM mx_track_places_state WHERE %(f)s::uuid IS NULL OR track_id = ANY(%(fam)s::uuid[])),
                          -- 0264: a kept track's page reads its kept placement: the worker's changes move it once
                          -- placed again (placed_at above, strict since 0269); a track never kept is placed live: all
                          -- its changes do
                          (SELECT json_build_array(count(*), max(c.id)) FROM mx_track_changes c
                            WHERE (%(f)s::uuid IS NULL OR c.track_id = ANY(%(fam)s::uuid[]))
                              AND (c.owner OR NOT EXISTS (SELECT 1 FROM mx_track_places_state s
                                                           WHERE s.track_id = c.track_id))),
                          -- 0207: the clustering's members and the sub-topics' names and digests (the jobs process's
                          -- and the worker's: the page may lag them within KEPT_LAG)
                          (SELECT json_build_array(count(*), max(since), sum(hashtext(post_id::text || subtopic_id::text)))
                             FROM mx_track_subtopic_members WHERE %(f)s::uuid IS NULL OR track_id = %(f)s::uuid),
                          (SELECT md5(string_agg(concat_ws(':', id, name, definition, named_by, members_hash,
                                                           last_member_at, valid_to), ',' ORDER BY id))
                             FROM mx_track_subtopics WHERE %(f)s::uuid IS NULL OR track_id = %(f)s::uuid),
                          (SELECT json_build_array(count(*), max(c.created_at)) FROM mx_track_subtopic_asks a
                             JOIN mx_calls c ON c.task_id = a.task_id
                            WHERE %(f)s::uuid IS NULL OR a.track_id = %(f)s::uuid)""", {"f": f, "fam": fam})
    loose = cur.fetchone()
    strict.append(loose[0])   # the placements kept (above)
    return strict, json.dumps([planner, *loose], default=str, separators=(",", ":"))


def placement_part(loose: str) -> str:
    """`page_inputs`' loose part without the planner's (the history scan's place): what a reader of the track's
    placement alone moves with (a week's issue, its "also" posts: track_brief.inputs)."""
    return json.dumps(json.loads(loose)[1:], separators=(",", ":"))


def _kept_key(folder_id: Optional[Any]) -> str:
    return _SUGGESTIONS if folder_id is None else str(folder_id)


def _build(cur: Cursor, folder_id: Optional[Any], now: datetime) -> Any:
    return suggestions(cur, now=now) if folder_id is None else shown_page(cur, folder_id, now=now)


def kept_page(cur: Cursor, folder_id: Optional[Any], *, now: Optional[datetime] = None, keep: bool = True) -> bytes:
    """GET /api/markx/tracks/{id} (`folder_id`) or /tracks/suggestions (None): the bytes kept, else built (as before,
    `shown_page` or `suggestions`) and kept (`keep` False: not kept). KeyError: no such folder."""
    from insight_core.markx import kept_pages
    now = now or datetime.now(timezone.utc)
    return kept_pages.kept_or_build(cur, "track", _kept_key(folder_id),
                                    lambda: kept_pages.Inputs(*page_inputs(cur, folder_id)),
                                    lambda: _build(cur, folder_id, now), until=now + KEPT_LAG, now=now,
                                    keep=keep)


def kept_keys(cur: Cursor) -> List[Optional[str]]:
    """The kept track views: every topic track's page and the suggestions (None); none without a topic track."""
    topics = [t["folder_id"] for t in described(cur)]
    return topics + [None] if topics else []


def kept_missing(cur: Cursor, now: Optional[datetime] = None) -> bool:
    """The jobs process's look: whether a track view is not kept for what the owner set now, lags behind the worker
    (its loose part moved), or ends its KEPT_LAG before the next looks."""
    from insight_core.markx import kept_pages
    now = now or datetime.now(timezone.utc)
    for f in kept_keys(cur):
        strict, lag = page_inputs(cur, f)
        key = _kept_key(f)
        if not kept_pages.has(cur, "track", key, kept_pages.NO_RUN, kept_pages.stamp("track", key, strict), loose=lag,
                              until_after=now + timedelta(seconds=2 * KEPT_GAP)):
            return True
    return False


def keep_pages(cur: Cursor, *, now: Optional[datetime] = None) -> Dict[str, Any]:
    """In the jobs process (jobs.Jobs.tracks), in one snapshot: each track view missing (`kept_missing`'s test) built
    by the routes' own path and kept; the views of tracks no longer topics pruned."""
    import time
    from insight_core.markx import kept_pages
    now = now or datetime.now(timezone.utc)
    out: Dict[str, Any] = {"built": [], "bytes": {}, "build_seconds": {}}
    keys = kept_keys(cur)
    for f in keys:
        strict, lag = page_inputs(cur, f)
        key = _kept_key(f)
        st = kept_pages.stamp("track", key, strict)
        if kept_pages.has(cur, "track", key, kept_pages.NO_RUN, st, loose=lag,
                          until_after=now + timedelta(seconds=2 * KEPT_GAP)):
            continue
        t0 = time.monotonic()
        body = kept_pages.encode(_build(cur, f, now))
        seconds = round(time.monotonic() - t0, 2)
        kept_pages.put(cur, "track", key, kept_pages.NO_RUN, st, body, seconds=seconds, until=now + KEPT_LAG,
                       loose=lag)
        out["built"].append(key)
        out["bytes"][key], out["build_seconds"][key] = len(body), seconds
    cur.execute("DELETE FROM mx_kept_pages WHERE page = 'track' AND NOT (key = ANY(%s))", ([_kept_key(f) for f in keys],))
    out["pruned"] = cur.rowcount
    return out


def label(cur: Cursor, folder_id: Any, *, post: Any, answer: str, note: Optional[str] = None) -> Dict[str, Any]:
    """The owner's ✓ / ✗ on a post for the track (in, out or undo). ValueError: another answer; KeyError: no such
    track or post."""
    if answer not in ANSWERS:
        raise ValueError(f"answer: one of {', '.join(ANSWERS)}")
    if not is_topic(get(cur, folder_id)):
        raise KeyError(folder_id)
    cur.execute("SELECT 1 FROM posts WHERE id = %s", (str(post),))
    if cur.fetchone() is None:
        raise KeyError(post)
    lid = repo.add_label(cur, item_kind=ITEM_KIND, a=str(post), b=str(folder_id), answer=answer,
                         note=(note or "").strip() or None)
    return {"id": str(lid), "label": None if answer == "undo" else answer}


def list_tracks(cur: Cursor) -> List[Dict[str, Any]]:
    """Every folder, with whether it is a topic (GET /api/markx/tracks)."""
    cur.execute("""SELECT f.id::text, f.name, f.kind, t.description, t.version, t.parent_id::text FROM folders f
                    LEFT JOIN mx_tracks t ON t.folder_id = f.id ORDER BY f.sort_order, f.name""")
    return [{"id": i, "name": n, "kind": k, "topic": bool((d or "").strip()), "description": d, "version": v,
             "parent": parent} for i, n, k, d, v, parent in cur.fetchall()]
