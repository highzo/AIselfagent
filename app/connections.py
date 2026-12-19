"""外部服务的连接状态：API 凭证 + 浏览器登录态。

两种连接方式：
1. API —— 把 token / key / 邮箱授权码存在 data/connections.json；
2. 浏览器登录 —— 用真实的 Edge/Chrome 打开站点让你登录，用户数据目录留在
   data/browser-profiles/<service>/，之后智能体用同一个目录以无头模式访问，
   站点看到的就是一个正常登录过的浏览器。

凭证只落本机，接口返回时一律打码。
"""
from __future__ import annotations

import json
import shutil
import threading
import time
from pathlib import Path

from . import config

CONN_FILE = Path(config.DATA_DIR) / "connections.json"
PROFILE_DIR = Path(config.DATA_DIR) / "browser-profiles"
PROFILE_DIR.mkdir(parents=True, exist_ok=True)

_LOCK = threading.RLock()
_SECRET_KEYS = ("token", "api_key", "password", "auth_code", "secret", "cookie")


def _load() -> dict:
    if not CONN_FILE.exists():
        return {}
    try:
        return json.loads(CONN_FILE.read_text(encoding="utf-8")) or {}
    except Exception:
        return {}


def _save(data: dict) -> None:
    tmp = CONN_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(CONN_FILE)


def get(service_id: str) -> dict:
    with _LOCK:
        return dict((_load().get(service_id) or {}))


def update(service_id: str, patch: dict) -> dict:
    with _LOCK:
        data = _load()
        cur = dict(data.get(service_id) or {})
        for k, v in (patch or {}).items():
            if v in (None, ""):
                cur.pop(k, None)
            else:
                cur[k] = v
        cur["updated"] = time.strftime("%Y-%m-%d %H:%M:%S")
        data[service_id] = cur
        _save(data)
        return cur


def clear(service_id: str, keep: tuple[str, ...] = ()) -> None:
    """退出登录：清凭证 + 清浏览器 profile。"""
    with _LOCK:
        data = _load()
        cur = data.get(service_id) or {}
        kept = {k: v for k, v in cur.items() if k in keep}
        if kept:
            data[service_id] = kept
        else:
            data.pop(service_id, None)
        _save(data)
    drop_profile(service_id)


def all_connections() -> dict:
    return _load()


# ---------------------------------------------------------------- 浏览器 profile
def profile(service_id: str, create: bool = True) -> Path:
    p = PROFILE_DIR / service_id
    if create:
        p.mkdir(parents=True, exist_ok=True)
    return p


def has_profile(service_id: str) -> bool:
    p = PROFILE_DIR / service_id
    if not p.is_dir():
        return False
    # 有 Cookies 才算真的登录过
    for rel in ("Default/Network/Cookies", "Default/Cookies", "Network/Cookies"):
        f = p / rel
        if f.is_file() and f.stat().st_size > 200:
            return True
    return (p / "Default").is_dir()


def drop_profile(service_id: str) -> bool:
    p = PROFILE_DIR / service_id
    if not p.exists():
        return False
    shutil.rmtree(p, ignore_errors=True)
    return not p.exists()


def profile_stamp(service_id: str) -> str:
    p = PROFILE_DIR / service_id
    try:
        return time.strftime("%m-%d %H:%M", time.localtime(p.stat().st_mtime))
    except OSError:
        return ""


def mask(rec: dict) -> dict:
    out = {}
    for k, v in (rec or {}).items():
        if k in _SECRET_KEYS and isinstance(v, str) and v:
            out[k] = v[:3] + "…" + v[-2:] if len(v) > 6 else "•••"
            out[k + "_set"] = True
        else:
            out[k] = v
    return out
