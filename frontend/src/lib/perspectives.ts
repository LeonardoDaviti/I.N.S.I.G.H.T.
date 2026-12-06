/** Why code gave a member its label, in plain words (the backend's perspectives rules `code:<rule>`). */
const RULE_WORDS: Record<string, string> = {
  links: 'the page most posts link to',
  maker: 'the maker’s own post',
  'maker-page': 'the maker’s own page',
  'maker-link': 'links to the maker’s page',
  'same-page': 'the same page as an earlier post',
  'nothing-own': 'adds nothing of its own',
  copy: 'a copy of an earlier post',
};

/** Who labelled a member: "Haiku", or "by rule: <why>" (0308: never the raw "code: maker link"). */
export function byWords(by: string | null): string {
  if (!by) return '';
  if (by === 'haiku') return 'Haiku';
  const rule = by.replace(/^code:/, '');
  return `by rule: ${RULE_WORDS[rule] ?? rule.replace(/[-_]/g, ' ')}`;
}
