// The Showcase's one Worker (0284): the site and its data are static assets (env.ASSETS); only /go (the outbound-click
// counter) and /feedback (the form) run code, routed here by wrangler.toml's run_worker_first. Both answer with
// X-Robots-Tag: noindex themselves (_headers covers only static assets). Nothing personal is stored: a click is its time
// and its target address; feedback is its time and its text.
const HEADERS = { "X-Robots-Tag": "noindex", "Referrer-Policy": "no-referrer", "Cache-Control": "no-store" };
const MAX_URL = 2048;
const MAX_TEXT = 2000;

function answer(body, status, extra = {}) {
  return new Response(body, { status, headers: { ...HEADERS, "Content-Type": "text/plain; charset=utf-8", ...extra } });
}

// A target the counter may send a reader to: an absolute http(s) address, never javascript:, data: or a relative path.
export function target(raw) {
  if (!raw || raw.length > MAX_URL) return null;
  let url;
  try { url = new URL(raw); } catch { return null; }
  return url.protocol === "https:" || url.protocol === "http:" ? url.toString() : null;
}

async function go(request, env) {
  const to = target(new URL(request.url).searchParams.get("u"));
  if (!to) return answer("Not a link this page can open.", 400);
  try {
    await env.DB.prepare("INSERT INTO clicks (at, url) VALUES (?, ?)").bind(new Date().toISOString(), to).run();
  } catch (e) {
    // a counter that fails never stops the reader: the link still opens
  }
  return new Response(null, { status: 302, headers: { ...HEADERS, Location: to } });
}

async function feedback(request, env) {
  if (request.method !== "POST") return answer("Send feedback from the form.", 405, { Allow: "POST" });
  const length = Number(request.headers.get("Content-Length") || "0");
  if (length > MAX_TEXT * 4 + 1024) return answer("Too long.", 413);
  let text = "";
  const type = request.headers.get("Content-Type") || "";
  try {
    if (type.includes("application/json")) text = String((await request.json()).text || "");
    else text = String((await request.formData()).get("text") || "");
  } catch {
    return answer("Could not read the feedback.", 400);
  }
  text = text.trim();
  if (!text) return answer("Empty feedback.", 400);
  if (text.length > MAX_TEXT) return answer("Too long.", 413);
  await env.DB.prepare("INSERT INTO feedback (at, text) VALUES (?, ?)").bind(new Date().toISOString(), text).run();
  return answer("Thank you.", 200);
}

export default {
  async fetch(request, env) {
    const path = new URL(request.url).pathname;
    if (path === "/go") return go(request, env);
    if (path === "/feedback") return feedback(request, env);
    const asset = await env.ASSETS.fetch(request);
    // a data file that isn't there is a 404, never the single-page fallback's index.html
    if (path.startsWith("/data/") && !(asset.headers.get("Content-Type") || "").includes("json"))
      return answer("Not in the Showcase.", 404);
    return asset;
  },
};
