import { Link } from 'react-router-dom'

/** Page citations (p.12, 15) that open the book at that page in the reader. */
export function PageLinks({ bookId, pages, prefix = 'p.' }: { bookId: number; pages: number[]; prefix?: string }) {
  if (!pages.length) return null
  return (
    <span className="page-links">
      {prefix}{pages.map((p, i) => (
        <span key={p}>{i > 0 && ', '}<Link to={`/read/${bookId}?page=${p}`} state={{ back: true }} title={`在原文第 ${p} 页打开`}>{p}</Link></span>
      ))}
    </span>
  )
}
