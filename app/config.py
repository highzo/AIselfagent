"""Configuration and filesystem layout for AIselfagent."""
from __future__ import annotations

import copy
import json
import os
import re
import threading
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = APP_ROOT / "web"
SKILLS_DIR = APP_ROOT / "skills"
DATA_DIR = APP_ROOT / "data"
WORKSPACE_DIR = APP_ROOT / "workspace"
TRAINING_DIR = APP_ROOT / "training"
ASSETS_DIR = APP_ROOT / "assets"
UPLOAD_DIR = DATA_DIR / "uploads"

for _d in (DATA_DIR, WORKSPACE_DIR, TRAINING_DIR, SKILLS_DIR, UPLOAD_DIR):
    _d.mkdir(parents=True, exist_ok=True)

SETTINGS_FILE = DATA_DIR / "settings.json"
DB_FILE = DATA_DIR / "aiselfagent.db"
LOG_DIR = DATA_DIR / "logs"
LOG_DIR.mkdir(exist_ok=True)

# 这台机器是不是「只存目录」的云端实例。
# 云端那台只该有技能目录（名字、仓库地址、分类），它不该有会自己执行命令的东西
# 在里面跑。部署脚本会在代码目录里放一个 .catalog-only 标记，这里只读它 ——
# 判断放在文件上而不是环境变量上：环境变量漏传就静默打开，标记文件不会。
CATALOG_ONLY = (APP_ROOT / ".catalog-only").exists()

_LOCK = threading.RLock()

DEFAULT_SETTINGS: dict = {
    "active_provider": "deepseek",
    "active_model": "deepseek-chat",
    "mode": "agent",              # chat | plan | agent
    "temperature": 0.7,
    "max_tokens": 8192,
    "workspace_root": str(WORKSPACE_DIR),
    "recent_workspaces": [],
    "permission": "write",        # read 只读 | write 可改文件 | full 可执行命令
    "allow_shell": True,
    "auto_memory": True,
    "auto_evolve": True,          # log every task as potential training data
    "closed_loop": True,          # 计划 → 干活 → 验收 → 建议 的运行时检查
    "auto_train": True,           # 数据攒够了就在后台自己练（用户只给 AI 取名）
    "auto_train_threshold": 20,   # 首批样本阈值，之后由 training.auto_plan 自适应
    "auto_train_model": "auto",   # auto = 按显存自动挑基座，不写死
    "auto_train_kind": "auto",    # auto = 按数据量自动选 lora / from_scratch
    "ai_name": "AIselfagent",     # 用户给这个 AI 取的名字，会用于自称与训练产物
    "lang": "auto",               # auto = 按 IP / 浏览器自动；也可以写死 zh-CN / en / ja…
    "github_token": "",           # optional, raises GitHub rate limit for the skill market
    "yyf_ai_name": "AIselfagent",  # 云云发开放接口里的 X-AI-Name 署名
    "yyf_api_key": "",            # optional，有 key 限额更高，无 key 也能发布
    "active_skills": ["autoloop", "karpathy-guidelines", "context-mode"],
    "closed_loop_defaulted": False,   # 只做一次：把「自主闭环」默认打开，之后尊重用户的手动开关
    # 选模型的策略：primary 固定主力 | round_robin 轮流摊额度 | hybrid 全家接力
    "routing_strategy": "primary",
    "hybrid_max_tries": 12,       # hybrid 一轮最多试几个候选，防止「全挂」时无限拖
    "providers": {},              # provider_id -> {api_key, api_keys[], base_url, enabled}
    "custom_providers": [],       # [{id,name,adapter,base_url,models,docs}]
    "training": {
        "dataset_size": 0,
        "last_export": None,
        "runs": [],
    },
    "ui": {"sidebar": True, "theme": "light"},
}


def _deep_merge(base: dict, patch: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (patch or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def _fix_workspace(raw) -> str:
    """把不适用于当前系统的老路径换掉。

    典型场景：Windows 上存的 `C:/` 拿到 Linux 板子上会被当成相对路径，
    在项目里造出一个叫 `C:` 的目录；反过来 `/home/pi/x` 拿到 Windows 上会变成
    盘符下的怪路径。跨系统搬家时这里直接回落到项目自带的 workspace。
    """
    text = str(raw or "").strip()
    if not text:
        return str(WORKSPACE_DIR)
    win_like = bool(re.match(r"^[A-Za-z]:[\\/]", text))
    posix_like = text.startswith("/")
    if os.name == "nt" and posix_like:
        return str(WORKSPACE_DIR)
    if os.name != "nt" and win_like:
        return str(WORKSPACE_DIR)
    return text


def load_settings() -> dict:
    with _LOCK:
        if SETTINGS_FILE.exists():
            try:
                data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
            except Exception:
                data = {}
        else:
            data = {}
        merged = _deep_merge(DEFAULT_SETTINGS, data)
        # 老用户升级：把闭环技能默认打开一次，之后按用户自己的开关来
        if not merged.get("closed_loop_defaulted"):
            act = merged.get("active_skills")
            if isinstance(act, list) and act and "autoloop" not in act:
                act.insert(0, "autoloop")
            merged["closed_loop_defaulted"] = True
        # 老用户升级：把「多文件项目落地规范」默认打开一次（它管的是写文件纪律）
        if not merged.get("project_skill_defaulted"):
            act = merged.get("active_skills")
            if isinstance(act, list) and "build-project" not in act:
                act.insert(0, "build-project")
            merged["project_skill_defaulted"] = True
        # 老用户升级：2048 是旧默认值，对「会思考的模型」太小了 ——
        # 推理内容能把 2048 吃干净，正文一个字不剩，工具也就不会被调用，
        # 用户看到的就是「它想了一大堆然后什么都不做」。当成没设过，抬到 8192。
        if not merged.get("max_tokens_migrated"):
            if int(merged.get("max_tokens") or 0) <= 2048:
                merged["max_tokens"] = 8192
            merged["max_tokens_migrated"] = True
        # keep workspace path valid
        ws = Path(_fix_workspace(merged.get("workspace_root")))
        if not ws.is_absolute():
            ws = APP_ROOT / ws
        # 工作区不能是整个磁盘：那等于让智能体在全盘随便写，历史上最容易出事的配置
        try:
            at_root = ws.parent == ws
        except Exception:
            at_root = False
        if at_root:
            merged["workspace_root_was_root"] = str(ws)
            ws = WORKSPACE_DIR
        ws.mkdir(parents=True, exist_ok=True)
        merged["workspace_root"] = str(ws)
        return merged


def save_settings(settings: dict) -> dict:
    with _LOCK:
        merged = _deep_merge(DEFAULT_SETTINGS, settings or {})
        tmp = SETTINGS_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(SETTINGS_FILE)
        return merged


def update_settings(patch: dict) -> dict:
    with _LOCK:
        current = load_settings()
        merged = _deep_merge(current, patch or {})
        return save_settings(merged)


def get_workspace(settings: dict | None = None) -> Path:
    settings = settings or load_settings()
    ws = Path(_fix_workspace(settings.get("workspace_root")))
    ws.mkdir(parents=True, exist_ok=True)
    return ws


def user_dirs() -> list[Path]:
    """用户自己那几个放东西的文件夹（桌面 / 下载 / 文档 / 图片）。

    只给「预览」用：AI 把生成的图、表格放到桌面，用户点开看是天经地义的事，
    但不能从这里改文件 —— 写入仍然只认工作区。
    """
    home = Path.home()
    names = ("Desktop", "Downloads", "Documents", "Pictures",
             "桌面", "下载", "文档", "图片")
    out: list[Path] = []
    for base in (home, home / "OneDrive"):
        for n in names:
            d = base / n
            try:
                if d.is_dir() and d.resolve() not in out:
                    out.append(d.resolve())
            except OSError:
                continue
    return out


def safe_join(root: Path, rel: str) -> Path:
    """Resolve rel inside root, refusing traversal."""
    root = root.resolve()
    target = (root / rel).resolve()
    if target != root and root not in target.parents:
        raise ValueError("path escapes workspace")
    return target


def app_info() -> dict:
    return {
        "name": "AIselfagent",
        "version": "1.30.0",
        "root": str(APP_ROOT),
        "workspace": str(get_workspace()),
    }
