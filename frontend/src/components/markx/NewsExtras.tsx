import type { NewsMarkx } from '../../services/api';
import { CameTrue, SourcesDiffer } from './MarkXBuilt';
import { RowChain } from './MarkXChain';
import { TextLink } from '../ui';

/**
 * One News (0286): what Mark X's News page showed of a row, under the reader's own row: the stories before and after
 * it about the same thing, what came true and where sources differ, how many posts retold it, the names surging in
 * it, and its story sheet. Nothing when the row has none of them.
 */
export default function NewsExtras({ markx }: { markx: NewsMarkx }) {
  const line = [
    markx.folded ? `${markx.folded} retold` : null,
    markx.surging?.length ? `surging: ${markx.surging.join(', ')}` : null,
  ].filter(Boolean).join(' · ');
  const chain = Boolean(markx.chain && (markx.chain.before?.length || markx.chain.after?.length));
  const built = Boolean(markx.built && (markx.built.came_true?.length || markx.built.disputes?.length));
  if (!line && !chain && !built && !markx.story) return null;
  return (
    <div data-news-markx className="mt-1 text-[0.8125rem] leading-5 text-fg-2 max-sm:col-start-1">
      {line ? <p data-news-markx-line className="text-fg-3">{line}</p> : null}
      <RowChain chain={markx.chain} />
      <CameTrue built={markx.built} />
      <SourcesDiffer built={markx.built} />
      {markx.story && (chain || built) ? (
        <p><TextLink to={`/markx/stories/${encodeURIComponent(markx.story)}`}>Perspectives and the story sheet</TextLink></p>
      ) : null}
    </div>
  );
}
