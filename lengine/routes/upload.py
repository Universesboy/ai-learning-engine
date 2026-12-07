"""Uploads of audio and video on this computer (online the Worker answers these paths and writes to R2), and voice notes."""
from __future__ import annotations

import shutil
import uuid
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from .. import media
from .. import api as core

router = APIRouter()


PART_SIZE = 20 * 1024 * 1024


class UploadStart(BaseModel):
    name: str
    size: int
    type: str | None = None


class UploadRef(BaseModel):
    key: str
    uploadId: str
    parts: list[dict] | None = None


_MEDIA_EXT = {".m4a", ".mp3", ".aac", ".ogg", ".opus", ".wav", ".mp4", ".m4v", ".webm", ".mov"}


def _upload_dir(upload_id: str) -> Path:
    if not upload_id.isalnum() or len(upload_id) != 32:
        raise HTTPException(404, "没有这个上传")
    return core.DATA / "media" / "parts" / upload_id


@router.get("/api/upload/config")
def upload_config():
    return {"backend": "local", "voice": False, "partSize": PART_SIZE}


@router.post("/api/upload/create")
def upload_create(body: UploadStart):
    ext = Path(body.name).suffix.lower()
    if ext not in _MEDIA_EXT:
        raise HTTPException(422, f"不支持的文件类型 {ext or '（无扩展名）'}")
    uid = uuid.uuid4().hex
    key = f"{media.UPLOAD_PREFIX}{uuid.uuid4().hex}{ext}"
    d = _upload_dir(uid)
    d.mkdir(parents=True)
    (d / "key").write_text(key)   # complete must use the key issued here
    return {"key": key, "uploadId": uid, "partSize": PART_SIZE}


@router.put("/api/upload/part")
async def upload_part(request: Request, key: str, uploadId: str, part: int):
    d = _upload_dir(uploadId)
    if not (d / "key").is_file() or (d / "key").read_text() != key or not 1 <= part <= 10000:
        raise HTTPException(404, "没有这个上传")
    tmp = d / f"{part}.tmp"
    n = 0
    with tmp.open("wb") as f:
        async for chunk in request.stream():
            n += len(chunk)
            if n > PART_SIZE * 2:
                raise HTTPException(413, "分片太大")
            f.write(chunk)
    try:
        tmp.replace(d / f"{part}.part")
    except FileNotFoundError:   # aborted while this part was arriving
        raise HTTPException(404, "没有这个上传")
    return {"partNumber": part, "etag": f"{part}-{n}"}


@router.post("/api/upload/complete")
def upload_complete(body: UploadRef):
    d = _upload_dir(body.uploadId)
    if not (d / "key").is_file() or (d / "key").read_text() != body.key:
        raise HTTPException(404, "没有这个上传")
    key = body.key
    nums = sorted(int(p["partNumber"]) for p in body.parts or [])
    if not nums or nums != list(range(1, len(nums) + 1)) or any(not (d / f"{i}.part").is_file() for i in nums):
        raise HTTPException(409, "分片不完整")
    core.UPLOADS.mkdir(parents=True, exist_ok=True)
    out = core.UPLOADS / key[len(media.UPLOAD_PREFIX):]
    with out.open("wb") as f:
        for i in nums:
            with (d / f"{i}.part").open("rb") as src:
                shutil.copyfileobj(src, f)
    shutil.rmtree(d, ignore_errors=True)
    return {"key": key, "size": out.stat().st_size}


@router.post("/api/upload/abort")
def upload_abort(body: UploadRef):
    shutil.rmtree(_upload_dir(body.uploadId), ignore_errors=True)
    return {"ok": True}


@router.post("/api/voice/transcribe")
def voice_transcribe_local():
    raise HTTPException(501, "语音转文字只在线上可用；可以用 iPhone 键盘上的麦克风或 Windows 的 Win+H 听写")


class Text(BaseModel):
    text: str


@router.post("/api/voice/simplify")
def voice_simplify(body: Text):
    """Speech recognition sometimes answers in traditional characters; the note box shows simplified."""
    return {"text": media.to_simplified(body.text[:20000])}
