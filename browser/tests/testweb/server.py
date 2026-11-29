"""The browser service tests' local web site (0293): synthetic pages only, served on a Docker network with no way out.

  /article/script     an article built by a script (a "needs script" page)
  /article/plain      an article in its HTML
  /limit              429
  /wall               403 "Just a moment..." (a challenge)
  /plain/<n>          small pages for the memory runs
  /set-login          sets a persistent login cookie (181 days), as a magic link would
  /api/me.json        names the account when the login cookie is sent
  /login/             a login page
  /r/examplesub/new/  a listing built from the shared records fixture: LISTING_FIRST posts, then LISTING_STEP more
                      on every ?every=N-th scroll, 2 s late (as Reddit's infinite listing)
  /article/cf         a normal article that loads Cloudflare's challenge-platform script (no challenge)
  /r/examplesub/comments/ex6/thread/  a thread: 5 comments, loaders ("5 more replies", "2 more replies", the bottom
                      "View more comments" bringing a "3 more replies"), each beside a permalink to /trap/<key>
  /                   the home feed: the home records fixture as a listing
  /subreddits/mine/   the subscriptions list, two pages (a side link that is no subscription)
  /probe/?host=H      a page asking for its own image and for H's (a private host the session must never reach)
  /r/examplesub/comments/ex7/wide/  a wide thread: 4 top-level comments with "10 more replies" each, and a bottom
                      loader bringing 4 more top-level (each with its loader) three times; /clicks: the clicks in order
  /hits               how many times each path was asked (the tests read it)
"""
from __future__ import annotations

import html
import json
import os
import urllib.parse
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

FIXTURE = os.getenv("FIXTURE", "/fixtures/listing_records.json")
HOME_FIXTURE = os.getenv("HOME_FIXTURE", "/fixtures/home_records.json")
SUBSCRIBED = (["examplesub", "othersub"], ["fourthsub"])   # the subscriptions list, two pages


def subscriptions(n: int) -> str:
    things = "".join(f'<div class="thing"><a class="title" href="http://testweb:8000/r/{name}/">r/{name}: a community</a>'
                     "</div>" for name in SUBSCRIBED[n])
    nxt = ('<div class="nav-buttons"><span class="next-button"><a href="http://testweb:8000/subreddits/mine/?page=2">'
           "next</a></span></div>") if n == 0 else ""
    return (f"<html><head><title>subreddits: mine</title></head><body><div id=siteTable>{things}</div>"
            f'<div class="side"><a href="http://testweb:8000/r/adsub/">r/adsub</a></div>{nxt}</body></html>')
FIRST = int(os.getenv("LISTING_FIRST", "3"))
STEP = int(os.getenv("LISTING_STEP", "2"))
LOAD_DELAY_MS = int(os.getenv("LISTING_DELAY_MS", "2000"))
COOKIE = "reddit_session"
HITS: Counter = Counter()

ARTICLE = " ".join(f"Sentence {n} of a long article that a reader keeps, with enough words to be one." for n in range(60))


def _post(record: dict) -> str:
    a = lambda v: html.escape(str(v), quote=True)   # noqa: E731
    attrs = (f'id="{a(record["id"])}" subreddit-prefixed-name="{a(record["subreddit"])}" post-title="{a(record["title"])}" '
             f'author="{a(record["author"])}" score="{a(record["score"])}" comment-count="{a(record["comments"])}" '
             f'created-timestamp="{a(record["created"])}" post-type="{a(record["type"])}" domain="{a(record["domain"])}" '
             f'content-href="{a(record["link"])}" permalink="{a(record["permalink"])}"'
             + (" nsfw" if record["nsfw"] else "") + (" promoted" if record["promoted"] else ""))
    flair = f'<shreddit-post-flair>{html.escape(record["flair"])}</shreddit-post-flair>' if record["flair"] else ""
    body = (f'<a slot="text-body" href="{a(record["permalink"])}"><div property="schema:articleBody">'
            f'{record["body_html"]}</div></a>') if record["body_html"] is not None else ""
    media = "".join(f'<img src="{a(m)}" alt="">' for m in record["media"])
    return f"<shreddit-post {attrs}>{flair}{body}{media}</shreddit-post>"


def listing(every: int = 1, fixture: str = "") -> str:
    """LISTING_FIRST posts, then LISTING_STEP more on every `every`-th wheel gesture, LOAD_DELAY_MS after it (Reddit's
    lazy loader: a batch every 3-4 scrolls, late)."""
    records = json.load(open(fixture or FIXTURE, encoding="utf-8"))["records"]
    posts = [_post(r) for r in records]
    return ("<html><head><title>r/examplesub</title><style>shreddit-post{display:block;height:900px}</style></head>"
            "<body><main id=feed></main><script>"
            f"const posts = {json.dumps(posts).replace('</', '<\\/')}; let shown = 0, gestures = 0, timer = null;"
            "function more(n) { const end = Math.min(posts.length, shown + n);"
            "  for (; shown < end; shown++) document.getElementById('feed').insertAdjacentHTML('beforeend', posts[shown]);"
            "  if (n !== FIRST_N) fetch('/more?at=' + shown); }"
            "more(FIRST_N);"
            "window.addEventListener('wheel', () => { clearTimeout(timer); timer = setTimeout(() => {"
            "  gestures++; if (gestures % EVERY_N === 0) setTimeout(() => more(STEP_N), DELAY_N); }, 300); });"
            "</script></body></html>").replace("FIRST_N", str(FIRST)).replace("STEP_N", str(STEP)) \
        .replace("EVERY_N", str(max(1, every))).replace("DELAY_N", str(LOAD_DELAY_MS))


THREAD = """<html><head><title>How we run the example model at home : r/examplesub</title><style>
shreddit-comment{display:block;margin-left:12px} body{min-height:3000px}</style></head><body>
<shreddit-post id="t3_ex6" post-title="How we run the example model at home" score="97" comment-count="30"
 created-timestamp="2026-11-29T15:42:35.469000+0000"></shreddit-post>
<shreddit-comment-tree id="tree"></shreddit-comment-tree>
<script>
let n = 0;
function comment(id, parent, depth, text) {
  return `<shreddit-comment thingid="t1_${id}" parentid="${parent}" author="reader_${id}" score="${10 - depth}"
    depth="${depth}" created="2026-11-29T16:0${depth}:00.000000+0000"><div slot="comment"><p>${text}
    <a href="https://docs.example.org/${id}">a link</a></p></div><span class="kids" id="kids-${id}"></span></shreddit-comment>`;
}
function loader(key, label, parentId) {
  // as Reddit: the loader's button opens replies in place; the permalink beside it leaves the page
  return `<faceplate-partial loading="action" id="load-${key}"><button onclick="load('${key}')">${label}</button>
    </faceplate-partial><a slot="more-comments-permalink" href="/trap/${key}">${label}</a>`;
}
const later = {
  c2: () => [1,2,3,4,5].map(i => comment('c2r' + i, 't1_c2', 1, 'A reply ' + i + ' under the second.')).join(''),
  c3: () => [1,2].map(i => comment('c3r' + i, 't1_c3', 1, 'A reply ' + i + ' under the third.')).join(''),
  c5: () => [1,2,3].map(i => comment('c5r' + i, 't1_c5', 1, 'A reply ' + i + ' under the fifth.')).join(''),
  more: () => [5,6,7,8].map(i => comment('c' + i, 't3_ex6', 0, 'Top comment ' + i + '.')).join(''),
};
function load(key) {
  setTimeout(() => {
    const at = document.getElementById('load-' + key);
    const html = later[key]();
    at.nextElementSibling && at.nextElementSibling.remove();
    at.outerHTML = html;
    if (key === 'more') document.getElementById('kids-c5').innerHTML = loader('c5', '3 more replies');
  }, 1200);
}
document.getElementById('tree').innerHTML =
  comment('c1', 't3_ex6', 0, 'Top comment 1.') + comment('c2', 't3_ex6', 0, 'Top comment 2.')
  + comment('c3', 't3_ex6', 0, 'Top comment 3.') + comment('c4', 't3_ex6', 0, 'Top comment 4.')
  + loader('more', 'View more comments');
document.getElementById('kids-c1').innerHTML = comment('c1a', 't1_c1', 1, 'A reply under the first.');
document.getElementById('kids-c2').innerHTML = loader('c2', '5 more replies');
document.getElementById('kids-c3').innerHTML = loader('c3', '2 more replies');
</script></body></html>"""


CLICKS: list = []   # the wide thread's clicks, in order (/clicks)

WIDE = """<html><head><title>A wide thread : r/examplesub</title><style>shreddit-comment{display:block}
body{min-height:3000px}</style></head><body>
<shreddit-post id="t3_ex7" post-title="A wide thread" score="300" comment-count="200"></shreddit-post>
<shreddit-comment-tree id="tree"></shreddit-comment-tree>
<script>
let tops = 0, batches = 0;
function comment(id, parent, depth) {
  return `<shreddit-comment thingid="t1_${id}" parentid="${parent}" author="reader_${id}" score="1" depth="${depth}"
    created="2026-11-29T16:00:00.000000+0000"><div slot="comment"><p>Comment ${id}.</p></div>
    <span id="kids-${id}"></span></shreddit-comment>`;
}
function loader(key, label) {
  return `<faceplate-partial loading="action" id="load-${key}"><button onclick="load('${key}')">${label}</button>
    </faceplate-partial><a slot="more-comments-permalink" href="/trap/${key}">${label}</a>`;
}
function addTops(n) {
  let html = '';
  for (let i = 0; i < n; i++) { tops++; html += comment('t' + tops, 't3_ex7', 0); }
  return html;
}
function withReplyLoaders(from, to) {
  for (let i = from; i <= to; i++) document.getElementById('kids-t' + i).innerHTML = loader('t' + i, '10 more replies');
}
function load(key) {
  fetch('/click/' + (key === 'more' ? 'bottom' : 'replies'));
  setTimeout(() => {
    const at = document.getElementById('load-' + key);
    at.nextElementSibling && at.nextElementSibling.remove();
    if (key === 'more') {
      const first = tops + 1;
      batches++;
      at.outerHTML = addTops(4) + (batches < 3 ? loader('more', 'View more comments') : '');
      withReplyLoaders(first, tops);
    } else {
      let html = '';
      for (let j = 0; j < 10; j++) html += comment(key + 'r' + j, 't1_' + key, 1);
      at.outerHTML = html;
    }
  }, 800);
}
document.getElementById('tree').innerHTML = addTops(4) + loader('more', 'View more comments');
withReplyLoaders(1, 4);
</script></body></html>"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:
        pass

    def _send(self, status: int, body: str, *, kind: str = "text/html", headers: dict | None = None) -> None:
        data = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", kind + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        HITS[path] += 1
        logged_in = f"{COOKIE}=" in (self.headers.get("Cookie") or "")
        if path == "/hits":
            return self._send(200, json.dumps(HITS), kind="application/json")
        if path == "/article/script":
            return self._send(200, "<html><head><title>A built article</title></head><body><main id=m></main><script>"
                                   f"document.getElementById('m').innerHTML = '<article><h1>A built article</h1>' + "
                                   f"{json.dumps(''.join(f'<p>{ARTICLE}</p>' for _ in range(3)))} + '</article>';"
                                   "</script></body></html>")
        if path == "/article/plain" or path.startswith("/plain/"):
            return self._send(200, f"<html><head><title>Plain</title></head><body><article><h1>Plain</h1><p>{ARTICLE}</p>"
                                   "</article></body></html>")
        if path == "/article/cf":
            return self._send(200, "<html><head><title>Plain with a script</title></head><body><article><h1>Plain</h1>"
                                   f"<p>{ARTICLE}</p></article><script src=\"/cdn-cgi/challenge-platform/scripts/jsd/"
                                   "main.js\"></script></body></html>")
        if path == "/limit":
            return self._send(429, "<html><body>Too many requests</body></html>", headers={"Retry-After": "3600"})
        if path == "/wall":
            return self._send(403, "<html><head><title>Just a moment...</title></head><body>"
                                   "<div id=challenge-platform>Checking your browser</div></body></html>")
        if path == "/set-login":
            return self._send(200, "<html><head><title>Logged in</title></head><body>ok</body></html>",
                              headers={"Set-Cookie": f"{COOKIE}=test-login-value; Max-Age=15638400; Path=/; HttpOnly"})
        if path == "/api/me.json":
            return self._send(200, json.dumps({"data": {"name": "test_reader"}} if logged_in else {}),
                              kind="application/json")
        if path.startswith("/login"):
            return self._send(200, "<html><head><title>Log in</title></head><body><form>log in</form></body></html>")
        if path == "/r/examplesub/comments/ex7/wide/":
            CLICKS.clear()
            return self._send(200, WIDE)
        if path.startswith("/click/"):
            CLICKS.append(path.rsplit("/", 1)[1])
            return self._send(200, "{}", kind="application/json")
        if path == "/clicks":
            return self._send(200, json.dumps(CLICKS), kind="application/json")
        if path == "/r/examplesub/comments/ex6/thread/":
            return self._send(200, THREAD)
        if path == "/probe/":
            other = html.escape(urllib.parse.parse_qs(self.path.partition("?")[2]).get("host", ["127.0.0.1"])[0])
            return self._send(200, "<html><head><title>Probe</title></head><body>"
                                   '<img src="/allowed-hit.png">'
                                   f'<img src="http://{other}:8000/private-hit.png">'
                                   '<img src="http://127.0.0.1:8790/health">'
                                   f"<script>fetch('http://{other}:8000/private-fetch')</script></body></html>")
        if path.startswith("/trap/"):
            return self._send(200, "<html><head><title>A permalink page</title></head><body>left</body></html>")
        if path == "/":
            return self._send(200, listing(1, HOME_FIXTURE))
        if path == "/subreddits/mine/":
            return self._send(200, subscriptions(1 if "page=2" in self.path else 0))
        if path == "/r/examplesub/new/":
            query = urllib.parse.parse_qs(self.path.partition("?")[2])
            return self._send(200, listing(int((query.get("every") or ["1"])[0])))
        if path == "/more":
            return self._send(200, "{}", kind="application/json")
        return self._send(404, "<html><body>Not found</body></html>")


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", int(os.getenv("PORT", "8000"))), Handler).serve_forever()
