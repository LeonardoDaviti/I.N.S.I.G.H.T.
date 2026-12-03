"""The Showcase's leak scan (showcase/CONTRACT.md "Leak scan"): one pass over every file of the output folder that
refuses a deploy on any hit. It checks structure, not words in content (a title may say "token"):
  - forbidden keys anywhere, except the keys directly inside a `fields` object (a track's own field names);
  - forbidden strings in any value (`/api/` only as the server's own path: a public address may hold it);
  - the private track's id anywhere (a file's path too), its name in any `name`, `description` or `header` field;
  - a `title` over 200 or an `excerpt` over 280 characters (export.LIMITS; URLs and ids are not length-checked).

    python -m insight_core.showcase.leak_scan <folder> [--name <private track name> ...]

exits 1 on any hit, printing them; the private ids come from INSIGHT_SHOWCASE_PRIVATE_TRACKS."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from urllib.parse import urlsplit
from typing import Any, Dict, Iterable, List

from insight_core.showcase.export import LIMITS as LENGTHS   # the title and excerpt cuts the export makes

FORBIDDEN_KEYS = frozenset({"read_at", "starred_at", "later_at", "personal", "saved_by_you", "stack", "seen", "unread",
                            "context", "quote", "sources", "source_id", "token"})
FORBIDDEN_STRINGS = (".local/", "insight_item=", "/api/")
from insight_core.showcase.export import private_host, secret_param   # one rule: what the export leaves out, the scan refuses
API = "/api/"   # the server's API: a path of its own (`/api/...`) or on a host with no dot (localhost, a container);
#                 a public page's address may hold it (image.cnbcfm.com/api/v1/image/..., the copy 2026-12-03)
NAMED = ("name", "description", "header")
SHOWN = 120   # a hit's value, cut to this


def _server_api(s: str) -> bool:
    """`/api/` as the server's: the value is a path (`/api/...`), or an address on a host with no dot holds it."""
    from urllib.parse import urlsplit
    if s.lstrip().startswith(API):
        return True
    for word in s.split():
        if API in word and "://" in word:
            try:
                host = urlsplit("http://" + word.split("://", 1)[1]).hostname
            except ValueError:
                return True
            if "." not in (host or ""):
                return True
    return False


def scan(folder: Any, private_track_ids: Iterable[str] = (), private_track_names: Iterable[str] = ()
         ) -> List[Dict[str, str]]:
    """Every hit in the folder's files: [{file, at (the JSON path), why, value}], in file order."""
    root = Path(folder)
    ids = [i.strip().lower() for i in private_track_ids if i and i.strip()]
    names = [n.strip().casefold() for n in private_track_names if n and n.strip()]
    hits: List[Dict[str, str]] = []
    for path in sorted(p for p in root.rglob("*") if p.is_file()):
        rel = path.relative_to(root).as_posix()

        def hit(at: str, why: str, value: Any = "") -> None:
            hits.append({"file": rel, "at": at, "why": why, "value": str(value)[:SHOWN]})
        if any(i in rel.lower() for i in ids):
            hit("", "the private track's id in a file's path", rel)
        try:
            data = json.loads(path.read_text("utf-8"))
        except (ValueError, UnicodeDecodeError):
            hit("", "not a JSON file")
            continue

        def text(s: str, at: str, key: str) -> None:
            for bad in FORBIDDEN_STRINGS:
                if bad in s and (bad != API or _server_api(s)):
                    hit(at, f"forbidden string {bad!r}", s)
            if s.startswith(("http://", "https://")):
                if secret_param(s):
                    hit(at, "a token-like parameter in an address", s)
                if private_host(urlsplit(s).hostname or ""):
                    hit(at, "an address on a private host (localhost, an IP, .local, .ts.net ...)", s)
            low = s.lower()
            if any(i in low for i in ids):
                hit(at, "the private track's id", s)
            if key in NAMED and any(n in s.casefold() for n in names):
                hit(at, f"the private track's name in a {key!r} field", s)
            if key in LENGTHS and len(s) > LENGTHS[key]:
                hit(at, f"{key} over {LENGTHS[key]} characters ({len(s)})", s)

        def walk(v: Any, at: str, key: str = "", in_fields: bool = False) -> None:
            if isinstance(v, dict):
                for k, x in v.items():
                    if not in_fields and k in FORBIDDEN_KEYS:
                        hit(f"{at}.{k}", f"forbidden key {k!r}")
                    text(k, f"{at}.{k}", "")   # a key is a value too (an id, an address)
                    walk(x, f"{at}.{k}", k, in_fields=k == "fields" and isinstance(x, dict))
            elif isinstance(v, list):
                for n, x in enumerate(v):
                    walk(x, f"{at}[{n}]", key)
            elif isinstance(v, str):
                text(v, at, key)
        walk(data, "$")
    return hits


def main(argv: List[str]) -> int:
    import argparse
    from insight_core.showcase import export
    ap = argparse.ArgumentParser(prog="python -m insight_core.showcase.leak_scan")
    ap.add_argument("folder")
    ap.add_argument("--name", action="append", default=[], help="a private track's name (repeatable)")
    args = ap.parse_args(argv)
    hits = scan(args.folder, export.private_tracks(), args.name)
    for h in hits:
        print(f"{h['file']} {h['at']}: {h['why']} {h['value']!r}")
    print(f"leak scan: {len(hits)} hits" + (", deploy refused" if hits else ""))
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
