/** Opening 全站搜索 from anywhere. The palette (components/SearchPalette.tsx) is mounted once and registers itself. */
let open: () => void = () => {}
export const registerSearch = (fn: () => void) => { open = fn; return () => { if (open === fn) open = () => {} } }

/** Call it directly in the tap: iOS only shows the keyboard for a field focused inside the gesture. */
export const openSearch = () => open()

const mac = typeof navigator !== 'undefined' && /Mac|iPhone|iPad/.test(navigator.platform)
export const SEARCH_KEY = mac ? '⌘K' : 'Ctrl K'
export const isSearchKey = (e: KeyboardEvent) => (e.ctrlKey || e.metaKey) && !e.altKey && !e.shiftKey && e.key.toLowerCase() === 'k'
