"""One-click training environment bootstrap.

Creates an isolated venv under training/.venv, picks the right PyTorch wheel for
this machine (CUDA if a usable GPU is present, otherwise CPU), installs the
fine-tuning stack, and streams progress into training/setup.log.

No admin rights are required for any of this. WSL is only detected (and can be
attempted) because native Windows PyTorch works fine without it.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import urllib.request
import sys
import threading
import time
from pathlib import Path

from . import config

VENV_DIR = config.TRAINING_DIR / ".venv"
SETUP_LOG = config.TRAINING_DIR / "setup.log"
STATE_FILE = config.TRAINING_DIR / "setup-state.json"

CPU_INDEX = "https://download.pytorch.org/whl/cpu"
CUDA_INDEX = "https://download.pytorch.org/whl/cu124"
BASE_PKGS = ["transformers", "datasets", "peft", "accelerate", "sentencepiece"]

# PyPI file downloads are unreliable from mainland China; pick a reachable mirror.
MIRRORS = [
    ("aliyun", "https://mirrors.aliyun.com/pypi/simple/"),
    ("tsinghua", "https://pypi.tuna.tsinghua.edu.cn/simple/"),
    ("official", "https://pypi.org/simple/"),
]
_MIRROR: dict = {"name": "", "url": "", "t": 0.0}
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0

_LOCK = threading.Lock()
_PROCS: dict[str, subprocess.Popen] = {}
_STATE: dict = {"status": "idle", "step": "", "started": 0.0, "finished": 0.0,
                "error": "", "kind": "", "index": ""}


def _load_state() -> None:
    """Survive a server restart: pick up whatever the last install recorded."""
    try:
        if STATE_FILE.exists():
            data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                _STATE.update({k: v for k, v in data.items() if k in _STATE})
    except Exception:
        pass


_load_state()


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------
def venv_python() -> Path | None:
    p = VENV_DIR / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    return p if p.exists() else None


def _save_state() -> None:
    try:
        STATE_FILE.write_text(json.dumps(_STATE, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def _log(line: str) -> None:
    line = line.rstrip()
    if not line:
        return
    try:
        if SETUP_LOG.exists() and SETUP_LOG.stat().st_size > 3 * 1024 * 1024:
            kept = SETUP_LOG.read_text(encoding="utf-8", errors="replace")[-500_000:]
            SETUP_LOG.write_text("…（日志过长，已截断）\n" + kept, encoding="utf-8")
        with SETUP_LOG.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def _heartbeat_loop() -> None:
    """Keep the state file fresh so a dead install can be detected."""
    while True:
        with _LOCK:
            if _STATE.get("status") not in ("starting", "running", "cancelling"):
                return
            _STATE["heartbeat"] = time.time()
            _save_state()
        time.sleep(10)


def _check_stale() -> None:
    with _LOCK:
        st = _STATE.get("status")
        beat = _STATE.get("heartbeat") or _STATE.get("started") or 0
        if st in ("starting", "running") and time.time() - beat > 90:
            _STATE["status"] = "interrupted"
            _STATE["error"] = "上次安装被中断了（应用重启或进程结束），可以重新点一键安装。"
            _STATE["finished"] = time.time()
            _save_state()


def _set(status: str, step: str = "", error: str = "") -> None:
    with _LOCK:
        _STATE["status"] = status
        if step:
            _STATE["step"] = step
        if error:
            _STATE["error"] = error
        if status in ("done", "failed", "cancelled"):
            _STATE["finished"] = time.time()
            _PKG_CACHE.update({"t": 0.0, "v": None})
        _save_state()


def _run(label: str, cmd: list[str], timeout: int | None = None) -> bool:
    """Run a step, streaming output into the shared log."""
    _log(f"\n$ {' '.join(cmd)}")
    _set("running", label)
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, encoding="utf-8", errors="replace",
                                creationflags=NO_WINDOW)
    except FileNotFoundError:
        _log(f"[失败] 找不到可执行文件: {cmd[0]}")
        return False
    with _LOCK:
        _PROCS["current"] = proc
    last = ""
    for line in proc.stdout or []:
        _log(line)
        last = line.strip()
    code = proc.wait(timeout=timeout) if timeout else proc.wait()
    with _LOCK:
        _PROCS.pop("current", None)
    if code != 0:
        _log(f"[失败] {label} 退出码 {code}")
        if last:
            _set("running", f"{label} 失败：{last[:120]}")
        return False
    return True


def _cancel_requested() -> bool:
    return _STATE.get("status") == "cancelling"


def pick_mirror(force: bool = False) -> tuple[str, str]:
    """First mirror that answers quickly; cached for 10 minutes."""
    now = time.time()
    if not force and _MIRROR["url"] and now - _MIRROR["t"] < 600:
        return _MIRROR["name"], _MIRROR["url"]
    for name, url in MIRRORS:
        try:
            req = urllib.request.Request(url + "pip/", headers={"User-Agent": "pip/26"})
            with urllib.request.urlopen(req, timeout=5) as r:
                if r.status == 200:
                    _MIRROR.update({"name": name, "url": url, "t": now})
                    return name, url
        except Exception:
            continue
    _MIRROR.update({"name": "official", "url": MIRRORS[-1][1], "t": now})
    return _MIRROR["name"], _MIRROR["url"]


def _pip(py: str, args: list[str], label: str, index: str | None = None) -> bool:
    _, mirror = pick_mirror()
    cmd = [py, "-m", "pip", "install", "--disable-pip-version-check",
           "--timeout", "45", "--retries", "2", "--progress-bar", "off", *args]
    if index:
        cmd += ["--index-url", index]
    else:
        cmd += ["-i", mirror]
    return _run(label, cmd)


def _install_torch_cpu(py: str) -> bool:
    """Latest wheel first, then known-good pins.

    Some mirrors list a brand-new torch entry in the index but never finish
    uploading the file, which makes pip sit on a 0-byte download forever.
    """
    for spec, label in (("torch", "最新版"),
                        ("torch<2.10", "2.9.x 兼容版"),
                        ("torch==2.9.1", "固定 2.9.1")):
        if _pip(py, [spec], f"安装 PyTorch {label}"):
            return True
        _log(f"{spec} 没装成，换下一个候选")
    _log("镜像都失败了，改用 PyTorch 官方 CPU 源再试一次")
    return _pip(py, ["torch"], "安装 PyTorch (官方 CPU 源)", index=CPU_INDEX)


# ---------------------------------------------------------------------------
# detection
# ---------------------------------------------------------------------------
def gpu_info() -> dict:
    exe = shutil.which("nvidia-smi")
    if not exe:
        return {"present": False, "name": "", "vram_gb": 0.0}
    try:
        out = subprocess.run(
            [exe, "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=12, creationflags=NO_WINDOW)
        first = (out.stdout or "").strip().splitlines()[0]
        name, _, mem = first.rpartition(",")
        return {"present": True, "name": name.strip(), "vram_gb": round(float(mem) / 1024, 1)}
    except Exception:
        return {"present": bool(exe), "name": "", "vram_gb": 0.0}


_PKG_CACHE: dict = {"t": 0.0, "v": None}


def venv_packages(force: bool = False) -> dict:
    now = time.time()
    # 探针要起一个子进程 import torch，冷启动 5–8 秒。环境不会每 15 秒变一次，
    # 缓存久一点；安装流程每次 _set() 都会主动让它失效。
    if not force and _PKG_CACHE["v"] and now - _PKG_CACHE["t"] < 600:
        return _PKG_CACHE["v"]
    py = venv_python()
    if not py:
        empty = {"torch": "", "cuda": False, "pkgs": {}, "python": ""}
        _PKG_CACHE.update({"t": now, "v": empty})
        return empty
    code = (
        "import json,sys\n"
        "out={'python':sys.version.split()[0],'torch':'','cuda':False,'pkgs':{}}\n"
        "try:\n"
        "    import torch;out['torch']=torch.__version__;out['cuda']=bool(torch.cuda.is_available())\n"
        "except Exception:pass\n"
        "for m in ['transformers','datasets','peft','accelerate','sentencepiece']:\n"
        "    try:\n"
        "        mod=__import__(m);out['pkgs'][m]=getattr(mod,'__version__','ok')\n"
        "    except Exception:out['pkgs'][m]=''\n"
        "print(json.dumps(out))\n"
    )
    try:
        r = subprocess.run([str(py), "-c", code], capture_output=True, text=True,
                           timeout=60, creationflags=NO_WINDOW)
        out = json.loads((r.stdout or "{}").strip().splitlines()[-1])
    except Exception:
        out = {"torch": "", "cuda": False, "pkgs": {}, "python": ""}
    _PKG_CACHE.update({"t": now, "v": out})
    return out


def wsl_info() -> dict:
    """Detect WSL presence only. We deliberately never execute wsl.exe here:
    it can be policy-blocked, and training on Windows does not need it."""
    exe = shutil.which("wsl")
    if not exe:
        return {"available": False, "distros": [], "needed": False,
                "note": "没有装 WSL。不影响训练：Windows 上有原生 PyTorch。"}
    return {"available": True, "distros": [], "needed": False,
            "note": "检测到 wsl.exe。本应用不调用它；要用 Linux 专属加速库时，"
                    "请在管理员终端执行 `wsl --install -d Ubuntu` 并重启，然后训练面板里手动选 WSL 解释器。"}


def _is_arm() -> bool:
    """ARM 板子（RK3588、树莓派）上 PyTorch 没有 CUDA 轮子，只能走 CPU 版。"""
    return os.uname().machine.lower().startswith(("arm", "aarch64")) if hasattr(os, "uname") else False


def status() -> dict:
    _check_stale()
    with _LOCK:
        state = dict(_STATE)
    pk = venv_packages()
    gpu = gpu_info()
    free_gb = 0.0
    try:
        free_gb = round(shutil.disk_usage(str(config.APP_ROOT)).free / 1024 ** 3, 1)
    except Exception:
        pass
    deps_ok = all(pk["pkgs"].get(m) for m in ("transformers", "datasets", "peft", "accelerate"))
    plan = "cuda" if (gpu["present"] and gpu["vram_gb"] >= 6 and not _is_arm()) else "cpu"
    log_tail = ""
    if SETUP_LOG.exists():
        try:
            lines = SETUP_LOG.read_text(encoding="utf-8", errors="replace").splitlines()
            log_tail = "\n".join(lines[-30:])
        except Exception:
            pass
    return {
        "state": state,
        "venv": {"exists": bool(venv_python()), "path": str(VENV_DIR),
                 "python": pk.get("python", "")},
        "torch": {"version": pk.get("torch", ""), "cuda": bool(pk.get("cuda"))},
        "packages": pk.get("pkgs", {}),
        "ready": bool(pk.get("torch")) and deps_ok,
        "gpu": gpu,
        "plan": plan,
        "plan_note": (
            f"检测到 {gpu['name']}（{gpu['vram_gb']}GB），装 CUDA 版 torch"
            if plan == "cuda" else
            "未检测到 ≥6GB 的 NVIDIA 显卡，装 CPU 版 torch（能跑小模型，速度慢）"
        ),
        "wsl": wsl_info(),
        "disk_free_gb": free_gb,
        "log_tail": log_tail,
        "no_window": bool(NO_WINDOW),
    }


# ---------------------------------------------------------------------------
# install
# ---------------------------------------------------------------------------
def start(kind: str = "auto") -> dict:
    _check_stale()
    with _LOCK:
        if _STATE.get("status") in ("running", "starting", "cancelling"):
            return {"ok": False, "error": "安装已经在进行中，等它跑完或先取消。"}
        _STATE.update({"status": "starting", "step": "准备中", "started": time.time(),
                       "finished": 0.0, "error": "", "kind": kind, "index": "",
                       "heartbeat": time.time()})
        _save_state()
    threading.Thread(target=_heartbeat_loop, daemon=True).start()
    SETUP_LOG.write_text(f"AIselfagent 训练环境安装 · {time.strftime('%Y-%m-%d %H:%M:%S')}\n", encoding="utf-8")
    t = threading.Thread(target=_worker, args=(kind,), daemon=True)
    t.start()
    return {"ok": True, "message": "已开始安装，面板会实时显示进度。"}


def _worker(kind: str) -> None:
    try:
        gpu = gpu_info()
        index = CUDA_INDEX if (kind == "cuda" or (kind == "auto" and gpu["present"]
                                                  and gpu["vram_gb"] >= 6 and not _is_arm())) else CPU_INDEX
        _STATE["index"] = index

        if not venv_python():
            _log("[1/4] 创建独立环境 .venv（不会污染系统 Python）")
            if not _run("创建虚拟环境", [sys.executable, "-m", "venv", str(VENV_DIR)]):
                hint = ("创建 venv 失败，可能是 Python 安装缺少 venv 模块。"
                        if os.name == "nt" else
                        "创建 venv 失败。先装 venv 模块：sudo apt install -y python3-venv python3-pip")
                _set("failed", error=hint)
                return
        else:
            _log("[1/4] 已存在 .venv，复用")

        py = venv_python()
        if not py:
            _set("failed", error="venv 创建后找不到 python 可执行文件。")
            return
        if _cancel_requested():
            _set("cancelled", error="用户取消")
            return

        mname, murl = pick_mirror()
        _log(f"[2/4] 升级 pip / setuptools / wheel（源：{mname}）")
        _pip(str(py), ["-U", "pip", "setuptools", "wheel"], "升级 pip")

        if index == CUDA_INDEX:
            _log("[3/4] 安装 PyTorch CUDA 版（官方源，体积大）")
            ok = _pip(str(py), ["torch"], "安装 PyTorch (CUDA)", index=CUDA_INDEX)
            if not ok:
                _log("CUDA 版失败，回退 CPU 版（走镜像）")
                ok = _pip(str(py), ["torch"], "安装 PyTorch (CPU 回退)")
        else:
            _log(f"[3/4] 安装 PyTorch CPU 版（源：{mname}）— 约 120MB，几分钟")
            ok = _install_torch_cpu(str(py))
        if not ok:
            _set("failed", error="PyTorch 安装失败，请看日志最后几行。")
            return

        _log("[4/4] 安装微调依赖：transformers / datasets / peft / accelerate / sentencepiece")
        if not _pip(str(py), BASE_PKGS, "安装微调依赖"):
            _set("failed", error="微调依赖安装失败，请看日志。")
            return

        pk = venv_packages()
        _log(f"\n完成：python {pk.get('python')} · torch {pk.get('torch')} · cuda={pk.get('cuda')}")
        _set("done", "安装完成", error="")
    except Exception as e:
        _log(f"[异常] {type(e).__name__}: {e}")
        _set("failed", error=f"{type(e).__name__}: {e}")


def stop() -> dict:
    with _LOCK:
        proc = _PROCS.get("current")
        if not proc:
            if _STATE.get("status") in ("starting", "running"):
                _STATE["status"] = "cancelling"
                _save_state()
                return {"ok": True, "message": "已请求取消，会在当前步骤结束时停下。"}
            return {"ok": False, "error": "现在没有正在进行的安装。"}
    try:
        proc.terminate()
        _log("\n[用户取消] 已终止当前步骤")
        _set("cancelled", error="用户取消")
        return {"ok": True}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def install_wsl() -> dict:
    """WSL cannot be installed unattended: it needs admin rights and a reboot.

    We return the exact commands instead of pretending to do it. This is a hard
    Windows limitation, not a missing feature.
    """
    have = bool(shutil.which("wsl"))
    return {
        "ok": False,
        "needs_admin": True,
        "needs_reboot": True,
        "output": (
            "WSL 需要管理员权限并重启，程序无法在你不知情时替你装。请在「以管理员身份运行」的 PowerShell 里执行：\n"
            "    wsl --install -d Ubuntu\n"
            "然后重启电脑，首次启动会要求设置 Linux 用户名和密码。\n\n"
            + ("（已检测到 wsl.exe，说明组件存在，可能只是还没有发行版。）"
               if have else "（当前系统没有 wsl.exe。）")
            + "\n提醒：本机训练不需要 WSL，直接点上面的「一键装训练环境」就行。"
        ),
    }
