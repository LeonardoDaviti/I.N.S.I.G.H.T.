"""Whether a page the browser shows is a bot challenge or a block, not the page asked for (0293).

The lab's 403 pages (2026-11-29): Cloudflare's "Just a moment..." and "Attention Required!", Akamai's "Access Denied",
PerimeterX's "Press & Hold", DataDome's captcha, Reddit's "Prove your humanity" and "blocked by network security".
Lightpanda names a challenge it recognised itself (its bot_challenge field); these markers catch the rest.
"""
from __future__ import annotations

import re
from typing import Optional

_TITLE_RE = re.compile(r"(?is)<title[^>]*>(.*?)</title>")
TITLE_MARKERS = re.compile(
    r"(?i)^\s*(?:just a moment|attention required|access denied|are you a robot|are you human|"
    r"verify you are human|security check|prove your humanity|human verification|pardon our interruption|"
    r"one more step|please wait)\b")
BODY_MARKERS = re.compile(
    r"(?i)challenge-platform|cf-chl|_cf_chl_opt|cf-turnstile|captcha-delivery\.com|px-captcha|"
    r"blocked by network security|prove your humanity|whoa there, pardner|"
    r"enable javascript and cookies to continue|checking (?:if the site connection is secure|your browser)")


def marker(html: Optional[str]) -> Optional[str]:
    """The marker that makes the page a challenge or a block, else None."""
    page = html or ""
    title = _TITLE_RE.search(page[:20000])
    if title and TITLE_MARKERS.search(" ".join(title.group(1).split())):
        return "title:" + " ".join(title.group(1).split())[:60]
    found = BODY_MARKERS.search(page[:200000])
    return f"body:{found.group(0).lower()}" if found else None
