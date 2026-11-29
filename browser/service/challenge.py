"""Whether a page the browser shows is a bot challenge or a block, not the page asked for (0293).

The same rule as INSIGHT's (backend/insight_core/ingestion/kinds/bot_wall.py), kept identical below the rule line
(browser/tests/test_challenge.py compares them and runs both on tests/fixtures/bot_walls.json): a challenge's title
is decisive; a body marker counts only on a page with little readable text. Lightpanda names a challenge it
recognised itself (its bot_challenge field); this rule catches the rest.
"""
# ---- the rule: one definition, kept identical in kinds/bot_wall.py and browser/service/challenge.py (a test says so)
from __future__ import annotations

import html as html_lib
import re
from typing import Optional

# A challenge or block page has little readable text. Measured on the lab's saved DOMs (Lightpanda 1.0.6 and
# headful Chromium, 2026-11-29): the pages caught only by a body marker had 7-13 visible characters (DataDome),
# Cloudflare's challenge bodies 75-676; every normal page carrying a marker (a site that loads Cloudflare's
# challenge-platform script on every page) had 677 or more, the 25 read in full or paywalled 1,606 or more.
CHALLENGE_TEXT_CHARS = 500
_TITLE_RE = re.compile(r"(?is)<title[^>]*>(.*?)</title>")
# decisive alone: a challenge's own title
TITLE_MARKERS = re.compile(
    r"(?i)^\s*(?:just a moment|attention required|access denied|are you a robot|are you human|"
    r"verify you are human|security check|prove your humanity|human verification|pardon our interruption|"
    r"one more step|please wait|press & hold|robot or human)\b")
# evidence only on a challenge-sized page: normal pages load these vendors' scripts too
BODY_MARKERS = re.compile(
    r"(?i)challenge-platform|cf-chl|_cf_chl_opt|cf-turnstile|cf-error-details|captcha-delivery\.com|px-captcha|"
    r"perimeterx|_incapsula_resource|reference #\d+\.[0-9a-f]+|blocked by network security|prove your humanity|"
    r"whoa there, pardner|enable javascript and cookies to continue|"
    r"checking (?:if the site connection is secure|your browser)|are you a robot|verify you are (?:a )?human")
_HIDDEN_RE = re.compile(r"(?is)<(script|style|noscript|template|svg)\b.*?</\1>|<!--.*?-->")
_TAG_RE = re.compile(r"(?s)<[^>]+>")
SCAN_CHARS = 200000           # where the markers are looked for
MAX_PAGE_CHARS = 8 * 1024 * 1024


def visible_chars(page: Optional[str]) -> int:
    """How much readable text the page has: its text without scripts, styles, tags and runs of space."""
    text = _TAG_RE.sub(" ", _HIDDEN_RE.sub(" ", page or ""))   # the whole page: an article can follow 1 MB of script
    return len(" ".join(html_lib.unescape(text).split()))


def marker(page: Optional[str]) -> Optional[str]:
    """Why the page is a challenge or a block (the marker found), or None: a challenge's title, or a body marker on
    a page with under CHALLENGE_TEXT_CHARS of readable text."""
    text = page or ""
    title = _TITLE_RE.search(text[:20000])
    if title and TITLE_MARKERS.search(" ".join(title.group(1).split())):
        return "title:" + " ".join(title.group(1).split())[:60]
    found = BODY_MARKERS.search(text[:SCAN_CHARS])
    if found and visible_chars(text[:MAX_PAGE_CHARS]) < CHALLENGE_TEXT_CHARS:
        return f"body:{found.group(0).lower()}"
    return None
