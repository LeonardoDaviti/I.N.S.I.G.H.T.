import { forwardRef, type AnchorHTMLAttributes, type ReactNode } from 'react';
import { Link, type LinkProps } from 'react-router-dom';
import { cn } from '../../lib/utils';

const LINK = 'text-link rounded-sm focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-fg';

/** A link whose text is a web address is one long word: it may break anywhere, so it never widens the page past a
 *  phone's screen (an entity's Cited list was 640 px wide on 390, 0308). Other link text breaks as words do. */
const URL_TEXT = '[overflow-wrap:anywhere]';
function isAddressText(children: ReactNode): boolean {
  return typeof children === 'string' && /^(?:[a-z][a-z0-9+.-]*:\/\/|www\.)\S{16,}/i.test(children.trim());
}

/** An underlined link in the text colour; internal paths go through the router, `external` opens a new tab
 *  (`rel="noreferrer"`). */
export const TextLink = forwardRef<HTMLAnchorElement, LinkProps & { muted?: boolean }>(function TextLink(
  { className, muted = false, ...props },
  ref,
) {
  return <Link ref={ref} className={cn(LINK, muted && 'text-fg-2', isAddressText(props.children) && URL_TEXT, className)} {...props} />;
});

export const ExternalLink = forwardRef<HTMLAnchorElement, AnchorHTMLAttributes<HTMLAnchorElement>>(function ExternalLink(
  { className, ...props },
  ref,
) {
  return <a ref={ref} target="_blank" rel="noreferrer noopener" className={cn(LINK, isAddressText(props.children) && URL_TEXT, className)} {...props} />;
});

export default TextLink;
