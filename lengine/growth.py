"""Personal growth notes: Markdown files kept by another Claude project and shown read-only here.

They live in DATA/growth (never in the repository) and are replaced by importing .md files or a .zip.
Every path is checked to stay inside that folder, zip entries included.
"""
from __future__ import annotations

import io
import os
import re
import tempfile
import zipfile
from pathlib import Path, PurePosixPath

# (key, label, how files are matched); the order is the page's tab order
SECTIONS = [
    ("overview", "总览", "growth-map.md"),
    ("capabilities", "能力", "capabilities.md"),
    ("projects", "项目", "projects/"),
    ("resources", "资源", "resources/"),
    ("reviews", "复盘", "reviews/"),
    ("journal", "日志", "journal.md"),
    ("integration", "知识关联", "integration.md"),
]
OTHER = ("other", "其他")
MAX_FILE = 2 << 20          # one note
MAX_TOTAL = 20 << 20        # one import, after unzipping
MAX_FILES = 500
JUNK = re.compile(r"(^|/)(__MACOSX/|\.DS_Store$|Thumbs\.db$|desktop\.ini$)", re.I)


_UMASK = os.umask(0); os.umask(_UMASK)


class GrowthError(ValueError):
    """A rejected import; the message is shown to the user as is."""


def clean_rel(name: str) -> str:
    """The upload's relative path as 'a/b.md', or GrowthError if it could leave the growth folder or is not .md."""
    raw = (name or "").replace("\\", "/")
    parts = [p for p in raw.split("/") if p not in ("", ".")]
    if not parts or raw.startswith("/") or re.match(r"^[A-Za-z]:", raw) or any(p == ".." for p in parts):
        raise GrowthError(f"路径不安全：{name}")
    if any(p.startswith(".") or "\x00" in p for p in parts):
        raise GrowthError(f"不接受隐藏文件：{name}")
    if not parts[-1].lower().endswith(".md"):
        raise GrowthError(f"只接受 .md 文件：{name}")
    return "/".join(parts)


def _inside(root: Path, rel: str) -> Path:
    p = (root / rel).resolve()
    if root.resolve() not in p.parents:
        raise GrowthError(f"路径不安全：{rel}")
    return p


def section_of(rel: str) -> str:
    rel = rel.lower()
    for key, _label, match in SECTIONS:
        if rel == match or (match.endswith("/") and rel.startswith(match)):
            return key
    return OTHER[0]


def _title(text: str, rel: str) -> str:
    for line in text.splitlines()[:40]:
        if m := re.match(r"^#{1,3}\s+(.+?)\s*#*\s*$", line):
            return m.group(1)
    return PurePosixPath(rel).stem


def tree(root: Path) -> dict:
    files = []
    if root.is_dir():
        base = root.resolve()
        for p in sorted(root.rglob("*")):
            if p.suffix.lower() != ".md":
                continue
            rel = p.relative_to(root).as_posix()
            if p.is_symlink() or not p.is_file() or base not in p.resolve().parents or any(s.startswith(".") for s in rel.split("/")):
                continue
            with p.open(encoding="utf-8", errors="replace") as f:
                head = f.read(4000)
            st = p.stat()
            files.append({"path": rel, "title": _title(head, rel), "section": section_of(rel),
                          "size": st.st_size, "mtime": int(st.st_mtime)})
    groups = []
    for key, label, _m in [*SECTIONS, (*OTHER, "")]:
        fs = [f for f in files if f["section"] == key]
        if key == "reviews":  # newest week first (2026-W49 after 2026-W48), the folder's README last
            fs.sort(key=lambda f: (not f["path"].lower().endswith("readme.md"), f["path"]), reverse=True)
        if key != OTHER[0] or fs:
            groups.append({"key": key, "label": label, "files": fs})
    return {"sections": groups, "count": len(files), "updated": max((f["mtime"] for f in files), default=None)}


def read(root: Path, rel: str) -> dict:
    rel = clean_rel(rel)
    p = _inside(root, rel)
    if not p.is_file():
        raise FileNotFoundError(rel)
    text = p.read_text(encoding="utf-8", errors="replace")
    return {"path": rel, "title": _title(text, rel), "section": section_of(rel), "text": text,
            "mtime": int(p.stat().st_mtime)}


def _strip_common_top(items: list[tuple[str, bytes]]) -> list[tuple[str, bytes]]:
    """A zipped or picked 'growth/' folder: drop the shared top folder so growth/projects/a.md lands at projects/a.md."""
    tops = {rel.split("/", 1)[0] for rel, _ in items}
    known = {m.rstrip("/") for _k, _l, m in SECTIONS}
    if len(tops) == 1 and all("/" in rel for rel, _ in items) and tops.pop().lower() not in known:
        return [(rel.split("/", 1)[1], data) for rel, data in items]
    return items


def _unzip(blob: bytes, name: str, skipped: list[str]) -> list[tuple[str, bytes]]:
    """A zipped folder may hold images or editor files next to the notes: those are skipped and reported.
    An entry that would leave the growth folder still rejects the whole import."""
    try:
        zf = zipfile.ZipFile(io.BytesIO(blob))
    except zipfile.BadZipFile:
        raise GrowthError(f"不是有效的 zip 文件：{name}")
    out, total = [], 0
    with zf:
        for info in zf.infolist():
            if info.is_dir() or JUNK.search(info.filename.replace("\\", "/")):
                continue
            fname = info.filename.replace("\\", "/")
            parts = [p for p in fname.split("/") if p not in ("", ".")]
            if not any(p == ".." for p in parts) and not fname.startswith("/") and parts and (
                    not parts[-1].lower().endswith(".md") or any(p.startswith(".") for p in parts)):
                skipped.append(info.filename)
                continue
            rel = clean_rel(info.filename)
            if info.file_size > MAX_FILE:
                raise GrowthError(f"文件太大（单个上限 2 MB）：{info.filename}")
            total += info.file_size
            if total > MAX_TOTAL or len(out) >= MAX_FILES:
                raise GrowthError("zip 解压后太大（上限 20 MB / 500 个文件）")
            with zf.open(info) as f:
                data = f.read(MAX_FILE + 1)  # file_size in the header can lie
            if len(data) > MAX_FILE:
                raise GrowthError(f"文件太大（单个上限 2 MB）：{info.filename}")
            out.append((rel, data))
    return out


def save(root: Path, uploads: list[tuple[str, bytes]], skipped: list[str] | None = None) -> list[str]:
    """Validates every upload first, then writes them all; nothing is written if any one is rejected.
    uploads: (file name as sent, which may carry a relative folder path, content)."""
    items: list[tuple[str, bytes]] = []
    for name, blob in uploads:
        if (name or "").lower().endswith(".zip"):
            items += _unzip(blob, name, skipped if skipped is not None else [])
        elif JUNK.search((name or "").replace("\\", "/")):
            continue
        else:
            rel = clean_rel(name)
            if len(blob) > MAX_FILE:
                raise GrowthError(f"文件太大（单个上限 2 MB）：{name}")
            items.append((rel, blob))
    if not items:
        raise GrowthError("没有找到 .md 文件")
    if len(items) > MAX_FILES or sum(len(b) for _, b in items) > MAX_TOTAL:
        raise GrowthError("一次导入太多（上限 20 MB / 500 个文件）")
    items = _strip_common_top(items)
    texts = {}
    for rel, blob in items:
        try:
            texts[rel] = blob.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise GrowthError(f"不是 UTF-8 编码的文本：{rel}")
    targets = {rel: _inside(root, rel) for rel in texts}
    for rel, p in targets.items():
        p.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=f".{p.name}.", suffix=".part")  # unique: imports may overlap
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
                f.write(texts[rel])
            os.chmod(tmp, 0o666 & ~_UMASK)  # mkstemp makes 0600; keep notes as readable as other data files
            os.replace(tmp, p)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
    return sorted(texts)
