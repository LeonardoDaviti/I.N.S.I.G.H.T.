// A Reddit thread page as records (0293): the post's counts and each shreddit-comment's attributes with its
// [slot=comment] text, HTML and links (the lab's capture/comments.js, measured on live threads 2026-11-29). Plain
// DOM reads only: no clicks, no requests.
() => {
  const p = document.querySelector('shreddit-post');
  const body = p ? p.querySelector('[slot="text-body"]') : null;
  return {
    post: p ? {id: p.getAttribute('id'), title: p.getAttribute('post-title'), score: p.getAttribute('score'),
               comments: p.getAttribute('comment-count'), created: p.getAttribute('created-timestamp'),
               body_text: body ? (body.innerText || body.textContent || '').trim() : null} : null,
    comments: [...document.querySelectorAll('shreddit-comment')].map(c => {
      const text = c.querySelector('[slot="comment"]');
      return {id: c.getAttribute('thingid'), parent: c.getAttribute('parentid'), author: c.getAttribute('author'),
              score: c.getAttribute('score'), depth: Number(c.getAttribute('depth') || 0), created: c.getAttribute('created'),
              text: text ? (text.innerText || text.textContent || '').trim() : '',
              html: text ? text.innerHTML : '',
              links: [...(text ? text.querySelectorAll('a[href]') : [])].map(a => a.href).slice(0, 10)};
    }),
  };
}
