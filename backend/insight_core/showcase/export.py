"""The Showcase export (0284): every data file of showcase/CONTRACT.md, from the functions the pages use, into a folder
the `showcase` container publishes. Read only: one READ ONLY transaction; no kept page is kept, no open counted, no
sample offered.

  - News: NewsService.news in the global order ("ranked"), whatever the owner's switch;
  - a story: perspective_views.story_view and its chain (graph.chain), as /api/markx/stories/{id};
  - an entity: entity_views.kept_full without `behind` (never kept_entity_page: it counts an open);
  - a track: tracks.kept_page, track_brief.kept_issue (its latest WEEKS), track_brief.table (its newest TABLE_ROWS).

Each file type has its own allow-list (a function a type): a field not named there is never written. The content rules
live here only: a post on a `.local` host or a watched page's item (`insight_item=`) is left out, titles and excerpts
are cut, a saved page is a normal post (`web`), the private tracks (INSIGHT_SHOWCASE_PRIVATE_TRACKS) and their
sub-tracks are never written. Files are written and never deleted.

A story's and an entity's page take ~0.4 s and ~1 s to build (the copy, 2026-12-03: 854 stories, 4,869 entities), so
each run builds them for at most SECONDS: the ones with no file first (News order, then the entities the story files
name), then the files older than their refresh age (STORY_AGE, ENTITY_AGE), oldest first; the rest wait for the next
run. A file younger than its age is not rebuilt: once caught up, a run builds the new stories and entities and ~1/12
of the stories and ~1/168 of the entities (~60-80 s an hour, not SECONDS every hour). News is rebuilt every run.

`run` is the hourly job's body (markx/jobs.py `Jobs.showcase`) with the publish handshake beside the data folder
(its parent P): P/READY is removed at the start and written after a clean leak scan ({built_at, files}); on any hit
P/SCAN.json holds them (at most SCAN_KEPT) and the run fails; P/deploy.json (the container's last deploy) is read
into the run's record."""
from __future__ import annotations

import json
import re
import os
import time
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Set
from urllib.parse import urlsplit

FORMAT = 1
DEFAULT_DIR = "/showcase/data"
TITLE_MAX, EXCERPT_MAX = 200, 280
LIMITS = {"title": TITLE_MAX, "excerpt": EXCERPT_MAX}
NEWS_POSTS = 5             # a News row's other posts, at most
ENTITY_STORIES = 20        # an entity's stories, at most
ENTITY_STORY_POSTS = 3     # and each story's posts
ENTITY_MENTIONS = 10       # its posts outside its stories
WEEKS = 4                  # a track's latest week issues
TABLE_ROWS = 500           # a table's newest rows
# the stories' and entities' build time a run, at most (the rest: the next run). The jobs run one at a time, so the
# export holds up decide and the other Mark X jobs while it runs: 120 s keeps a run to ~3 min with News and the tracks
# (the copy: ~50 s for them); the first catch-up (~6,400 entities at ~1 s) then takes ~2 days of hourly runs.
SECONDS = 120.0
MAX_SECONDS = 700.0        # INSIGHT_SHOWCASE_SECONDS at most: under the jobs' 900 s kill (HARD_LIMIT) with News and tracks


def budget() -> float:
    """The build budget a run: INSIGHT_SHOWCASE_SECONDS (e.g. 700 for the first catch-up night: ~10 h instead of ~2
    days), else SECONDS; never over MAX_SECONDS."""
    try:
        value = float(os.environ.get("INSIGHT_SHOWCASE_SECONDS") or SECONDS)
    except ValueError:
        value = SECONDS
    return max(30.0, min(value, MAX_SECONDS))
STORY_AGE = 12 * 3600.0    # a story file is rebuilt once older than this (News itself is rebuilt every run)
ENTITY_AGE = 7 * 86400.0   # an entity file once older than this (a beta: an entity page may lag a week)
SCAN_KEPT = 50             # the leak scan's hits kept in SCAN.json


# ---- configuration (environment only) ---------------------------------------------------------------------------

def on() -> bool:
    """INSIGHT_SHOWCASE: on (on, 1, true, yes) or off (anything else; the default)."""
    return os.getenv("INSIGHT_SHOWCASE", "off").strip().lower() in ("on", "1", "true", "yes")


def folder() -> Path:
    """INSIGHT_SHOWCASE_DIR: the data folder (default /showcase/data); the handshake files sit in its parent."""
    return Path(os.getenv("INSIGHT_SHOWCASE_DIR", "").strip() or DEFAULT_DIR)


def private_tracks() -> List[str]:
    """INSIGHT_SHOWCASE_PRIVATE_TRACKS: the track ids never written, comma-separated."""
    return [t.strip().lower() for t in os.getenv("INSIGHT_SHOWCASE_PRIVATE_TRACKS", "").split(",") if t.strip()]


# ---- the content rules ------------------------------------------------------------------------------------------

# a query parameter whose name has a part like these carries an access token or a signature (a subscriber's share
# link, a signed address): view_token, api_key, sig, X-Amz-Signature, session_id ...
SECRET_PARTS = {"token", "key", "apikey", "sig", "signature", "auth", "session", "secret", "password", "jwt",
                "si"}   # si: a YouTube/Spotify share id, which ties the link to the account that shared it


def secret_param(url: Any) -> bool:
    """Whether the address carries a token-like query (or fragment) parameter."""
    parts = urlsplit(str(url))
    for chunk in (parts.query, parts.fragment):
        for pair in chunk.split("&"):
            name = pair.split("=", 1)[0] if "=" in pair else ""
            if SECRET_PARTS & set(re.split(r"[^a-z0-9]+", name.lower())):
                return True
    return False


PRIVATE_SUFFIXES = (".local", ".internal", ".lan", ".home", ".ts.net", ".localhost")


def private_host(host: str) -> bool:
    """A host only the owner's network reaches: no dot (localhost, a docker service), an IP address, or a private
    suffix (the local bridges' .local, a Tailscale .ts.net name ...)."""
    host = host.lower().strip("[]")
    if not host or "." not in host or host.endswith(PRIVATE_SUFFIXES):
        return True
    return bool(re.fullmatch(r"[0-9.]+|[0-9a-f:]+", host))


def hidden(url: Any) -> bool:
    """A post left out: not an http(s) address, on a private host (the local bridges' `.local`, localhost, an IP, a
    Tailscale name), a watched page's item (`insight_item=`), or an address carrying a token-like parameter
    (`?view_token=...`): left out, never rewritten."""
    if not url:
        return False
    u = str(url)
    if not u.startswith(("https://", "http://")):
        return True
    return "insight_item=" in u or private_host(urlsplit(u).hostname or "") or secret_param(u)


def _hidden_value(v: Any) -> bool:
    """A field's shown value that is an address the export would hide (a private host, a token, not http(s))."""
    return isinstance(v, str) and "://" in v[:12] and hidden(v)


def source_of(source: Any, url: Any) -> Optional[str]:
    """A post's source name as published: a page the owner saved by hand comes in as the source "Saved" (the Saved
    source's handle), which would mark it saved by the owner; it is named by its site instead (example.com)."""
    name = str(source or "").strip()
    if name and name.casefold() != "saved":
        return name
    host = (urlsplit(str(url or "")).hostname or "").lower()
    return host[4:] if host.startswith("www.") else (host or None)


def picture(url: Any) -> Optional[str]:
    """A picture's own address, or None: not an http(s) address (a proxied one), or on a `.local` host."""
    u = str(url or "")
    return u if u.startswith(("https://", "http://")) and not hidden(u) else None


def cut(text: Any, limit: int) -> Optional[str]:
    """`text` at most `limit` characters: cut at a word boundary with "…" appended."""
    if text is None:
        return None
    t = " ".join(str(text).split())
    if len(t) <= limit:
        return t
    head = t[:limit - 1]
    space = head.rfind(" ")
    if space > limit // 2:
        head = head[:space]
    return head.rstrip(" ,;:.-–—") + "…"


def platform(p: Any) -> Any:
    """A saved page is a normal post: written as `web`."""
    return "web" if p == "saved" else p


def at(v: Any) -> Optional[str]:
    """An ISO 8601 UTC string (a date stays a date), or None."""
    if v is None or v == "":
        return None
    if isinstance(v, str):
        try:
            v = datetime.fromisoformat(v.replace("Z", "+00:00"))
        except ValueError:
            try:
                return date.fromisoformat(v).isoformat()
            except ValueError:
                return None
    if isinstance(v, datetime):
        v = v if v.tzinfo else v.replace(tzinfo=timezone.utc)
        return v.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    if isinstance(v, date):
        return v.isoformat()
    return None


def _kept(d: Dict[str, Any]) -> Dict[str, Any]:
    """A missing optional field is omitted, not null."""
    return {k: v for k, v in d.items() if v is not None and v != ""}


def _post(title: Any, source: Any, when: Any, url: Any) -> Optional[Dict[str, Any]]:
    """A post as a line ({title, source, at, url}), or None when it is left out."""
    if hidden(url):
        return None
    return _kept({"title": cut(title, TITLE_MAX), "source": source_of(source, url), "at": at(when), "url": url})


def _byline(b: Any) -> Optional[str]:
    """The byline's one line ("@acme via Feed, quoting @other"), only when it says more than the source."""
    if not isinstance(b, dict) or not (b.get("author") or b.get("quoting")):
        return None
    who = f"{b['author']} via {b.get('via')}" if b.get("author") else str(b.get("via") or "")
    return f"{who}, quoting {b['quoting']}" if b.get("quoting") else who


# ---- the allow-lists, one a file type ---------------------------------------------------------------------------

def news_file(answer: Dict[str, Any], built_at: str) -> Dict[str, Any]:
    """data/news.json from NewsService.news's answer (its items in its order). A row whose lead post is left out is
    left out; `story` is Mark X's story id (the caller drops it when the story has no file)."""
    rows = []
    for i in answer.get("items") or []:
        if hidden(i.get("url")):
            continue
        story = i.get("story") or {}
        news = i.get("news") or {}
        others = [p for p in (_post(x.get("title"), x.get("source_display_name"),
                                    x.get("published_at") or x.get("sort_at"), x.get("url"))
                              for x in story.get("posts") or []) if p][:NEWS_POSTS]
        rows.append(_kept({
            "id": str(story.get("id") or i.get("id")), "story": (news.get("markx") or {}).get("story"),
            "title": cut(i.get("title"), TITLE_MAX), "excerpt": cut(i.get("excerpt"), EXCERPT_MAX), "url": i.get("url"),
            "source": source_of(i.get("source_display_name"), i.get("url")), "platform": platform(i.get("platform")),
            "published_at": at(i.get("published_at")), "thumb": picture(i.get("media_thumb")),
            "voices": story.get("voices"), "first_at": at(news.get("first_at")), "posts": others}))
    shown = {r["id"] for r in rows}
    sections = []
    for g in (answer.get("sections") or {}).get("groups") or []:
        ids = [str(r) for r in g.get("rows") or [] if str(r) in shown]
        if g.get("title") and ids:
            sections.append({"title": g["title"], "rows": ids})
    return {"built_at": built_at, "sections": sections, "rows": rows}


def story_file(view: Dict[str, Any], chain: Optional[Dict[str, Any]],
               published: Optional[Set[str]] = None) -> Dict[str, Any]:
    """data/stories/<id>.json from story_view's answer and its chain. `published`: the stories with a file (News's and
    those kept); a before/after story without one is left out, so no link leads nowhere (None: all kept)."""
    st = view.get("story") or {}
    posts = view.get("posts") or {}
    built = view.get("built") or {}
    sheet = view.get("sheet") or {}
    lines = []
    for m in view.get("members") or []:
        p = posts.get(m.get("post")) or {}
        if not p or hidden(p.get("url")):
            continue
        lines.append(_kept({"id": p.get("id"), "title": cut(p.get("title"), TITLE_MAX), "source": source_of(p.get("source"), p.get("url")),
                            "at": at(p.get("at")), "url": p.get("url"), "byline": _byline(p.get("byline")),
                            "label": m.get("label")}))
    told = sheet.get("original") or {}
    first = (built.get("original") or {}).get("post")
    pick = first if first in posts else told.get("post")
    o = posts.get(pick) or {}
    original = None
    if o and not hidden(o.get("url")):
        original = _kept({"title": cut(o.get("title"), TITLE_MAX), "source": source_of(o.get("source"), o.get("url")), "at": at(o.get("at")),
                          "url": o.get("url"),
                          "excerpt": cut(told.get("text"), EXCERPT_MAX) if pick == told.get("post") else None})

    def side(xs: Any) -> List[Dict[str, Any]]:
        return [_kept({"story": x.get("story"), "headline": x.get("headline"), "at": at(x.get("first_at"))})
                for x in xs or [] if x.get("story") and (published is None or x["story"] in published)]
    return _kept({
        "id": st.get("id"), "headline": st.get("headline"), "first_at": at(st.get("first_at")),
        "event_type": built.get("event_type"),
        "things": [_kept({k: t.get(k) for k in ("id", "name", "type", "role")}) for t in view.get("things") or []],
        "posts": lines, "original": original,
        "facts": [f["fact"] for f in sheet.get("new_facts") or [] if f.get("fact")],
        "claims": [c["claim"] for c in sheet.get("claims") or [] if c.get("claim")],
        "opinions": [o["point"] for o in sheet.get("opinions") or [] if o.get("point")],
        "before": side((chain or {}).get("before")), "after": side((chain or {}).get("after"))})


def entity_file(page: Dict[str, Any], entity_id: str, exported: Set[str],
                published: Optional[Set[str]] = None) -> Dict[str, Any]:
    """data/entities/<id>.json from kept_full's page; `exported`: the entities with a page (its maker only then);
    `published`: the stories with a file, the only ones listed (None: all)."""
    e = page.get("entity") or {}
    stories = []
    for b in page.get("stories") or []:
        if len(stories) >= ENTITY_STORIES:
            break
        if published is not None and b.get("story") not in published:
            continue
        ps = [p for p in (_post(x.get("title"), x.get("source"), x.get("at"), x.get("url"))
                          for x in b.get("posts") or []) if p]
        stories.append(_kept({"story": b.get("story"), "headline": b.get("headline"), "first_at": at(b.get("first_at")),
                              "voices": b.get("voices"), "posts_total": len(ps), "posts": ps[:ENTITY_STORY_POSTS]}))
    mentions = [p for p in (_post(x.get("title"), x.get("source"), x.get("at"), x.get("url"))
                            for x in page.get("loose") or []) if p][:ENTITY_MENTIONS]
    maker = page.get("maker") or {}
    original = (page.get("original") or {}).get("url")
    addresses = [u for u in dict.fromkeys([original, *((a or {}).get("url") for a in page.get("addresses") or [])])
                 if u and not hidden(u)]
    brief = page.get("brief") or {}
    timeline = (page.get("timeline") or {}).get("items") or []
    return _kept({
        "id": entity_id, "name": e.get("name"), "type": e.get("type"),
        "maker": ({"id": maker["id"], "name": maker.get("name")} if maker.get("id") in exported else None),
        "aliases": list(page.get("aliases") or []), "addresses": addresses,
        "brief": [_kept({"text": ln.get("text"), "note": ln.get("note")})
                  for part in ("what", "how", "results") for ln in brief.get(part) or [] if ln.get("text")],
        "stories": stories, "mentions": mentions,
        "timeline": [_kept({"at": at(x.get("at")), "name": x.get("name") or x.get("headline"), "kind": x.get("kind")})
                     for x in timeline if x.get("top")]})


def track_entry(track: Dict[str, Any], weeks: Sequence[str], tables: Sequence[Dict[str, Any]],
                exported: Set[str]) -> Dict[str, Any]:
    """An entry of data/tracks.json from the track page's `track`; `parent` only when the parent is exported."""
    parent = (track.get("parent") or {}).get("id")
    return _kept({"id": track.get("id"), "name": track.get("name"), "description": track.get("description"),
                  "parent": parent if parent in exported else None, "weeks": list(weeks),
                  "tables": [_kept({"kind": t.get("kind"), "label": t.get("label"), "count": t.get("count")})
                             for t in tables]})


def _thing(t: Dict[str, Any]) -> Dict[str, Any]:
    """A track's row (track_brief.thing_view): its name (the `name` field, else its first), the other fields' shown
    text, its picture, its dates and its posts ({title, url, at})."""
    fields = {k: v for k, v in (t.get("fields") or {}).items() if isinstance(v, dict)}
    name_key = "name" if "name" in fields else next(iter(fields), None)
    return _kept({"name": fields[name_key].get("shown") if name_key else None,
                  "fields": {k: cut(v["shown"], LIMITS[k]) if k in LIMITS else v["shown"]   # a "title" field too
                             for k, v in fields.items() if k != name_key and v.get("shown") is not None
                             and not _hidden_value(v["shown"])},   # a link field the export would hide: left out
                  "image": picture((t.get("image") or {}).get("url")),
                  "first_at": at(t.get("first_at")), "last_at": at(t.get("last_at")),
                  "posts": [_kept({"title": cut(p.get("title"), TITLE_MAX), "url": p.get("url"), "at": at(p.get("at"))})
                            for p in t.get("posts") or [] if not hidden(p.get("url"))]})


def issue_file(track_id: str, issue: Dict[str, Any]) -> Dict[str, Any]:
    """data/tracks/<id>/issues/<week>.json from kept_issue's issue."""
    week = issue.get("week") or {}
    return {"track": track_id, "week": _kept({"start": week.get("start"), "end": week.get("end")}),
            "points": [{"text": p["text"]} for p in issue.get("points") or [] if p.get("text")],
            "sections": [_kept({"kind": s.get("kind"), "header": s.get("header"), "about": s.get("about"),
                                "things": [{k: v for k, v in _thing(t).items() if k in ("name", "fields", "posts")}
                                           for t in s.get("things") or []]})
                         for s in issue.get("sections") or []]}


def table_file(track_id: str, kind: str, table: Dict[str, Any]) -> Dict[str, Any]:
    """data/tracks/<id>/tables/<kind>.json from track_brief.table's answer."""
    return {"track": track_id, "kind": kind, "count": table.get("count"),
            "fields": [_kept({"name": f.get("name"), "label": f.get("label")}) for f in table.get("fields") or []],
            "rows": [_thing(t) for t in (table.get("things") or [])[:TABLE_ROWS]]}


# ---- the export -------------------------------------------------------------------------------------------------

def _write(path: Path, data: Any) -> int:
    """One file, compact UTF-8 JSON (an existing one rewritten, never deleted); its bytes."""
    path.parent.mkdir(parents=True, exist_ok=True)
    body = json.dumps(data, ensure_ascii=False, separators=(",", ":"), default=str).encode("utf-8")
    path.write_bytes(body)
    return len(body)


def _queue(ids: Iterable[str], where: Path, age: float, now: float) -> List[str]:
    """`ids` to build: those with no file first (in their order), then the files older than `age` seconds at `now`
    (a wall-clock time), oldest first. A younger file is not rebuilt."""
    ids = list(dict.fromkeys(ids))
    mtime = {}
    for i in ids:
        try:
            mtime[i] = (where / f"{i}.json").stat().st_mtime
        except FileNotFoundError:
            pass
    stale = (i for i in ids if i in mtime and now - mtime[i] >= age)
    return [i for i in ids if i not in mtime] + sorted(stale, key=lambda i: mtime[i])


def export(cur: Any, db_url: str, out: Path, *, private: Sequence[str] = (), now: Optional[datetime] = None,
           seconds: float = SECONDS, clock: Callable[[], float] = time.monotonic) -> Dict[str, Any]:
    """Every file into `out` on `cur` (the caller's read-only transaction; News reads its own connection). Returns
    {counts, written, left (stories and entities waiting for the next run), bytes, built_at, private_names}."""
    from insight_core.markx import entity_views, graph, perspective_views, track_brief, tracks
    from insight_core.markx import track_things as TT
    from insight_core.markx.jobs import _settle   # what a page's build let go goes back to the OS (peak: one page)
    from insight_core.services.news_service import NewsService
    now = now or datetime.now(timezone.utc)
    built_at = at(now)
    out.mkdir(parents=True, exist_ok=True)
    written: Dict[str, int] = {"news": 0, "stories": 0, "entities": 0, "tracks": 0, "issues": 0, "tables": 0}
    size = 0

    # News, in the global order whatever the owner's switch (NewsService.ranked: "ranked" = global only)
    news = news_file(NewsService(db_url, clock=lambda: now).news("all", order="ranked"), built_at)
    _settle()

    # the stories of News: the missing first, then the oldest files, for at most `seconds` with the entities
    t0 = clock()
    story_dir = out / "stories"
    ids = [r["story"] for r in news["rows"] if r.get("story")]
    left = {"stories": 0, "entities": 0}
    queue = _queue(ids, story_dir, STORY_AGE, time.time())
    published = set(ids) | ({p.stem for p in story_dir.glob("*.json")} if story_dir.exists() else set())
    for n, sid in enumerate(queue):
        if clock() - t0 >= seconds / 2:
            left["stories"] = len(queue) - n
            break
        view = perspective_views.story_view(cur, sid)
        if view is None:
            continue
        chain = graph.chain(cur, view["story"]["id"]) if graph.chain_config()["on"] else None
        size += _write(story_dir / f"{sid}.json", story_file(view, chain, published))
        written["stories"] += 1
        del view, chain
    stories = {p.stem for p in story_dir.glob("*.json")}
    for r in news["rows"]:
        if r.get("story") not in stories:
            r.pop("story", None)
    size += _write(out / "news.json", news)
    written["news"] = 1

    # the entities every story file names (a story file is never deleted: nor are its entities' pages refreshed less)
    things: List[str] = []
    for p in sorted(story_dir.glob("*.json")):
        things += [t["id"] for t in json.loads(p.read_bytes()).get("things") or [] if t.get("id")]
    exported = set(things)
    entity_dir = out / "entities"
    queue = _queue(things, entity_dir, ENTITY_AGE, time.time())
    for n, eid in enumerate(queue):
        if clock() - t0 >= seconds:
            left["entities"] = len(queue) - n
            break
        body = entity_views.kept_full(cur, eid, now=now, keep=False)
        if body is None:
            continue
        size += _write(entity_dir / f"{eid}.json", entity_file(json.loads(body), eid, exported, stories))
        written["entities"] += 1
        del body
        _settle()   # a big entity's page (an org's: ~4 MB, +130 MB to build) never stacks on the last one's

    # the tracks but the private ones and theirs
    private_ids = {p.lower() for p in private}
    every = tracks.described(cur)
    hidden_tracks = [t for t in every if str(t["folder_id"]).lower() in private_ids
                     or str(t.get("parent_id") or "").lower() in private_ids]   # the private ones and their sub-tracks
    names = [t["name"] for t in hidden_tracks if t.get("name")]
    hidden_ids = [str(t["folder_id"]).lower() for t in hidden_tracks]
    for tid in hidden_ids:   # a track made private after it was exported: its files go (the one deletion, private data)
        gone = out / "tracks" / tid
        if gone.exists():
            import shutil
            shutil.rmtree(gone)
    shown = [t for t in every if str(t["folder_id"]).lower() not in hidden_ids]
    ids_shown = {str(t["folder_id"]) for t in shown}
    entries = []
    for t in shown:
        tid = str(t["folder_id"])
        page = json.loads(tracks.kept_page(cur, tid, now=now, keep=False))
        weeks = track_brief.issues(cur, tid, now=now)[:WEEKS]
        for w in weeks:
            got = json.loads(track_brief.kept_issue(cur, tid, date.fromisoformat(w), now=now, keep=False))
            size += _write(out / "tracks" / tid / "issues" / f"{w}.json", issue_file(tid, got))
            written["issues"] += 1
        tables = []
        for kind in (list(TT._kinds(cur, tid)) if TT.on() else []):   # the kinds track_brief.table answers
            got = track_brief.table(cur, tid, kind, {}, limit=TABLE_ROWS)
            size += _write(out / "tracks" / tid / "tables" / f"{kind}.json", table_file(tid, kind, got))
            written["tables"] += 1
            tables.append({"kind": kind, "count": got.get("count")})
        entries.append(track_entry(page["track"], weeks, tables, ids_shown))
        del page
        _settle()
    size += _write(out / "tracks.json", {"tracks": entries})
    written["tracks"] = len(entries)

    counts = {"news": len(news["rows"]), "stories": len(stories),
              "entities": sum(1 for _ in entity_dir.glob("*.json")) if entity_dir.exists() else 0,
              "tracks": len(entries)}
    size += _write(out / "manifest.json", {"format": FORMAT, "built_at": built_at, "counts": counts})
    return {"built_at": built_at, "counts": counts, "written": written, "left": left, "bytes": size,
            "private_names": names, "private_ids": hidden_ids}


# ---- the hourly job's body, with the publish handshake ----------------------------------------------------------

def _read(path: Path) -> Any:
    try:
        return json.loads(path.read_bytes())
    except (OSError, ValueError):
        return None


def run(db_url: str, *, out: Optional[Path] = None, private: Optional[Sequence[str]] = None,
        now: Optional[datetime] = None, seconds: Optional[float] = None) -> Dict[str, Any]:
    """One export (Jobs.showcase): READY removed, the container's last deploy read (`deploy`), every file written in
    one READ ONLY snapshot, the leak scan run; clean: READY {built_at, files} written and SCAN.json removed; a hit:
    SCAN.json {at, total, hits (at most SCAN_KEPT)} and the run fails. A failed deploy fails the run too (its error
    shown). Never raises: the run's record {ok, error?, deploy?, counts, written, left, bytes, hits, files}."""
    from insight_core.db import database
    from insight_core.showcase import leak_scan
    from insight_core.utils.failure import failure_text
    out = out or folder()
    private = private_tracks() if private is None else [p.lower() for p in private]
    top = out.parent
    top.mkdir(parents=True, exist_ok=True)
    try:   # the publisher (another container, user `showcase`) writes deploy.json here: the volume is theirs alone
        top.chmod(0o777)
    except OSError:
        pass
    (top / "READY").unlink(missing_ok=True)
    deploy = _read(top / "deploy.json")
    record: Dict[str, Any] = {"deploy": deploy} if deploy is not None else {}
    errors = []
    if isinstance(deploy, dict) and deploy.get("ok") is False:
        errors.append(f"publish failed: {deploy.get('error') or 'no error given'}")
    try:
        with database.transaction(db_url) as cur:
            cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            got = export(cur, db_url, out, private=private, now=now, seconds=budget() if seconds is None else seconds)
    except Exception as exc:  # noqa: BLE001 - the run's failure, recorded; READY stays absent
        return {"ok": False, "error": "; ".join([f"export failed: {failure_text(exc)}", *errors]), **record}
    names = got.pop("private_names")
    hits = leak_scan.scan(out, sorted(set(private) | set(got.pop("private_ids", []))), names)
    record.update(got, hits=len(hits))
    if hits:
        _write(top / "SCAN.json", {"at": got["built_at"], "total": len(hits), "hits": hits[:SCAN_KEPT]})
        errors.insert(0, f"leak scan: {len(hits)} hits, deploy refused")
    elif not (top / "COMPLETE").exists() and sum(got["left"].values()):
        # the first catch-up (~2 days of runs): nothing is published until every story and entity has its file once,
        # so the first readers meet no link to a page not built yet; afterwards each clean run publishes
        record["waiting"] = "the first complete export: nothing published yet"
        (top / "SCAN.json").unlink(missing_ok=True)
    else:
        (top / "COMPLETE").touch()
        record["files"] = sum(1 for p in out.rglob("*") if p.is_file())
        _write(top / "READY", {"built_at": got["built_at"], "files": record["files"]})
        (top / "SCAN.json").unlink(missing_ok=True)
    return {"ok": not errors, **({"error": "; ".join(errors)} if errors else {}), **record}
