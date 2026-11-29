"""Public pages through Lightpanda: one process per page, never tabs (0293; an independent test saw 8 GB with 10 tabs
in one process). Telemetry off. Every request the page makes to a private address is blocked by Lightpanda itself.

render(url) -> {status, final_url, html, challenged, marker, requests}: the page's own HTTP status, where it ended,
the rendered DOM, whether it is a challenge or a block, and how many requests the page made (Lightpanda's metrics).
"""
from __future__ import annotations

import asyncio
import json
import os
import re
from typing import Any, Dict, List

from . import challenge, guard

LIGHTPANDA = os.getenv("BROWSER_LIGHTPANDA", "/usr/local/bin/lightpanda")
WAIT_MS = int(os.getenv("BROWSER_RENDER_WAIT_MS", "5000"))
TERMINATE_MS = int(os.getenv("BROWSER_RENDER_TERMINATE_MS", "25000"))
MAX_HTML_BYTES = int(os.getenv("BROWSER_RENDER_MAX_BYTES", str(5 * 1024 * 1024)))
CONCURRENCY = int(os.getenv("BROWSER_RENDER_CONCURRENCY", "2"))   # at most this many Lightpanda processes at once
_REQUESTS_RE = re.compile(r'^http_requests_total\{mode="[a-z]+"\} (\d+)', re.M)

_slots = asyncio.Semaphore(CONCURRENCY)


def command(url: str) -> List[str]:
    return [LIGHTPANDA, "fetch", "--json", "--dump", "html", "--metrics", "--wait-until", "networkidle",
            "--wait-ms", str(WAIT_MS), "--terminate-ms", str(TERMINATE_MS), "--dump-max-bytes", str(MAX_HTML_BYTES),
            "--block-private-networks", *[a for c in guard.exempt_cidrs() for a in ("--block-cidrs", c)],
            "--log-level", "fatal", url]


def _parsed(out: str) -> Dict[str, Any]:
    """Lightpanda's --json object (its first line) and the request count from its --metrics after it."""
    first, _, metrics = out.partition("\n")
    try:
        answer = json.loads(first)
    except ValueError:
        answer = {"error": "no answer", "http_status": 0, "content": ""}
    answer["_requests"] = sum(int(n) for n in _REQUESTS_RE.findall(metrics))
    return answer


async def render(url: str) -> Dict[str, Any]:
    env = {**os.environ, "LIGHTPANDA_DISABLE_TELEMETRY": "true"}
    async with _slots:
        proc = await asyncio.create_subprocess_exec(*command(url), stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.DEVNULL, env=env)
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), timeout=TERMINATE_MS / 1000 + 20)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            return {"status": 0, "final_url": url, "html": "", "challenged": False, "marker": None,
                    "requests": 0, "error": "timeout"}
    answer = _parsed(out.decode("utf-8", errors="replace"))
    html = answer.get("content") or ""
    found = answer.get("bot_challenge") or ((answer.get("page_status") or {}).get("resource_challenge"))
    mark = (f"lightpanda:{found}" if found else None) or challenge.marker(html)
    return {"status": int(answer.get("http_status") or 0), "final_url": answer.get("url") or url, "html": html,
            "challenged": bool(mark), "marker": mark, "requests": answer["_requests"],
            "error": answer.get("error")}
