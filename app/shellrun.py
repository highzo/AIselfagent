"""本地命令执行器：不会因为「孙进程占着管道」把调用线程卡死。

## 为什么不用 subprocess.run(timeout=)

旧实现是 `subprocess.run(cmd, shell=True, capture_output=True, timeout=60)`。
在 Windows 上它有一个致命组合：

1. `shell=True` → 真正跑起来的是 `cmd.exe /c <命令>`；
2. `capture_output=True` → cmd.exe（以及它拉起的所有子进程）都继承了同一根 stdout 管道；
3. `winget install node` / `npm install` / `ffmpeg -i` 这类命令会拉起自己的子进程；
4. 60 秒到点，Python 杀掉的是 `cmd.exe`，`winget.exe` 还活着，管道因此没有 EOF；
5. `subprocess.run` 的超时分支里还会再 `communicate()` 一次等 EOF —— 于是**永远等下去**。

表现就是用户说的「点了发送，转圈，再也没反应」：连「命令超时」的提示都不会出现，
整个 HTTP 请求线程死在那里。

## 这里的做法

- **输出写临时文件，不走管道** → 没有 EOF 可等，超时一定能返回；
- **杀整棵进程树**：Windows 用 `taskkill /F /T`，posix 用 `killpg`；
- **慢命令可以丢后台**：拿一个 job id 轮询，不占住这一轮对话；
- 输出只读尾部若干字节，避免一个 `dir /s` 就把上下文冲爆。
"""
from __future__ import annotations

import os
import re
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path

# Windows 上别弹黑框
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
_NEW_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) if os.name == "nt" else 0

DEFAULT_TIMEOUT = 120.0      # 普通命令
LONG_TIMEOUT = 900.0         # 装包 / 编译 / 下载
OUT_LIMIT = 8000             # 回给模型的最大字符数

# 这些命令天生慢：给足时间，并且默认不设 60 秒的死线
_LONG_HINTS = re.compile(
    r"\b(npm|pnpm|yarn|npx)\s+(i|install|add|ci)\b|"
    r"\bpip3?\s+install\b|\bpython[0-9.]*\s+-m\s+pip\b|"
    r"\b(winget|choco|scoop)\s+install\b|"
    r"\bgit\s+clone\b|\bgit\s+submodule\b|"
    r"\b(apt|apt-get|yum|dnf|apk|pacman)\s+(-y\s+)?(install|update)\b|"
    r"\bdocker\s+(build|pull)\b|\bcargo\s+(build|install)\b|"
    r"\b(composer|gem|conda|go)\s+(install|get)\b|"
    r"\b(make|cmake|ninja|msbuild|gradle|mvn|dotnet\s+build)\b|"
    r"\bffmpeg\b|\bffprobe\b|\bwhisper\b|\byt-dlp\b|"
    r"\bpytest\b|\bvitest\b|\bjest\b|\bplaywright\s+install\b",
    re.I,
)


def is_long(cmd: str) -> bool:
    return bool(_LONG_HINTS.search(cmd or ""))


# 「装东西」这一类：天生要几分钟，默认丢后台，别把对话挂在那儿
_AUTO_BG = re.compile(
    r"\b(npm|pnpm|yarn)\s+(i|install|add|ci)\b|"
    r"\bpip3?\s+install\b|\bpython[0-9.]*\s+-m\s+pip\b|"
    r"\b(winget|choco|scoop)\s+install\b|"
    r"\bgit\s+clone\b|\bgit\s+submodule\b|"
    r"\b(apt|apt-get|yum|dnf|apk|pacman)\s+(-y\s+)?(install|update)\b|"
    r"\bdocker\s+(build|pull)\b|\bcargo\s+(build|install)\b|"
    r"\b(composer|gem|conda)\s+install\b|\bgo\s+(install|get)\b|"
    r"\b(make|cmake|ninja|msbuild|gradle|mvn|dotnet\s+build)\b|"
    r"\bplaywright\s+install\b",
    re.I,
)


def auto_bg(cmd: str) -> bool:
    """要不要默认丢后台。装包 / 编译 / 克隆都是分钟级的，前台等只会让用户干瞪眼。"""
    return bool(_AUTO_BG.search(cmd or ""))


def pick_timeout(cmd: str) -> float:
    return LONG_TIMEOUT if is_long(cmd) else DEFAULT_TIMEOUT


# ---------------------------------------------------------------------------
# 进程树
# ---------------------------------------------------------------------------

def _kill_tree(pid: int) -> None:
    """把整棵进程树杀干净 —— 只杀 cmd.exe 会把孙进程留成孤儿，下一次还卡。"""
    if os.name == "nt":
        try:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                           capture_output=True, timeout=15, creationflags=_NO_WINDOW)
        except Exception:
            pass
        return
    try:
        import signal
        os.killpg(os.getpgid(pid), signal.SIGKILL)
    except Exception:
        try:
            os.kill(pid, 9)
        except Exception:
            pass


def _read(path: str, limit: int = 200_000) -> str:
    """读尾部。文件可能还被活着的孙进程写着，所以一律容错。

    编码不能一上来就 utf-8 + errors=replace —— 那样中文 Windows 的 cp936
    输出会被「成功」地解成乱码（每个替换字符都合法，看不出错）。这里先严格
    试 utf-8，失败再试 gbk，最后才用替换兜底。
    """
    try:
        p = Path(path)
        if not p.exists():
            return ""
        size = p.stat().st_size
        with open(path, "rb") as f:
            if size > limit:
                f.seek(-limit, os.SEEK_END)
            raw = f.read()
    except Exception:
        return ""
    if not raw:
        return ""
    for enc in ("utf-8", "gbk", "cp936"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _trim(text: str, limit: int = OUT_LIMIT) -> str:
    text = (text or "").strip("\r\n")
    if len(text) <= limit:
        return text
    head = text[: limit // 3]
    tail = text[-(limit - limit // 3):]
    return f"{head}\n\n……（中间省略 {len(text) - limit} 字）……\n\n{tail}"


_PROJECT = Path(__file__).resolve().parent.parent
_EXTRA_DIRS: list[str] | None = None


def extra_dirs() -> list[str]:
    """把「明明装了、但不在 PATH 上」的运行时找出来。

    真实踩到过：机器上 node 在 `~\\.workbuddy\\binaries\\node\\versions\\22.x\\`，
    可服务进程继承的 PATH 是旧的，`node -v` 在 cmd 里直接「不是内部或外部命令」。
    模型于是认定「没装 node」，跑去 winget 装了两小时 —— 其实一步之遥。
    """
    global _EXTRA_DIRS
    if _EXTRA_DIRS is not None:
        return _EXTRA_DIRS
    cands: list[str] = []
    try:
        import sys
        cands.append(str(Path(sys.executable).parent))
    except Exception:
        pass
    # 项目自带的工具（npm 装进来的 ffmpeg 静态包就落在这儿）
    for sub in ("tools/node_modules/@ffmpeg-installer/win32-x64",
                "tools/node_modules/@ffprobe-installer/win32-x64",
                "tools/node_modules/@ffmpeg-installer/linux-x64",
                "tools/node_modules/@ffprobe-installer/linux-x64",
                "tools/node_modules/.bin", "tools/bin"):
        cands.append(str(_PROJECT / sub))
    home = Path.home()
    # WorkBuddy / Codex 一类宿主自带的 node、git
    for pat in (".workbuddy/binaries/node/versions/*",
                ".workbuddy/binaries/git/*/bin",
                ".workbuddy/binaries/git/*/cmd",
                "AppData/Local/Programs/nodejs",
                "AppData/Roaming/npm",
                "scoop/shims"):
        try:
            for p in sorted(home.glob(pat), reverse=True):
                cands.append(str(p))
        except Exception:
            pass
    for p in (r"C:\Program Files\nodejs", r"C:\Program Files\Git\cmd",
              r"C:\ffmpeg\bin", "/usr/local/bin", "/opt/homebrew/bin"):
        cands.append(p)
    seen, out = set(), []
    for c in cands:
        try:
            if not c or c in seen or c.endswith(".locks"):
                continue
            if Path(c).is_dir():
                seen.add(c)
                out.append(c)
        except Exception:
            continue
    _EXTRA_DIRS = out
    return out


def child_env() -> dict:
    """子进程的环境：把找得到的运行时目录塞到 PATH 前面。"""
    env = dict(os.environ)
    dirs = extra_dirs()
    if dirs:
        key = "Path" if os.name == "nt" else "PATH"
        old = env.get(key) or env.get("PATH") or ""
        env[key] = os.pathsep.join(dirs + ([old] if old else []))
    if os.name != "nt":
        env.setdefault("PYTHONIOENCODING", "utf-8")
        env.setdefault("LANG", "C.UTF-8")
    return env


_WIN_SQ_PROG = re.compile(r"^'([^']+)'(.*)$", re.S)


def fix_cmd(cmd: str) -> str:
    """把模型带过来的 bash / JSON 习惯纠正成 cmd 能吃的样子。

    实测踩过两种，都在真实任务里烧掉过步骤：

    ① JSON 转义漏进命令里：模型把 `cd /d "C:\\...\\omnios\\"` 写成
       `cd /d \\"C:\\...\\omnios\\"`（反斜杠 + 引号两个字符）。cmd 不认
       反斜杠转义，于是把 `\\"C:\\...` 整串当成非法路径，回一句
       「文件名、目录名或卷标语法不正确」，它再猜一次路径 —— 实测连烧三步。
       cmd 里 `\\"` 永远不等于 `"`，所以这种串一律压平。

    ② 单引号包路径：`'C:\\...\\python.exe' run.py` 是 bash 习惯，cmd 会把
       连引号一起当程序名，回「'"C:\\...\\python.exe"' 不是内部或外部命令」。
       只动「第一个词被单引号包住」这一种，后面的参数原样保留。
    """
    if os.name != "nt":
        return cmd
    s = cmd.strip()
    if not s:
        return cmd

    # ① 反斜杠转义的引号：cmd 里没有这种语法，直接还原成引号
    if '\\"' in s:
        s = s.replace('\\"', '"')
        # 顺带收拾 `"C:\path\"` 这种尾反斜杠 + 引号（cmd 的解析器会在这里分裂）
        s = re.sub(r'([A-Za-z0-9_.\-])\\"', r'\1"', s)

    if not s.startswith("'"):
        return s
    m = _WIN_SQ_PROG.match(s)
    if not m:
        return s
    prog, rest = m.group(1), m.group(2)
    if not rest or rest[0] not in " \t":
        return s                     # 不是「程序 + 参数」的形态，别乱动
    return '"%s"%s' % (prog, rest)


def _spawn(cmd: str, cwd: str) -> tuple[subprocess.Popen, str, str]:
    """起进程，stdout/stderr 落到临时文件。返回 (proc, out_path, err_path)。"""
    cmd = fix_cmd(cmd)
    fd_o, out_path = tempfile.mkstemp(prefix="asg-out-", suffix=".log")
    fd_e, err_path = tempfile.mkstemp(prefix="asg-err-", suffix=".log")
    fo = os.fdopen(fd_o, "wb")
    fe = os.fdopen(fd_e, "wb")
    kwargs: dict = {
        "shell": True,
        "cwd": cwd or None,
        "stdin": subprocess.DEVNULL,
        "stdout": fo,
        "stderr": fe,
        "close_fds": True,
        "env": child_env(),
    }
    if os.name == "nt":
        # 单独开一个进程组，taskkill /T 才有东西可杀
        kwargs["creationflags"] = _NO_WINDOW | _NEW_GROUP
    else:
        kwargs["start_new_session"] = True
    try:
        proc = subprocess.Popen(cmd, **kwargs)
    finally:
        fo.close()
        fe.close()
    return proc, out_path, err_path


# ---------------------------------------------------------------------------
# 前台跑
# ---------------------------------------------------------------------------

def run(cmd: str, cwd: str, timeout: float | None = None) -> dict:
    """在 cwd 下执行 cmd，超时必定返回（不会再卡死）。

    返回 {ok, output, code, timed_out, secs}
    """
    cmd = (cmd or "").strip()
    if not cmd:
        return {"ok": False, "output": "命令是空的", "code": -1, "timed_out": False, "secs": 0.0}
    limit = timeout or pick_timeout(cmd)
    t0 = time.time()
    proc, out_path, err_path = _spawn(cmd, cwd)
    timed_out = False
    try:
        proc.wait(timeout=limit)
    except subprocess.TimeoutExpired:
        timed_out = True
        _kill_tree(proc.pid)
        try:
            proc.wait(timeout=8)
        except Exception:
            pass

    secs = round(time.time() - t0, 1)
    out = (_read(out_path) + _read(err_path)).strip()
    code = proc.returncode if proc.returncode is not None else -9

    if timed_out:
        head = (f"命令跑满 {int(limit)} 秒还没结束，已连整棵进程树一起杀掉"
                f"（不是失败，是它还没干完）。\n"
                f"慢命令（装包 / 编译 / 下载 / 转码）下回加 background=true 丢后台，"
                f"再用 job=\"<id>\" 轮询，这一轮就不必等着。\n")
        return {"ok": False, "output": head + ("\n已捕获的输出：\n" + _trim(out) if out else ""),
                "code": code, "timed_out": True, "secs": secs}

    return {"ok": code == 0, "output": _trim(out) or f"(exit {code}，没有输出)",
            "code": code, "timed_out": False, "secs": secs}


# ---------------------------------------------------------------------------
# 后台跑
# ---------------------------------------------------------------------------

_LOCK = threading.Lock()
_JOBS: dict[str, dict] = {}
_MAX_JOBS = 12


def _reap() -> None:
    """别让 _JOBS 无限长：只留最近 12 个。"""
    with _LOCK:
        if len(_JOBS) <= _MAX_JOBS:
            return
        done = [(j["id"], j["started"]) for j in _JOBS.values() if not j["running"]]
        done.sort(key=lambda x: x[1])
        for jid, _ in done[: len(_JOBS) - _MAX_JOBS]:
            _JOBS.pop(jid, None)


def start(cmd: str, cwd: str, label: str = "") -> dict:
    """丢后台跑，立刻返回 job id。"""
    cmd = (cmd or "").strip()
    if not cmd:
        return {"ok": False, "output": "命令是空的"}
    proc, out_path, err_path = _spawn(cmd, cwd)
    jid = uuid.uuid4().hex[:8]
    job = {"id": jid, "cmd": cmd, "label": label or cmd[:60], "proc": proc,
           "out": out_path, "err": err_path, "started": time.time(),
           "running": True, "code": None, "notified": False, "polls": 0}
    with _LOCK:
        _JOBS[jid] = job

    def watch() -> None:
        try:
            proc.wait()
        except Exception:
            pass
        job["running"] = False
        job["code"] = proc.returncode

    threading.Thread(target=watch, daemon=True, name=f"job-{jid}").start()
    _reap()
    return {"ok": True, "job": jid,
            "output": f"已在后台开始（job={jid}）：{job['label']}\n"
                      f'查进度：run_shell(job="{jid}")'}


def poll(jid: str, wait: float = 60.0) -> dict:
    """查后台任务。

    第一次查快速返回（这一轮不必等着）；从第二次查同一个 job 开始，会自动
    等它结束再回话（最多 wait 秒）。这样做是因为模型原来会连着轮询二三十次
    把步数烧光——等结果这件事应该在工具里做，不该让模型反复试探。
    """
    job = _JOBS.get(jid)
    if not job:
        live = ", ".join(j for j, v in _JOBS.items() if v["running"]) or "（没有在跑的）"
        return {"ok": False, "output": f"没有这个 job: {jid}。在跑的：{live}"}

    job["polls"] = job.get("polls", 0) + 1
    if job["running"] and job["polls"] > 1 and wait > 0:
        deadline = time.time() + min(wait, 180.0)
        while job["running"] and time.time() < deadline:
            time.sleep(0.5)

    out = (_read(job["out"]) + _read(job["err"])).strip()
    secs = round(time.time() - job["started"], 1)
    if job["running"]:
        tail = _trim(out, 4000)
        return {"ok": True, "running": True,
                "output": f"job={jid} 还在跑（已 {secs}s，命令：{job['cmd'][:80]}）\n"
                          f"这一轮已经等了 {int(min(wait, 180))} 秒还没完，别连着空轮询——"
                          f"先把手上别的活干完，或者直接把现状告诉用户。\n"
                          + (f"目前输出尾部：\n{tail}" if tail else "目前还没有输出。")}
    code = job["code"]
    return {"ok": code == 0, "running": False,
            "output": f"job={jid} 结束（{secs}s，exit {code}）\n"
                      + (_trim(out) or "(没有输出)")}


def jobs() -> list[dict]:
    with _LOCK:
        return [{"id": j["id"], "cmd": j["cmd"][:120], "running": j["running"],
                 "secs": round(time.time() - j["started"], 1), "code": j["code"]}
                for j in _JOBS.values()]


def kill(jid: str) -> dict:
    job = _JOBS.get(jid)
    if not job:
        return {"ok": False, "output": f"没有这个 job: {jid}"}
    try:
        _kill_tree(job["proc"].pid)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "output": f"杀不掉：{e}"}
    return {"ok": True, "output": f"已停 job={jid}"}
