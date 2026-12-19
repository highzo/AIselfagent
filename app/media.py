"""生图 / 生视频。

图片走 Agnes 的 /images/generations（实测 12 秒出图，返回 url）；
视频走 Agnes 的 /videos（mode=text 或 keyframe，queue 满时返回 503，要重试）。
图片再兜一层免密钥的 Pollinations —— 没配 key 或者 Agnes 挂了也能出图。

生成物统一落在 data/media/ 下，由服务端以 /media/<文件名> 暴露给聊天窗，
这样不论工作区设成哪个盘，图都能显示。
"""
from __future__ import annotations

import base64
import json
import random
import re
import string
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from . import config

MEDIA_DIR = config.DATA_DIR / "media"
MEDIA_DIR.mkdir(parents=True, exist_ok=True)

_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/125.0 Safari/537.36")
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

AGNES_BASE = "https://apihub.agnes-ai.com/v1"
IMAGE_MODELS = ("agnes-image-2.5-flash", "agnes-image-2.1-flash", "agnes-image-2.0-flash")
VIDEO_MODELS = ("agnes-video-2.5-flash", "agnes-video-2.5")

_SIZE_WORDS = {
    "square": "1024x1024", "方": "1024x1024", "方形": "1024x1024", "正方形": "1024x1024",
    "portrait": "1024x1536", "竖": "1024x1536", "竖版": "1024x1536", "手机": "1024x1536",
    "9:16": "1024x1536",
    "landscape": "1536x1024", "横": "1536x1024", "横版": "1536x1024", "宽屏": "1536x1024",
    "16:9": "1536x1024",
}


# --------------------------------------------------------------------------- utils
def normalize_size(size: str | None, count_hint: str = "") -> str:
    s = str(size or "").strip().lower()
    if s in _SIZE_WORDS:
        return _SIZE_WORDS[s]
    m = re.match(r"^(\d{2,4})\s*[x×*]\s*(\d{2,4})$", s)
    if m:
        w, h = int(m.group(1)), int(m.group(2))
        # 各家上限差别大，统一收到 512–2048 这个安全区，保持长宽比
        if w > 2048 or h > 2048:
            k = 2048 / max(w, h)
            w, h = int(w * k) // 8 * 8, int(h * k) // 8 * 8
        if w < 512 or h < 512:
            k = 512 / min(w, h)
            w, h = int(w * k) // 8 * 8, int(h * k) // 8 * 8
        return f"{w}x{h}"
    return "1024x1024"


def _slug(text: str, n: int = 24) -> str:
    """文件名只用 ASCII：中文名在 URL 里要转义，遇到不转义的客户端就取不到图。"""
    t = re.sub(r"[^0-9A-Za-z]+", "-", (text or "").strip())[:n].strip("-")
    return t or "gen"


def _stamp() -> str:
    return time.strftime("%Y%m%d-%H%M%S")


def _rand(n: int = 4) -> str:
    return "".join(random.choice(string.ascii_lowercase + string.digits) for _ in range(n))


def _save(data: bytes, ext: str, prefix: str, prompt: str) -> Path:
    p = MEDIA_DIR / f"{prefix}_{_stamp()}_{_rand()}_{_slug(prompt)}.{ext}"
    p.write_bytes(data)
    return p


def _get(url: str, timeout: int = 120) -> tuple[bytes, str]:
    req = urllib.request.Request(url, headers={"User-Agent": _UA})
    with _OPENER.open(req, timeout=timeout) as r:
        return r.read(), (r.headers.get("Content-Type") or "")


def _post(url: str, body: dict, key: str, timeout: int = 180) -> tuple[int, str]:
    req = urllib.request.Request(
        url, data=json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json",
                 "User-Agent": _UA})
    try:
        with _OPENER.open(req, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8", "ignore")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "ignore")
    except Exception as e:  # 网络层
        return 0, f"{type(e).__name__}: {e}"


def _json(raw: str):
    try:
        return json.loads(raw)
    except Exception:
        return None


def _keys(settings: dict) -> list[tuple[str, str]]:
    """能用来做图片/视频的 (base_url, key)，按优先级排。"""
    provs = settings.get("providers") or {}
    out: list[tuple[str, str]] = []
    prefer = str(settings.get("media_provider") or "").strip()
    order = ([prefer] if prefer else []) + ["agnes"] + [
        k for k in provs if k not in ("agnes", prefer)]
    for pid in order:
        cfg = provs.get(pid) or {}
        key = str(cfg.get("api_key") or "").strip()
        if not key:
            continue
        base = str(cfg.get("base_url") or "").strip().rstrip("/")
        if pid == "agnes" or "agnes" in base:
            out.append((base or AGNES_BASE, key))
    # 自定义 provider 里 base_url 指向 agnes 的也算
    return out


def has_agnes(settings: dict) -> bool:
    return bool(_keys(settings))


def _media_url(p: Path) -> str:
    return "/media/" + p.name


def _entry(p: Path, prompt: str, **extra) -> dict:
    d = {"path": str(p), "url": _media_url(p), "name": p.name,
         "bytes": p.stat().st_size, "markdown": f"![{prompt[:40]}]({_media_url(p)})"}
    d.update(extra)
    return d


# --------------------------------------------------------------------------- image
def image(prompt: str, size: str | None = None, n: int = 1, model: str = "",
          settings: dict | None = None) -> dict:
    settings = settings or {}
    prompt = (prompt or "").strip()
    if not prompt:
        return {"ok": False, "error": "提示词是空的，没法画。"}
    n = max(1, min(int(n or 1), 4))
    size = normalize_size(size)
    models = [model] if model else list(IMAGE_MODELS)
    keys = _keys(settings)

    errors: list[str] = []
    for base, key in keys:
        for mdl in models:
            body = {"model": mdl, "prompt": prompt, "n": n, "size": size}
            st, raw = _post(f"{base}/images/generations", body, key, timeout=180)
            obj = _json(raw) or {}
            if st == 200:
                items = obj.get("data") or []
                files, failed = [], []
                for it in items:
                    try:
                        if it.get("b64_json"):
                            data = base64.b64decode(it["b64_json"])
                        elif it.get("url"):
                            data, _ct = _get(it["url"], timeout=180)
                        else:
                            continue
                        files.append(_entry(_save(data, "png", "img", prompt), prompt))
                    except Exception as e:
                        failed.append(f"{type(e).__name__}: {e}")
                if files:
                    return {"ok": True, "files": files, "provider": "agnes", "model": mdl,
                            "size": size, "seconds": round(float(obj.get("_t") or 0), 1),
                            "note": ("；".join(failed) if failed else "")}
                errors.append(f"{mdl}: 返回 200 但没有图片（{raw[:120]}）")
                continue
            msg = str(obj.get("error", {}).get("message") if isinstance(obj.get("error"), dict)
                      else obj.get("message") or raw)[:160]
            errors.append(f"{mdl} HTTP {st}: {msg}")
            if "size" in msg.lower() or "尺寸" in msg:
                break                     # 这家不认这个尺寸，换一家
            if st in (401, 403):
                break                     # key 不行，换下一个 provider
    # 兜底：免密钥
    fb = _pollinations(prompt, size, n)
    if fb.get("ok"):
        fb["note"] = "；".join(errors[-2:] + ([fb["note"]] if fb.get("note") else []))
        return fb
    return {"ok": False, "error": "生图都失败了：\n" + "\n".join(errors[-4:] + [fb.get("error", "")])}


def _pollinations(prompt: str, size: str, n: int) -> dict:
    try:
        w, h = size.split("x")
        files = []
        for i in range(n):
            seed = random.randint(1, 10 ** 8)
            url = ("https://image.pollinations.ai/prompt/"
                   + urllib.parse.quote(prompt[:900], safe="")
                   + f"?width={w}&height={h}&nologo=true&model=flux&seed={seed}")
            data, ctype = _get(url, timeout=180)
            if len(data) < 2000 or "image" not in (ctype or "image"):
                return {"ok": False, "error": f"备用通道返回的不是图片（{ctype}, {len(data)} 字节）"}
            files.append(_entry(_save(data, "jpg", "img", prompt), prompt))
        return {"ok": True, "files": files, "provider": "pollinations", "model": "flux",
                "size": size, "note": "（用的免密钥通道）"}
    except Exception as e:
        return {"ok": False, "error": f"备用通道失败：{type(e).__name__}: {e}"}


# --------------------------------------------------------------------------- video
def _vid_id(obj: dict) -> str:
    for k in ("id", "task_id", "taskId", "job_id", "jobId"):
        if obj.get(k):
            return str(obj[k])
    d = obj.get("data")
    if isinstance(d, dict):
        for k in ("id", "task_id", "taskId", "job_id"):
            if d.get(k):
                return str(d[k])
    return ""


def _vid_state(obj: dict) -> tuple[str, str]:
    """返回 (状态, 视频地址)。"""
    d = obj.get("data") if isinstance(obj.get("data"), dict) else obj
    st = str(d.get("status") or d.get("state") or obj.get("status") or "").lower()
    url = ""
    for k in ("video_url", "videoUrl", "url", "output", "result_url", "download_url"):
        v = d.get(k) if isinstance(d, dict) else None
        if isinstance(v, str) and v.startswith("http"):
            url = v
            break
        if isinstance(v, list) and v and isinstance(v[0], str) and v[0].startswith("http"):
            url = v[0]
            break
    return st, url


def video_create(prompt: str, model: str = "", seconds: int = 5, aspect: str = "16:9",
                 first_frame: str = "", last_frame: str = "",
                 settings: dict | None = None) -> dict:
    settings = settings or {}
    prompt = (prompt or "").strip()
    if not prompt:
        return {"ok": False, "error": "视频提示词是空的。"}
    keys = _keys(settings)
    if not keys:
        return {"ok": False, "error": "没配 Agnes 的 Key，生视频暂时只能走 Agnes（图片可以走免密钥通道）。"}
    mode = "keyframe" if (first_frame or last_frame) else "text"
    body = {"mode": mode, "model": model or VIDEO_MODELS[0], "prompt": prompt,
            "seconds": max(3, min(int(seconds or 5), 10)),
            "aspect_ratio": aspect or "16:9", "size": "720P"}
    if first_frame:
        body["first_frame"] = first_frame
    if last_frame:
        body["last_frame"] = last_frame

    errors = []
    queue_full = False
    for base, key in keys:
        for mdl in ([model] if model else list(VIDEO_MODELS)):
            body["model"] = mdl
            st, raw = _post(f"{base}/videos", body, key, timeout=120)
            obj = _json(raw) or {}
            if st == 200:
                jid = _vid_id(obj)
                if jid:
                    return {"ok": True, "jobId": jid, "model": mdl, "mode": mode,
                            "seconds": body["seconds"]}
                errors.append(f"{mdl}: 提交成功但没拿到任务号（{raw[:120]}）")
                continue
            code = str(obj.get("code") or "")
            if st == 503 or "queue_full" in code:
                queue_full = True
                errors.append(f"{mdl}: 站点视频队列满了")
                continue
            msg = str(obj.get("message") or obj.get("error") or raw)[:160]
            errors.append(f"{mdl} HTTP {st}: {msg}")
            if st in (401, 403):
                break
    if queue_full:
        return {"ok": False, "queue_full": True, "error": (
            "站点（Agnes）的视频队列现在是满的，排不进去 —— 这是对方排队上限，不是你参数写错。\n"
            "建议：① 过几分钟再试（先 wait(seconds=120)）；② 或者先用 image_gen 出张图顶上。")}
    return {"ok": False, "error": "提交视频任务失败：\n" + "\n".join(errors[-4:])}


def video_job(job_id: str, settings: dict | None = None) -> dict:
    settings = settings or {}
    job_id = (job_id or "").strip()
    if not job_id:
        return {"ok": False, "error": "缺少任务号。"}
    keys = _keys(settings)
    if not keys:
        return {"ok": False, "error": "没配 Agnes 的 Key。"}
    last = ""
    for base, key in keys:
        url = f"{base}/videos/{urllib.parse.quote(job_id)}"
        req = urllib.request.Request(url, headers={"Authorization": f"Bearer {key}",
                                                   "User-Agent": _UA})
        try:
            with _OPENER.open(req, timeout=60) as r:
                obj = _json(r.read().decode("utf-8", "ignore")) or {}
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", "ignore")
            o = _json(raw) or {}
            if str(o.get("code")) == "task_not_exist":
                return {"ok": False, "gone": True,
                        "error": "任务不存在（可能已被站点清理），需要重新提交。"}
            last = f"HTTP {e.code}: {raw[:160]}"
            continue
        except Exception as e:
            last = f"{type(e).__name__}: {e}"
            continue
        st, vurl = _vid_state(obj)
        done = bool(vurl) or st in ("succeeded", "success", "completed", "done", "finished")
        if vurl:
            try:
                data, ctype = _get(vurl, timeout=300)
                p = _save(data, "mp4", "vid", job_id)
                return {"ok": True, "done": True, "jobId": job_id,
                        "files": [_entry(p, "视频")], "state": st or "done",
                        "seconds": 0}
            except Exception as e:
                return {"ok": False, "done": False, "jobId": job_id,
                        "error": f"视频好了但下载失败：{type(e).__name__}: {e}", "url": vurl}
        if st in ("failed", "error", "cancelled", "canceled"):
            msg = ""
            d = obj.get("data") if isinstance(obj.get("data"), dict) else obj
            msg = str(d.get("error") or d.get("message") or "")[:160]
            return {"ok": False, "done": True, "jobId": job_id, "state": st,
                    "error": f"站点那边生成失败了：{msg or st}"}
        try:
            prog = int(obj.get("progress") or (obj.get("data") or {}).get("progress") or 0)
        except Exception:
            prog = 0
        return {"ok": True, "done": False, "jobId": job_id, "state": st or "running",
                "progress": prog}
    return {"ok": False, "error": last or "查询失败"}


def video_wait(job_id: str, timeout: int = 240, tick=None, stop=None,
               settings: dict | None = None, gap: int = 10) -> dict:
    """等到出片或者超时。视频一般 1–4 分钟；别用 3 秒一次的频率去打它。"""
    t0 = time.time()
    last = {}
    while time.time() - t0 < timeout:
        if stop and stop():
            return {"ok": False, "stopped": True, "jobId": job_id}
        cur = video_job(job_id, settings)
        last = cur
        if cur.get("done"):
            cur["seconds"] = int(time.time() - t0)
            return cur
        if not cur.get("ok"):
            if cur.get("gone"):
                return cur
        if tick:
            tick(cur, int(time.time() - t0))
        left = timeout - (time.time() - t0)
        if left <= 0:
            break
        wait = min(gap, left)
        while wait > 0:
            if stop and stop():
                return {"ok": False, "stopped": True, "jobId": job_id}
            step = min(1.0, wait)
            time.sleep(step)
            wait -= step
    return {"ok": True, "done": False, "jobId": job_id, "state": last.get("state", "running"),
            "seconds": int(time.time() - t0)}
