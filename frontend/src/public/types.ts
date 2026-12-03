// Showcase (0284): the static export's files, exactly as showcase/CONTRACT.md (format 1) writes them.
// A missing optional field is omitted, never null. Dates are ISO 8601 UTC strings.

export interface Manifest {
  format: number
  built_at: string
  counts: { news: number; stories: number; entities: number; tracks: number }
}

/** A post in a list: News other posts, an entity's story posts and mentions. */
export interface PostRef {
  title: string
  source?: string
  at?: string
  url: string
}

export interface NewsRow {
  id: string
  story?: string
  title: string
  excerpt?: string
  url: string
  source?: string
  platform?: string
  published_at?: string
  thumb?: string
  voices?: number
  first_at?: string
  posts?: PostRef[]
}

export interface News {
  built_at: string
  sections: { title: string; rows: string[] }[]
  rows: NewsRow[]
}

export interface StoryLink {
  story: string
  headline: string
  at?: string
}

export interface Story {
  id: string
  headline: string
  first_at?: string
  event_type?: string
  things?: { id: string; name: string; type?: string; role?: string }[]
  posts?: (PostRef & { id: string; byline?: string; label?: string })[]
  original?: PostRef & { excerpt?: string }
  facts?: string[]
  claims?: string[]
  opinions?: string[]
  before?: StoryLink[]
  after?: StoryLink[]
}

export interface Entity {
  id: string
  name: string
  type?: string
  maker?: { id: string; name: string }
  aliases?: string[]
  addresses?: string[]
  brief?: { text: string; note?: string }[]
  stories?: { story: string; headline: string; first_at?: string; voices?: number; posts_total?: number; posts?: PostRef[] }[]
  mentions?: PostRef[]
  timeline?: { at: string; name: string; kind?: string }[]
}

export interface Track {
  id: string
  name: string
  description?: string
  parent?: string
  weeks?: string[]
  tables?: { kind: string; label?: string; count: number }[]
}

export interface Tracks {
  tracks: Track[]
}

/** A post under a track thing or table row: the contract gives it no source. */
export interface ThingPost {
  title: string
  url: string
  at?: string
}

export interface Issue {
  track: string
  week: { start: string; end: string }
  points?: { text: string }[]
  sections?: {
    kind: string
    header: string
    about?: string
    things?: { name: string; fields?: Record<string, string>; posts?: ThingPost[] }[]
  }[]
}

export interface Table {
  track: string
  kind: string
  count: number
  fields: { name: string; label?: string }[]
  rows: {
    name: string
    fields?: Record<string, string>
    image?: string
    first_at?: string
    last_at?: string
    posts?: ThingPost[]
  }[]
}
