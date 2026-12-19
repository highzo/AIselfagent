"""Detect the machine and recommend models that actually fit it."""
from __future__ import annotations

import ctypes
import json
import os
import platform
import shutil
import subprocess
import time
from pathlib import Path

_CACHE: dict | None = None
_CACHE_T = 0.0


def _total_ram_gb() -> float:
    system = platform.system()
    if system == "Windows":
        try:
            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            stat = MEMORYSTATUSEX()
            stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat))
            return round(stat.ullTotalPhys / 1024**3, 1)
        except Exception:
            pass
    elif system == "Linux":
        # 板子上没有 wmic，但 /proc/meminfo 一定有
        try:
            for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
                if line.startswith("MemTotal:"):
                    kb = float(line.split()[1])
                    return round(kb / 1024**2, 1)
        except Exception:
            pass
    elif system == "Darwin":
        try:
            raw = subprocess.run(["sysctl", "-n", "hw.memsize"], capture_output=True,
                                 text=True, timeout=5).stdout.strip()
            if raw.isdigit():
                return round(int(raw) / 1024**3, 1)
        except Exception:
            pass
    try:
        import psutil  # optional
        return round(psutil.virtual_memory().total / 1024**3, 1)
    except Exception:
        return 0.0


def _cpu_name() -> str:
    if platform.system() == "Linux":
        # ARM 板子的 /proc/cpuinfo 里 model name 常常是空的，退到 Hardware 字段
        try:
            text = Path("/proc/cpuinfo").read_text(encoding="utf-8", errors="replace")
            for key in ("model name", "Hardware", "Processor", "cpu model"):
                for line in text.splitlines():
                    if line.lower().startswith(key.lower()) and ":" in line:
                        val = line.split(":", 1)[1].strip()
                        if val:
                            return val
        except Exception:
            pass
    return platform.processor() or platform.machine()


def _board() -> str:
    """开发板型号。RK3588 这类板子在设备树里写着，读出来比问用户靠谱。

    `AISELFAGENT_BOARD=RK3588` 可以手动指定 —— 开发板上写脚本、或者想在
    电脑上模拟一块板子的行为（限内存、限线程、走 GPIO 模拟层）时用得上。
    """
    forced = (os.environ.get("AISELFAGENT_BOARD") or "").strip()
    if forced:
        return forced
    for p in ("/proc/device-tree/model", "/sys/firmware/devicetree/base/model"):
        try:
            raw = Path(p).read_bytes().decode("utf-8", "replace")
            name = raw.replace("\x00", "").strip()
            if name:
                return name
        except Exception:
            continue
    if platform.system() == "Linux":
        for p in ("/sys/class/dmi/id/product_name", "/sys/class/dmi/id/board_name"):
            try:
                name = Path(p).read_text(encoding="utf-8", errors="replace").strip()
                if name and name.lower() not in ("to be filled by o.e.m.", "default string"):
                    return name
            except Exception:
                continue
    return ""


def _npu() -> str:
    """板载 NPU：现在不用它跑，但以后可以把训练好的模型扔进去。"""
    if platform.system() != "Linux":
        return ""
    for p in ("/sys/kernel/debug/rknpu/version", "/sys/kernel/debug/rknpu/load"):
        if Path(p).exists():
            return "rockchip-rknpu"
    board = _board().lower()
    if "rk3588" in board or "rk3588" in platform.machine().lower():
        return "rockchip-rknpu"
    return ""


def _gpus() -> list[dict]:
    out: list[dict] = []
    exe = shutil.which("nvidia-smi")
    if exe:
        try:
            raw = subprocess.run(
                [exe, "--query-gpu=name,memory.total,driver_version",
                 "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=8,
            ).stdout.strip()
            for line in raw.splitlines():
                parts = [p.strip() for p in line.split(",")]
                if len(parts) >= 2:
                    out.append({
                        "vendor": "nvidia",
                        "name": parts[0],
                        "vram_gb": round(float(parts[1]) / 1024, 1),
                        "driver": parts[2] if len(parts) > 2 else "",
                    })
        except Exception:
            pass
    if not out and platform.system() == "Windows":
        try:
            raw = subprocess.run(
                ["powershell", "-NoProfile", "-Command",
                 "Get-CimInstance Win32_VideoController | Select-Object Name,AdapterRAM | ConvertTo-Json"],
                capture_output=True, text=True, timeout=10,
            ).stdout.strip()
            if raw:
                data = json.loads(raw)
                if isinstance(data, dict):
                    data = [data]
                for g in data:
                    name = g.get("Name", "GPU")
                    vram = (g.get("AdapterRAM") or 0) / 1024**3
                    out.append({"vendor": "unknown", "name": name,
                                "vram_gb": round(vram, 1), "driver": ""})
        except Exception:
            pass
    if not out and platform.system() == "Linux":
        # 板子上没有独显，但可能有 Mali/VideoCore；列出来只是为了让人看懂
        try:
            raw = subprocess.run(["lspci"], capture_output=True, text=True,
                                 timeout=6).stdout
            for line in raw.splitlines():
                low = line.lower()
                if "vga compatible" in low or "3d controller" in low or "display controller" in low:
                    name = line.split(":", 2)[-1].strip() or "GPU"
                    out.append({"vendor": "unknown", "name": name,
                                "vram_gb": 0.0, "driver": "", "shared": True})
        except Exception:
            pass
    return out


def _disk_free_gb(path: Path) -> float:
    try:
        usage = shutil.disk_usage(str(path))
        return round(usage.free / 1024**3, 1)
    except Exception:
        return 0.0


def detect(force: bool = False) -> dict:
    global _CACHE, _CACHE_T
    # 探测要跑 wmic / nvidia-smi，冷启动 7 秒以上。强制刷新也留 2 分钟缓冲，
    # 否则每点一次「硬件」都要盯着空面板等半天。
    if _CACHE and (not force or time.time() - _CACHE_T < 120):
        return _CACHE

    cpus = os.cpu_count() or 0
    ram = _total_ram_gb()
    gpus = _gpus()
    vram = max([g["vram_gb"] for g in gpus], default=0.0)
    arch = platform.machine().lower()
    board = _board()
    is_arm = arch.startswith(("aarch64", "arm", "arm64"))

    # capability tier
    if vram >= 24 and ram >= 64:
        tier, label = "workstation", "工作站级 — 可本地微调中型模型"
    elif vram >= 12 and ram >= 32:
        tier, label = "gpu-pro", "独立显卡 — 可跑 7B 量化、LoRA 微调"
    elif vram >= 6 and ram >= 15:
        tier, label = "gpu-lite", "入门独显 — 可跑 3B 量化、轻量微调"
    elif ram >= 15:
        tier, label = "cpu", "CPU 推理 — 适合 <1.5B 小模型或调用云端 API"
    else:
        tier, label = "minimal", "低配 — 建议以云端 API 为主"

    recommendation = {
        "workstation": ["Qwen2.5-14B-Instruct", "Qwen2.5-7B-Instruct", "MiniMind-108M"],
        "gpu-pro": ["Qwen2.5-7B-Instruct", "Qwen2.5-3B-Instruct", "MiniMind-108M"],
        "gpu-lite": ["Qwen2.5-1.5B-Instruct", "Qwen2.5-0.5B-Instruct", "MiniMind-108M"],
        "cpu": ["Qwen2.5-0.5B-Instruct", "MiniMind-108M", "MiniMind-26M"],
        "minimal": ["MiniMind-26M", "Qwen2.5-0.5B-Instruct"],
    }[tier]
    if is_arm:
        # ARM 板子（RK3588 / 树莓派）内存是焊死的，跑不动 0.5B 以上的指令模型，
        # 但 26M–108M 的小模型和从零训练完全够用来验证「机器人有脑子」这条路。
        recommendation = ["MiniMind-26M", "MiniMind-108M", "Qwen2.5-0.5B-Instruct"]
        # 别把一块 8GB 的 RK3588 说成「低配」——它是嵌入式主力，不是弱机
        who = board or f"{arch} 板卡"
        label = f"{who} — CPU 推理，NPU 可后续接入"

    training = {
        "from_scratch": True,
        "lora": tier in ("workstation", "gpu-pro", "gpu-lite"),
        "cpu_tiny": True,
        "note": {
            "workstation": "可进行 7B LoRA 与小型从零预训练。",
            "gpu-pro": "可进行 7B 4bit LoRA；从零训练建议 <=100M 参数。",
            "gpu-lite": "建议 1.5B 以内 LoRA 或 26M–108M 从零训练。",
            "cpu": "建议只做 26M–108M 的 CPU 小模型训练，或纯 API 使用。",
            "minimal": "不建议本地训练，请优先使用云端模型。",
        }[tier],
    }
    if is_arm:
        training["note"] = ("ARM 板子适合从零训练 26M–108M 的小模型（几分钟一轮），"
                            "推理走 CPU；有 NPU 时可以后续接 RKNN 把模型塞进去。")

    _CACHE = {
        "os": f"{platform.system()} {platform.release()} ({platform.machine()})",
        "python": platform.python_version(),
        "cpu": _cpu_name(),
        "cores": cpus,
        "arch": arch,
        "arm": is_arm,
        "board": board,
        "npu": _npu(),
        "ram_gb": ram,
        "gpus": gpus,
        "vram_gb": vram,
        "disk_free_gb": _disk_free_gb(Path.home()),
        "tier": tier,
        "tier_label": label,
        "recommended_models": recommendation,
        "training": training,
        "runtimes": {
            "ollama": bool(shutil.which("ollama")),
            "python": bool(shutil.which("python") or shutil.which("python3")),
            "node": bool(shutil.which("node")),
            "ffmpeg": bool(shutil.which("ffmpeg")),
        },
    }
    _CACHE_T = time.time()
    return _CACHE
