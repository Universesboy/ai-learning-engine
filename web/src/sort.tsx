import { useMemo, useState } from 'react'

/** One way to order a list. `cmp` absent means "leave the list in the order the server sent it". */
export interface SortOption<T> { key: string; label: string; cmp?: (a: T, b: T) => number }

const zh = new Intl.Collator('zh-CN', { numeric: true, sensitivity: 'base' })
// the zh collation puts Chinese ahead of English; an A-to-Z list reads better with numbers, then English, then Chinese
const group = (s: string) => /^[0-9]/.test(s) ? 0 : /^[A-Za-z]/.test(s) ? 1 : 2

/** By name: numbers, then English by letter, then Chinese by pinyin. Items with no text go last. */
export function byText<T>(get: (x: T) => string | null | undefined) {
  return (a: T, b: T) => {
    const x = (get(a) ?? '').trim(), y = (get(b) ?? '').trim()
    if (!x || !y) return x ? -1 : y ? 1 : 0
    return group(x) - group(y) || zh.compare(x, y)
  }
}

/** By a date or a number. Items that have no value go last whichever way the order runs. */
export function byValue<T>(get: (x: T) => string | number | null | undefined, dir: 'asc' | 'desc') {
  return (a: T, b: T) => {
    const x = get(a), y = get(b)
    const nx = x === null || x === undefined || x === '', ny = y === null || y === undefined || y === ''
    if (nx || ny) return nx ? (ny ? 0 : 1) : -1
    const c = x! < y! ? -1 : x! > y! ? 1 : 0
    return dir === 'asc' ? c : -c
  }
}

/** The chosen order for one list, remembered in this browser. An unknown saved key falls back to the first option. */
export function useSort<T>(storageKey: string, options: SortOption<T>[]) {
  const [saved, setSaved] = useState<string>(() => { try { return localStorage.getItem(storageKey) || '' } catch { return '' } })
  const option = options.find(o => o.key === saved) ?? options[0]
  const pick = (key: string) => { setSaved(key); try { localStorage.setItem(storageKey, key) } catch { /* private mode */ } }
  return { option, pick }
}

/** The items in the chosen order. Sorting is stable, so equal items keep the order they came in. */
export function useSorted<T>(items: T[], option: SortOption<T>): T[] {
  return useMemo(() => option.cmp ? [...items].sort(option.cmp) : items, [items, option])
}

export function SortSelect<T>({ options, value, onChange, className = '' }: { options: SortOption<T>[]; value: string; onChange: (key: string) => void; className?: string }) {
  return (
    <label className={`sort-select ${className}`.trim()}>
      <span className="faint">排序</span>
      <select value={value} onChange={e => onChange(e.target.value)} aria-label="排序方式">
        {options.map(o => <option key={o.key} value={o.key}>{o.label}</option>)}
      </select>
    </label>
  )
}
