// The Showcase's public build check (issue 0284, testing plan 3), run after `vite build --mode public`.
//   node scripts/public-bundle-check.mjs   fail when dist-public's JS holds a private marker (/api/, markx/lab,
//                                          read_at, token), any POST other than the feedback form's one, or is over
//                                          250 KB in total; prints the JS and CSS sizes (raw and gzip)
import { readdirSync, readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { gzipSync } from 'node:zlib';

const dist = join(dirname(fileURLToPath(import.meta.url)), '..', 'dist-public');
const MAX_JS = 250 * 1024;
const FORBIDDEN = ['/api/', 'markx/lab', 'read_at', 'token'];

const files = readdirSync(join(dist, 'assets')).map((name) => join(dist, 'assets', name));
const read = (ext) => files.filter((f) => f.endsWith(ext)).map((f) => ({ f, text: readFileSync(f, 'utf8') }));
const js = read('.js');
const css = read('.css');
const size = (list) => list.reduce((n, { text }) => n + Buffer.byteLength(text), 0);
const gz = (list) => list.reduce((n, { text }) => n + gzipSync(text, { level: 9 }).length, 0);

const problems = [];
if (!js.length) problems.push('no JS found in dist-public/assets');
for (const { f, text } of js) {
  for (const word of FORBIDDEN) if (text.includes(word)) problems.push(`${f}: contains "${word}"`);
  // Exactly one POST is allowed: src/public/feedback.ts's fetch to /feedback.
  for (const m of text.matchAll(/POST/g)) {
    const around = text.slice(Math.max(0, m.index - 200), m.index + 200);
    if (!around.includes('/feedback')) problems.push(`${f}: a POST outside the feedback form`);
  }
}
const posts = js.reduce((n, { text }) => n + (text.match(/POST/g) ?? []).length, 0);
if (posts > 1) problems.push(`${posts} POSTs in the bundle; only the feedback form's one is allowed`);
if (size(js) > MAX_JS) problems.push(`JS is ${size(js)} bytes, over ${MAX_JS}`);

const kb = (n) => `${(n / 1024).toFixed(1)} KB`;
console.log(`public bundle: JS ${kb(size(js))} (${kb(gz(js))} gzip), CSS ${kb(size(css))} (${kb(gz(css))} gzip)`);
if (problems.length) {
  console.error(`public bundle check failed:\n  ${problems.join('\n  ')}`);
  process.exit(1);
}
console.log('public bundle check passed');
