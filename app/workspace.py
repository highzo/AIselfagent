"""Workspace (working directory) handling for the composer's 工作区 picker."""
from __future__ import annotations

import os
import string
from pathlib import Path

from . import config

MAX_ENTRIES = 300


def current(settings: dict | None = None) -> str:
    return str(config.get_workspace(settings))


def drives() -> list[str]:
    if os.name != "nt":
        return ["/"]
    return [f"{d}:\\" for d in string.ascii_uppercase if Path(f"{d}:\\").exists()]


def _resolve(path: str) -> Path:
    if not path:
        return config.get_workspace()
    p = Path(path).expanduser()
    try:
        return p.resolve()
    except Exception:
        return p


def browse(path: str = "") -> dict:
    p = _resolve(path)
    if not p.exists():
        return {"ok": False, "error": f"路径不存在：{p}", "path": str(p), "drives": drives()}
    if p.is_file():
        p = p.parent

    dirs, files, err = [], [], ""
    try:
        for child in sorted(p.iterdir(), key=lambda x: (x.is_file(), x.name.lower())):
            try:
                if child.is_dir():
                    dirs.append(child.name)
                else:
                    files.append({"name": child.name,
                                  "size": child.stat().st_size,
                                  "ext": child.suffix.lower()})
            except (PermissionError, OSError):
                continue
            if len(dirs) + len(files) >= MAX_ENTRIES:
                break
    except PermissionError:
        err = "没有权限读取这个目录"
    except Exception as e:
        err = f"{type(e).__name__}: {e}"

    parent = str(p.parent) if p.parent != p else ""
    return {
        "ok": not err, "error": err, "path": str(p), "parent": parent,
        "dirs": dirs, "files": files,
        "drives": drives(),
        "is_workspace": str(p) == current(),
    }


def set_root(path: str) -> dict:
    p = _resolve(path)
    if not p.exists() or not p.is_dir():
        raise ValueError(f"不是有效的文件夹：{p}")
    settings = config.load_settings()
    recent = [x for x in (settings.get("recent_workspaces") or []) if x != str(p)]
    recent.insert(0, str(p))
    config.update_settings({"workspace_root": str(p), "recent_workspaces": recent[:8]})
    # 整盘会被安全策略换成默认目录。以前这一步是悄悄换的，用户还在磁盘根目录下找文件，
    # 自然找不到 —— 现在把替换结果和原因一起返回，界面必须说清楚。
    real = config.get_workspace(config.load_settings())
    out: dict = {"ok": True, "path": str(real), "recent": recent[:8]}
    try:
        moved = real.resolve() != p.resolve()
    except OSError:
        moved = False
    if moved:
        out["fallback"] = True
        out["fallback_from"] = str(p)
        out["reason"] = ("整个磁盘不能当工作区 —— 那等于让智能体在全盘随便写。"
                         f"已经换成 {real}；建议在盘里新建一个文件夹专门放项目。")
    return out


def fallback_from(settings: dict | None = None) -> str:
    """如果用户选的是整盘、被安全策略换掉了，返回他原本选的那个路径。"""
    s = settings or config.load_settings()
    return str(s.get("workspace_root_was_root") or "")


def recent(settings: dict | None = None) -> list[str]:
    settings = settings or config.load_settings()
    out = [x for x in (settings.get("recent_workspaces") or []) if Path(x).is_dir()]
    cur = current(settings)
    if cur not in out:
        out.insert(0, cur)
    return out[:8]


def ensure_sandbox(settings: dict) -> Path:
    """The agent's writable root — created if the user picked something odd."""
    p = config.get_workspace(settings)
    p.mkdir(parents=True, exist_ok=True)
    return p
