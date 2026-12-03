// Showcase (0284): the public pages' few shared pieces. Deliberately separate from the app's components.
import { useState, type AnchorHTMLAttributes, type MouseEvent, type ReactNode } from 'react'
import { FEEDBACK_MAX, sendFeedback } from './feedback'
import type { Loaded } from './publicData'
import { base, fmtDate, navigate, outHref, outRel, to, usePath, words } from './router'
import type { PostRef, ThingPost } from './types'

/** An in-site link: a real <a> (open in a new tab works), routed without a reload on a plain click. */
export function Link({ href, ...rest }: { href: string } & AnchorHTMLAttributes<HTMLAnchorElement>) {
  const onClick = (e: MouseEvent<HTMLAnchorElement>) => {
    if (e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return
    e.preventDefault()
    navigate(href)
  }
  return <a href={base + href} onClick={onClick} {...rest} />
}

/** An outbound link: a new tab, no opener, no referrer. */
export function Out({ url, className, children }: { url: string; className?: string; children: ReactNode }) {
  return (
    <a href={outHref(url)} target="_blank" rel={outRel()} className={className}>
      {children}
    </a>
  )
}

/** "Source · 3 Dec 2026", skipping the missing parts. */
export function Meta({ parts, className = '' }: { parts: (string | undefined | false)[]; className?: string }) {
  const shown = parts.filter(Boolean)
  if (!shown.length) return null
  return <div className={`text-small text-fg-3 ${className}`}>{shown.join(' · ')}</div>
}

export function Thumb({ src, className }: { src?: string; className: string }) {
  const [broken, setBroken] = useState(false)
  if (!src || broken) return null
  return <img src={src} alt="" loading="lazy" referrerPolicy="no-referrer" className={className} onError={() => setBroken(true)} />
}

export function H2({ children }: { children: ReactNode }) {
  return <h2 className="mb-2 mt-8 text-micro font-semibold uppercase tracking-wide text-fg-3">{children}</h2>
}

/** A list of posts that open the original (with an optional label before the title). */
export function PostList({ posts }: { posts: ((PostRef | ThingPost) & { label?: string; byline?: string })[] }) {
  return (
    <ul className="space-y-2">
      {posts.map((p, i) => (
        <li key={`${p.url}-${i}`} className="text-body">
          {p.label && <span className="mr-2 rounded bg-raised px-1.5 py-0.5 text-micro text-fg-2">{words(p.label)}</span>}
          <Out url={p.url} className="text-fg hover:underline">{p.title}</Out>
          <Meta parts={['source' in p && p.source, p.byline, fmtDate(p.at)]} />
        </li>
      ))}
    </ul>
  )
}

export function Bullets({ items }: { items: string[] }) {
  return (
    <ul className="list-disc space-y-1 pl-5 text-body text-fg">
      {items.map((t, i) => <li key={i}>{t}</li>)}
    </ul>
  )
}

/** Loading, missing and failed states; renders children only once the file is there. */
export function Await<T>({ loaded, what, children }: { loaded: Loaded<T>; what: string; children: (data: T) => ReactNode }) {
  if (loaded.state === 'ready') return <>{children(loaded.data)}</>
  if (loaded.state === 'loading') return <p className="text-body text-fg-3">Loading…</p>
  if (loaded.state === 'missing') return <NotFound what={what} />
  return <p className="text-body text-fg-2">This {what} could not be loaded. Try again in a moment.</p>
}

export function NotFound({ what = 'page' }: { what?: string }) {
  return (
    <div className="py-10">
      <h1 className="text-title text-fg">Not here</h1>
      <p className="mt-2 text-body text-fg-2">
        This {what} is not in the Showcase (it may have left the latest export). <Link href={to.news()} className="underline">Back to News</Link>
      </p>
    </div>
  )
}

function Feedback() {
  const page = usePath()
  const [open, setOpen] = useState(false)
  const [text, setText] = useState('')
  const [state, setState] = useState<'idle' | 'sending' | 'sent' | 'failed'>('idle')
  if (!open) {
    return (
      <button type="button" onClick={() => { setOpen(true); setState('idle') }} className="underline hover:text-fg">
        Feedback
      </button>
    )
  }
  if (state === 'sent') return <p>Thank you, it was sent.</p>
  return (
    <form
      className="mt-2 w-full"
      onSubmit={async (e) => {
        e.preventDefault()
        setState('sending')
        const ok = await sendFeedback(text, page)
        setState(ok ? 'sent' : 'failed')
        if (ok) setText('')
      }}
    >
      <label htmlFor="feedback" className="block text-small text-fg-2">What would you change, or what was wrong? (text only)</label>
      <textarea
        id="feedback"
        value={text}
        maxLength={FEEDBACK_MAX}
        onChange={(e) => setText(e.target.value)}
        rows={4}
        className="mt-1 w-full rounded border border-line bg-surface p-2 text-body text-fg"
      />
      <div className="mt-1 flex items-center gap-3">
        <button type="submit" disabled={!text.trim() || state === 'sending'} className="rounded bg-inverse px-3 py-1 text-small text-inverse-fg disabled:opacity-50">
          {state === 'sending' ? 'Sending…' : 'Send'}
        </button>
        <button type="button" onClick={() => setOpen(false)} className="text-small underline">Cancel</button>
        <span className="ml-auto text-micro">{text.length}/{FEEDBACK_MAX}</span>
      </div>
      {state === 'failed' && <p className="mt-1 text-small text-fg">It could not be sent. Try again later.</p>}
    </form>
  )
}

export function Shell({ children }: { children: ReactNode }) {
  return (
    <div className="mx-auto min-h-screen max-w-2xl px-4 pb-10 pt-5">
      <header className="mb-6 flex items-baseline gap-4 border-b border-line pb-3">
        <Link href={to.news()} className="text-heading text-fg">INSIGHT</Link>
        <span className="text-micro text-fg-3">Showcase · beta</span>
        <nav className="ml-auto flex gap-4 text-small text-fg-2">
          <Link href={to.news()} className="hover:text-fg">News</Link>
          <Link href={to.about()} className="hover:text-fg">About</Link>
        </nav>
      </header>
      <main>{children}</main>
      <footer className="mt-12 flex flex-wrap items-baseline gap-x-4 gap-y-1 border-t border-line pt-3 text-small text-fg-3">
        <span>A view-only copy. Every article belongs to its publisher.</span>
        <Feedback />
      </footer>
    </div>
  )
}
