"""A page that is a bot wall, not the page asked for: a challenge or a block a person's browser gets past (0293).

Read from the wall vendors' own markers (never a site's name): Cloudflare's challenge ("Just a moment...",
"Attention Required!", challenge-platform, cf-chl, Turnstile), Akamai's "Access Denied" reference page, PerimeterX
("px-captcha", "Press & Hold"), DataDome (captcha-delivery.com), Imperva ("Pardon Our Interruption"), and the
generic "are you a robot / verify you are human / enable JavaScript and cookies" walls. full_text renders a 403 whose
body is one through the browser once; the browser service tells its own rendered page by the same kinds of markers
(browser/service/challenge.py). The markers are the lab's (2026-11-29, 39 sampled 403 pages); not yet measured on
the server's 362 (gate G2 counts them).
"""
from __future__ import annotations

import re
from typing import Optional

_TITLE_RE = re.compile(r"(?is)<title[^>]*>(.*?)</title>")
TITLE_MARKERS = re.compile(
    r"(?i)^\s*(?:just a moment|attention required|access denied|are you a robot|are you human|"
    r"verify you are human|security check|prove your humanity|human verification|pardon our interruption|"
    r"one more step|please wait|press & hold|robot or human)\b")
BODY_MARKERS = re.compile(
    r"(?i)challenge-platform|cf-chl|_cf_chl_opt|cf-turnstile|cf-error-details|captcha-delivery\.com|px-captcha|"
    r"perimeterx|_incapsula_resource|reference #\d+\.[0-9a-f]+|blocked by network security|prove your humanity|"
    r"enable javascript and cookies to continue|checking (?:if the site connection is secure|your browser)|"
    r"are you a robot|verify you are (?:a )?human")


def marker(page: Optional[str]) -> Optional[str]:
    """Why the page is a bot wall (the marker found), or None."""
    text = page or ""
    title = _TITLE_RE.search(text[:20000])
    if title and TITLE_MARKERS.search(" ".join(title.group(1).split())):
        return "title:" + " ".join(title.group(1).split())[:60]
    found = BODY_MARKERS.search(text[:65536])
    return f"body:{found.group(0).lower()}" if found else None
