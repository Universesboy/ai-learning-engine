"""自动字幕: speech to text for episodes that have no subtitles, on Cloudflare Workers AI (Whisper).

The learner starts it per episode after seeing the estimate (about $0.03 per hour of audio). Steps, in a
background thread:

1. get the audio: the file on this computer (media_path), or online the object media/<key> from R2 (rclone,
   which the container already has configured);
2. ffmpeg cuts it into 5-minute mono 16 kHz MP3 pieces (small requests, and a failed piece is retried alone);
3. each piece goes to the speech-to-text endpoint, by default http://ai.engine/transcribe: online the
   Cloudflare Worker intercepts that host (Containers outbound interception) and runs Workers AI with its
   own binding, so the container holds no extra key;
4. the segments, shifted by the piece's offset, become subtitle cues and go through media.import_episode
   like downloaded subtitles: pages, chapters, search, knowledge map and review need nothing new.

Every piece's audio seconds are logged to llm_usage (model WHISPER_MODEL), so the cost report includes it.
"""
from __future__ import annotations

import os
import subprocess
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path

from . import disk, media
from .llm import WHISPER_MODEL, cost_usd

PIECE_SECONDS = 300
BITRATE_KBPS = 48
ENDPOINT = os.environ.get("TRANSCRIBE_URL", "http://ai.engine/transcribe")
_lock = threading.Lock()
_running: set[int] = set()


def estimate_usd(duration_sec: float | None) -> float | None:
    return None if not duration_sec else round(cost_usd(WHISPER_MODEL, int(duration_sec), 0) or 0, 4)


def busy() -> bool:
    return bool(_running)


def is_running(book_id: int) -> bool:
    return book_id in _running


@contextmanager
def fetch_audio(ep: dict, dest: Path):
    """The episode's audio as a local file, for as long as the block runs. Online the whole object is copied from R2
    into dest, once the disk has room for it (disk.r2_download; a video upload can be gigabytes)."""
    if ep.get("media_path") and Path(ep["media_path"]).is_file():
        yield Path(ep["media_path"])
        return
    bucket = os.environ.get("R2_BUCKET")
    if not (bucket and ep.get("media_key")):
        raise RuntimeError("找不到这一集的音频文件")
    out = dest / ("audio" + Path(ep["media_key"]).suffix)
    with disk.r2_download(f"r2:{bucket}/{media.MEDIA_PREFIX}{ep['media_key']}", out):
        yield out


def split(audio: Path, dest: Path, piece: int = PIECE_SECONDS) -> list[Path]:
    subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-i", str(audio), "-vn", "-ac", "1", "-ar", "16000",
                    "-b:a", f"{BITRATE_KBPS}k", "-f", "segment", "-segment_time", str(piece), "-reset_timestamps", "1",
                    str(dest / "piece%04d.mp3")], check=True, capture_output=True, timeout=3600)
    return sorted(dest.glob("piece*.mp3"))


def whisper_http(data: bytes, lang: str | None = None) -> dict:
    """POST one MP3 piece; the answer is Workers AI's: {text, segments: [{start, end, text}], vtt}.
    lang: None = Mandarin (the default, with a simplified-Chinese prompt); 'auto' = let Whisper detect it."""
    import httpx
    r = httpx.post(ENDPOINT + (f"?lang={lang}" if lang else ""), content=data,
                   headers={"content-type": "audio/mpeg"}, timeout=300)
    if r.status_code != 200:
        raise RuntimeError(f"转写服务返回 {r.status_code}：{r.text[:200]}")
    return r.json()


def _duration(path: Path) -> float:
    """Length of one piece. The image ships ffmpeg without ffprobe; the pieces are constant 48 kbit/s MP3,
    so the size gives the length to a fraction of a second."""
    try:
        out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                             capture_output=True, text=True, timeout=60)
        return float(out.stdout.strip())
    except (OSError, ValueError, subprocess.SubprocessError):
        return path.stat().st_size * 8 / (BITRATE_KBPS * 1000)


def cues_from_pieces(results: list[tuple[float, dict]]) -> list[media.Cue]:
    cues: list[media.Cue] = []
    for offset, res in results:
        for s in res.get("segments") or []:
            text = (s.get("text") or "").strip()
            if text:
                start = offset + float(s.get("start") or 0)
                cues.append(media.Cue(start, max(start, offset + float(s.get("end") or 0)), text))
    cues.sort(key=lambda c: c.start)
    return cues


def run(con, book_id: int, *, fetch=fetch_audio, splitter=split, whisper=whisper_http, duration=_duration) -> dict:
    ep = dict(con.execute("SELECT * FROM books WHERE id=?", (book_id,)).fetchone())
    lang = media.speech_lang(ep)
    con.execute("UPDATE books SET transcribe_status='running', transcribe_error=NULL WHERE id=?", (book_id,))
    con.commit()
    try:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_p = Path(tmp)
            with fetch(ep, tmp_p) as audio:
                pieces = splitter(audio, tmp_p)
                if audio.parent == tmp_p:
                    audio.unlink(missing_ok=True)   # only the small pieces stay on disk from here on
            if not pieces:
                raise RuntimeError("音频里没有可转写的内容")
            results, offset = [], 0.0
            for p in pieces:
                data = p.read_bytes()
                for attempt in range(3):
                    try:
                        res = whisper(data, lang) if lang else whisper(data)
                        break
                    except Exception:
                        if attempt == 2:
                            raise
                secs = duration(p)
                con.execute("INSERT INTO llm_usage(purpose, model, prompt_tokens, completion_tokens, seconds, book_id) "
                            "VALUES ('transcribe', ?, ?, 0, ?, ?)", (WHISPER_MODEL, int(round(secs)), secs, book_id))
                con.commit()
                results.append((offset, res))
                offset += secs
        cues = cues_from_pieces(results)
        if not cues:
            raise RuntimeError("转写结果是空的")
        if con.execute("SELECT transcript_status FROM books WHERE id=?", (book_id,)).fetchone()[0] == "ready":
            # subtitles were uploaded meanwhile: they win, and are not labelled as AI output
            con.execute("UPDATE books SET transcribe_status='done' WHERE id=?", (book_id,))
            con.commit()
            return {"status": "skipped", "book_id": book_id, "warnings": []}
        r = media.add_subtitles_cues(con, book_id, cues, lang=lang)
        note = "字幕由 AI 语音识别生成，可能有错字" + ("；" + "；".join(r["warnings"]) if r["warnings"] else "")
        con.execute("UPDATE books SET transcribe_status='done', media_note=? WHERE id=?", (note, book_id))
        media.keep_post_note(con, book_id, ep.get("media_note"), note)
        con.commit()
        return r
    except Exception as e:
        con.rollback()
        msg = e.stderr.decode(errors="ignore")[-300:] if isinstance(e, subprocess.CalledProcessError) and e.stderr else str(e)
        con.execute("UPDATE books SET transcribe_status='failed', transcribe_error=? WHERE id=?", (msg[:500] or type(e).__name__, book_id))
        con.commit()
        raise


def start(con, book_id: int, **kw) -> bool:
    """Runs in the background; False if this episode is already being transcribed."""
    with _lock:
        if book_id in _running:
            return False
        _running.add(book_id)

    def work():
        try:
            run(con, book_id, **kw)
        except Exception:
            pass   # recorded on the book row
        finally:
            with _lock:
                _running.discard(book_id)

    threading.Thread(target=work, daemon=True, name=f"transcribe-{book_id}").start()
    return True


def run_here(con, book_id: int, **kw) -> dict | None:
    """Like start() but in the calling thread (a queue that transcribes one episode after another).
    None when this episode is already being transcribed."""
    with _lock:
        if book_id in _running:
            return None
        _running.add(book_id)
    try:
        return run(con, book_id, **kw)
    finally:
        with _lock:
            _running.discard(book_id)
