// The account's subscriptions page (old Reddit's /subreddits/mine/, 0293): each listed community's name, and the
// address of the next page when there is one. Plain DOM reads only.
() => {
  const names = [...document.querySelectorAll('#siteTable .thing a.title, #siteTable .thing a[data-sr-name]')]
    .map(a => { const m = (a.getAttribute('href') || '').match(/\/r\/([A-Za-z0-9_]+)\/?(?:[?#].*)?$/); return m ? m[1] : null; })
    .filter(Boolean);
  const next = document.querySelector('.nav-buttons .next-button a');
  return {names: [...new Set(names)], next: next ? next.href : null};
}
