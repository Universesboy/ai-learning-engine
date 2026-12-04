"""Import the 政经鲁社长 Patreon member audio (or any folder laid out the same way) as podcast episodes.

Reads 媒体清单.csv (post_id, 标题, 日期, 档位, 时长, 音频路径, 链接 ...) and the timed subtitles
<YYYYMMDD>_<post_id>.zh.vtt next to it. Re-running is safe: episodes already imported (by post_id) are
skipped, and an episode that had no subtitles picks them up once they appear. Nothing in the source folder
is changed or moved.

    # local app: write straight into data/engine.db (the app may be running)
    python scripts/import_podcasts.py --root "C:\\Users\\Colin\\Desktop\\鲁学\\patreon_media"

    # online app: build a bundle (metadata + subtitles, ~10 MB) to upload on the 播客 page
    python scripts/import_podcasts.py --root "...\\patreon_media" --bundle luxue-podcasts.zip

    # list of audio files and their R2 keys, read by the container's upload-media command
    python scripts/import_podcasts.py --root "...\\patreon_media" --upload-list media-upload.tsv

    # one video (subtitles from <name>.zh.vtt next to it, or --vtt); --bundle / --upload-list work the same way
    python scripts/import_podcasts.py --video fixtures/sample-video/sample.mp4 --title "样例：需求与供给"
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path, PureWindowsPath

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from lengine import db, media  # noqa: E402

SERIES_KEY = "luxue"  # media keys look like luxue/<post_id>.m4a


def read_catalogue(root: Path) -> tuple[list[dict], list[dict]]:
    """Entries for every row with audio, and the rows that cannot be imported (with the reason)."""
    path = root / "媒体清单.csv"
    with path.open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    entries, skipped = [], []
    seen: set[str] = set()
    for r in rows:
        pid = (r.get("post_id") or "").strip()
        title = (r.get("标题") or "").strip()
        rel = (r.get("音频路径") or "").strip()
        if not pid:
            skipped.append({"external_id": "", "title": title, "error": "清单这一行没有 post_id"})
            continue
        if pid in seen:
            skipped.append({"external_id": pid, "title": title, "error": "清单里 post_id 重复，只导入第一行"})
            continue
        seen.add(pid)
        if not rel or (r.get("是否成功") or "成功") != "成功":
            skipped.append({"external_id": pid, "title": title, "error": f"没有音频：{r.get('失败原因') or '清单未给出音频路径'}"})
            continue
        local = root.joinpath(*PureWindowsPath(rel).parts)  # the CSV is written on Windows
        ext = local.suffix.lower() or ".m4a"
        entries.append({
            "source_type": "podcast", "external_id": pid, "title": title,
            "published_at": (r.get("日期") or "").strip() or None, "tier": (r.get("档位") or "").strip() or None,
            "series": media.series_for(title), "duration_sec": media.parse_duration(r.get("时长")),
            "external_url": (r.get("链接") or "").strip() or None,
            "media_key": f"{SERIES_KEY}/{pid}{ext}", "media_mime": media.MIME.get(ext, "audio/mp4"),
            "media_path": str(local),
        })
    return entries, skipped


def subtitle_for(root: Path, pid: str) -> str | None:
    """The Chinese track only: other languages in the folder are mislabeled machine output."""
    found = sorted(root.glob(f"*_{pid}.zh.vtt"))
    return found[0].read_text(encoding="utf-8-sig") if found else None


def video_entry(path: Path, title: str | None = None, ext_id: str | None = None, vtt: Path | None = None):
    """One video file as an entry (source type video), with its subtitles if there are any."""
    if not path.is_file():
        raise SystemExit(f"找不到视频文件：{path}")
    with path.open("rb") as f:   # stable id from the content, so re-running (or renaming the file) skips it
        ext_id = ext_id or hashlib.sha1(f.read(1 << 20)).hexdigest()[:12]
    vtt = vtt or next((p for p in (path.with_suffix(".zh.vtt"), path.with_suffix(".vtt")) if p.exists()), None)
    sub = vtt.read_text(encoding="utf-8-sig") if vtt and vtt.exists() else None
    duration = None
    if shutil.which("ffprobe"):
        r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                           capture_output=True, text=True)
        duration = media.parse_duration(r.stdout.strip()) if r.returncode == 0 else None
    if duration is None and sub:
        cues = media.parse_vtt(sub)
        duration = cues[-1].end if cues else None
    ext = path.suffix.lower() or ".mp4"
    return {"source_type": "video", "external_id": ext_id, "title": title or path.stem, "published_at": None,
            "tier": None, "series": None, "duration_sec": duration, "external_url": None,
            "media_key": f"video/{ext_id}{ext}", "media_mime": media.MIME.get(ext, "video/mp4"),
            "media_path": str(path.resolve())}, sub


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", help="folder holding 媒体清单.csv, the .zh.vtt files and 会员/ 核心会员/")
    ap.add_argument("--video", help="import one video file instead of the podcast folder")
    ap.add_argument("--vtt", help="--video: subtitles (default <name>.zh.vtt next to the video)")
    ap.add_argument("--title", help="--video: title (default the file name)")
    ap.add_argument("--id", help="--video: a stable id (default derived from the file content)")
    ap.add_argument("--db", default="data/engine.db")
    ap.add_argument("--bundle", help="write a bundle for the online app instead of importing locally")
    ap.add_argument("--upload-list", help="write <local file>\\t<R2 key> lines for the audio upload")
    args = ap.parse_args(argv)
    if bool(args.root) == bool(args.video):
        ap.error("give either --root (podcast folder) or --video (one video file)")
    if args.video:
        video = Path(args.video)
        e, sub = video_entry(video, args.title, args.id, Path(args.vtt) if args.vtt else None)
        root, entries, skipped = video.resolve().parent, [e], []
        subtitle_for_entry = lambda _e: sub  # noqa: E731
    else:
        root = Path(args.root)
        entries, skipped = read_catalogue(root)
        subtitle_for_entry = lambda e: subtitle_for(root, e["external_id"])  # noqa: E731
    missing_audio = [e for e in entries if not Path(e["media_path"]).exists()]

    if args.upload_list:
        with open(args.upload_list, "w", encoding="utf-8", newline="\n") as f:
            for e in entries:
                if Path(e["media_path"]).exists():
                    rel = Path(e["media_path"]).relative_to(root).as_posix()
                    f.write(f"{rel}\t{media.MEDIA_PREFIX}{e['media_key']}\n")
        size = sum(Path(e["media_path"]).stat().st_size for e in entries if Path(e["media_path"]).exists())
        print(f"{len(entries) - len(missing_audio)} files, {size / 1e9:.2f} GB -> {args.upload_list}")
    if args.bundle:
        subs = {e["external_id"]: s for e in entries if (s := subtitle_for_entry(e))}
        Path(args.bundle).write_bytes(media.make_bundle(entries, subs))
        print(f"bundle: {len(entries)} episodes, {len(subs)} with Chinese subtitles -> {args.bundle}")
    if args.bundle or args.upload_list:
        return 0

    con = db.connect(args.db)
    report = media.import_manifest(con, entries, subtitle_for_entry)
    report["failed"] += skipped
    print(json.dumps({k: (len(v) if k in ("imported", "transcript_added", "updated", "skipped") else v)
                      for k, v in report.items()}, ensure_ascii=False, indent=1))
    if missing_audio:
        print(f"注意：{len(missing_audio)} 集在本机找不到音频文件（仍已登记，可播放线上版）")
    kind = entries[0]["source_type"] if entries else "podcast"
    total = con.execute("SELECT count(*) n, sum(transcript_status='ready') ready FROM books WHERE source_type=?",
                        (kind,)).fetchone()
    print(f"{'视频' if kind == 'video' else '播客'}共 {total['n']} 集，其中 {total['ready'] or 0} 集有字幕可学习")
    return 1 if report["failed"] and not (report["imported"] or report["skipped"] or report["transcript_added"]) else 0


if __name__ == "__main__":
    sys.exit(main())
