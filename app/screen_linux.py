"""Linux 桌面操作后端（X11 优先，Wayland 尽力而为）。

为什么不复用 pyautogui：
    pyautogui 在 Linux 上要拖 Xlib + scrot + python3-tk 三套依赖，树莓派 / RK3588
    这类板子装起来动辄报「DISPLAY 找不到」、`Xlib.error.DisplayNameError`。
    而 xdotool / wmctrl 是发行版仓库里的单个小包（各 ~100KB），apt 一条命令就有，
    连 XWayland 窗口也能操作。所以这里走命令行，PIL 只用来解码/缩放/编码。

为什么截图有五个候选：
    板子上装的桌面环境千奇百怪：Pillow 的 ImageGrab 在 Linux 上依赖 XCB 支持
    （有的发行版编译时没带），scrot 是 X11 事实标准，ImageMagick 的 import 几乎
    必装，grim 是 Wayland 的，gnome-screenshot 在 GNOME 上兜底。
    一个不行就换下一个，比「装不上就报错」实在。

中文输入为什么走剪贴板：
    xdotool type 发的是 keysym，遇到没有键位映射的汉字会静默丢掉或打出乱码
    （实测『中文』变『涓枃』）。ASCII 它能打得很干净，所以只在非 ASCII 时才
    动剪贴板，且用完把用户原来的剪贴板内容还回去。

没图形界面时（机器人只接了串口 / SSH）：
    available() 返回 False，上层会告诉模型「用 run_shell」，而不是抛一堆异常。
"""
from __future__ import annotations

import io
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

IS_MAC = sys.platform == "darwin"


# ---------------------------------------------------------------------------
# 会话探测
# ---------------------------------------------------------------------------
def session() -> str:
    """当前图形会话类型：x11 / wayland / none。"""
    if os.environ.get("DISPLAY"):
        return "x11"        # Wayland 上也常有 XWayland 的 DISPLAY，xdotool 能用
    if os.environ.get("WAYLAND_DISPLAY"):
        return "wayland"
    return "none"


def _has(tool: str) -> bool:
    return shutil.which(tool) is not None


def _xdo() -> bool:
    return _has("xdotool")


def available() -> bool:
    """这台机器能不能做桌面操作。"""
    if session() == "none":
        return False
    if IS_MAC:
        try:
            import pyautogui  # noqa: F401
            return True
        except Exception:
            return False
    return _xdo() or _has("wtype") or _has("ydotool")


def missing() -> str:
    """缺什么、怎么装 —— 直接抄给用户看。"""
    if session() == "none":
        return ("这台机器没有图形界面（DISPLAY / WAYLAND_DISPLAY 都没设），桌面操作不可用。"
                "只能接显示器进桌面，或者用 run_shell 做文件/命令类任务。")
    lack = [t for t in ("xdotool", "wmctrl", "scrot") if not _has(t)]
    if not lack:
        return ""
    return ("缺这些工具：%s\n"
            "  Debian/Ubuntu/麒麟/统信： sudo apt install -y xdotool wmctrl scrot\n"
            "  Fedora/CentOS：          sudo dnf install -y xdotool wmctrl scrot\n"
            "  Arch：                  sudo pacman -S xdotool wmctrl scrot\n"
            "  银河麒麟/统信若源里没有 scrot，装 imagemagick 也行（用 import 截图）"
            % " ".join(lack))


def backend() -> str:
    """一句话说明现在靠什么在工作，方便排查。"""
    if IS_MAC:
        return "macOS · pyautogui"
    s = session()
    if s == "none":
        return "无图形界面（headless）"
    parts = []
    if _xdo():
        parts.append("xdotool")
    if _has("wmctrl"):
        parts.append("wmctrl")
    for t in ("scrot", "import", "grim", "gnome-screenshot"):
        if _has(t):
            parts.append(t)
            break
    return f"{s} · " + (" + ".join(parts) or "只有 python 回退")


# ---------------------------------------------------------------------------
# 命令执行
# ---------------------------------------------------------------------------
class ScreenError(RuntimeError):
    pass


def _run(args: list[str], timeout: float = 15, stdin: bytes | None = None) -> subprocess.CompletedProcess:
    """跑一条命令，永不抛异常（返回 returncode），错误信息留着自己拼。"""
    try:
        return subprocess.run(args, input=stdin, capture_output=True, timeout=timeout)
    except FileNotFoundError:
        return subprocess.CompletedProcess(args, 127, b"", f"没有这个命令：{args[0]}".encode())
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(args, 124, b"", b"timeout")


def _run_ok(args: list[str], timeout: float = 15, stdin: bytes | None = None) -> bytes:
    p = _run(args, timeout, stdin)
    if p.returncode != 0:
        err = (p.stderr or b"").decode("utf-8", "replace").strip()
        raise ScreenError(f"{args[0]} 失败（{p.returncode}）：{err[:200]}")
    return p.stdout or b""


# ---------------------------------------------------------------------------
# 屏幕
# ---------------------------------------------------------------------------
def _pil():
    from PIL import ImageGrab, Image  # noqa: F401
    return ImageGrab, Image


def grab_image():
    """抓一张全屏 PIL 图。五种方式挨个试，全都失败才抛错。"""
    ImageGrab, _Image = _pil()
    errs: list[str] = []

    if IS_MAC:
        try:
            return ImageGrab.grab()
        except Exception as e:
            errs.append(f"ImageGrab: {e}")

    # 1) Pillow 自己抓（Linux 需要编译时带 xcb）
    if session() != "none":
        try:
            return ImageGrab.grab()
        except Exception as e:
            errs.append(f"ImageGrab: {type(e).__name__}")

    # 2) scrot（X11，最轻）
    if _has("scrot"):
        try:
            data = _run_ok(["scrot", "-o", "-z", "-"], timeout=20)
            if data[:4] == b"\x89PNG":
                return _Image.open(io.BytesIO(data))
            errs.append("scrot: 输出不是 PNG")
        except Exception as e:
            errs.append(f"scrot: {e}")

    # 3) ImageMagick import（X11，几乎必装）
    if _has("import"):
        try:
            data = _run_ok(["import", "-window", "root", "png:-"], timeout=25)
            if data[:4] == b"\x89PNG":
                return _Image.open(io.BytesIO(data))
            errs.append("import: 输出不是 PNG")
        except Exception as e:
            errs.append(f"import: {e}")

    # 4) grim（Wayland）
    if _has("grim"):
        try:
            data = _run_ok(["grim", "-t", "png", "-"], timeout=20)
            if data[:4] == b"\x89PNG":
                return _Image.open(io.BytesIO(data))
            errs.append("grim: 输出不是 PNG")
        except Exception as e:
            errs.append(f"grim: {e}")

    # 5) gnome-screenshot 落到临时文件
    if _has("gnome-screenshot"):
        tmp = f"/tmp/_aiselfagent_shot_{os.getpid()}.png"
        try:
            _run_ok(["gnome-screenshot", "-f", tmp], timeout=25)
            if Path(tmp).exists() and Path(tmp).stat().st_size > 0:
                img = _Image.open(tmp)
                img.load()
                Path(tmp).unlink(missing_ok=True)
                return img
        except Exception as e:
            errs.append(f"gnome-screenshot: {e}")

    raise ScreenError("截不到屏幕：" + ("；".join(errs) or "没有任何可用的截图工具") + "\n" + missing())


def encode_png(img, max_width: int = 0) -> bytes:
    _ImageGrab, Image = _pil()
    if img.mode != "RGB":
        img = img.convert("RGB")
    if max_width and img.width > max_width:
        img = img.resize((max_width, round(img.height * max_width / img.width)), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def encode_jpeg(img, max_width: int = 1600, quality: int = 78) -> bytes:
    _ImageGrab, Image = _pil()
    if img.mode != "RGB":
        img = img.convert("RGB")
    if max_width and img.width > max_width:
        img = img.resize((max_width, round(img.height * max_width / img.width)), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=quality)
    return buf.getvalue()


_SIZE_CACHE: dict[str, tuple[float, tuple[int, int]]] = {}
_SIZE_TTL = 8.0


def size(force: bool = False) -> tuple[int, int]:
    """屏幕尺寸。带缓存 —— 没有 xdotool 的机器上取尺寸要现抓一张图（几百毫秒），
    而每次点击前 _clamp 都会问一次尺寸，不缓存的话点十下多花三秒。"""
    now = time.time()
    hit = _SIZE_CACHE.get("s")
    if hit and not force and now - hit[0] < _SIZE_TTL:
        return hit[1]
    got = (0, 0)
    if _xdo():
        try:
            out = _run_ok(["xdotool", "getdisplaygeometry"], timeout=5).decode().split()
            if len(out) == 2 and out[0].isdigit():
                got = (int(out[0]), int(out[1]))
        except Exception:
            pass
    if got == (0, 0):
        if _has("xrandr"):
            try:
                txt = _run_ok(["xrandr", "--current"], timeout=5).decode()
                m = re.search(r"current\s+(\d+)\s*x\s*(\d+)", txt)
                if m:
                    got = (int(m.group(1)), int(m.group(2)))
            except Exception:
                pass
    if got == (0, 0):
        try:
            got = grab_image().size
        except Exception:
            got = (0, 0)
    if got != (0, 0):
        _SIZE_CACHE["s"] = (now, got)
    return got


# ---------------------------------------------------------------------------
# 鼠标
# ---------------------------------------------------------------------------
_BTN = {"left": "1", "middle": "2", "right": "3"}


def move(x: int, y: int, seconds: float = 0.0) -> str:
    if _xdo():
        if seconds and seconds > 0:
            # 有些程序只认移动事件，瞬移过去它收不到 hover
            steps = max(4, int(seconds * 30))
            for step in range(1, steps + 1):
                _run(["xdotool", "mousemove", "--sync",
                      str(int(x)), str(int(y))], timeout=3)
                time.sleep(seconds / steps)
            return f"鼠标移到 ({x}, {y})"
        _run_ok(["xdotool", "mousemove", "--sync", str(int(x)), str(int(y))], timeout=8)
        return f"鼠标移到 ({x}, {y})"
    _pyauto().moveTo(int(x), int(y), duration=seconds or 0.1)
    return f"鼠标移到 ({x}, {y})"


def _pos() -> tuple[int, int]:
    if _xdo():
        out = _run_ok(["xdotool", "getmouselocation"], timeout=5).decode()
        mx = re.search(r"x:(\d+)", out)
        my = re.search(r"y:(\d+)", out)
        if mx and my:
            return int(mx.group(1)), int(my.group(1))
        return 0, 0
    p = _pyauto().position()
    return int(p.x), int(p.y)


def click(x: int = -1, y: int = -1, button: str = "left", clicks: int = 1,
          seconds: float = 0.0) -> str:
    button = (button or "left").lower()
    if button not in _BTN:
        button = "left"
    n = max(1, int(clicks))
    if x >= 0 and y >= 0:
        move(x, y, seconds)
    if _xdo():
        args = ["xdotool", "click", "--repeat", str(n), "--delay", "60", _BTN[button]]
        if x >= 0 and y >= 0:
            args = ["xdotool", "mousemove", "--sync", str(int(x)), str(int(y)),
                    "click", "--repeat", str(n), "--delay", "60", _BTN[button]]
        _run_ok(args, timeout=10)
    else:
        _pyauto().click(x if x >= 0 else None, y if y >= 0 else None,
                        clicks=n, button=button)
    px, py = _pos()
    from .screen import _btn
    return (f"在 ({px}, {py}) {'双击' if n > 1 else ''}点击{_btn(button)}"
            f"{' 共 ' + str(n) + ' 次' if n > 1 else ''}")


def drag(x1: int, y1: int, x2: int, y2: int, seconds: float = 0.5,
         button: str = "left") -> str:
    if _xdo():
        btn = _BTN.get(button, "1")
        _run_ok(["xdotool", "mousemove", "--sync", str(int(x1)), str(int(y1))], timeout=6)
        time.sleep(0.08)
        _run_ok(["xdotool", "mousedown", btn], timeout=5)
        time.sleep(0.08)
        # 分步移动：一次跳到位的话很多程序认不出是拖拽，只当成移动
        steps = max(8, int(seconds * 30))
        for i in range(1, steps + 1):
            _run(["xdotool", "mousemove", "--sync",
                  str(int(x1 + (x2 - x1) * i / steps)),
                  str(int(y1 + (y2 - y1) * i / steps))], timeout=3)
            time.sleep(max(0.01, seconds / steps))
        _run_ok(["xdotool", "mouseup", btn], timeout=5)
    else:
        p = _pyauto()
        p.moveTo(x1, y1)
        p.dragTo(x2, y2, duration=seconds, button=button)
    return f"从 ({x1}, {y1}) 拖到 ({x2}, {y2})"


def scroll(amount: int = -300, x: int = -1, y: int = -1) -> str:
    amount = int(amount)
    if x >= 0 and y >= 0:
        move(x, y)
    if _xdo():
        # X11 的滚轮是按键 4（上）/ 5（下），一格约 120 单位，和 Windows 对齐
        btn = "4" if amount > 0 else "5"
        n = max(1, abs(amount) // 120)
        _run_ok(["xdotool", "click", "--repeat", str(n), "--delay", "20", btn], timeout=15)
    else:
        _pyauto().scroll(amount // 120 or (1 if amount > 0 else -1))
    return f"滚动 {amount}"


def _pyauto():
    try:
        import pyautogui
    except Exception:
        raise ScreenError("没有 xdotool，也没装 pyautogui，无法模拟鼠标键盘。\n" + missing())
    return pyautogui


# ---------------------------------------------------------------------------
# 键盘
# ---------------------------------------------------------------------------
# xdotool 的键名（X11 keysym），和 Windows 的 VK 不是一套
_KEYMAP = {
    "ctrl": "ctrl", "control": "ctrl", "shift": "shift", "alt": "alt",
    "win": "super", "cmd": "super", "command": "super", "meta": "super", "super": "super",
    "enter": "Return", "return": "Return", "tab": "Tab", "esc": "Escape",
    "escape": "Escape", "space": "space", "backspace": "BackSpace",
    "delete": "Delete", "del": "Delete", "insert": "Insert",
    "home": "Home", "end": "End", "pageup": "Prior", "pagedown": "Next",
    "up": "Up", "down": "Down", "left": "Left", "right": "Right",
    "capslock": "Caps_Lock", "printscreen": "Print", "menu": "Menu",
    "plus": "plus", "minus": "minus",
}
for _i in range(1, 25):
    _KEYMAP[f"f{_i}"] = f"F{_i}"


def _combo_to_xdo(combo: str) -> str:
    keys = [k.strip().lower() for k in str(combo).replace("+", " + ").split("+") if k.strip()]
    if not keys:
        raise ScreenError("按键是空的")
    out = []
    for k in keys:
        if k in _KEYMAP:
            out.append(_KEYMAP[k])
        elif len(k) == 1:
            out.append(k)
        elif k in ("super_l", "super_r"):
            out.append(k)
        else:
            raise ScreenError(f"不认识的按键：{k}（X11 写法见 xdotool key 的说明，"
                              "组合键用 ctrl+s 这种形式）")
    return "+".join(out)


def key(combo: str) -> str:
    if _xdo():
        _run_ok(["xdotool", "key", "--clearmodifiers", _combo_to_xdo(combo)], timeout=10)
    elif _has("wtype"):
        # wtype 的写法是「修饰键 -M，普通键 -k」，最后一个键才算 -k
        parts = [k.strip().lower() for k in str(combo).replace("+", " + ").split("+") if k.strip()]
        mods = [_KEYMAP.get(p, p) for p in parts[:-1]]
        last = parts[-1] if parts else ""
        args = ["wtype"]
        for m in mods:
            args += ["-M", m]
        args += ["-k", _KEYMAP.get(last, last)]
        _run_ok(args, timeout=10)
    else:
        _pyauto().hotkey(*[k.strip() for k in str(combo).split("+")])
    return f"按下 {combo}"


# --- 剪贴板：中文输入的唯一可靠路径 ---------------------------------------
def _clip_get() -> bytes:
    for cmd in (["wl-paste", "--no-newline"], ["xclip", "-selection", "clipboard", "-o"],
                ["xsel", "--clipboard", "--output"]):
        if _has(cmd[0]):
            p = _run(cmd, timeout=5)
            if p.returncode == 0:
                return p.stdout or b""
    return b""


def _clip_set(data: bytes) -> bool:
    for cmd in (["wl-copy"], ["xclip", "-selection", "clipboard", "-i"],
                ["xsel", "--clipboard", "--input"]):
        if _has(cmd[0]):
            p = _run(cmd, timeout=8, stdin=data)
            if p.returncode == 0:
                time.sleep(0.12)
                return True
    return False


def type_text(text: str, interval: float = 0.0) -> str:
    text = str(text or "")
    if not text:
        return "（没有要输入的文字）"
    ascii_only = all(ord(c) < 128 for c in text)

    if _xdo():
        if ascii_only:
            delay = int((interval or 0.012) * 1000)
            _run_ok(["xdotool", "type", "--clearmodifiers", "--delay", str(max(1, delay)), text],
                    timeout=max(20, len(text) // 20))
        else:
            # 汉字没有键位映射，xdotool type 会打错；走剪贴板再粘贴
            old = _clip_get()
            if not _clip_set(text.encode("utf-8")):
                raise ScreenError("要输入中文，但机器上没有 xclip / xsel / wl-copy，装一个即可：\n"
                                  "  sudo apt install -y xclip")
            time.sleep(0.15)
            _run_ok(["xdotool", "key", "--clearmodifiers", "ctrl+v"], timeout=8)
            time.sleep(0.25)
            if old:
                _clip_set(old)      # 把用户原来的剪贴板还回去
    elif _has("wtype"):
        _run_ok(["wtype", "--", text], timeout=max(20, len(text) // 10))
    else:
        _pyauto().write(text, interval=interval or 0.02)
    head = text if len(text) <= 40 else text[:40] + "…"
    return f"输入了 {len(text)} 个字符：{head}"


# ---------------------------------------------------------------------------
# 窗口
# ---------------------------------------------------------------------------
def _exe_of(pid: int) -> str:
    if pid <= 0:
        return ""
    try:
        return Path(f"/proc/{pid}/comm").read_text(encoding="utf-8", errors="replace").strip()
    except Exception:
        return ""


_WMCTRL_LINE = re.compile(
    r"^(0x[0-9a-fA-F]+)\s+(-?\d+)\s+(\d+)\s+(-?\d+)\s+(-?\d+)\s+(\d+)\s+(\d+)\s+\S+\s*(.*)$")


def list_windows(limit: int = 40) -> list[dict]:
    out: list[dict] = []
    if _has("wmctrl"):
        p = _run(["wmctrl", "-lpG"], timeout=8)
        if p.returncode == 0:
            for line in (p.stdout or b"").decode("utf-8", "replace").splitlines():
                m = _WMCTRL_LINE.match(line.strip())
                if not m:
                    continue
                wid, _desk, pid, _x, _y, _w, _h, title = m.groups()
                title = title.strip()
                if not title:
                    continue
                out.append({"hwnd": wid, "title": title, "pid": int(pid),
                            "exe": _exe_of(int(pid)),
                            "x": int(_x), "y": int(_y),
                            "w": int(_w), "h": int(_h)})
    if not out and _xdo():
        # 没装 wmctrl 时的退路：逐个窗口问标题和 PID，慢一点但能用
        p = _run(["xdotool", "search", "--onlyvisible", "--name", ""], timeout=10)
        for line in (p.stdout or b"").decode().splitlines()[:max(limit * 3, 40)]:
            wid = line.strip()
            if not wid:
                continue
            name = _run(["xdotool", "getwindowname", wid], timeout=3).stdout or b""
            title = name.decode("utf-8", "replace").strip()
            if not title:
                continue
            pid_raw = _run(["xdotool", "getwindowpid", wid], timeout=3).stdout or b""
            pid = int(pid_raw.strip() or 0) if pid_raw.strip().isdigit() else 0
            out.append({"hwnd": wid, "title": title, "pid": pid, "exe": _exe_of(pid)})
    return out[:limit]


def activate(title_part: str) -> str:
    part = str(title_part or "").strip().lower()
    if not part:
        return "需要给出窗口标题的一部分"
    wins = list_windows(80)

    def _hit(w: dict) -> bool:
        return (part in w["title"].lower()
                or (w.get("exe") and part in str(w["exe"]).lower()))

    hit = next((w for w in wins if _hit(w)), None)
    if hit is None:
        near = "；".join(f"{w['title'][:24]}[{w['exe']}]" for w in wins[:8]) or "（没有可见窗口）"
        return f"没找到标题含「{title_part}」的窗口。现在的窗口有：{near}"
    if _has("wmctrl") and str(hit["hwnd"]).startswith("0x"):
        _run(["wmctrl", "-i", "-a", str(hit["hwnd"])], timeout=8)
    elif _xdo():
        _run(["xdotool", "windowactivate", "--sync", str(hit["hwnd"])], timeout=8)
    elif IS_MAC:
        _pyauto()
    time.sleep(0.25)
    return f"已切到「{hit['title'][:40]}」"


def foreground_title() -> str:
    if _xdo():
        p = _run(["xdotool", "getactivewindow", "getwindowname"], timeout=5)
        if p.returncode == 0:
            return (p.stdout or b"").decode("utf-8", "replace").strip()
    if _has("wmctrl"):
        p = _run(["wmctrl", "-l"], timeout=6)
        # wmctrl 不直接给活动窗口，用 xprop 更准，但没有 xdotool 的机器上凑合用
        p2 = _run(["xprop", "-root", "_NET_ACTIVE_WINDOW"], timeout=6)
        m = re.search(rb"(0x[0-9a-fA-F]+)", p2.stdout or b"")
        if m and p.returncode == 0:
            wid = m.group(1).decode()
            for line in (p.stdout or b"").decode("utf-8", "replace").splitlines():
                if line.startswith(wid):
                    return line.split(None, 3)[-1].strip()
    return ""


# ---------------------------------------------------------------------------
# 打开程序
# ---------------------------------------------------------------------------
# Linux 没有「记事本」这个统一名字，桌面环境各有各的。按常见程度排，
# 找到哪个用哪个；都没有就让 xdg-open 交给桌面环境自己决定。
APP_CANDIDATES = {
    "记事本": ["gnome-text-editor", "gedit", "kate", "mousepad", "leafpad", "xed", "pluma"],
    "notepad": ["gnome-text-editor", "gedit", "kate", "mousepad", "leafpad", "xed", "pluma"],
    "文本编辑器": ["gnome-text-editor", "gedit", "kate", "mousepad", "leafpad"],
    "计算器": ["gnome-calculator", "kcalc", "galculator", "xcalc"],
    "终端": ["x-terminal-emulator", "gnome-terminal", "konsole", "xfce4-terminal",
             "lxterminal", "xterm"],
    "terminal": ["x-terminal-emulator", "gnome-terminal", "konsole", "xfce4-terminal",
                 "lxterminal", "xterm"],
    "文件管理器": ["nautilus", "dolphin", "thunar", "pcmanfm", "nemo", "caja"],
    "浏览器": ["google-chrome", "chromium", "chromium-browser", "firefox"],
    "browser": ["google-chrome", "chromium", "chromium-browser", "firefox"],
    "截图": ["gnome-screenshot", "spectacle", "xfce4-screenshooter"],
    "设置": ["gnome-control-center", "systemsettings", "xfce4-settings-manager"],
}


def open_app(name: str) -> str:
    raw = str(name or "").strip()
    if not raw:
        return "需要给出程序名或文件路径"

    # 1) 已经是路径 / URL / 文件名（含斜杠或点）→ 交给 xdg-open
    looks_like_path = ("/" in raw or raw.startswith("~")
                       or Path(raw).expanduser().exists()
                       or raw.startswith("http://") or raw.startswith("https://"))
    if looks_like_path:
        target = str(Path(raw).expanduser()) if not raw.startswith("http") else raw
        try:
            subprocess.Popen(["xdg-open", target], stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)
            time.sleep(1.5)
            return f"已用默认程序打开「{raw}」，当前前台窗口：{foreground_title()}"
        except Exception as e:
            return f"打不开「{raw}」：{e}"

    # 2) 直接能执行
    exe = shutil.which(raw)
    if exe:
        try:
            subprocess.Popen([exe], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True)
            time.sleep(1.5)
            return f"已启动「{raw}」，当前前台窗口：{foreground_title()}"
        except Exception as e:
            return f"启动「{raw}」失败：{e}"

    # 3) 别名表里挨个找
    key = raw.lower()
    for cand in APP_CANDIDATES.get(raw, APP_CANDIDATES.get(key, [])):
        exe = shutil.which(cand)
        if exe:
            try:
                subprocess.Popen([exe], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 start_new_session=True)
                time.sleep(1.5)
                return f"已启动「{raw}」（实际是 {cand}），当前前台窗口：{foreground_title()}"
            except Exception:
                continue

    # 4) 最后让 xdg-open 试试（有些程序注册了 desktop entry 而不是命令）
    if _has("xdg-open"):
        p = _run(["xdg-open", raw], timeout=6)
        if p.returncode == 0:
            time.sleep(1.2)
            return f"已交给 xdg-open 打开「{raw}」"

    have = "、".join(sorted({Path(shutil.which(c)).name for c in
                            ("gnome-text-editor", "gedit", "kate", "nautilus",
                             "gnome-terminal", "xterm") if shutil.which(c)})) or "（没认出常见桌面程序）"
    return (f"打不开「{raw}」。这台机器上认得的程序有：{have}。"
            "也可以直接给命令或文件路径，比如 open_app('/home/pi/a.txt') 或 open_app('chromium')")


def describe() -> str:
    w, h = size()
    wins = list_windows(8)
    titles = "；".join(f"{x['title'][:26]}" for x in wins) or "（没有可见窗口）"
    note = missing()
    return (f"平台 Linux（{platform_name()}），会话 {session()}，后端 {backend()}，"
            f"屏幕 {w}×{h}，前台窗口「{foreground_title()[:40]}」。\n"
            f"可见窗口：{titles}" + (f"\n{note}" if note else ""))


def platform_name() -> str:
    try:
        for p in ("/proc/device-tree/model", "/sys/firmware/devicetree/base/model"):
            raw = Path(p).read_bytes().split(b"\x00")[0].decode("utf-8", "replace").strip()
            if raw:
                return raw
    except Exception:
        pass
    try:
        rel = Path("/etc/os-release").read_text(encoding="utf-8", errors="replace")
        m = re.search(r'PRETTY_NAME="?([^"\n]+)', rel)
        if m:
            return m.group(1)
    except Exception:
        pass
    import platform
    return f"{platform.system()} {platform.machine()}"
