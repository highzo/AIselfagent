"""多语言（i18n）。

决定「这个人在用什么语言」的优先级，从高到低：

1. 设置里手动选的（`lang`，用户自己点过就以他为准，永不被 IP 覆盖）
2. IP 归属地（https://api.ip.sb/geoip/）→ 国家 → 语言
3. 浏览器发来的 Accept-Language
4. 默认 zh-CN

为什么用 IP 而不是只认浏览器：用户在国外用中文系统、或者在国内用英文系统都很常见，
IP 至少能反映「他现在人在哪」。但 IP 只做**默认值**，一旦用户手动选过就不再改它。

GEO 查询一定不能拖慢启动：缓存 12 小时、超时 3 秒、失败就静默回落，
并且 bootstrap 里只读缓存，不在请求线程里等网络。
"""
from __future__ import annotations

import json
import threading
import time
import urllib.request
from pathlib import Path

from . import config

LOCALES: list[dict] = [
    {"code": "zh-CN", "native": "简体中文", "en": "Chinese (Simplified)", "rtl": False},
    {"code": "zh-TW", "native": "繁體中文", "en": "Chinese (Traditional)", "rtl": False},
    {"code": "en", "native": "English", "en": "English", "rtl": False},
    {"code": "ja", "native": "日本語", "en": "Japanese", "rtl": False},
    {"code": "ko", "native": "한국어", "en": "Korean", "rtl": False},
    {"code": "es", "native": "Español", "en": "Spanish", "rtl": False},
    {"code": "pt", "native": "Português", "en": "Portuguese", "rtl": False},
    {"code": "fr", "native": "Français", "en": "French", "rtl": False},
    {"code": "de", "native": "Deutsch", "en": "German", "rtl": False},
    {"code": "ru", "native": "Русский", "en": "Russian", "rtl": False},
    {"code": "ar", "native": "العربية", "en": "Arabic", "rtl": True},
    {"code": "vi", "native": "Tiếng Việt", "en": "Vietnamese", "rtl": False},
]
DEFAULT = "zh-CN"
_BY_CODE = {x["code"]: x for x in LOCALES}

# 浏览器 / 系统里五花八门的写法，统一收口
_ALIASES = {
    "zh": "zh-CN", "zh-cn": "zh-CN", "zh-hans": "zh-CN", "zh-sg": "zh-CN", "zh-my": "zh-CN",
    "zh-tw": "zh-TW", "zh-hk": "zh-TW", "zh-mo": "zh-TW", "zh-hant": "zh-TW",
    "en-us": "en", "en-gb": "en", "en-au": "en", "en-ca": "en", "en-in": "en", "en-nz": "en",
    "ja-jp": "ja", "ko-kr": "ko", "es-es": "es", "es-mx": "es", "es-419": "es",
    "pt-br": "pt", "pt-pt": "pt", "fr-fr": "fr", "fr-ca": "fr",
    "de-de": "de", "de-at": "de", "de-ch": "de", "ru-ru": "ru",
    "ar-sa": "ar", "ar-eg": "ar", "ar-ae": "ar", "vi-vn": "vi",
}

# 国家 → 语言。只放「主流语言就是它」的国家；其余（北欧、荷兰、印度…）回落到英文，
# 总比硬塞一个他不会的语言强。
COUNTRY = {
    "CN": "zh-CN", "SG": "zh-CN", "MY": "zh-CN",
    "TW": "zh-TW", "HK": "zh-TW", "MO": "zh-TW",
    "US": "en", "GB": "en", "AU": "en", "CA": "en", "NZ": "en", "IE": "en",
    "IN": "en", "PH": "en", "ZA": "en", "NG": "en", "KE": "en", "PK": "en",
    "NL": "en", "SE": "en", "NO": "en", "DK": "en", "FI": "en", "PL": "en",
    "CZ": "en", "GR": "en", "IL": "en", "TR": "en", "UA": "en", "CH": "de",
    "JP": "ja", "KR": "ko",
    "ES": "es", "MX": "es", "AR": "es", "CO": "es", "CL": "es", "PE": "es",
    "VE": "es", "UY": "es", "EC": "es", "BO": "es", "CR": "es", "DO": "es",
    "GT": "es", "HN": "es", "NI": "es", "PA": "es", "PY": "es", "SV": "es", "CU": "es",
    "BR": "pt", "PT": "pt", "AO": "pt", "MZ": "pt", "CV": "pt", "TL": "pt",
    "FR": "fr", "BE": "fr", "LU": "fr", "MC": "fr", "SN": "fr", "CI": "fr",
    "CM": "fr", "ML": "fr", "BF": "fr", "NE": "fr", "TG": "fr", "BJ": "fr",
    "GA": "fr", "CG": "fr", "CD": "fr", "MG": "fr", "HT": "fr",
    "DE": "de", "AT": "de", "LI": "de",
    "RU": "ru", "BY": "ru", "KZ": "ru", "KG": "ru", "UZ": "ru", "AM": "ru",
    "AZ": "ru", "MD": "ru", "TJ": "ru", "TM": "ru", "GE": "ru",
    "SA": "ar", "AE": "ar", "EG": "ar", "DZ": "ar", "MA": "ar", "TN": "ar",
    "LY": "ar", "IQ": "ar", "JO": "ar", "KW": "ar", "QA": "ar", "BH": "ar",
    "OM": "ar", "YE": "ar", "SD": "ar", "SY": "ar", "LB": "ar", "PS": "ar",
    "VN": "vi",
}

GEO_FILE: Path = config.DATA_DIR / "geo.json"
GEO_TTL = 12 * 3600
GEO_URL = "https://api.ip.sb/geoip/"

_cat_cache: dict[str, tuple[float, dict]] = {}   # code -> (mtime 之和, 目录)
_last = {"code": DEFAULT}          # 最近一次解析结果，提示词里直接读，不再走网络
_geo_lock = threading.Lock()
_geo_mem: dict = {"at": 0.0, "data": None}
_geo_busy = False


def locales() -> list[dict]:
    return LOCALES


def norm(code: str | None) -> str | None:
    c = (code or "").strip()
    if not c:
        return None
    if c in _BY_CODE:
        return c
    low = c.lower()
    if low in _ALIASES:
        return _ALIASES[low]
    base = low.split("-")[0]
    if base in _ALIASES:
        return _ALIASES[base]
    if base in _BY_CODE:
        return base
    return None


# --------------------------------------------------------------------- geo
def _read_geo_file() -> dict | None:
    try:
        d = json.loads(GEO_FILE.read_text(encoding="utf-8"))
        if isinstance(d, dict) and time.time() - float(d.get("_at") or 0) < GEO_TTL:
            return d
    except Exception:
        pass
    return None


def geo(force: bool = False, net: bool = True) -> dict | None:
    """当前出口 IP 的归属地。失败返回 None（离线、被墙、超时都算正常）。

    net=False 时只读缓存，绝不发网络请求 —— bootstrap 那种首屏路径用它，
    宁可先给默认语言，也别让用户在空白页等三秒。
    """
    if not force:
        if _geo_mem["data"] and time.time() - _geo_mem["at"] < GEO_TTL:
            return _geo_mem["data"]
        cached = _read_geo_file()
        if cached:
            _geo_mem.update({"at": float(cached.get("_at") or 0), "data": cached})
            return cached
    if not net:
        return None
    req = urllib.request.Request(
        GEO_URL, headers={"User-Agent": "AIselfagent/1.22 (+local)", "Accept": "application/json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=3.5) as r:
            d = json.loads(r.read(20000).decode("utf-8", "replace"))
        if not isinstance(d, dict):
            return None
        d["_at"] = time.time()
        _geo_mem.update({"at": d["_at"], "data": d})
        try:
            GEO_FILE.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass
        return d
    except Exception:
        return None


def warm_geo() -> None:
    """启动时后台预热一次：只写缓存，不阻塞任何请求。"""
    global _geo_busy
    with _geo_lock:
        if _geo_busy or _geo_mem["data"] or _read_geo_file():
            return
        _geo_busy = True

    def run():
        global _geo_busy
        try:
            geo(force=True)
        finally:
            _geo_busy = False

    threading.Thread(target=run, daemon=True).start()


def _from_accept(accept: str) -> str | None:
    """`zh-CN,zh;q=0.9,en;q=0.8` → 第一个我们认识的语言。按 q 值排。"""
    items = []
    for i, part in enumerate(accept.split(",")):
        bits = part.strip().split(";")
        tag = bits[0].strip()
        q = 1.0
        for b in bits[1:]:
            if b.strip().startswith("q="):
                try:
                    q = float(b.strip()[2:])
                except ValueError:
                    q = 1.0
        if tag:
            items.append((-q, i, tag))
    for _, _, tag in sorted(items):
        code = norm(tag)
        if code:
            return code
    return None


def resolve(settings: dict | None = None, accept: str = "", net: bool = True) -> dict:
    """返回 {code, source, country, ip, geo_ok}。source 说明是哪一级定的。"""
    settings = settings or {}
    want = (settings.get("lang") or "auto").strip()
    picked = norm(want) if want and want.lower() != "auto" else None
    g = None
    if picked:
        _last["code"] = picked
        return {"code": picked, "source": "setting", "country": "", "ip": "", "geo_ok": False}
    g = geo(net=net)
    cc = (g or {}).get("country_code") or ""
    code = COUNTRY.get(cc.upper()) if cc else None
    if code:
        _last["code"] = code
        return {"code": code, "source": "ip", "country": g.get("country") or cc,
                "ip": g.get("ip") or "", "geo_ok": True}
    code = _from_accept(accept)
    if code:
        _last["code"] = code
        return {"code": code, "source": "browser", "country": g.get("country") if g else "",
                "ip": (g or {}).get("ip") or "", "geo_ok": bool(g)}
    _last["code"] = DEFAULT
    return {"code": DEFAULT, "source": "default",
            "country": (g or {}).get("country") or "", "ip": (g or {}).get("ip") or "",
            "geo_ok": bool(g)}


def current_code() -> str:
    return _last["code"]


# ----------------------------------------------------------------- catalog
def catalog(code: str | None) -> dict:
    """语言包是可以直接改的（用户在 locales/ 里加词条，下一轮就要生效），
    所以缓存带 mtime：文件改过就重读。"""
    code = norm(code) or DEFAULT
    chain = (code, "en", DEFAULT)
    stamp = 0.0
    for c in chain:
        try:
            stamp += (config.APP_ROOT / "app" / "locales" / f"{c}.json").stat().st_mtime
        except OSError:
            continue
    hit = _cat_cache.get(code)
    if hit and hit[0] == stamp:
        return hit[1]
    data: dict = {}
    # 回落链：本语言 → 英文 → 简体中文（缺的键不显示空白，给一个能看懂的说法）
    for c in chain:
        p = config.APP_ROOT / "app" / "locales" / f"{c}.json"
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                for k, v in d.items():
                    data.setdefault(k, v)
        except Exception:
            continue
    _cat_cache[code] = (stamp, data)
    return data


def text(code: str, key: str, default: str = "") -> str:
    return catalog(code).get(key) or default or key


def ui_payload(settings: dict | None = None, accept: str = "", net: bool = True) -> dict:
    """前端需要的一整包：当前语言、可选语言、全部文案、按 IP 看到的国家。"""
    settings = settings or {}
    info = resolve(settings, accept, net=net)
    meta = _BY_CODE.get(info["code"]) or _BY_CODE[DEFAULT]
    return {
        "code": info["code"],
        "source": info["source"],
        "country": info.get("country") or "",
        "ip": info.get("ip") or "",
        "geo_ok": info.get("geo_ok", False),
        "rtl": bool(meta.get("rtl")),
        "native": meta.get("native"),
        "locales": LOCALES,
        "catalog": catalog(info["code"]),
    }


def language_name(code: str | None, english: bool = False) -> str:
    m = _BY_CODE.get(norm(code) or "") or _BY_CODE[DEFAULT]
    return m["en"] if english else m["native"]


def prompt_directive(code: str | None) -> str:
    """给模型的一句话：用这个语言回答。中文环境不啰嗦。"""
    code = norm(code) or DEFAULT
    if code.startswith("zh"):
        return ""
    name = language_name(code, english=True)
    native = language_name(code)
    return (f"\n## Language\nReply in {name} ({native}). Keep code, file paths, commands and tool "
            f"arguments unchanged; only the prose you write to the user should be in {name}.\n")
