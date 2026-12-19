"""分身：把主智能体自己复制一份到隔离目录，用独立凭据去干活。

为什么是「复制一份代码」而不是「同一进程里多开几个线程」：

1. **数据要隔离**。分身不能改主库、看不到主的会话记录和别人的凭据。
   同一个进程里做不到 —— 模块级路径是全局的，谁先 import 谁定死。
2. **凭据要隔离**。一把 key 一个分身，谁花超了一眼就能看出来，
   而不是三把 key 混在一个余额里互相甩锅。
3. **环境要隔离**。分身可以在自己目录里随便跑 shell、写文件、装东西，
   主目录不受牵连。
4. **可移植**。分身目录自带全部代码，打成包拷到 Termux / 另一台 Linux 上
   解开就能跑，不需要重装依赖（这个项目核心零第三方依赖）。

**这不是容器**。隔离的是数据、凭据、工作区，不是系统权限。
`permission="full"` 的分身能执行本机命令 —— 它跑什么取决于你派什么活。
要真隔离就放进容器/虚拟机里跑，这里只保证「不互相踩数据」。

目录结构（每个分身一份）：

    workspace/clones/<名字>/
      app/                 # 主智能体的全部代码（含全部工具）
      web/                 # 需要界面时能直接 python run.py
      skills/              # 同一套技能
      scripts/clone_worker.py
      data/settings.json   # 只有自己那把 key，600
      data/clone.log       # 这个分身自己的日志
      work/                # 它的工作区，产物都在这
      tasks/<id>.json      # 每件任务的输入与结果
      clone.json           # 元信息（不带凭据）
      run.sh               # Linux / Termux 下直接跑
"""
from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tarfile
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import config

CLONE_ROOT = config.WORKSPACE_DIR / "clones"
KEYS_FILE = config.DATA_DIR / "clone_keys.json"
MARK = "@@CLONE_RESULT@@"
DEFAULT_MODEL = "glm-4-flash"

# 复制过去的目录。web/ 一起带上：手机或小主机上想开界面时，直接
# `python run.py` 就有，不用再单独拷一份。
COPY_DIRS = ("app", "web", "skills")
COPY_FILES = ("requirements.txt", "README.md", "run.py", "start.sh")


class CloneError(ValueError):
    pass


CLOUD_REFUSAL = ("这台是云端，只存技能目录（名字、仓库地址、分类），不干活。"
                 "分身在你自己的电脑（本机）上跑：本地启动后打开 http://127.0.0.1:8765。")


def _local_only() -> None:
    """云端实例一律不许建分身、不许派活。

    这一层不看 HTTP 头、不看有没有登录 —— 它看的是"这台机器是不是云端实例"
    这个事实本身。放在这里是因为它是最后一道：路由写错了、有人直接
    `from app import clones` 调，也一样过不去。
    """
    if config.CATALOG_ONLY:
        raise CloneError(CLOUD_REFUSAL)


# --------------------------------------------------------------------------- 凭据
def key_bank() -> dict:
    """读分身专用凭据。只给 slot / model 这些能露的字段，key 本身不外传。"""
    _local_only()
    if not KEYS_FILE.exists():
        raise CloneError(
            f"没有 {KEYS_FILE.name}。分身要用自己的凭据，先放一份：\n"
            '{"provider":"zhipu","base_url":"…","model":"glm-4-flash",'
            '"keys":[{"slot":1,"api_key":"…"}]}')
    try:
        d = json.loads(KEYS_FILE.read_text(encoding="utf-8"))
    except Exception as e:
        raise CloneError(f"{KEYS_FILE.name} 读不出来（{e}）") from None
    keys = [k for k in (d.get("keys") or []) if isinstance(k, dict) and k.get("api_key")]
    if not keys:
        raise CloneError(f"{KEYS_FILE.name} 里一把 key 都没有")
    return {"provider": d.get("provider") or "zhipu",
            "base_url": (d.get("base_url") or "").rstrip("/"),
            "model": d.get("model") or DEFAULT_MODEL,
            "keys": keys}


def _slot(bank: dict, slot: int) -> dict:
    for k in bank["keys"]:
        if int(k.get("slot") or 0) == int(slot):
            return k
    raise CloneError(f"没有第 {slot} 号凭据（现有："
                     f"{', '.join(str(k.get('slot')) for k in bank['keys'])}）")


def verify_keys(model: str = "", timeout: int = 75) -> list[dict]:
    """每把 key 打一次最小请求。返回里绝不含 key 本身。

    **串行**，不并行。三把同时发，免费档网关会直接回 429「速率限制」或者干脆
    超时 —— 看起来像三把都坏了，串着打每把都是好的（实测 4.8s / 5.8s / 9.0s）。
    宁可多等十几秒，也不要给用户一个「全都不通」的假警报。
    """
    bank = key_bank()
    model = model or bank["model"]
    url = (bank["base_url"] or "https://open.bigmodel.cn/api/paas/v4") + "/chat/completions"

    def one(k: dict) -> dict:
        # max_tokens 别给太小：glm-4.5-flash 是思考型，32 个 token 全用在
        # reasoning 上，正文空、finish_reason=length —— 看起来像「key 坏了」，
        # 其实人家好好的。400 足够它想完再答两个字。
        body = json.dumps({"model": model, "max_tokens": 400, "temperature": 0,
                           "messages": [{"role": "user", "content": "只回复两个字：可用"}]}
                          ).encode("utf-8")
        req = urllib.request.Request(url, data=body, method="POST", headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + k["api_key"]})
        t0 = time.time()
        row = {"slot": int(k.get("slot") or 0), "model": model}
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                j = json.loads(r.read())
            choices = j.get("choices") or []
            msg = (choices[0].get("message") or {}) if choices else {}
            text = (msg.get("content") or "").strip()
            # 有 choices 就说明鉴权过了、模型名也对 —— 这才是这把 key 能不能用。
            # 正文空只影响这一轮的回答，不影响它去干活（真干活时 max_tokens 是 8192）。
            row.update({"ok": bool(choices), "status": r.status,
                        "seconds": round(time.time() - t0, 1), "reply": text[:24],
                        "note": "" if text else "通了，但这轮正文是空的（思考预算不够）"})
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")[:160]
            row.update({"ok": False, "status": e.code,
                        "seconds": round(time.time() - t0, 1), "note": detail})
        except Exception as e:                                  # noqa: BLE001
            row.update({"ok": False, "status": 0,
                        "seconds": round(time.time() - t0, 1),
                        "note": f"{type(e).__name__}: {str(e)[:120]}"})
        return row

    keys = bank["keys"]
    return [one(k) for k in keys]


# --------------------------------------------------------------------------- 复制
def _safe_name(name: str) -> str:
    """目录名只留安全字符。中文名会被洗空，所以给个哈希兜底。"""
    raw = re.sub(r"[^A-Za-z0-9_.-]+", "-", str(name or "").strip()).strip("-.")
    if not raw:
        raw = "clone-" + secrets.token_hex(3)
    return raw[:40]


def _copy_tree(src: Path, dst: Path) -> int:
    n = 0
    for p in src.rglob("*"):
        if not p.is_file():
            continue
        rel = p.relative_to(src)
        if "__pycache__" in rel.parts or p.suffix in (".pyc", ".pyo"):
            continue
        target = dst / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, target)
        n += 1
    return n


def sync_code(name: str, dirs: tuple = ("app", "web")) -> dict:
    """把主目录的最新代码推到分身，保留它的 data/ work/ tasks/。

    为什么必须有这个动作：分身是「复制一份代码」，主目录修了 bug，分身手里还是
    旧代码。真实故障——主目录修过 failover 的一个坑（把没启动的 LM Studio 当备胎，
    真正的错因被「连不上 localhost:1234」盖住），分身没同步，于是每次派活报的都是
    假错因，白查半天才发现代码是旧的。修完主目录要能一键推下去，不能靠人手 cp。

    只覆盖 app/ 和 web/：data/（含它自己那把 key）、work/（干出来的产物）、
    tasks/（历史）一律不碰。同名的 .pyc 一并清掉——字节码不改的话，
    Python 有可能拿旧的跑，改了源码却「没生效」，这种问题最难查。
    """
    _local_only()
    root = CLONE_ROOT / _safe_name(name)
    if not (root / "clone.json").exists():
        raise CloneError(f"没有这个分身：{name}")
    copied = 0
    touched: list[str] = []
    for d in dirs:
        src = config.APP_ROOT / d
        dst = root / d
        if not src.is_dir():
            continue
        copied += _copy_tree(src, dst)
        touched.append(d)
        pyc = dst / "__pycache__"
        if pyc.is_dir():
            shutil.rmtree(pyc, ignore_errors=True)
    if not touched:
        raise CloneError("主目录里没有可同步的代码目录")
    return {"ok": True, "name": _safe_name(name), "dirs": touched, "files": copied}


def spawn(name: str, slot: int = 1, model: str = "", permission: str = "full",
          with_skills: bool = True) -> dict:
    """把主智能体复制成一个独立分身。同名会覆盖同名分身（先删再建）。"""
    _local_only()
    bank = key_bank()
    key = _slot(bank, slot)["api_key"]
    model = model or bank["model"]
    slug = _safe_name(name)
    root = CLONE_ROOT / slug
    # 同名就**原地更新**：只覆盖代码和配置，保留 work/ 里已经干出来的东西、tasks/ 里的历史。
    # 早先这里是先 rmtree 再建 —— 重建一次就把分身之前干活的产物全删了，
    # 而且一次删上百个文件会触发安全策略的批量删除确认，正常发版都被拦。
    root.mkdir(parents=True, exist_ok=True)

    copied = 0
    for d in COPY_DIRS:
        if d == "skills" and not with_skills:
            continue
        src = config.APP_ROOT / d
        if src.is_dir():
            copied += _copy_tree(src, root / d)
    for f in COPY_FILES:
        src = config.APP_ROOT / f
        if src.is_file():
            (root / f).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, root / f)
            copied += 1

    # worker 必须在分身里有一份：它靠自己的位置算出分身根，不依赖主目录
    worker_src = config.APP_ROOT / "scripts" / "clone_worker.py"
    if not worker_src.exists():
        raise CloneError("找不到 scripts/clone_worker.py，分身没法执行任务")
    (root / "scripts").mkdir(parents=True, exist_ok=True)
    shutil.copy2(worker_src, root / "scripts" / "clone_worker.py")

    for d in ("data", "work", "tasks"):
        (root / d).mkdir(parents=True, exist_ok=True)

    main_name = ""
    try:
        main_name = str(config.load_settings().get("ai_name") or "")
    except Exception:
        pass

    # 只写「和主 AI 不同」的部分，其余由 config.load_settings 补默认值。
    # 三个 *_defaulted 是给老用户的迁移开关：不置 True 的话，load_settings 会
    # 在内存里偷偷塞进 autoloop / build-project 两个技能，分身行为就和主 AI 不一样了。
    settings = {
        "active_provider": bank["provider"],
        "active_model": model,
        "mode": "agent",
        "permission": permission,
        "allow_shell": permission == "full",
        "temperature": 0.3,
        "max_tokens": 8192,
        "workspace_root": str(root / "work"),
        "providers": {bank["provider"]: {
            "api_key": key,
            "base_url": bank["base_url"],
            "enabled": True,
        }},
        # 分身不攒训练数据、不进闭环：它只负责把这一件活干完，
        # 学习是主 AI 的事 —— 否则每个分身都在自己目录里长一套数据，没人看。
        "auto_memory": False,
        "auto_evolve": False,
        "closed_loop": False,
        "auto_train": False,
        "ai_name": (f"{main_name}·{slug}" if main_name else f"分身·{slug}"),
        "lang": "zh-CN",
        "active_skills": ["build-project", "code-review"],
        "closed_loop_defaulted": True,
        "project_skill_defaulted": True,
        "max_tokens_migrated": True,
    }
    sf = root / "data" / "settings.json"
    sf.write_text(json.dumps(settings, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        os.chmod(sf, 0o600)
    except Exception:
        pass

    meta = {
        "name": slug,
        "title": str(name),
        "slot": int(slot),
        "model": model,
        "provider": bank["provider"],
        "permission": permission,
        "created": time.strftime("%Y-%m-%d %H:%M:%S"),
        "platform": f"{sys.platform}/{os.uname().machine if hasattr(os, 'uname') else 'win'}",
        "python": sys.version.split()[0],
        "files": copied,
    }
    (root / "clone.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2),
                                     encoding="utf-8")

    (root / "run.sh").write_text(
        "#!/bin/sh\n"
        "# 在 Linux / Termux 下直接给分身派一件活：\n"
        '#   ./run.sh "把这批文件按类型归一下类"\n'
        'cd "$(dirname "$0")" || exit 1\n'
        'exec python3 scripts/clone_worker.py "$@"\n', encoding="utf-8")
    # 安卓（Termux）上第一次跑先过一遍这个：它会确认 python 在、跑一次自检。
    # 不用 bash 的路径前缀，env sh 在 Termux 和普通 Linux 上都能用。
    (root / "termux_setup.sh").write_text(
        "#!/usr/bin/env sh\n"
        "# 在 Termux / Android 上准备并自检这个分身\n"
        'set -e\ncd "$(dirname "$0")" || exit 1\n'
        "PY=python3\n"
        'if ! command -v "$PY" >/dev/null 2>&1; then\n'
        '  if command -v pkg >/dev/null 2>&1; then\n'
        '    echo "没装 python，正在装…"; pkg install -y python\n'
        "  else\n"
        '    echo "找不到 python3，也没有 pkg（不是 Termux？先装 python3）"; exit 1\n'
        "  fi\n"
        "fi\n"
        'echo "== 自检 =="\n'
        '"$PY" scripts/clone_worker.py --self-check || true\n'
        "cat <<'TIP'\n"
        "用法：\n"
        '  ./run.sh "把工作区里的文件按类型归类"\n'
        "  AISELFAGENT_PORT=8790 AISELFAGENT_NO_BROWSER=1 python3 run.py\n"
        "     然后在手机浏览器打开 http://127.0.0.1:8790\n"
        "TIP\n", encoding="utf-8")
    for sh in ("run.sh", "termux_setup.sh"):
        try:
            os.chmod(root / sh, 0o755)
        except Exception:
            pass

    return {"name": slug, "title": str(name), "root": str(root), "slot": int(slot),
            "model": model, "provider": bank["provider"], "permission": permission,
            "files": copied, "created": meta["created"]}


# --------------------------------------------------------------------------- 派活
def _extract(stdout: str) -> dict | None:
    for line in reversed((stdout or "").splitlines()):
        i = line.find(MARK)
        if i >= 0:
            try:
                return json.loads(line[i + len(MARK):])
            except Exception:
                return None
    return None


def _root_of(name: str) -> Path:
    root = CLONE_ROOT / _safe_name(name)
    if not (root / "clone.json").exists():
        raise CloneError(f"没有叫「{name}」的分身。先建一个：POST /api/clones")
    return root


def clone_info(name: str) -> dict:
    root = _root_of(name)
    meta = json.loads((root / "clone.json").read_text(encoding="utf-8"))
    meta["root"] = str(root)
    meta["tasks"] = len(list((root / "tasks").glob("*.json"))) if (root / "tasks").is_dir() else 0
    meta["ready"] = (root / "scripts" / "clone_worker.py").exists()
    return meta


def list_clones() -> list[dict]:
    if not CLONE_ROOT.is_dir():
        return []
    out = []
    for d in sorted(CLONE_ROOT.iterdir()):
        if not (d / "clone.json").exists():
            continue
        try:
            meta = json.loads((d / "clone.json").read_text(encoding="utf-8"))
        except Exception:
            continue
        meta["root"] = str(d)
        tdir = d / "tasks"
        files = sorted(tdir.glob("*.json")) if tdir.is_dir() else []
        meta["tasks"] = len(files)
        meta["last"] = ""
        if files:
            try:
                last = json.loads(files[-1].read_text(encoding="utf-8"))
                meta["last"] = f"{last.get('status')} · {str(last.get('task'))[:40]}"
                meta["last_at"] = last.get("start") or 0
                # 把「上次改了哪几个文件」带到列表里，面板上就能直接看见痕迹，
                # 不用点进历史里翻。老任务没有这个字段，返回 0 就行。
                meta["last_ok"] = bool(last.get("ok"))
                meta["last_touched"] = list(last.get("touched") or [])[:12]
                meta["last_touched_n"] = int(last.get("touched_n") or 0)
                meta["last_seconds"] = last.get("seconds") or 0
                meta["last_finished"] = last.get("finished") or ""
                meta["last_no_change"] = bool(last.get("no_change"))
                # 卡片上原来显示的是 clone.json 里的默认模型，跟实际跑的不是一回事
                # （分身换过模型之后，显示还停在旧值，看着像在跑 glm，其实在跑 deepseek）。
                meta["last_model"] = last.get("model") or ""
                meta["last_provider"] = last.get("provider") or ""
            except Exception:
                pass
        out.append(meta)
    return out


# 分身只有自己那一家可换，主智能体的「换家重试」在这里救不了它。
# 免费档模型并发时网关偶尔会回一个空响应或限流，重跑一次基本就过了；
# 而真正的配置错误（key 错、模型名不存在）重跑也是白搭，所以只认这几类信号。
_RETRY_HINTS = ("没有 choices", "网络", "超时", "timed out", "429", "502", "503",
                "504", "Connection", "限流", "rate limit", "temporarily",
                "overloaded", "空响应")


def _retryable(rec: dict) -> bool:
    blob = " ".join(str(rec.get(k) or "") for k in ("error", "output", "stderr"))
    return any(h in blob for h in _RETRY_HINTS)


_WIN_PATH = re.compile(r"[A-Za-z]:\\[^\s\"'，。；、）（()<>|*?\n]+")


def _watch_dirs(task: str) -> list[str]:
    """从任务书里把「要改的目录」抠出来。

    我们派活时一定把目标文件的全路径写在任务书里（不写它就会乱放），
    所以按绝对路径提取目录，是拿到「它到底动了哪」最省事也最准的办法。
    """
    dirs: set[str] = set()
    for m in _WIN_PATH.finditer(task or ""):
        raw = m.group(0).rstrip("。，；、)）")
        try:
            d = Path(raw).parent
            while not d.exists() and d.parent != d:
                d = d.parent
            if d.is_dir():
                dirs.add(str(d))
        except OSError:
            continue
    return sorted(dirs)


def _snap(dirs: list[str]) -> dict[str, int]:
    """记下这些目录里每个文件的修改时间（不递归，只看这一层）。"""
    out: dict[str, int] = {}
    for d in dirs:
        try:
            for f in Path(d).iterdir():
                if f.is_file():
                    try:
                        out[str(f)] = f.stat().st_mtime_ns
                    except OSError:
                        pass
        except OSError:
            continue
    return out


def _diff(before: dict[str, int], after: dict[str, int]) -> list[str]:
    return [p for p, mt in after.items() if before.get(p) != mt]


def dispatch(name: str, task: str, timeout: int = 600, steps: int = 14,
             mock: bool = False, role: str = "", tid: str = "") -> dict:
    """让一个分身干一件活，等它交回结论。

    用子进程而不是线程：分身要能随便跑 shell、崩了不能带上主进程、
    而且它的 sys.path / 工作区都是自己的 —— 线程做不到这三件事里任何一件。
    """
    _local_only()
    root = _root_of(name)
    task = (task or "").strip()
    if not task:
        raise CloneError("任务描述是空的")
    tid = tid or (time.strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(3))
    tdir = root / "tasks"
    tdir.mkdir(parents=True, exist_ok=True)
    rec = {"id": tid, "task": task, "status": "running", "mock": bool(mock),
           "start": time.time(), "started": time.strftime("%Y-%m-%d %H:%M:%S")}
    # 「痕迹」：开工前给目标目录拍个快照，收工后比一下，就知道它真改了哪些文件。
    # 光看 steps 数没用 —— 它可能调了 20 次工具读文件，一个字都没写。
    watch = _watch_dirs(task)
    before = _snap(watch)
    (tdir / f"{tid}.json").write_text(json.dumps(rec, ensure_ascii=False, indent=2),
                                      encoding="utf-8")

    cmd = [sys.executable, str(root / "scripts" / "clone_worker.py"),
           "--task", task, "--steps", str(max(2, min(40, int(steps)))),
           "--seconds", str(max(20, int(timeout)))]
    if mock:
        cmd.append("--mock")
    if role:
        cmd += ["--role", role]
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1",
           "AISELF_CLONE": name}
    # mock 是确定性的剧本，失败就是真失败，重跑没意义；
    # 真实模型才值得再给一次机会（免费档并发时确实会抽风）。
    max_tries = 1 if mock else 2
    tried = 0
    while tried < max_tries:
        tried += 1
        t0 = time.time()
        try:
            p = subprocess.run(cmd, cwd=str(root), capture_output=True, text=True,
                               encoding="utf-8", errors="replace",
                               timeout=timeout + 90, env=env)
            res = _extract(p.stdout or "")
            ok = bool(res and res.get("ok"))
            rec.update({
                "status": "done" if ok else "failed",
                "ok": ok,
                "output": (res or {}).get("output", ""),
                "steps": (res or {}).get("steps", 0),
                "seconds": round(time.time() - t0, 1),
                "code": p.returncode,
                "model": (res or {}).get("model", ""),
                "provider": (res or {}).get("provider", ""),
                "error": "" if res else "分身没有交回结果（看 stderr）",
                "stderr": (p.stderr or "")[-1800:],
            })
        except subprocess.TimeoutExpired:
            # 超时不重试：再来一遍大概率还是超时，只会把等待翻倍
            rec.update({"status": "timeout", "ok": False,
                        "seconds": round(time.time() - t0, 1),
                        "error": f"超过 {timeout} 秒还在跑，已中止"})
            break
        except Exception as e:                                  # noqa: BLE001
            rec.update({"status": "failed", "ok": False,
                        "seconds": round(time.time() - t0, 1),
                        "error": f"{type(e).__name__}: {str(e)[:200]}"})
            if not _retryable(rec):
                break
        if rec.get("ok") or tried >= max_tries or not _retryable(rec):
            break
        rec["retrying"] = True
        time.sleep(3)
    rec["attempts"] = tried
    touched = _diff(before, _snap(watch))
    rec["touched"] = touched[:40]
    rec["touched_n"] = len(touched)
    # 任务书里写了具体文件、跑完却一个都没变 —— 这是「假装完成」的硬证据。
    # 不直接判失败（有的活是只读的），但要让面板上看得见。
    rec["no_change"] = bool(rec.get("ok") and watch and not touched)
    rec["watch"] = watch[:8]

    rec["finished"] = time.strftime("%Y-%m-%d %H:%M:%S")
    (tdir / f"{tid}.json").write_text(json.dumps(rec, ensure_ascii=False, indent=2),
                                      encoding="utf-8")
    with open(tdir / "history.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps({k: rec.get(k) for k in
                            ("id", "status", "ok", "seconds", "mock", "started")},
                           ensure_ascii=False) + "\n")
    return rec


# 正在跑的分身：名字 -> 当前这件活。一个分身同时只干一件，
# 否则两件活抢同一个 work/ 目录，产物会互相覆盖，谁错都说不清。
_RUNNING: dict[str, dict] = {}
_RUN_LOCK = threading.Lock()

# 全局闸门：同一时刻真正在跑的分身数量，默认 1（排队）。
#
# 为什么要串行：分身各有各的 key，但都从同一台机器同一个出口 IP 出去，
# 模型服务是按账号+IP 一起限速的。实测三个分身同时开工，两个立刻 429
# （错误码 1302「账户已达到速率限制」），智谱网关在高负载下还会顺手吐一个
# 500「Request method 'GET' not supported」—— 这条错误跟我们发的 POST 毫无关系，
# 它是网关自己编的。三个分身全都卡在 11.5 秒失败（内部重试 3 次正好这么久），
# 表面看是「代码有问题」，实际是它们互相踩。
# 串行之后单次慢一点，但每次跑出来的结果都是真的。
try:
    _MAX_PARALLEL = max(1, int(os.environ.get("AISELFAGENT_CLONE_PARALLEL") or 1))
except ValueError:
    _MAX_PARALLEL = 1
_GATE = threading.BoundedSemaphore(_MAX_PARALLEL)


def _set_status(slug: str, tid: str, status: str) -> None:
    """只改任务文件里的 status，别的不动。排队/开跑要能分得清。"""
    p = CLONE_ROOT / slug / "tasks" / f"{tid}.json"
    try:
        rec = json.loads(p.read_text(encoding="utf-8"))
        rec["status"] = status
        p.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:                                           # noqa: BLE001
        pass


def running(name: str = "") -> dict:
    with _RUN_LOCK:
        if name:
            return dict(_RUNNING.get(_safe_name(name)) or {})
        return {k: dict(v) for k, v in _RUNNING.items()}


def _bg(slug: str, tid: str, task: str, timeout: int, steps: int,
        mock: bool, role: str) -> None:
    # 先排队，拿到坑位才真开跑。排队期间状态是 queued，
    # 界面上能看出「在等前面那个干完」，而不是「卡住没反应」。
    waited = time.time()
    with _RUN_LOCK:
        cur = _RUNNING.get(slug)
        if cur and cur.get("id") == tid:
            cur["status"] = "queued"
    _GATE.acquire()
    try:
        queued_for = round(time.time() - waited, 1)
        with _RUN_LOCK:
            cur = _RUNNING.get(slug)
            if cur and cur.get("id") == tid:
                cur["status"] = "running"
                if queued_for >= 1:
                    cur["queued_for"] = queued_for
        _set_status(slug, tid, "running")
        dispatch(slug, task, timeout=timeout, steps=steps, mock=mock, role=role, tid=tid)
    except Exception as e:                                      # noqa: BLE001
        # 后台线程里的异常没人接，必须自己落盘，否则任务永远停在 running
        try:
            p = CLONE_ROOT / slug / "tasks" / f"{tid}.json"
            rec = (json.loads(p.read_text(encoding="utf-8"))
                   if p.exists() else {"id": tid, "task": task})
            rec.update({"status": "failed", "ok": False,
                        "error": f"{type(e).__name__}: {str(e)[:200]}",
                        "finished": time.strftime("%Y-%m-%d %H:%M:%S")})
            p.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:                                       # noqa: BLE001
            pass
    finally:
        # 坑位一定要还：漏一次，后面所有分身永远排队
        try:
            _GATE.release()
        except ValueError:
            pass
        with _RUN_LOCK:
            cur = _RUNNING.get(slug)
            if not cur or cur.get("id") == tid:
                _RUNNING.pop(slug, None)


def dispatch_async(name: str, task: str, timeout: int = 600, steps: int = 14,
                   mock: bool = False, role: str = "") -> dict:
    """派活但不等结果，立刻返回任务号。

    一件活可能跑十分钟：HTTP 请求挂那么久，中间随便一个代理超时就断，
    前端只能看到「失败」，其实它还在好好地干活。所以走「先接单、后取件」。
    """
    _local_only()
    root = _root_of(name)
    task = (task or "").strip()
    if not task:
        raise CloneError("任务描述是空的")
    slug = _safe_name(name)
    with _RUN_LOCK:
        cur = _RUNNING.get(slug)
        if cur:
            raise CloneError(f"「{slug}」还在跑上一件活（{str(cur.get('task'))[:24]}），"
                             f"等它交完再派，别让两个活抢同一个工作区")
        tid = time.strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(3)
        _RUNNING[slug] = {"id": tid, "task": task, "start": time.time(),
                          "started": time.strftime("%Y-%m-%d %H:%M:%S")}
    tdir = root / "tasks"
    tdir.mkdir(parents=True, exist_ok=True)
    rec = {"id": tid, "task": task, "status": "queued", "mock": bool(mock),
           "start": time.time(), "started": time.strftime("%Y-%m-%d %H:%M:%S")}
    (tdir / f"{tid}.json").write_text(json.dumps(rec, ensure_ascii=False, indent=2),
                                      encoding="utf-8")
    threading.Thread(target=_bg, name=f"clone-{slug}",
                     args=(slug, tid, task, timeout, steps, mock, role),
                     daemon=True).start()
    return rec


def tasks(name: str, limit: int = 20) -> list[dict]:
    root = _root_of(name)
    tdir = root / "tasks"
    if not tdir.is_dir():
        return []
    files = sorted(tdir.glob("*.json"), reverse=True)[:max(1, min(200, limit))]
    out = []
    for f in files:
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        d.pop("stderr", None)
        out.append(d)
    return out


def run_batch(items: list[dict], timeout: int = 600) -> list[dict]:
    """一批活分给多个分身并行干。

    items 每项 {task, name?}；不给 name 就按现有分身轮流分配。
    不传 key、不共享线程栈 —— 每个分身是独立进程，互不影响。
    """
    _local_only()
    names = [c["name"] for c in list_clones()]
    if not names:
        raise CloneError("一个分身都没有，先 spawn 几个")
    jobs = []
    for i, it in enumerate(items or []):
        task = str((it or {}).get("task") or "").strip()
        if not task:
            continue
        jobs.append((str(it.get("name") or names[i % len(names)]), task))
    if not jobs:
        raise CloneError("没有可执行的任务")
    with ThreadPoolExecutor(max_workers=min(6, len(jobs))) as ex:
        futs = [ex.submit(dispatch, n, t, timeout) for n, t in jobs]
        return [f.result() for f in futs]


def bundle(name: str, out: str = "") -> dict:
    """把一个分身打成包，用来拷到 Termux / 另一台机器上跑。

    **包里含 data/settings.json，也就是这个分身那把 key。** 所以生成出来
    立刻 chmod 600，并在返回值里写清楚 —— 这个文件不要发群里、不要传网盘公开链接。
    只想要代码不要凭据的话，把包里的 data/settings.json 删掉，到目标机器上再填。
    """
    root = _root_of(name)
    slug = _safe_name(name)
    out_path = Path(out) if out else (config.WORKSPACE_DIR / f"clone-{slug}.tar.gz")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    with tarfile.open(out_path, "w:gz", compresslevel=6) as tf:
        for p in sorted(root.rglob("*")):
            if not p.is_file():
                continue
            rel = p.relative_to(root)
            if "__pycache__" in rel.parts or p.suffix in (".pyc", ".pyo"):
                continue
            if rel.as_posix() == "data/clone.log":       # 日志没价值，还占体积
                continue
            tf.add(str(p), arcname=f"{slug}/{rel.as_posix()}")
            n += 1
    try:
        os.chmod(out_path, 0o600)
    except Exception:
        pass
    return {"name": slug, "path": str(out_path), "files": n,
            "bytes": out_path.stat().st_size,
            "contains_key": (root / "data" / "settings.json").exists()}


def remove(name: str) -> bool:
    """删掉一个分身。只删 workspace/clones 下那一个目录。"""
    root = CLONE_ROOT / _safe_name(name)
    if not root.is_dir():
        return False
    # 双保险：确认目标确实在分身目录里，别让拼出来的路径跑到别处去
    if CLONE_ROOT.resolve() not in root.resolve().parents:
        raise CloneError("拒绝删除：目标不在分身目录内")
    shutil.rmtree(root)
    return True
