#!/usr/bin/env python3
"""Compare what two versions of the code derive from ONE read-only copy of real data (v10.55, plan 0285 phase 1).

    scripts/realdata-compare.py PROBE [--base REF] [--runs N] [--db NAME] [--ignore KEY ...]

PROBE is a Python file defining `probe(cur) -> {name: JSON-able}`: what to build (pages, plans, stamps) on a cursor
of a read-only transaction. Each side (the base: a git ref, default the deployed commit in VERSION's git, else
HEAD; the head: this working tree) runs it RUNS times (default 2) in its own process (PYTHONHASHSEED differs) on the
copy, each run timed. The report:
  - deterministic: each side's runs give identical outputs (a build that differs from itself can't be compared);
  - equal: base and head give identical outputs, else every differing path (list indexes folded: `a[].b`);
  - seconds: each side's best run, and the probe's own `timings` if it returns one ({"__seconds__": {...}}).
`--ignore KEY` leaves a key out of the comparison at any depth (a field known to vary).

The copy is read only: the connection sets default_transaction_read_only and the harness asserts it, so a probe that
writes fails. `--temp` (owner 2026-11-28: temp tables allowed, e.g. a decision run's reading): the probe role
insight_probe may only SELECT and make temp tables; the harness asserts it holds no write privilege and is no
superuser, so a write to a real table fails all the same. Nothing is cloned, dumped or kept (owner 2026-11-19: one copy, never cloned). The code runs in the
local insight-backend image with the side's code mounted over /app.

Env: SCRATCH_CONTAINER (insight-scratch-db), IMAGE (insight-backend:latest).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, Iterator, List, Tuple

ROOT = Path(__file__).resolve().parents[1]
RUNNER = r'''
import json, os, sys, time
sys.path.insert(0, "/app")
from insight_core.db import database
ns = {}
exec(compile(open("/probe.py").read(), "/probe.py", "exec"), ns)
t0 = time.monotonic()
with database.transaction(os.environ["URL"]) as cur:
    if os.environ.get("TEMP_MODE") == "1":   # temp tables allowed: the role may only read and make temp tables
        cur.execute("""SELECT NOT r.rolsuper AND NOT EXISTS (
                             SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                              WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p')
                                AND (has_table_privilege(current_user, c.oid, 'INSERT')
                                     OR has_table_privilege(current_user, c.oid, 'UPDATE')
                                     OR has_table_privilege(current_user, c.oid, 'DELETE')))
                         FROM pg_roles r WHERE r.rolname = current_user""")
        assert cur.fetchone()[0], "the probe role must not write any table"
    else:
        cur.execute("SHOW transaction_read_only")
        assert cur.fetchone()[0] == "on", "the copy must be read only"
    out = ns["probe"](cur)
seconds = time.monotonic() - t0
json.dump({"seconds": seconds, "out": out}, open("/out/result.json", "w"), default=str, sort_keys=True)
'''


def sh(*args: str, **kw: Any) -> str:
    return subprocess.run(args, check=True, capture_output=True, text=True, **kw).stdout.strip()


def copy_url(container: str, db: str, temp: bool = False) -> Tuple[str, str]:
    """The copy's address: read only (default_transaction_read_only), or with `temp` the probe role that may only
    read and make temp tables (insight_probe; its password in ~/.config/insight/scratch-ro-pass)."""
    net = sh("docker", "inspect", "-f", "{{range $k,$v := .NetworkSettings.Networks}}{{$k}}{{end}}", container)
    if temp:
        pw = (Path.home() / ".config/insight/scratch-ro-pass").read_text().strip()
        return f"postgresql://insight_probe:{pw}@{container}:5432/{db}", net
    user = sh("docker", "exec", container, "printenv", "POSTGRES_USER")
    pw = sh("docker", "exec", container, "printenv", "POSTGRES_PASSWORD")
    return (f"postgresql://{user}:{pw}@{container}:5432/{db}"
            "?options=-c%20default_transaction_read_only%3Don"), net


def tree(ref: str, into: Path) -> Path:
    """The backend of `ref` (git archive), or this working tree's for ref '.'."""
    if ref == ".":
        return ROOT / "backend"
    into.mkdir(parents=True, exist_ok=True)
    archive = subprocess.run(["git", "-C", str(ROOT), "archive", ref, "backend"], check=True, capture_output=True).stdout
    subprocess.run(["tar", "-x", "-C", str(into)], input=archive, check=True)
    return into / "backend"


def run_side(code: Path, probe: Path, url: str, net: str, image: str) -> Dict[str, Any]:
    with tempfile.TemporaryDirectory() as out:
        os.chmod(out, 0o777)
        runner = Path(out) / "runner.py"
        runner.write_text(RUNNER)
        proc = subprocess.run(["docker", "run", "--rm", "--network", net, "-v", f"{code}:/app:ro",
                               "-v", f"{probe}:/probe.py:ro", "-v", f"{out}:/out", "-w", "/tmp",
                               "-e", "PYTHONPATH=/app", "-e", "INSIGHT_LOG_LEVEL=WARNING", "-e", f"URL={url}",
                               "-e", f"TEMP_MODE={os.environ.get('TEMP_MODE', '0')}",
                               "--entrypoint", "python", image, "/out/runner.py"], capture_output=True, text=True)
        if proc.returncode:
            sys.stderr.write(proc.stderr[-4000:])
            raise SystemExit(f"the probe failed on {code}")
        return json.loads((Path(out) / "result.json").read_text())


def strip(x: Any, ignore: set) -> Any:
    if isinstance(x, dict):
        return {k: strip(v, ignore) for k, v in x.items() if k not in ignore}
    if isinstance(x, list):
        return [strip(v, ignore) for v in x]
    return x


def diffs(a: Any, b: Any, path: str = "") -> Iterator[str]:
    if type(a) is not type(b):
        yield path or "."
    elif isinstance(a, dict):
        for k in sorted(set(a) | set(b)):
            if k not in a or k not in b:
                yield f"{path}.{k}"
            else:
                yield from diffs(a[k], b[k], f"{path}.{k}")
    elif isinstance(a, list):
        if len(a) != len(b):
            yield f"{path}[len]"
        for x, y in zip(a, b):
            yield from diffs(x, y, f"{path}[]")
    elif a != b:
        yield path or "."


def report(name: str, runs: List[Dict[str, Any]], ignore: set) -> Dict[str, Any]:
    timings = [r["out"].pop("__seconds__", None) for r in runs]
    if any(timings):
        print(f"{name}: the probe's own seconds: {timings}")
    outs = [strip(r["out"], ignore) for r in runs]
    same = all(o == outs[0] for o in outs[1:])
    best = min(r["seconds"] for r in runs)
    print(f"{name}: {len(runs)} runs, best {best:.2f}s, deterministic: {'yes' if same else 'NO'}")
    if not same:
        for k in outs[0]:
            paths = sorted({p for o in outs[1:] for p in diffs(outs[0].get(k), o.get(k))})
            if paths:
                print(f"   {k}: varies at {paths[:8]}")
    return outs[0]


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("probe", type=Path)
    ap.add_argument("--base", default="HEAD")
    ap.add_argument("--runs", type=int, default=2)
    ap.add_argument("--db", default=os.environ.get("REALDATA_DB", "insight_srv1127_check_a"))
    ap.add_argument("--ignore", action="append", default=[])
    ap.add_argument("--head-only", action="store_true", help="run only the working tree (a profile, a measurement)")
    ap.add_argument("--only", help="run only this ref ('.' the working tree): a profile of deployed code")
    ap.add_argument("--save", type=Path, help="keep each side's first output here (base.json, head.json)")
    ap.add_argument("--temp", action="store_true", help="the probe may make temp tables (the read-and-temp role)")
    a = ap.parse_args()
    os.environ["TEMP_MODE"] = "1" if a.temp else "0"
    url, net = copy_url(os.environ.get("SCRATCH_CONTAINER", "insight-scratch-db"), a.db, temp=a.temp)
    image = os.environ.get("IMAGE", "insight-backend:latest")
    ignore = set(a.ignore)
    with tempfile.TemporaryDirectory() as tmp:
        base_code = None if (a.head_only or a.only) else tree(a.base, Path(tmp) / "base")
        sides = {}
        if a.only:
            a.head_only = True
            todo = [(f"only {a.only}", tree(a.only, Path(tmp) / "only"))]
        else:
            todo = ([("base " + a.base, base_code)] if not a.head_only else []) + \
                [("head (working tree)", tree(".", Path(tmp)))]
        for side, code in todo:
            sides[side] = report(side, [run_side(code, a.probe.resolve(), url, net, image) for _ in range(a.runs)],
                                 ignore)
    if a.head_only:
        (_head, h_out), = sides.items()
        if a.save:
            a.save.mkdir(parents=True, exist_ok=True)
            (a.save / "head.json").write_text(json.dumps(h_out, sort_keys=True, default=str))
        print(json.dumps(h_out, default=str)[:20000])
        return
    (base, b_out), (head, h_out) = sides.items()
    if a.save:
        a.save.mkdir(parents=True, exist_ok=True)
        (a.save / "base.json").write_text(json.dumps(b_out, sort_keys=True, default=str))
        (a.save / "head.json").write_text(json.dumps(h_out, sort_keys=True, default=str))
    keys = sorted(set(b_out) | set(h_out))
    equal = [k for k in keys if b_out.get(k) == h_out.get(k)]
    print(f"equal: {len(equal)} of {len(keys)}")
    for k in keys:
        if k not in equal:
            paths = sorted({re.sub(r"\[\]", "[]", p) for p in diffs(b_out.get(k), h_out.get(k))})
            print(f"   {k}: differs at {paths[:8]}{' …' if len(paths) > 8 else ''}")
    sys.exit(0 if len(equal) == len(keys) else 1)


if __name__ == "__main__":
    main()
