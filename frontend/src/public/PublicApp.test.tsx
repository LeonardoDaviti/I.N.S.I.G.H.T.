// Showcase (0284): the public pages' routes and News against the contract's sample data.
import { render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import news from '../../public-data/data/news.json'
import { PublicApp } from './PublicApp'
import { match } from './router'

describe('public router', () => {
  it('maps every Showcase path', () => {
    expect(match('/')).toEqual({ page: 'news' })
    expect(match('/s/abc')).toEqual({ page: 'story', id: 'abc' })
    expect(match('/e/abc')).toEqual({ page: 'entity', id: 'abc' })
    expect(match('/t/t1')).toEqual({ page: 'track', id: 't1' })
    expect(match('/t/t1/w/2026-11-30')).toEqual({ page: 'week', id: 't1', week: '2026-11-30' })
    expect(match('/t/t1/table/models')).toEqual({ page: 'table', id: 't1', kind: 'models' })
    expect(match('/about')).toEqual({ page: 'about' })
    expect(match('/settings')).toEqual({ page: 'notfound' })
    expect(match('/s/a/b')).toEqual({ page: 'notfound' })
  })
})

describe('News', () => {
  afterEach(() => vi.unstubAllGlobals())

  it('reads data/news.json: a story row opens its story page, a row without one opens the original', async () => {
    vi.stubGlobal('fetch', vi.fn(async (url: string) =>
      url.endsWith('news.json') ? new Response(JSON.stringify(news), { headers: { 'Content-Type': 'application/json' } }) : new Response('', { status: 404 })))
    render(<PublicApp />)
    const story = await screen.findByRole('link', { name: news.rows[0].title })
    expect(story.getAttribute('href')).toBe(`/s/${news.rows[0].story}`)
    const plain = screen.getByRole('link', { name: news.rows[2].title })
    expect(plain.getAttribute('href')).toBe(news.rows[2].url)
    expect(plain.getAttribute('rel')).toBe('noopener noreferrer')
  })
})
