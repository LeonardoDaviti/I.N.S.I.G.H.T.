"""realdata-compare probe: the same-thing pairs (track_things.same_pairs) of every topic track and kind, for all rows
and for the rows changed since each track's last complete pass, and their seconds."""
import time


def probe(cur):
    from insight_core.db.repo_operations import SystemSettingsRepository as Settings
    from insight_core.markx import track_things as TT, tracks
    out, secs = {}, 0.0
    for t in tracks.described(cur):
        kinds = TT._kinds(cur, t["folder_id"])
        rows = [x for x in TT.current(cur, t["folder_id"]) if x["kind"] in kinds]
        if len(rows) < 2:
            continue
        rs = TT.reports(cur, t["folder_id"], [x["id"] for x in rows])
        ments = TT._mentions(cur, sorted({r["post"] for v in rs.values() for r in v}))
        got = Settings.get(cur, TT.SAME_PASS + str(t["folder_id"]))
        since = (got[0] or {}).get("at") if got else None
        changed = {x["id"] for x in rows if since is None or str(x.get("updated_at") or "") >= since} if since else None
        for kname, kind in kinds.items():
            mine = [x for x in rows if x["kind"] == kname]
            if len(mine) < 2:
                continue
            for label, only in (("all", None), ("changed", changed)):
                t0 = time.monotonic()
                pairs = TT.same_pairs(kind, mine, rs, ments, only=only)
                secs += time.monotonic() - t0
                out[f"{t['name']}:{kname}:{label}"] = [list(p) for p in pairs]
    out["__seconds__"] = {"same_pairs": round(secs, 1)}
    return out
