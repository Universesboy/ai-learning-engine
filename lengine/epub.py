"""EPUB import with the standard library only (zipfile + xml.etree + html.parser).

ebooklib is AGPL, so it is avoided like PyMuPDF. An EPUB is a zip: META-INF/container.xml names the package
document (OPF), whose manifest lists the files, whose spine gives the reading order, and whose navigation
document (EPUB 3 nav.xhtml) or NCX (EPUB 2) gives the table of contents.

The reader shows the original file (foliate-js in the browser). This module only produces what the rest of the
engine needs: readable text in reading order for search, citations and knowledge maps, cut into "pages" of
about TEXT_PAGE_CHARS characters that each remember the spine document (href) they came from, and chapters that
follow the book's own table of contents. Encrypted (DRM) books are refused with a clear message.
"""
from __future__ import annotations

import posixpath
import re
import zipfile
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote
from xml.etree import ElementTree as ET

NS = {
    "c": "urn:oasis:names:tc:opendocument:xmlns:container",
    "opf": "http://www.idpf.org/2007/opf",
    "dc": "http://purl.org/dc/elements/1.1/",
    "ncx": "http://www.daisy.org/z3986/2005/ncx/",
    "x": "http://www.w3.org/1999/xhtml",
    "epub": "http://www.idpf.org/2007/ops",
    "enc": "urn:oasis:names:tc:opendocument:xmlns:container",
}
# Font obfuscation is not DRM: the text is readable. Anything else in encryption.xml locks the content.
FONT_OBFUSCATION = {"http://www.idpf.org/2008/embedding", "http://ns.adobe.com/pdf/enc#RC"}
PAGE_CHARS = 1500


class EpubError(ValueError):
    pass


@dataclass
class TocEntry:
    title: str
    href: str          # spine document path inside the zip (no fragment)
    fragment: str | None
    depth: int


@dataclass
class EpubBook:
    title: str | None
    author: str | None
    language: str | None
    spine: list[str]                      # zip paths in reading order (linear items)
    toc: list[TocEntry]
    texts: dict[str, str] = field(default_factory=dict)   # zip path -> plain text with blank lines between blocks


def _xml(z: zipfile.ZipFile, name: str) -> ET.Element:
    try:
        return ET.fromstring(z.read(name))
    except KeyError:
        raise EpubError(f"EPUB 缺少文件：{name}")
    except ET.ParseError as e:
        raise EpubError(f"EPUB 里的 {name} 不是有效的 XML：{e}")


def _join(base: str, href: str) -> tuple[str, str | None]:
    href, _, frag = unquote(href).partition("#")
    path = posixpath.normpath(posixpath.join(posixpath.dirname(base), href)) if href else base
    return path, frag or None


def _check_drm(z: zipfile.ZipFile) -> None:
    if "META-INF/encryption.xml" not in z.namelist():
        return
    root = _xml(z, "META-INF/encryption.xml")
    algos = {m.get("Algorithm") for m in root.iter() if m.tag.endswith("EncryptionMethod")}
    if algos - FONT_OBFUSCATION:
        raise EpubError("这本 EPUB 受 DRM 加密保护，无法读取。请导入没有加密的版本（例如自己购买后合法导出的无 DRM 文件）。")
    if "META-INF/rights.xml" in z.namelist():
        raise EpubError("这本 EPUB 带有版权保护（rights.xml），无法读取。")


class _Text(HTMLParser):
    """XHTML -> text. Block elements end a paragraph; headings become Markdown headings so the text keeps its
    structure; scripts, styles and the <head> are dropped. Nothing is reworded."""
    BLOCK = {"p", "div", "section", "article", "blockquote", "li", "tr", "br", "hr", "pre", "figure", "figcaption",
             "table", "ul", "ol", "dl", "dt", "dd", "aside", "header", "footer", "nav", "td", "th"}
    SKIP = {"script", "style", "head", "title"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.cur: list[str] = []
        self.skip = 0
        self.heading = 0
        self.li = False

    def _flush(self):
        text = re.sub(r"[ \t\r\n ]+", " ", "".join(self.cur)).strip()
        self.cur = []
        if text:
            if self.heading:
                text = "#" * min(self.heading, 6) + " " + text
            elif self.li:
                text = "- " + text
            self.out.append(text)

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skip += 1
        elif re.fullmatch(r"h[1-6]", tag):
            self._flush()
            self.heading = int(tag[1])
        elif tag in self.BLOCK:
            self._flush()
            self.li = tag == "li"
        elif tag == "img":
            alt = dict(attrs).get("alt")
            if alt and alt.strip():
                self.cur.append(f"[图：{alt.strip()}]")

    def handle_endtag(self, tag):
        if tag in self.SKIP:
            self.skip = max(0, self.skip - 1)
        elif re.fullmatch(r"h[1-6]", tag):
            self._flush()
            self.heading = 0
        elif tag in self.BLOCK:
            self._flush()
            self.li = False

    def handle_data(self, data):
        if not self.skip:
            self.cur.append(data)

    def text(self) -> str:
        self._flush()
        return "\n\n".join(self.out)


def html_text(raw: bytes) -> str:
    p = _Text()
    p.feed(raw.decode("utf-8", errors="replace"))
    p.close()
    return p.text()


def _nav_toc(z: zipfile.ZipFile, nav_path: str) -> list[TocEntry]:
    root = _xml(z, nav_path)
    navs = [n for n in root.iter(f"{{{NS['x']}}}nav") if n.get(f"{{{NS['epub']}}}type", "").split().count("toc")]
    if not navs:
        navs = list(root.iter(f"{{{NS['x']}}}nav"))[:1]
    out: list[TocEntry] = []

    def walk(ol: ET.Element, depth: int):
        for li in ol.findall("x:li", NS):
            a = li.find("x:a", NS)
            if a is None:
                a = li.find("x:span", NS)
            if a is not None:
                title = re.sub(r"\s+", " ", "".join(a.itertext())).strip()
                href = a.get("href")
                if href and title:
                    path, frag = _join(nav_path, href)
                    out.append(TocEntry(title, path, frag, depth))
            sub = li.find("x:ol", NS)
            if sub is not None:
                walk(sub, depth + 1)

    for nav in navs:
        ol = nav.find("x:ol", NS)
        if ol is not None:
            walk(ol, 0)
    return out


def _ncx_toc(z: zipfile.ZipFile, ncx_path: str) -> list[TocEntry]:
    root = _xml(z, ncx_path)
    out: list[TocEntry] = []

    def walk(el: ET.Element, depth: int):
        for np in el.findall("ncx:navPoint", NS):
            label = np.find("ncx:navLabel/ncx:text", NS)
            content = np.find("ncx:content", NS)
            if label is not None and content is not None and content.get("src"):
                path, frag = _join(ncx_path, content.get("src"))
                out.append(TocEntry(re.sub(r"\s+", " ", label.text or "").strip() or "（无标题）", path, frag, depth))
            walk(np, depth + 1)

    nav_map = root.find("ncx:navMap", NS)
    if nav_map is not None:
        walk(nav_map, 0)
    return out


def read(path: str | Path) -> EpubBook:
    try:
        z = zipfile.ZipFile(path)
    except zipfile.BadZipFile:
        raise EpubError("文件不是有效的 EPUB（无法作为 zip 打开）")
    with z:
        _check_drm(z)
        container = _xml(z, "META-INF/container.xml")
        rootfile = container.find(".//c:rootfile", NS)
        if rootfile is None or not rootfile.get("full-path"):
            raise EpubError("EPUB 的 container.xml 没有指明内容文件")
        opf_path = rootfile.get("full-path")
        opf = _xml(z, opf_path)
        meta = opf.find("opf:metadata", NS)
        first = lambda tag: next((re.sub(r"\s+", " ", e.text).strip() for e in (meta.findall(f"dc:{tag}", NS) if meta is not None else [])
                                  if e.text and e.text.strip()), None)
        manifest = {}
        nav_path = ncx_path = None
        for item in opf.findall("opf:manifest/opf:item", NS):
            p, _ = _join(opf_path, item.get("href", ""))
            manifest[item.get("id")] = (p, item.get("media-type", ""))
            if "nav" in (item.get("properties") or "").split():
                nav_path = p
            if item.get("media-type") == "application/x-dtbncx+xml":
                ncx_path = p
        spine_el = opf.find("opf:spine", NS)
        if spine_el is None:
            raise EpubError("EPUB 没有阅读顺序（spine）")
        if not ncx_path and spine_el.get("toc") in manifest:
            ncx_path = manifest[spine_el.get("toc")][0]
        spine = []
        for ref in spine_el.findall("opf:itemref", NS):
            if ref.get("linear", "yes") == "no":
                continue
            p, mt = manifest.get(ref.get("idref"), (None, ""))
            if p and ("html" in mt or p.endswith((".xhtml", ".html", ".htm"))):
                spine.append(p)
        if not spine:
            raise EpubError("EPUB 的阅读顺序里没有正文")
        toc: list[TocEntry] = []
        try:
            toc = _nav_toc(z, nav_path) if nav_path else []
        except EpubError:
            toc = []
        if not toc and ncx_path:
            try:
                toc = _ncx_toc(z, ncx_path)
            except EpubError:
                toc = []
        texts = {}
        for p in spine:
            try:
                texts[p] = html_text(z.read(p))
            except KeyError:
                texts[p] = ""
        book = EpubBook(first("title"), first("creator"), first("language"), spine, [t for t in toc if t.href in texts], texts)
    if not any(t.strip() for t in book.texts.values()):
        raise EpubError("EPUB 里没有可读的文字（可能全部是图片）")
    return book


def _paginate(text: str, target: int = PAGE_CHARS) -> list[str]:
    paras = [p for p in text.split("\n\n") if p.strip()]
    pages, cur = [], ""
    for p in paras:
        if cur and len(cur) + len(p) > target:
            pages.append(cur)
            cur = p
        else:
            cur = f"{cur}\n\n{p}" if cur else p
    if cur:
        pages.append(cur)
    return pages


def structure(book: EpubBook, fallback_title: str = "正文"):
    """(pages, chapters, page_hrefs): pages in reading order, each tagged with its spine document; chapters
    start at the spine documents the table of contents points to (top-level entries, or the first level that
    has more than one entry), so a chapter never starts mid-page. Spine documents before the first chapter
    form a 前言 chapter."""
    from .ingest import Chapter

    pages: list[str] = []
    hrefs: list[str] = []
    first_page: dict[str, int] = {}
    for p in book.spine:
        first_page[p] = len(pages) + 1
        for piece in _paginate(book.texts.get(p, "")):
            pages.append(piece)
            hrefs.append(p)
    if not pages:
        return [], [], []
    levels = sorted({t.depth for t in book.toc})
    level = next((d for d in levels if sum(t.depth == d for t in book.toc) > 1), levels[0] if levels else 0)
    marks: list[tuple[str, str]] = []
    seen = set()
    for t in book.toc:
        if t.depth == level and t.href not in seen and first_page.get(t.href, 0) <= len(pages):
            seen.add(t.href)
            marks.append((t.title, t.href))
    marks.sort(key=lambda m: book.spine.index(m[1]))
    starts = []
    for title, href in marks:
        pg = first_page[href]
        # an empty spine document (e.g. an image-only title page) starts where the next text starts
        if pg > len(pages):
            continue
        if starts and starts[-1][1] == pg:
            continue
        starts.append((title, pg, href))
    chapters: list[Chapter] = []
    if not starts or starts[0][1] > 1:
        end = (starts[0][1] - 1) if starts else len(pages)
        chapters.append(Chapter("前言" if starts else (book.title or fallback_title), 1, end, "front" if starts else "body"))
    from .ingest import _classify
    for i, (title, pg, href) in enumerate(starts):
        end = starts[i + 1][1] - 1 if i + 1 < len(starts) else len(pages)
        kind = _classify(title, before_first_chapter=False)
        sections = [(t.title, first_page[t.href]) for t in book.toc
                    if t.depth > level and first_page.get(t.href, 0) and pg <= first_page[t.href] <= end]
        chapters.append(Chapter(title, pg, end, kind, sections=sections))
    return pages, chapters, hrefs
