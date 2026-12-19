"""Attachment store: files the user drops into the composer.

Bytes land in data/uploads/<id><ext>, metadata in <id>.json. Extraction is done
once at upload time so the chat request stays cheap.
"""
from __future__ import annotations

import json
import re
import time
import uuid
from pathlib import Path

from . import config, docs

MAX_BYTES = 25 * 1024 * 1024
MAX_KEEP = 200          # prune oldest files beyond this
_SAFE = re.compile(r"[^0-9A-Za-z\u4e00-\u9fff._-]+")


def _dir() -> Path:
    config.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    return config.UPLOAD_DIR


def _meta_path(aid: str) -> Path:
    return _dir() / f"{aid}.json"


def save(name: str, data: bytes) -> dict:
    if not data:
        raise ValueError("空文件")
    if len(data) > MAX_BYTES:
        raise ValueError(f"文件超过 {MAX_BYTES // 1024 // 1024}MB")

    clean = _SAFE.sub("_", Path(name or "file").name)[:80] or "file"
    ext = Path(clean).suffix.lower()
    aid = uuid.uuid4().hex[:12]
    target = _dir() / f"{aid}{ext}"
    target.write_bytes(data)

    try:
        info = docs.extract(target)
        info["name"] = clean          # keep the user's original name
        info["path"] = str(target)
    except Exception as e:
        info = {"name": clean, "path": str(target), "ext": ext, "size": len(data),
                "kind": "unknown", "text": "", "chars": 0, "meta": {},
                "warning": f"解析失败: {e}", "ok": False}

    rec = {
        "id": aid, "name": clean, "ext": ext, "size": len(data),
        "kind": info.get("kind", "unknown"), "chars": info.get("chars", 0),
        "meta": info.get("meta", {}), "warning": info.get("warning", ""),
        "file": str(target), "created": time.time(),
        "preview": (info.get("text") or "")[:400],
    }
    _meta_path(aid).write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
    _prune()
    return rec


def save_from_path(src: str) -> dict:
    p = Path(src).expanduser()
    if not p.is_absolute() and not p.is_file():
        # 「加入附件」用的是工作区里的相对路径（AI 也这么写），别按进程 CWD 找
        p = config.get_workspace() / p
    if not p.is_file():
        raise ValueError(f"文件不存在：{p}")
    if p.stat().st_size > MAX_BYTES:
        raise ValueError(f"文件超过 {MAX_BYTES // 1024 // 1024}MB")
    return save(p.name, p.read_bytes())


def get(aid: str) -> dict | None:
    p = _meta_path(aid)
    if not p.is_file():
        return None
    try:
        rec = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not Path(rec.get("file", "")).is_file():
        return None
    return rec


def full_text(rec: dict) -> str:
    """Re-read the file for the full extracted text (preview is truncated)."""
    f = Path(rec.get("file", ""))
    if f.is_file():
        try:
            info = docs.extract(f)
            info["name"] = rec.get("name") or f.name
            return docs.render_for_prompt(info)
        except Exception as e:
            return f'<file name="{rec.get("name")}">\n（读取失败: {e}）\n</file>'
    return f'<file name="{rec.get("name")}">\n（文件已不存在）\n</file>'


def images_of(records: list[dict]) -> list[dict]:
    """Image payloads for vision models."""
    out = []
    for rec in records:
        if rec.get("kind") != "image":
            continue
        mime = (rec.get("meta") or {}).get("mime") or "image/png"
        url = docs.as_data_url(rec.get("file", ""), mime)
        if not url:
            continue
        out.append({"mime": mime, "data": url.split(",", 1)[1], "name": rec.get("name")})
    return out


def resolve(ids: list[str]) -> list[dict]:
    return [r for r in (get(str(i)) for i in ids or []) if r]


def delete(aid: str) -> bool:
    rec = get(aid)
    if not rec:
        return False
    for p in (Path(rec["file"]), _meta_path(aid)):
        try:
            p.unlink(missing_ok=True)
        except Exception:
            pass
    return True


def _prune() -> None:
    files = sorted(_dir().glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    for stale in files[MAX_KEEP:]:
        try:
            rec = json.loads(stale.read_text(encoding="utf-8"))
            Path(rec.get("file", "")).unlink(missing_ok=True)
        except Exception:
            pass
        try:
            stale.unlink(missing_ok=True)
        except Exception:
            pass


def recent(limit: int = 12) -> list[dict]:
    out = []
    for p in sorted(_dir().glob("*.json"), key=lambda x: x.stat().st_mtime, reverse=True)[:limit]:
        try:
            rec = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        rec.pop("file", None)
        out.append(rec)
    return out
