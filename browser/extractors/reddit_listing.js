// A Reddit listing page's posts as records (0293): each shreddit-post element's attributes and its text body's HTML.
// Run inside the page (the browser service's listing call; later the browser extension of 0262). Plain DOM reads only:
// no clicks, no requests. Measured on live pages 2026-11-29 (plan/research/browser-lab, private): every field on all
// 77 posts of a never-visited subreddit.
() => [...document.querySelectorAll('shreddit-post')].map(p => {
  const a = n => p.getAttribute(n);
  const slot = p.querySelector('[slot="text-body"]');
  const body = slot ? (slot.querySelector('[property="schema:articleBody"]') || slot) : null;
  const media = [...p.querySelectorAll('img[src*="redd.it"], img[src*="redditmedia"], shreddit-player, video')]
    .map(m => m.getAttribute('src') || m.getAttribute('poster') || '')
    .filter(s => /^https?:\/\//.test(s)).slice(0, 8);
  const flair = p.querySelector('shreddit-post-flair, flair-tag, [slot="post-flair"]');
  return {
    id: a('id'), subreddit: a('subreddit-prefixed-name'), title: a('post-title'), author: a('author'),
    score: a('score'), comments: a('comment-count'), created: a('created-timestamp'), type: a('post-type'),
    domain: a('domain'), link: a('content-href'), permalink: a('permalink'), nsfw: a('nsfw') !== null,
    flair: flair ? (flair.innerText || flair.textContent || '').trim() || null : null,
    promoted: a('promoted') !== null || !!p.closest('shreddit-ad-post'),
    body_text: body ? (body.innerText || body.textContent || '').trim() || null : null,
    body_html: body ? body.innerHTML : null, media,
  };
})
