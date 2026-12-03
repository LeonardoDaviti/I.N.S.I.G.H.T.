// node --test showcase/worker/  (Node 22: Request, Response, URL are global)
import test from "node:test";
import assert from "node:assert/strict";
import worker, { target } from "./index.js";

function fakeDb() {
  const rows = [];
  return { rows, prepare: (sql) => ({ bind: (...args) => ({ run: async () => rows.push([sql, ...args]) }) }) };
}
const same = { headers: { "Sec-Fetch-Site": "same-origin" } };
const env = (db = fakeDb()) => ({ DB: db, ASSETS: { fetch: async () => new Response("asset", { status: 200 }) } });

test("target accepts only absolute http(s) addresses", () => {
  assert.equal(target("https://example.com/a?b=1"), "https://example.com/a?b=1");
  assert.equal(target("http://example.com/"), "http://example.com/");
  for (const bad of [null, "", "javascript:alert(1)", "data:text/html,x", "/relative", "//evil.com", "ftp://x.y/", "x".repeat(3000)])
    assert.equal(target(bad), null, String(bad).slice(0, 30));
});

test("/go counts the click and redirects, noindex", async () => {
  const e = env();
  const r = await worker.fetch(new Request("https://s.dev/go?u=" + encodeURIComponent("https://example.com/x"), same), e);
  assert.equal(r.status, 302);
  assert.equal(r.headers.get("Location"), "https://example.com/x");
  assert.equal(r.headers.get("X-Robots-Tag"), "noindex");
  assert.equal(e.DB.rows.length, 1);
  assert.equal(e.DB.rows[0][2], "https://example.com/x");
});

test("/go refuses a bad target and stores nothing", async () => {
  const e = env();
  const r = await worker.fetch(new Request("https://s.dev/go?u=javascript:alert(1)", same), e);
  assert.equal(r.status, 400);
  assert.equal(r.headers.get("X-Robots-Tag"), "noindex");
  assert.equal(e.DB.rows.length, 0);
});

test("/go still redirects when the counter fails", async () => {
  const broken = { prepare: () => ({ bind: () => ({ run: async () => { throw new Error("d1 down"); } }) }) };
  const r = await worker.fetch(new Request("https://s.dev/go?u=https://example.com/", same), env(broken));
  assert.equal(r.status, 302);
});

test("/feedback stores text from a POST, refuses empty, long and GET, never echoes", async () => {
  const e = env();
  const post = (body, type = "application/json") =>
    worker.fetch(new Request("https://s.dev/feedback", { method: "POST", headers: { "Content-Type": type, "Sec-Fetch-Site": "same-origin" }, body }), e);
  let r = await post(JSON.stringify({ text: "  <b>nice</b>  " }));
  assert.equal(r.status, 200);
  assert.equal(await r.text(), "Thank you.");
  assert.equal(r.headers.get("X-Robots-Tag"), "noindex");
  assert.equal(e.DB.rows[0][2], "<b>nice</b>");
  assert.equal((await post(JSON.stringify({ text: "   " }))).status, 400);
  assert.equal((await post(JSON.stringify({ text: "x".repeat(2001) }))).status, 413);
  assert.equal((await post("{not json")).status, 400);
  const form = new URLSearchParams({ text: "from a form" });
  assert.equal((await post(form.toString(), "application/x-www-form-urlencoded")).status, 200);
  const get = await worker.fetch(new Request("https://s.dev/feedback"), e);
  assert.equal(get.status, 405);
  assert.equal(e.DB.rows.length, 2);
});

test("every other path is a static asset", async () => {
  const r = await worker.fetch(new Request("https://s.dev/s/abc"), env());
  assert.equal(await r.text(), "asset");
});


test("/go and /feedback answer only the Showcase's own pages", async () => {
  const e = env();
  const cross = await worker.fetch(new Request("https://s.dev/go?u=https://evil.example/", { headers: { "Sec-Fetch-Site": "cross-site" } }), e);
  assert.equal(cross.status, 403);
  const none = await worker.fetch(new Request("https://s.dev/go?u=https://evil.example/"), e);
  assert.equal(none.status, 403);
  const referred = await worker.fetch(new Request("https://s.dev/go?u=https://example.com/", { headers: { Referer: "https://s.dev/s/abc" } }), e);
  assert.equal(referred.status, 302);
  const fb = await worker.fetch(new Request("https://s.dev/feedback", { method: "POST", headers: { "Content-Type": "application/json", Origin: "https://evil.example" }, body: '{"text":"spam"}' }), e);
  assert.equal(fb.status, 403);
  assert.equal(e.DB.rows.length, 1);
});
