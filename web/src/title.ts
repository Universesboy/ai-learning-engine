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

// Only marks that file names leave behind are cut. "三体-死神永生" or "《论语》别裁" look much like them, so when in doubt
// the title stays as it is: a long name is a smaller harm than two volumes that read the same.
const SURNAME = /^[王李张刘陈杨黄赵吴周徐孙马朱胡郭何林罗郑梁谢宋唐许韩冯邓曹彭曾萧田董袁潘蒋蔡余杜叶程苏魏吕丁任沈姚卢姜崔钟谭陆汪范石廖贾韦付邹熊孟秦邱侯江尹薛雷史龙段][\u3400-\u9fff]{1,2}$/
const BILINGUAL = '（中英双语）'

function shorten(title: string): string {
  let t = title.trim()
  const bilingual = t.endsWith(BILINGUAL)                                         // the app's own mark for a translated copy
  if (bilingual) t = t.slice(0, -BILINGUAL.length)
  t = t.replace(/^\d{2}_\d{2}_(?=\D)/, '')                                        // "03_12_费曼…": a numbered download
  t = t.replace(/(?:\s*\([^()]*\))?\s*\([^()]*(?:z-lib|1lib|libgen)[^()]*\)/gi, '')   // "(陈波) (z-library.sk, …)": author and site
  t = t.replace(/\.(?:pdf|epub|mobi|azw3?)(?=$|[-\s_(（]).*$/i, '')                 // the file ending and all behind it
  const quoted = t.match(/^[^《》]{1,20}\s*[-—]\s*《([^》]+)》$/)                     // 作者 -《书名》
    ?? t.match(/^《([^》]+)》[\u3400-\u9fff]{1,8}·[\u3400-\u9fff]{1,8}$/)             // 《书名》丹尼尔·卡尼曼
  if (quoted) t = quoted[1]
  if (CJK.test(t)) {
    // a Chinese name followed by its English one, author and publisher: "中文名-English Title-Publisher (2020)"
    const latin = t.match(/^(.*?[\u3400-\u9fff）)])\s*-\s*([[(]?[A-Za-z0-9][^\u3400-\u9fff]*)$/)
    if (latin && CJK.test(latin[1]) && latin[2].split(/[\s-]+/).length >= 3) t = latin[1]
    t = t.replace(/\s*[[(（]\s*(?:978)?\d{10,13}\s*[\])）]/g, '')                    // ISBN
    t = t.replace(/\s*\(?\[[美英日德法意俄奥加澳荷瑞以印韩]国?\][^()]*\)?\s*$/, '')       // "([日]井上理)", "[美] Steven …"
    t = t.replace(/\s*-\s*[\u3400-\u9fff]{1,8}(?:·[\u3400-\u9fff]{1,8})+.*$/, '')   // "-彼得·蒂尔 & …": a translated name
    t = t.replace(/\s*-\s*([\u3400-\u9fff]{2,3})$/, (all, name) => (SURNAME.test(name) ? '' : all))   // "-黄铁鹰"
    t = t.replace(/[（(][^（()）]*$/, '')                                            // a bracket the file name cut off
    t = t.replace(/(\d)_(?=\d)/g, '$1/').replace(/_\s*/g, '：')
  }
  t = t.replace(/\s{2,}/g, ' ').trim()
  return t.length >= 2 ? t + (bilingual ? BILINGUAL : '') : title
}

/** At most n characters, for chips and graph labels. */
export const short = (s: string, n: number) => (s.length > n ? `${s.slice(0, n - 1)}…` : s)
