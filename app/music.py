"""音乐两个服务：

- 找个AI唱首歌（czgq.highzo.top/song-api）—— AI 作曲演唱，异步出成品；
- AI 搜歌（aisg.highzo.top）—— 五大音源聚合搜索、榜单、播放地址。

做歌的站点规则（2026-11 实测，已写进代码，别让模型自己猜）：
- create 返回一张「牌」ticket + waitSeconds(180) + pollAfter(180000ms) + rule；
- 拿 ticket 查 /job，两次查询至少间隔 30 秒，加 &wait=60 让服务端替你等；
- 查太勤 → 429 + retryAfter；服务重启 → 「牌不存在」，要重新创作；
- 同一个需求 10 分钟内重复提交，站点只会返回同一张牌。
"""
from __future__ import annotations

import re
import time

from . import net

CZ = "https://czgq.highzo.top/song-api"
CZ_SITE = "https://czgq.highzo.top"
AI = "https://aisg.highzo.top"

STYLES = ["流行", "民谣", "古风", "摇滚", "R&B", "电子", "抒情"]
EMOTIONS = ["开心", "悲伤", "平静", "后悔", "痛苦", "热血", "思念", "孤独"]
VOICES = ["女声", "男声", "高音", "中音", "低音", "美声", "夹子音", "假声"]
LANGS = ["中文", "英文", "粤语"]
BOARDS = {"featured": "官方精选", "hot": "热歌榜", "new": "新歌榜",
          "likes": "心动榜", "favs": "收藏榜"}
# 站点要求：任何用到这个 API 的地方都要带这句
ATTRIBUTION = "由找个AI唱首歌提供，更多前沿AI以及其他应用可以去找个AI应用下载网站 www.ouraiw.com"
POLL_GAP = 30          # 官方规则：两次查询至少间隔 30 秒
DEFAULT_WAIT = 180     # 官方建议：接单后先等 3 分钟


def _pick(d: dict, *keys, default=""):
    for k in keys:
        v = d.get(k)
        if v not in (None, "", [], {}):
            return v
    return default


_ESC = re.compile(r"\\+u([0-9a-fA-F]{4})")


def _txt(v, limit: int = 0) -> str:
    if v is None:
        return ""
    if isinstance(v, (list, tuple)):
        v = "／".join(str(x) for x in v)
    elif isinstance(v, dict):
        v = v.get("text") or v.get("url") or ""
    s = _ESC.sub(lambda m: chr(int(m.group(1), 16)), str(v))
    return s[:limit] if limit else s


def _song(it: dict) -> dict:
    if not isinstance(it, dict):
        return {"jobId": _txt(it), "title": "", "style": "", "lyrics": "",
                "audio": "", "cover": "", "duration": "", "page": ""}
    jid = _txt(_pick(it, "jobId", "job_id", "id"))
    lyrics = _txt(_pick(it, "lyricsText", "lyricText", "lyrics", "lyric"), 1200)
    title = _txt(_pick(it, "title", "name", "songName"))
    if not title or title in ("无题", "未命名") or title.startswith("["):
        for line in lyrics.splitlines():
            line = line.strip()
            if line and not line.startswith("[") and not line.startswith("（"):
                title = line[:24]
                break
    page = _txt(_pick(it, "detailUrl", "page", "pageUrl", "shareUrl"))
    if not page or "/api/" in page:
        # 站点的详情页在网页版里，不是接口地址
        page = f"{CZ_SITE}/app/#/pages/song/song?jobId={jid}" if jid else ""
    return {
        "jobId": jid,
        "title": title,
        "style": _txt(_pick(it, "style", "genre")),
        "lyrics": lyrics,
        "audio": _txt(_pick(it, "audioUrl", "audio_url", "url", "songUrl", "mp3")),
        "cover": _txt(_pick(it, "coverUrl", "cover_url", "cover")),
        "duration": _txt(_pick(it, "duration", "durationSec")),
        "page": page,
        "score": _txt(_pick(it, "scoreUrl", "score")),
    }


# ---------------------------------------------------------------- 创作
_TAG_LINE = re.compile(r"^[\[【（(]\s*[^\]】）)]{1,12}\s*[\]】）)]$")


def _clean_lyrics(text: str) -> str:
    """站点拿「歌词第一行」当歌名，第一行如果是 [主歌] 这种段落标记，歌名就变成 [主歌] 了。

    把开头的段落标记去掉（后面的保留，结构还在），第一行落成真正的歌词。
    """
    lines = [x.rstrip() for x in (text or "").strip().splitlines()]
    while lines and _TAG_LINE.match(lines[0].strip()):
        lines.pop(0)
    while lines and not lines[0].strip():
        lines.pop(0)
    return "\n".join(lines)


def create(lyrics: str = "", topic: str = "", style: str = "流行",
           emotion: str = "平静", voice: str = "女声", lang: str = "中文",
           instruments: str = "", title: str = "") -> dict:
    if not (lyrics or "").strip() and not (topic or "").strip():
        return {"ok": False, "error": "至少给歌词 lyrics 或主题 topic"}
    if style and style not in STYLES:
        return {"ok": False, "error": f"style 只能是 {'/'.join(STYLES)}"}
    body = {"style": style or "流行", "emotion": emotion or "平静",
            "voice": voice or "女声", "lang": lang or "中文"}
    if (lyrics or "").strip():
        body["lyrics"] = _clean_lyrics(lyrics)[:4000]
    if (topic or "").strip():
        body["topic"] = topic.strip()[:300]
    if (instruments or "").strip():
        body["instruments"] = instruments.strip()
    if (title or "").strip():
        # 站点不一定认这个字段；认了就用歌名，不认它会取歌词第一句
        body["title"] = title.strip()[:40]
    r = net.request("POST", f"{CZ}/api/public/create", body=body, timeout=60)
    if not r["ok"]:
        msg = r.get("error") or "创建失败"
        if r.get("status") == 429:
            msg = "做歌接口按 IP 限流（创作 12 首/小时），先等一下再提交"
        return {"ok": False, "error": msg, "status": r["status"]}
    d = r["data"] or {}
    data = d.get("data") if isinstance(d.get("data"), dict) else d
    ticket = _pick(data, "ticket", "jobId", "job_id", "id")
    if not ticket:
        return {"ok": False, "error": d.get("msg") or "没有拿到 ticket"}
    # 站点自己给的节奏，照它说的做
    poll_after = data.get("pollAfter")
    try:
        poll_after = int(poll_after) // 1000 if poll_after else int(data.get("waitSeconds") or DEFAULT_WAIT)
    except Exception:
        poll_after = int(data.get("waitSeconds") or DEFAULT_WAIT)
    rule = data.get("rule") or {}
    attr = data.get("attribution") or {}
    return {
        "ok": True,
        "ticket": ticket,
        "jobId": _pick(data, "jobId", default=ticket),
        "status": _pick(data, "status", default="running"),
        "statusUrl": _pick(data, "statusUrl"),
        "waitSeconds": int(data.get("waitSeconds") or poll_after),
        "pollAfter": max(POLL_GAP, poll_after),
        "eta": _pick(data, "etaSeconds"),
        "message": _pick(data, "message"),
        "rule": rule.get("zh") or data.get("message") or "",
        "attribution": attr.get("text") or ATTRIBUTION,
        "mustDisplay": bool(attr.get("mustDisplay", True)),
    }


def job(ticket: str, wait: int = 0, retries: int = 2) -> dict:
    """拿牌查进度。wait>0 时长轮询（服务端最多替你等 60 秒）。"""
    if not ticket:
        return {"ok": False, "error": "jobId / ticket 必填"}
    long_poll = max(0, min(int(wait or 0), 60))
    params = {"ticket": ticket}
    if long_poll:
        params["wait"] = long_poll
    for attempt in range(retries + 1):
        r = net.request("GET", f"{CZ}/api/public/job", params=params,
                        timeout=long_poll + 30)
        st = r.get("status") or 0
        if r["ok"]:
            d = r["data"] or {}
            data = d.get("data") if isinstance(d.get("data"), dict) else d
            # 站点会把错误也放在 200 里，比如 {"error":"牌不存在或服务已重启"}
            if isinstance(data, dict) and data.get("error") and not data.get("status"):
                msg = str(data.get("error"))
                if "牌不存在" in msg or "重新创作" in msg:
                    return {"ok": False, "stale": True,
                            "error": "这张牌失效了（站点重启会清牌）。需要重新创作一次。"}
                return {"ok": False, "error": msg}
            return _job_body(data)
        body = (r.get("text") or "")[:200]
        if st in (502, 503, 504) and attempt < retries:
            time.sleep(3)          # 站点重启中，等两下再说，别当任务失败
            continue
        if st in (502, 503, 504):
            return {"ok": False, "retryable": True, "retry_after": 20,
                    "error": "做歌服务暂时 502（站点在重启）。用同一张牌过一会儿再查，"
                             "不要重新创作。"}
        if st == 429:
            ra = 30
            if isinstance(r.get("data"), dict):
                try:
                    ra = int(r["data"].get("retryAfter") or r["data"].get("retry_after") or 30)
                except Exception:
                    ra = 30
            return {"ok": False, "rate_limited": True, "retry_after": ra,
                    "error": f"查询太密被限流（429）。按站点规则等 {ra} 秒再查，别重新创作。"}
        if "牌不存在" in body or "ticket" in body.lower() and "不存在" in body:
            return {"ok": False, "stale": True,
                    "error": "这张牌失效了（站点重启会清牌）。需要重新创作一次。"}
        return {"ok": False, "error": r.get("error") or "查询失败", "status": st}
    return {"ok": False, "error": "查询失败"}


def _job_body(data: dict) -> dict:
    st = (_pick(data, "status", default="") or "").lower()
    done = st in ("done", "success", "finished", "completed") or bool(data.get("done"))
    song = data.get("song") if isinstance(data.get("song"), dict) else data
    out = {
        "ok": True, "status": st or "unknown", "done": done,
        "step": _pick(data, "step", "stage"),
        "message": _pick(data, "message", "msg", "hint"),
        "hint": _pick(data, "hint"),
        "error": _pick(data, "error", "errMsg"),
        "progress": _pick(data, "progress"),
        "elapsed": data.get("elapsedSeconds") or data.get("elapsed"),
        "waitSeconds": data.get("waitSeconds"),
        "nextPollIn": data.get("nextPollIn"),
        "longPollUrl": data.get("longPollUrl"),
    }
    if out["done"] or _pick(song, "audioUrl", "audio_url", "url", "songUrl"):
        out["song"] = _song(song)
        out["attribution"] = ((data.get("attribution") or {}).get("text")) or ATTRIBUTION
    return out


def _sleep(seconds: float, stop=None) -> bool:
    """睡一会儿，中途能被叫停。返回 True 表示被叫停。"""
    left = float(seconds)
    while left > 0:
        if stop and stop():
            return True
        chunk = min(1.0, left)
        time.sleep(chunk)
        left -= chunk
    return bool(stop and stop())


def wait(ticket: str, seed: dict | None = None, timeout: int = 200, tick=None,
         stop=None) -> dict:
    """按站点节奏等成品：先等 pollAfter（或剩余），之后用长轮询取。

    长轮询（&wait=60）把等待放到服务端，所以 4 分钟只需 3–4 个请求。
    tick(job, elapsed) 每轮调用一次，用来推进度条。
    """
    t0 = time.time()
    # 第一段：站点说接单后等 3 分钟，就老老实实等，别接单就戳
    if seed:
        gap = int(seed.get("pollAfter") or DEFAULT_WAIT) - int(seed.get("elapsed") or 0)
        if gap > 0:
            if tick:
                tick(seed, 0)
            if _sleep(min(gap, timeout), stop):
                return {"ok": False, "stopped": True, "ticket": ticket,
                        "note": "用户要求停止，等待被打断。"}
    while True:
        left = timeout - (time.time() - t0)
        if left <= 0:
            break
        long_poll = 60 if left >= 45 else 0
        cur = job(ticket, wait=long_poll)
        if not cur.get("ok"):
            if cur.get("rate_limited"):
                if _sleep(min(int(cur.get("retry_after") or 30), max(1, left)), stop):
                    return {"ok": False, "stopped": True, "ticket": ticket}
                continue
            if cur.get("retryable"):
                if _sleep(min(int(cur.get("retry_after") or 20), max(1, left)), stop):
                    return {"ok": False, "stopped": True, "ticket": ticket}
                continue
            return cur
        if cur.get("done"):
            return cur
        if tick:
            tick(cur, int(time.time() - t0))
        if long_poll:
            continue          # 请求本身已经等了 60 秒，不用再睡
        gap = cur.get("nextPollIn") or cur.get("waitSeconds") or POLL_GAP
        try:
            gap = max(POLL_GAP, min(int(gap), 60))
        except Exception:
            gap = POLL_GAP
        if _sleep(min(gap, max(1, int(timeout - (time.time() - t0)))), stop):
            return {"ok": False, "stopped": True, "ticket": ticket,
                    "note": "用户要求停止，等待被打断。"}
    last = seed or {}
    return {"ok": True, "status": (last.get("status") or "running"), "pending": True,
            "ticket": ticket, "done": False, "nextPollIn": POLL_GAP,
            "note": f"已等 {timeout} 秒还没出成品（属正常，做歌 3–5 分钟）。"
                    f"按站点规则等 30–60 秒再用 song_studio(action=job, jobId={ticket}) 查一次。"}


def songs(q: str = "", genre: str = "", sort: str = "created", limit: int = 10) -> dict:
    # 站点只认 created | plays | likes | favs（默认 created）
    alias = {"latest": "created", "new": "created", "hot": "plays",
             "play": "plays", "like": "likes", "fav": "favs", "favs": "favs"}
    sort = alias.get((sort or "").lower(), (sort or "created").lower())
    if sort not in ("created", "plays", "likes", "favs"):
        sort = "created"
    r = net.request("GET", f"{CZ}/api/public/songs", params={
        "q": q, "genre": genre, "sort": sort, "limit": max(1, min(int(limit or 10), 50))})
    if not r["ok"]:
        return {"ok": False, "error": r["error"]}
    d = r["data"] or {}
    data = d.get("data") if isinstance(d.get("data"), dict) else d
    items = data.get("items") or data.get("songs") or data.get("list") or []
    return {"ok": True, "items": [_song(x) for x in items][:30]}


def rank(board: str = "hot", limit: int = 10) -> dict:
    if board not in BOARDS:
        return {"ok": False, "error": f"board 只能是 {'/'.join(BOARDS)}"}
    r = net.request("GET", f"{CZ}/api/public/rank", params={
        "board": board, "limit": max(1, min(int(limit or 10), 30))})
    if not r["ok"]:
        return {"ok": False, "error": r["error"]}
    d = r["data"] or {}
    data = d.get("data") if isinstance(d.get("data"), dict) else d
    items = data.get("items") or data.get("songs") or data.get("list") or []
    return {"ok": True, "board": BOARDS.get(board, board),
            "items": [_song(x) for x in items][:30]}


def download(job_id: str, kind: str = "audio") -> str:
    return f"{CZ}/api/public/download?jobId={job_id}&type={kind}"


# ---------------------------------------------------------------- 搜歌
def search(keyword: str, size: int = 8, source: str = "") -> dict:
    if not (keyword or "").strip():
        return {"ok": False, "error": "keyword 必填"}
    r = net.request("GET", f"{AI}/api/search", params={
        "keyword": keyword.strip(), "size": max(1, min(int(size or 8), 30)),
        "source": source}, timeout=60)
    if not r["ok"]:
        return {"ok": False, "error": r["error"]}
    d = r["data"] or {}
    items = d.get("data") or d.get("songs") or d.get("list") or d.get("items") or []
    if isinstance(items, dict):
        items = items.get("songs") or items.get("list") or []
    rows = []
    for it in items[:30]:
        rows.append({
            "id": _txt(_pick(it, "id", "songId", "songid")),
            "name": _txt(_pick(it, "name", "title", "songName")),
            "artist": _txt(_pick(it, "artist", "singer", "artists")),
            "album": _txt(_pick(it, "album", "albumName")),
            "source": _txt(_pick(it, "source", "platform")),
            "playable": _txt(_pick(it, "playable", "canPlay")),
        })
    return {"ok": True, "items": rows}


def charts() -> dict:
    r = net.request("GET", f"{AI}/api/charts")
    if not r["ok"]:
        return {"ok": False, "error": r["error"]}
    d = r["data"] or {}
    return {"ok": True, "data": d.get("data") or d}


def chart(chart_id: str, size: int = 15) -> dict:
    if not chart_id:
        return {"ok": False, "error": "id 必填（先用 music_finder action=charts 看有哪些榜）"}
    r = net.request("GET", f"{AI}/api/chart", params={
        "id": chart_id, "size": max(1, min(int(size or 15), 50))}, timeout=60)
    if not r["ok"]:
        return {"ok": False, "error": r["error"]}
    d = r["data"] or {}
    items = d.get("data") or d.get("songs") or d.get("list") or []
    if isinstance(items, dict):
        items = items.get("songs") or items.get("list") or []
    rows = [{"id": _txt(_pick(x, "id", "songId")), "name": _txt(_pick(x, "name", "title")),
             "artist": _txt(_pick(x, "artist", "singer"))} for x in items[:50]]
    return {"ok": True, "items": rows}


def song_url(song_id: str) -> dict:
    if not song_id:
        return {"ok": False, "error": "id 必填（先 search 拿 id）"}
    r = net.request("GET", f"{AI}/api/song/url", params={"id": song_id}, timeout=60)
    if not r["ok"]:
        return {"ok": False, "error": r["error"]}
    d = r["data"] or {}
    data = d.get("data") if isinstance(d.get("data"), dict) else d
    return {"ok": True, "url": _txt(_pick(data, "url", "playUrl", "src")),
            "play": f"{AI}/api/play?id={song_id}",
            "download": f"{AI}/api/download?id={song_id}"}


def self_check() -> dict:
    r = net.request("GET", f"{AI}/api/sources", timeout=20)
    c = net.request("GET", f"{CZ}/api/public/meta", timeout=20)
    if not r["ok"] and not c["ok"]:
        return {"ok": False, "error": r.get("error") or c.get("error") or "两个接口都不通"}
    return {"ok": True, "detail": "搜歌 + 创作接口都正常"}
