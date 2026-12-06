/** Shared shapes of the reading view. A Locator is where the reader is; every view writes and reads the same
 *  shape, so a position saved in one view (原版 PDF) opens in another (文字版) at the same page. */

export type BookFormat = 'pdf' | 'epub' | 'md' | 'txt'
export type ViewKind = 'original' | 'text'

export interface TocItem {
  id: number; ord: number; title: string; page_start: number; page_end: number
  kind: string | null; part: string | null; locator: string | null
}

export interface Locator {
  view?: ViewKind
  page?: number          // page in the pages table (= printed PDF page for PDFs)
  offset?: number        // 0..1 inside that page
  cfi?: string           // EPUB position (original view)
  href?: string          // EPUB document
  fraction?: number      // EPUB share of the book
  text?: string          // a few words at that place, to check a restored position
}

export interface SavedPosition {
  book_id: number; locator: Locator; progression: number; chapter_id: number | null
  device: string | null; client_time: string | null; updated_at: string; finished_at: string | null; stale?: boolean
}

export interface ReaderMeta {
  book: { id: number; title: string; author: string | null; format: BookFormat; kind: string; pages: number; chars: number; ocr_pages: number }
  file: { available: boolean; url: string | null; size: number | null }
  views: ViewKind[]
  default_view: ViewKind | null
  note: string | null
  toc: TocItem[]
  page_docs: [number, string][]   // EPUB: [first text page, document], in order
  outline: { title: string; depth: number; page: number; chapter_id: number | null }[]
  position: SavedPosition | null
}

export interface Relocation {
  locator: Locator
  progression: number          // 0..1 of the whole book
  chapterId: number | null
  label: string                // 第 12 / 270 页, 第 3 章 · 40%, …
  chapterLeft?: string | null  // 本章还剩 …
  byReader?: boolean           // the reader turned the page or scrolled there (not a jump the view made itself)
}

export interface Target {
  page?: number
  offset?: number
  chapterId?: number
  cfi?: string
  href?: string
  fraction?: number
  query?: string               // flash this text after arriving (search hits)
  near?: string                // put this text at the top (switching 原版 ↔ 文字版), no flash
  anywhere?: boolean           // the query may be anywhere in the chapter, not only on that page (records made in the EPUB)
}

/** What the shell can ask any view to do. */
export interface ReaderViewHandle {
  goTo(t: Target): void
  next(): void
  prev(): void
}

export interface EpubTocItem { label: string; href: string; subitems?: EpubTocItem[] }

export interface SearchHit {
  page: number; locator: string | null; chapter_id: number | null; chapter: string | null
  match: string; before: string; after: string; cfi?: string
}

/** A selection in the book, ready to become a record: its anchor (TextAnchor + view, page, EPUB href/cfi), the
 *  selected words, and where it is on screen (for the toolbar). */
export interface Selected {
  anchor: Record<string, any>
  quote: string
  page: number | null
  rect: DOMRect
}

/** A record as a view needs it to draw it. href: the EPUB document it is in. */
export interface DrawnRecord {
  id: number | string; kind: string; color: string | null; anchor: Record<string, any>; href?: string
}
