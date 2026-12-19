"""Trained artifacts -> a chat-able local model.

Everything is offline and dependency-free on the app side: the heavy lifting
happens in training/.venv via training/infer.py, spawned once per request.

An artifact is a folder under training/output/<run_id>/ that contains either
tinylm.pt (from-scratch tiny GPT) or adapter_config.json (LoRA adapter).
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from . import config

OUT_DIR = config.TRAINING_DIR / "output"
LOG_DIR = config.TRAINING_DIR / "logs"

_LOCK = threading.Lock()          # 一次只跑一个本地推理，别把 CPU 抢光


class LocalModelError(Exception):
    pass


def _venv_python() -> Path | None:
    p = config.TRAINING_DIR / (".venv/Scripts/python.exe" if os.name == "nt" else ".venv/bin/python")
    return p if p.exists() else None


def _kind_of(folder: Path) -> str:
    if (folder / "tinylm.pt").exists():
        return "from_scratch"
    if (folder / "adapter_config.json").exists():
        return "lora"
    return ""


def _size_mb(folder: Path) -> float:
    total = 0
    for p in folder.rglob("*"):
        try:
            if p.is_file():
                total += p.stat().st_size
        except OSError:
            pass
    return round(total / 1024 / 1024, 1)


_STEP_RE = re.compile(r"step\s+(\d+)\s*/\s*(\d+).*?loss\s+([0-9.]+)", re.I)
_LOSS_RE = re.compile(r"loss[ :]+([0-9.]+)", re.I)


def _log_stats(run_id: str) -> dict:
    """Last step/loss from the training log, so the card can show a real number."""
    log = LOG_DIR / f"{run_id}.log"
    if not log.exists():
        return {}
    try:
        text = log.read_text(encoding="utf-8", errors="replace")[-20000:]
    except Exception:
        return {}
    steps = _STEP_RE.findall(text)
    losses = _LOSS_RE.findall(text)
    out = {}
    if steps:
        step, total, loss = steps[-1]
        out["step"] = int(step)
        out["steps"] = int(total)
        out["loss"] = float(loss)
    if losses:
        out.setdefault("loss", float(losses[-1]))
    return out


def _runs_meta(settings: dict) -> dict:
    return {r.get("id"): r for r in (settings.get("training", {}).get("runs") or [])}


def artifacts(settings: dict | None = None, refresh: bool = False) -> list[dict]:
    """All usable training outputs, newest first."""
    settings = settings or config.load_settings()
    meta = _runs_meta(settings)
    name = (settings.get("ai_name") or "AIselfagent").strip()
    out = []
    if not OUT_DIR.exists():
        return out
    for folder in OUT_DIR.iterdir():
        if not folder.is_dir():
            continue
        kind = _kind_of(folder)
        if not kind:
            continue
        rid = folder.name
        info = meta.get(rid) or {}
        params = info.get("params") or {}
        stats = _log_stats(rid)
        try:
            mtime = folder.stat().st_mtime
        except OSError:
            mtime = 0
        base = ""
        if kind == "lora":
            try:
                cfg = json.loads((folder / "adapter_config.json").read_text(encoding="utf-8"))
                base = cfg.get("base_model_name_or_path") or ""
            except Exception:
                base = ""
        label = name if kind == "from_scratch" else f"{name} · LoRA"
        out.append({
            "id": rid,
            "label": label,
            "kind": kind,
            "kind_label": "从零训练 tiny" if kind == "from_scratch" else "LoRA 微调",
            "base": base,
            "path": str(folder),
            "size_mb": _size_mb(folder),
            "created": params.get("started") or info.get("started") or mtime,
            "steps": stats.get("steps") or params.get("steps") or 0,
            "step": stats.get("step") or 0,
            "loss": stats.get("loss"),
            "pairs": params.get("pairs") or 0,
            "ready": _venv_python() is not None,
        })
    out.sort(key=lambda a: a["created"] or 0, reverse=True)
    return out


def model_ids(settings: dict | None = None) -> list[str]:
    return [a["id"] for a in artifacts(settings)]


def describe(model_id: str | None = None, settings: dict | None = None) -> dict | None:
    items = artifacts(settings)
    if not items:
        return None
    if not model_id:
        return items[0]
    for a in items:
        if a["id"] == model_id:
            return a
    return items[0]


def generate(messages: list[dict], model_id: str | None = None,
             temperature: float = 0.8, max_tokens: int = 320,
             stop=None, timeout: int = 900) -> dict:
    """Run one inference. Returns {"ok": bool, "text": str} or raises LocalModelError."""
    art = describe(model_id)
    if not art:
        raise LocalModelError("还没有训练好的模型。先去「训练与进化」练一轮。")
    py = _venv_python()
    if not py:
        raise LocalModelError("训练环境不在了（training/.venv 缺失），去训练面板重新装一次。")

    req = {
        "messages": [{"role": m.get("role", "user"), "content": str(m.get("content") or "")}
                     for m in messages][-8:],
    }
    fd, req_path = tempfile.mkstemp(prefix="aisa-req-", suffix=".json")
    os.close(fd)                      # Windows 上不关掉，后面删文件会报「正在使用」
    tmp = Path(req_path)
    tmp.write_text(json.dumps(req, ensure_ascii=False), encoding="utf-8")
    cmd = [str(py), str(config.TRAINING_DIR / "infer.py"),
           "--artifact", art["path"], "--messages", str(tmp),
           "--max-new", str(max(16, int(max_tokens))),
           "--temperature", str(max(0.05, float(temperature)))]

    if not _LOCK.acquire(timeout=120):
        tmp.unlink(missing_ok=True)
        raise LocalModelError("本地模型正忙，稍等一下再发。")
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        proc = subprocess.Popen(cmd, cwd=str(config.TRAINING_DIR),
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, encoding="utf-8", errors="replace",
                                creationflags=flags)
        deadline = time.time() + timeout
        while proc.poll() is None:
            if stop and stop():
                proc.kill()
                tmp.unlink(missing_ok=True)
                return {"ok": True, "text": "", "stopped": True}
            if time.time() > deadline:
                proc.kill()
                raise LocalModelError(f"本地推理超过 {timeout} 秒还没跑完，先停下了。")
            time.sleep(0.15)
        stdout, stderr = proc.communicate()
    finally:
        tmp.unlink(missing_ok=True)
        _LOCK.release()

    line = ""
    for ln in (stdout or "").splitlines():
        if ln.strip().startswith("{"):
            line = ln.strip()
    if not line:
        raise LocalModelError((stderr or stdout or "本地模型没有输出").strip()[-400:])
    try:
        data = json.loads(line)
    except Exception:
        raise LocalModelError(line[:300])
    if not data.get("ok"):
        raise LocalModelError(str(data.get("error") or "本地推理失败"))
    text = (data.get("text") or "").strip()
    return {"ok": True, "text": text, "kind": data.get("kind"), "model": art["id"]}


def status(settings: dict | None = None) -> dict:
    items = artifacts(settings)
    return {
        "count": len(items),
        "venv": bool(_venv_python()),
        "current": items[0]["id"] if items else "",
        "models": items,
    }
