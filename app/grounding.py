"""视觉定位：把「右上角那个齿轮图标」变成屏幕上的一个点。

为什么不直接让主模型说坐标：
    1. 执行者可能根本看不见图（本地 qwen3 是纯文本模型，精简模式就是这样），
       那就得有个单独的看图模型来翻译「描述 → 坐标」——Agent S3 的 grounding agent
       干的就是这件事（它专用 UI-TARS-1.5-7B）。
    2. 就算主模型能看图，它给的坐标也常常偏 —— 尤其是 3B–8B 这类小模型。
       专用定位只做一件事，错得少，还能设成固定温度，可复现。

这里的土办法是被实测筛出来的：
    * 问百分比、不问像素。同一个模型对「蓝色按钮在水平方向百分之几」答 90（正解），
      对「给出像素坐标」答 905（实际 1440）—— 模型不擅长图片的绝对像素尺度，
      但很擅长相对位置。百分比拿回来再按图宽换算，稳得多。
    * 叠网格看着聪明，实测反而更差（同一张图 90,5 变成 85,10），所以默认不开。
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import re

from . import config, providers, screen

_CACHE: dict[str, dict] = {}
_CACHE_MAX = 64

PROMPT = (
    "看这张电脑屏幕截图，找到「{desc}」。\n"
    "回答它的中心在整张图里的相对位置：水平方向百分之几、垂直方向百分之几"
    "（左上角是 0,0，右下角是 100,100，精确到 0.1）。\n"
    "只输出一个 JSON，不要解释：{{\"found\": true, \"x_pct\": 数字, \"y_pct\": 数字}}。"
    "找不到就 found: false。"
)


def _imgs():
    from PIL import Image, ImageDraw
    return Image, ImageDraw


def overlay_grid(png: bytes, step: float = 0.1) -> bytes:
    """在图上叠 10% 网格并标百分比。返回 PNG。"""
    Image, ImageDraw = _imgs()
    img = Image.open(io.BytesIO(png)).convert("RGB")
    d = ImageDraw.Draw(img, "RGBA")
    w, h = img.size
    n = max(2, round(1 / step))
    for i in range(1, n):
        x = round(w * i / n)
        y = round(h * i / n)
        d.line([(x, 0), (x, h)], fill=(255, 0, 0, 90), width=1)
        d.line([(0, y), (w, y)], fill=(255, 0, 0, 90), width=1)
        d.text((x + 2, 2), f"{i * 100 // n}%", fill=(200, 0, 0, 220))
        d.text((2, y + 1), f"{i * 100 // n}%", fill=(200, 0, 0, 220))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _parse(text: str) -> tuple[bool, float, float, bool]:
    """→ (found, x, y, is_percent)"""
    t = str(text or "")
    m = re.search(r"\{[^{}]*\}", t, re.S)
    if m:
        try:
            o = json.loads(m.group(0))
            found = bool(o.get("found", True))
            if "x_pct" in o or "y_pct" in o:
                return found, float(o.get("x_pct") or 0), float(o.get("y_pct") or 0), True
            return found, float(o.get("x") or 0), float(o.get("y") or 0), False
        except Exception:
            pass
    nums = re.findall(r"-?\d+(?:\.\d+)?", t)[:2]
    if len(nums) == 2:
        return True, float(nums[0]), float(nums[1]), False
    return False, 0.0, 0.0, False


def _vision_settings(settings: dict) -> tuple[dict, str | None, str | None]:
    """定位用哪家模型：优先 vision_provider / vision_model，没配就用当前这家。"""
    pid = str(settings.get("vision_provider") or "").strip() or None
    mdl = str(settings.get("vision_model") or "").strip() or None
    return settings, pid, mdl


def locate(description: str, settings: dict | None = None, png: bytes | None = None,
           screen_size: tuple[int, int] | None = None,
           use_cache: bool = True, grid: bool = False) -> dict:
    """描述 → 屏幕坐标。

    返回 {"ok": bool, "x": int, "y": int, "note": str, "raw": str}
    x/y 已经是真实屏幕坐标（可以直接给 screen.click）。
    """
    desc = str(description or "").strip()
    if not desc:
        return {"ok": False, "x": 0, "y": 0, "note": "要定位什么？描述不能为空", "raw": ""}
    settings = settings or config.load_settings()
    if not providers.supports_vision(settings) and not settings.get("vision_model"):
        return {"ok": False, "x": 0, "y": 0,
                "note": "当前模型看不到图片，且没配 vision_model（data/settings.json 里填一个能看图的模型）",
                "raw": ""}

    real_w, real_h = screen_size or screen.size() or (0, 0)
    if png is None:
        png = screen.screenshot_jpeg(1600)          # 直接是 JPEG，体积只有 PNG 的 1/8
    key = hashlib.md5(png).hexdigest() + "|" + desc
    if use_cache and key in _CACHE:
        return dict(_CACHE[key])

    shot = overlay_grid(png) if grid else png
    b64 = base64.b64encode(shot).decode("ascii")
    _s, pid, mdl = _vision_settings(settings)
    msgs = [{"role": "user", "content": PROMPT.format(desc=desc)}]
    try:
        res = providers.complete(msgs, settings, provider_id=pid, model=mdl,
                                 temperature=0.0,
                                 images=[{"mime": screen.mime_of(shot), "data": b64}])
        raw = str(res.get("text") or "")
    except Exception as e:
        return {"ok": False, "x": 0, "y": 0, "note": f"定位模型调用失败：{e}", "raw": ""}

    found, vx, vy, pct = _parse(raw)
    if not found or (vx == 0 and vy == 0):
        out = {"ok": False, "x": 0, "y": 0,
               "note": f"模型在图上没找到「{desc}」。可以先用 desktop 的 shot 看一眼再描述得更具体些（例如「左上角标题栏右侧的最小化按钮」）",
               "raw": raw[:300]}
        _remember(key, out)
        return out

    from PIL import Image
    img_w, img_h = Image.open(io.BytesIO(png)).size
    # 模型给的可能是百分比，也可能是像素：<=100 一律当百分比（一张图上不会只有 100px）
    if pct or (0 <= vx <= 100 and 0 <= vy <= 100):
        ix, iy = vx / 100 * img_w, vy / 100 * img_h
    else:
        ix, iy = vx, vy
    ix = max(0, min(ix, img_w - 1))
    iy = max(0, min(iy, img_h - 1))
    sx = real_w / img_w if real_w and img_w else 1.0
    sy = real_h / img_h if real_h and img_h else 1.0
    x, y = int(round(ix * sx)), int(round(iy * sy))
    out = {"ok": True, "x": x, "y": y,
           "note": f"「{desc}」在 ({x}, {y})（截图 {img_w}×{img_h}，屏幕 {real_w}×{real_h}）",
           "raw": raw[:300]}
    _remember(key, out)
    return out


def _remember(key: str, val: dict) -> None:
    if len(_CACHE) >= _CACHE_MAX:
        _CACHE.pop(next(iter(_CACHE)))
    _CACHE[key] = dict(val)


def clear_cache() -> None:
    _CACHE.clear()
