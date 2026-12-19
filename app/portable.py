"""跨平台层：Windows / Linux / macOS / Android(Termux) / 开发板 的差异都收在这里。

为什么要单独一层：
之前 `os.name == "nt"` 散在十个文件里，每加一个平台就要改十处，而且必然漏。
更要紧的是**模型也要知道自己在什么机器上** —— 它会照着 Linux 的语法在 Windows
上敲 `apt install`，然后卡在那里反复重试。所以这里除了给代码用，还负责生成
一行给模型看的「这台机器能怎么用」。
"""
from __future__ import annotations

import os
import platform
import shutil
import socket
import subprocess
import sys
from pathlib import Path

IS_WIN = os.name == "nt"
IS_MAC = sys.platform == "darwin"


# ---------------------------------------------------------------------------
# 平台识别
# ---------------------------------------------------------------------------
def is_android() -> bool:
    """真安卓（含 Termux）—— 不是「用 WSL 跑在 Windows 上」。"""
    if IS_WIN or IS_MAC:
        return False
    if os.environ.get("ANDROID_ROOT") or os.environ.get("ANDROID_DATA"):
        return True
    if os.environ.get("PREFIX", "").find("com.termux") >= 0:
        return True
    return Path("/system/build.prop").exists()


def is_termux() -> bool:
    return "com.termux" in os.environ.get("PREFIX", "")


def board_model() -> str:
    """树莓派 / RK3588 / Jetson 这类开发板，读设备树里的型号。"""
    for p in ("/proc/device-tree/model", "/sys/firmware/devicetree/base/model"):
        try:
            raw = Path(p).read_bytes().split(b"\x00")[0].decode("utf-8", "replace").strip()
            if raw:
                return raw
        except Exception:
            continue
    return ""


def os_tag() -> str:
    if IS_WIN:
        return "windows"
    if IS_MAC:
        return "macos"
    if is_android():
        return "android"
    return "linux"


def shell() -> str:
    """实际可用的 shell，给模型看。"""
    if IS_WIN:
        return "cmd"
    if is_termux():
        return "sh"        # Termux 没有 /bin/bash，但有 sh
    return "bash" if shutil.which("bash") else "sh"


def arch() -> str:
    m = platform.machine().lower()
    if m in ("aarch64", "arm64"):
        return "arm64"
    if m.startswith("arm"):
        return "arm"
    if m in ("x86_64", "amd64"):
        return "x64"
    return m or "unknown"


def python_exe() -> str:
    return sys.executable or ("python" if IS_WIN else "python3")


# ---------------------------------------------------------------------------
# 包管理器 / 安装命令
# ---------------------------------------------------------------------------
def pkg_manager() -> tuple[str, str]:
    """返回 (名字, 装单个包的完整命令模板)。模板里的 {pkg} 会被替换。"""
    if IS_WIN:
        if shutil.which("winget"):
            return "winget", "winget install --id {pkg} -e --accept-package-agreements --accept-source-agreements"
        if shutil.which("choco"):
            return "choco", "choco install {pkg} -y"
        return "none", ""
    if is_termux():
        return "pkg", "pkg install -y {pkg}"
    for name, tmpl in (
        ("apt", "sudo apt install -y {pkg}"),
        ("dnf", "sudo dnf install -y {pkg}"),
        ("yum", "sudo yum install -y {pkg}"),
        ("pacman", "sudo pacman -S --noconfirm {pkg}"),
        ("apk", "sudo apk add {pkg}"),
        ("zypper", "sudo zypper install -y {pkg}"),
    ):
        if shutil.which(name.replace("apt", "apt-get") if name == "apt" else name):
            if name == "apt" and not shutil.which("sudo"):
                tmpl = "apt-get install -y {pkg}"      # 容器里通常是 root
            return name, tmpl
        if name == "apt" and shutil.which("apt-get"):
            return "apt", (tmpl if shutil.which("sudo") else "apt-get install -y {pkg}")
    return "none", ""


def install_hint(pkg: dict[str, str] | str) -> str:
    """给模型看的装工具指引。传 PKG_NAMES['ffmpeg'] 或直接传 'ffmpeg'。"""
    name, tmpl = pkg_manager()
    if name == "none":
        return "这台机器上没找到认识的包管理器，先看看能不能用现成的，实在需要再让用户手动装。"
    if isinstance(pkg, str):
        # 传裸名字时先查一次表：Windows 上 git 的包名是 Git.Git，不是 git
        pkg = PKG_NAMES.get(pkg) or {"linux": pkg, "windows": pkg,
                                     "macos": pkg, "android": pkg}
    p = pkg.get(os_tag()) or pkg.get("linux") or ""
    return f"`{tmpl.format(pkg=p)}`（{name}）" if p else ""


# 常用工具在各平台上的包名
PKG_NAMES = {
    "ffmpeg": {"windows": "Gyan.FFmpeg", "linux": "ffmpeg", "macos": "ffmpeg", "android": "ffmpeg"},
    "git": {"windows": "Git.Git", "linux": "git", "macos": "git", "android": "git"},
    "node": {"windows": "OpenJS.NodeJS.LTS", "linux": "nodejs", "macos": "node", "android": "nodejs-lts"},
    "chromium": {"windows": "Google.Chrome", "linux": "chromium", "macos": "google-chrome",
                 "android": "x11-repo && pkg install chromium"},
}


# ---------------------------------------------------------------------------
# 目录
# ---------------------------------------------------------------------------
def home() -> Path:
    try:
        return Path.home()
    except Exception:
        return Path(os.environ.get("USERPROFILE") or os.environ.get("HOME") or ".")


def desktop() -> Path:
    """桌面目录。安卓没有传统桌面，回落到下载目录。"""
    h = home()
    if IS_WIN:
        for name in ("Desktop", "桌面"):
            p = h / name
            if p.exists():
                return p
        return h / "Desktop"
    for name in ("Desktop", "桌面"):
        p = h / name
        if p.exists():
            return p
    for name in ("Downloads", "下载"):
        p = h / name
        if p.exists():
            return p
    return h


def open_url(url: str) -> bool:
    """用系统默认浏览器打开。板子上常常没有，返回 False 让调用方降级。"""
    try:
        if IS_WIN:
            os.startfile(url)          # type: ignore[attr-defined]
            return True
        if IS_MAC:
            subprocess.Popen(["open", url])
            return True
        if is_termux():
            subprocess.Popen(["termux-open-url", url])
            return True
        exe = shutil.which("xdg-open")
        if exe:
            subprocess.Popen([exe, url], stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
            return True
    except Exception:
        pass
    return False


def has_display() -> bool:
    if IS_WIN or IS_MAC:
        return True
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def lan_ip() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.settimeout(0.6)
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
    except Exception:
        return ""


# ---------------------------------------------------------------------------
# 开机自启
# ---------------------------------------------------------------------------
SERVICE_NAME = "aiselfagent"


def _systemd_unit(root: Path, port: int) -> str:
    return f"""[Unit]
Description=AIselfagent local agent
After=network-online.target

[Service]
Type=simple
WorkingDirectory={root}
Environment=AISELFAGENT_NO_BROWSER=1
Environment=AISELFAGENT_PORT={port}
ExecStart={python_exe()} {root / 'run.py'} --no-browser
Restart=always
RestartSec=5

[Install]
WantedBy=default.target
"""


def autostart(mode: str = "install", port: int = 8765, root: Path | None = None) -> dict:
    """装/卸开机自启。开发板、安卓、PC 各有各的规矩，这里统一收口。"""
    root = root or Path(__file__).resolve().parent.parent
    if IS_WIN:
        folder = home() / "AppData" / "Roaming" / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
        cmd_file = folder / f"{SERVICE_NAME}.cmd"
        try:
            if mode == "remove":
                cmd_file.unlink(missing_ok=True)
                return {"ok": True, "output": f"已移除开机自启：{cmd_file}"}
            folder.mkdir(parents=True, exist_ok=True)
            cmd_file.write_text(
                "@echo off\r\n"
                f'set AISELFAGENT_NO_BROWSER=1\r\nset AISELFAGENT_PORT={port}\r\n'
                f'cd /d "{root}"\r\n'
                f'start "" /min "{python_exe()}" run.py --no-browser\r\n',
                encoding="gbk", errors="replace")
            return {"ok": True, "output": f"已设置开机自启：{cmd_file}"}
        except Exception as e:
            return {"ok": False, "output": f"设置自启失败：{e}"}

    if is_termux():
        boot = home() / ".termux" / "boot"
        script = boot / f"{SERVICE_NAME}.sh"
        try:
            if mode == "remove":
                script.unlink(missing_ok=True)
                return {"ok": True, "output": f"已移除：{script}"}
            boot.mkdir(parents=True, exist_ok=True)
            script.write_text(
                "#!/data/data/com.termux/files/usr/bin/sh\n"
                f"cd {root}\n"
                f"AISELFAGENT_NO_BROWSER=1 AISELFAGENT_PORT={port} "
                f"{python_exe()} run.py --no-browser >> {root}/logs/boot.log 2>&1 &\n",
                encoding="utf-8")
            script.chmod(0o755)
            return {"ok": True, "output": (
                f"已写入 {script}\n"
                "还需要两步（只需一次）：\n"
                "1. 在 F-Droid 装 Termux:Boot 并打开它一次\n"
                "2. 给 Termux 关掉电池优化，否则息屏会被系统杀掉")}
        except Exception as e:
            return {"ok": False, "output": f"写入失败：{e}"}

    unit_dir = home() / ".config" / "systemd" / "user"
    unit = unit_dir / f"{SERVICE_NAME}.service"
    try:
        if mode == "remove":
            unit.unlink(missing_ok=True)
            subprocess.run(["systemctl", "--user", "daemon-reload"],
                           capture_output=True, timeout=15)
            subprocess.run(["systemctl", "--user", "disable", SERVICE_NAME],
                           capture_output=True, timeout=15)
            return {"ok": True, "output": f"已移除 {unit}"}
        if not shutil.which("systemctl"):
            return {"ok": False, "output": (
                "这台机器没有 systemd。可以手动加一行到 /etc/rc.local 或 crontab：\n"
                f"@reboot cd {root} && AISELFAGENT_NO_BROWSER=1 {python_exe()} run.py --no-browser")}
        unit_dir.mkdir(parents=True, exist_ok=True)
        unit.write_text(_systemd_unit(root, port), encoding="utf-8")
        for args in (["systemctl", "--user", "daemon-reload"],
                     ["systemctl", "--user", "enable", "--now", SERVICE_NAME]):
            r = subprocess.run(args, capture_output=True, timeout=30)
            if r.returncode != 0:
                return {"ok": False, "output": (
                    f"{' '.join(args)} 失败：{r.stderr.decode('utf-8', 'replace')[:300]}\n"
                    f"单元文件已写到 {unit}，可手动 enable")}
        return {"ok": True, "output": (
            f"已启用 systemd 用户服务 {SERVICE_NAME}（{unit}）\n"
            "看状态：systemctl --user status " + SERVICE_NAME + "\n"
            "想让开机时没登录也跑：sudo loginctl enable-linger $USER")}
    except Exception as e:
        return {"ok": False, "output": f"设置自启失败：{e}"}


# ---------------------------------------------------------------------------
# 给模型看的一行
# ---------------------------------------------------------------------------
def env_line(extra: list[str] | None = None) -> str:
    """这台机器是什么、能怎么用 —— 直接进系统提示。

    不写清楚的话，模型会在 Windows 上敲 `ls -la`、在开发板上敲 `winget`，
    然后花掉十几次工具调用才发现用错语法。
    """
    bits = [f"{platform.system()} {platform.release()}"]
    tag = os_tag()
    if tag == "android":
        bits.append("Android" + ("(Termux)" if is_termux() else ""))
    model = board_model()
    if model:
        bits.append(model)
    bits.append(arch())

    shell_name = shell()
    if shell_name == "cmd":
        bits.append("shell=cmd，路径用反斜杠，列目录用 dir，找不到命令用 where")
    elif shell_name == "sh":
        bits.append("shell=sh，路径用正斜杠，不要用 bash 专有语法")
    else:
        bits.append("shell=bash，路径用正斜杠")

    name, _ = pkg_manager()
    if name != "none":
        bits.append(f"包管理器={name}")
    if tag == "android" and not is_termux():
        bits.append("权限受限：普通应用不能随便写系统目录")
    if not has_display():
        bits.append("无图形界面：打不开浏览器窗口，只能起服务让人从别的设备访问")
    if extra:
        bits += [x for x in extra if x]
    return " · ".join(bits)


def capabilities() -> dict:
    """这台机器现在具备哪些能力 —— 启动时打一次，也进 /api/health。"""
    return {
        "os": os_tag(),
        "platform": f"{platform.system()} {platform.release()}",
        "arch": arch(),
        "board": board_model(),
        "shell": shell(),
        "pkg": pkg_manager()[0],
        "python": python_exe(),
        "display": has_display(),
        "termux": is_termux(),
        "node": shutil.which("node") or "",
        "ffmpeg": shutil.which("ffmpeg") or "",
        "git": shutil.which("git") or "",
        "lan_ip": lan_ip(),
    }
