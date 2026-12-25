/**
 * A book's name as shown. Many titles are the names of the files they came from ("金钱心理学：…-Morgan Housel - The
 * Psychology of Money_ …-Harriman House (2020)"): this keeps the part a reader would call the book by. Only for
 * showing; the stored title is untouched, and the edit form shows that one.
 */
const CJK = /[\u3400-\u9fff]/
const seen = new Map<string, string>()

export function bookTitle(title: string | null | undefined): string {
  if (!title) return ''
  let t = seen.get(title)
  if (t === undefined) { t = shorten(title); seen.set(title, t) }
  return t
}

function shorten(title: string): string {
  let t = title.trim()
  t = t.replace(/^\d{1,2}_\d{1,2}_(?=\D)/, '')                                    // "03_12_费曼…": a numbered download
  t = t.replace(/(?:\s*\([^()]*\))?\s*\([^()]*(?:z-lib|1lib|libgen)[^()]*\)/gi, '')                   // "(陈波) (z-library.sk, …)": author and site
  t = t.replace(/\.(?:pdf|epub|mobi|azw3?)(?=$|[-\s_(（]).*$/i, '')                 // the file ending and all behind it
  const quoted = t.match(/^(?:[^《》]{1,20}\s*[-—]\s*)?《([^》]+)》[^《》]{0,12}$/)       // 作者 -《书名》, 《书名》作者
  if (quoted) t = quoted[1]
  if (CJK.test(t)) {
    // a Chinese name followed by its English one, author and publisher: "中文名-English Title-Publisher (2020)"
    const latin = t.match(/^(.*?[\u3400-\u9fff）)])\s*-\s*[[(]?[A-Za-z0-9][^\u3400-\u9fff]*$/)
    if (latin && CJK.test(latin[1])) t = latin[1]
    t = t.replace(/\s*[[(（]\s*(?:978)?\d{10,13}\s*[\])）]/g, '')                    // ISBN
    t = t.replace(/\s*\(?\[[\u3400-\u9fff]{1,3}\][^()]*\)?\s*$/, '')                // "([日]井上理)", "[美] Steven …"
    t = t.replace(/\s*-\s*[\u3400-\u9fff]{1,8}(?:·[\u3400-\u9fff]{1,8})+.*$/, '')   // "-彼得·蒂尔 & …": a translated name
    t = t.replace(/\s*-\s*(?![\u3400-\u9fff]*[册卷部篇版集章辑要])[\u3400-\u9fff]{2,5}$/, '')
    t = t.replace(/[（(][^（()）]*$/, '')                                            // a bracket the file name cut off                               // "-黄铁鹰", "-彼得德鲁克"
    t = t.replace(/(\d)_(?=\d)/g, '$1/').replace(/_\s*/g, '：')
  }
  t = t.replace(/\s{2,}/g, ' ').trim()
  return t.length >= 2 ? t : title
}

/** At most n characters, for chips and graph labels. */
export const short = (s: string, n: number) => (s.length > n ? `${s.slice(0, n - 1)}…` : s)
