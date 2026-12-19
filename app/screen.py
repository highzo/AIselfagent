"""桌面操作：截屏、鼠标、键盘、窗口。

为什么要这个模块：
    现在的工具只能改文件、跑命令、开浏览器（CDP）。可用户说的「打开软件、点一下这个按钮」
    是纯桌面动作 —— 微信、剪映、资源管理器、系统设置，都没有 CDP 可用。
    Agent S3 靠 pyautogui + 视觉定位做这件事；我们不想多装一堆依赖
    （pyautogui / pyscreeze / pygetwindow 在 Windows 上还常被 Pillow 版本卡住），
    所以这里直接用 ctypes 调 user32 —— 零依赖，只靠 Pillow 截图。

关键坑（实测）：
    1. DPI 缩放。Windows 上进程若没声明 DPI 感知，截出来的图是缩放后的逻辑尺寸，
       而 SetCursorPos 用的是物理坐标，两个坐标系差 1.25/1.5 倍 ——
       表现为「每次都点偏一点点」。所以 import 时就声明 PER_MONITOR_DPI_AWARE。
    2. 中文输入。SendInput 的 KEYEVENTF_UNICODE 能直接打中文，不用剪贴板；
       剪贴板方案会污染用户剪贴板（用户正在复制别的东西时很讨厌）。
    3. 焦点。点击前必须把目标窗口提到前台，否则点的是遮挡它的那个窗口。
"""
from __future__ import annotations

import io
import os
import platform
import sys
import time

IS_WIN = sys.platform.startswith("win")
IS_MAC = sys.platform == "darwin"

# 这两个 import 必须放在 IS_WIN 里面。
# ctypes.wintypes 在 Linux 上 import 就抛 ValueError: _type_ 'v' not supported，
# 而 agent.py 会 import 本模块 —— 一旦无条件导入，整个服务在板子上起不来。
if IS_WIN:
    import ctypes
    import ctypes.wintypes as _wt
else:
    _wt = None  # type: ignore[assignment]

if not IS_WIN:
    # 非 Windows 的鼠标键盘走 screen_linux（xdotool / wmctrl / 截图工具），
    # 不再依赖 pyautogui —— 板子上装那套依赖经常卡在 Xlib 编译上。
    from . import screen_linux as _lx
else:
    _lx = None  # type: ignore[assignment]

# ---------------------------------------------------------------------------
# DPI：必须在任何截图 / 坐标计算之前声明，否则坐标和截图不是一个尺度
# ---------------------------------------------------------------------------
if IS_WIN:
    import ctypes
    # 2 = PROCESS_PER_MONITOR_DPI_AWARE（Win8.1+）；失败再退回系统级
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def why_unavailable() -> str:
    """做不了桌面操作时，告诉模型/用户到底缺什么。"""
    if IS_WIN:
        return ""
    try:
        return _lx.missing()
    except Exception:
        return ""


def available() -> bool:
    """这台机器能不能做桌面操作。

    Windows 走 user32，肯定可以；Linux / macOS 要看有没有图形会话和输入工具，
    机器人只接了串口的话这里是 False，上层会引导模型改用 run_shell。
    """
    if IS_WIN:
        return True
    return _lx.available()


def _pil():
    from PIL import ImageGrab, Image  # noqa: F401
    return ImageGrab, Image


# ---------------------------------------------------------------------------
# 屏幕
# ---------------------------------------------------------------------------
def size() -> tuple[int, int]:
    if IS_WIN:
        import ctypes
        u = ctypes.windll.user32
        return int(u.GetSystemMetrics(0)), int(u.GetSystemMetrics(1))
    return _lx.size()


def _grab():
    """抓一张全屏图。Windows 用 ImageGrab（含多显示器），其他平台交给后端挑工具。"""
    if IS_WIN:
        ImageGrab, Image = _pil()
        img = ImageGrab.grab(all_screens=True)
        return img.convert("RGB") if img.mode != "RGB" else img
    if IS_MAC:
        ImageGrab, _Image = _pil()
        img = ImageGrab.grab()
        return img.convert("RGB") if img.mode != "RGB" else img
    return _lx.grab_image()


def _render(fmt: str, max_width: int, quality: int = 78) -> bytes:
    """缩放 + 编码只写一次。以前 png/jpeg 两个函数各抄一遍，改一处忘另一处。"""
    img = _grab()
    _ImageGrab, Image = _pil()
    if img.mode != "RGB":
        img = img.convert("RGB")
    if max_width and img.width > max_width:
        h = round(img.height * max_width / img.width)
        img = img.resize((max_width, h), Image.LANCZOS)
    buf = io.BytesIO()
    if fmt == "png":
        img.save(buf, format="PNG")
    else:
        img.save(buf, format="JPEG", quality=quality)
    return buf.getvalue()


def screenshot_jpeg(max_width: int = 1600, quality: int = 78) -> bytes:
    """截全屏，返回 JPEG 字节。

    为什么是 JPEG 不是 PNG：截图里全是渐变和照片壁纸，1600 宽的 PNG 有 1MB，
    base64 之后 1.3MB，每一步都塞一张，几轮就把上下文和带宽吃光；
    JPEG 质量 78 只要 120KB 左右，文字仍然看得清。
    max_width 先缩到这个宽度再编码 —— 1920 原图对模型没有额外信息量。
    """
    return _render("jpeg", max_width, quality)


def screenshot_png(max_width: int = 1600) -> bytes:
    return _render("png", max_width)


def mime_of(data: bytes) -> str:
    return "image/jpeg" if data[:2] == b"\xff\xd8" else "image/png"


def screenshot_b64(max_width: int = 1600) -> str:
    import base64
    return base64.b64encode(screenshot_jpeg(max_width)).decode("ascii")


def save_screenshot(path: str, max_width: int = 0) -> str:
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    with open(path, "wb") as f:
        f.write(screenshot_png(max_width))
    return path


# ---------------------------------------------------------------------------
# 鼠标
# ---------------------------------------------------------------------------
def _clamp(x: int, y: int) -> tuple[int, int]:
    w, h = size()
    if w and h:
        # 越界点击会跑到别的显示器 / 什么都不点中，静默失败最难查
        x = max(0, min(int(x), w - 1))
        y = max(0, min(int(y), h - 1))
    return int(x), int(y)


if IS_WIN:
    MOUSEEVENTF = {"left": 0x0002, "right": 0x0008, "middle": 0x0020}
    MOUSEEVENTF_UP = {"left": 0x0004, "right": 0x0010, "middle": 0x0040}


def move(x: int, y: int, seconds: float = 0.0) -> str:
    if not IS_WIN:
        return _lx.move(x, y, seconds)
    x, y = _clamp(x, y)
    import ctypes
    u = ctypes.windll.user32
    if seconds <= 0:
        u.SetCursorPos(x, y)
    else:
        # 有些程序（游戏、远控）只认移动事件，瞬移过去它看不到
        steps = max(4, int(seconds * 30))
        cx, cy = _pos()
        for i in range(1, steps + 1):
            u.SetCursorPos(int(cx + (x - cx) * i / steps),
                           int(cy + (y - cy) * i / steps))
            time.sleep(seconds / steps)
    return f"鼠标移到 ({x}, {y})"


def _pos() -> tuple[int, int]:
    if not IS_WIN:
        return _lx._pos()
    pt = _wt.POINT()
    ctypes.windll.user32.GetCursorPos(ctypes.byref(pt))
    return int(pt.x), int(pt.y)


def click(x: int = -1, y: int = -1, button: str = "left", clicks: int = 1,
          seconds: float = 0.0) -> str:
    """点一下。x/y 给 -1 表示用当前鼠标位置（先 move 再 click 的组合）。"""
    if not IS_WIN:
        return _lx.click(x, y, button, clicks, seconds)
    button = (button or "left").lower()
    if button not in ("left", "right", "middle"):
        button = "left"
    if x >= 0 and y >= 0:
        move(x, y, seconds)
    x, y = _pos()
    import ctypes
    u = ctypes.windll.user32
    down, up = MOUSEEVENTF[button], MOUSEEVENTF_UP[button]
    for i in range(max(1, int(clicks))):
        u.mouse_event(down, 0, 0, 0, 0)
        time.sleep(0.02)
        u.mouse_event(up, 0, 0, 0, 0)
        if i + 1 < int(clicks):
            time.sleep(0.06)     # 太快的第二次会被当成单击
    return f"在 ({x}, {y}) {'双击' if int(clicks) > 1 else ''}点击{_btn(button)}{' 共 ' + str(clicks) + ' 次' if int(clicks) > 1 else ''}"


def _btn(b: str) -> str:
    return {"left": "左键", "right": "右键", "middle": "中键"}.get(b, "左键")


def drag(x1: int, y1: int, x2: int, y2: int, seconds: float = 0.5,
         button: str = "left") -> str:
    """按住从 (x1,y1) 拖到 (x2,y2)。分步移动，中间要有时间，否则很多程序收不到拖拽。"""
    if not IS_WIN:
        return _lx.drag(x1, y1, x2, y2, seconds, button)
    import ctypes
    u = ctypes.windll.user32
    move(x1, y1)
    time.sleep(0.05)
    u.mouse_event(MOUSEEVENTF.get(button, 0x0002), 0, 0, 0, 0)
    time.sleep(0.08)
    steps = max(8, int(seconds * 30))
    for i in range(1, steps + 1):
        u.SetCursorPos(int(x1 + (x2 - x1) * i / steps),
                       int(y1 + (y2 - y1) * i / steps))
        time.sleep(seconds / steps)
    u.mouse_event(MOUSEEVENTF_UP.get(button, 0x0004), 0, 0, 0, 0)
    return f"从 ({x1}, {y1}) 拖到 ({x2}, {y2})"


def scroll(amount: int = -300, x: int = -1, y: int = -1) -> str:
    """滚轮。负数向下，正数向上（和浏览器的 scrollBy 方向一致，别搞反）。"""
    amount = int(amount)
    if not IS_WIN:
        return _lx.scroll(amount, x, y)
    if x >= 0 and y >= 0:
        move(x, y)
    import ctypes
    u = ctypes.windll.user32
    step = 120
    left = abs(amount)
    data = step if amount > 0 else -step
    while left > 0:
        u.mouse_event(0x0800, 0, 0, data, 0)   # MOUSEEVENTF_WHEEL
        left -= step
        time.sleep(0.02)
    return f"滚动 {amount}"


# ---------------------------------------------------------------------------
# 键盘
# ---------------------------------------------------------------------------
VK = {
    "ctrl": 0x11, "control": 0x11, "shift": 0x10, "alt": 0x12,
    "win": 0x5B, "cmd": 0x5B, "command": 0x5B, "meta": 0x5B,
    "enter": 0x0D, "return": 0x0D, "tab": 0x09, "esc": 0x1B, "escape": 0x1B,
    "space": 0x20, "backspace": 0x08, "delete": 0x2E, "del": 0x2E,
    "insert": 0x2D, "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22,
    "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
    "capslock": 0x14, "printscreen": 0x2C, "menu": 0x5D, "apps": 0x5D,
}
for _i in range(1, 25):
    VK[f"f{_i}"] = 0x6F + _i
for _c in "0123456789":
    VK[_c] = 0x30 + int(_c)
for _c in "abcdefghijklmnopqrstuvwxyz":
    VK[_c] = ord(_c.upper())


def _parse_combo(combo: str) -> list[int]:
    keys = [k.strip().lower() for k in str(combo).replace("+", " + ").split("+") if k.strip()]
    if len(keys) == 1 and " " in keys[0]:
        pass
    out = []
    for k in keys:
        if k in VK:
            out.append(VK[k])
        elif len(k) == 1:
            out.append(ord(k.upper()))
        else:
            raise ValueError(f"不认识的按键：{k}")
    return out


def key(combo: str) -> str:
    """按组合键，例如 "ctrl+s"、"win"、"enter"、"alt+tab"。"""
    if not IS_WIN:
        return _lx.key(combo)
    keys = _parse_combo(combo)
    import ctypes
    u = ctypes.windll.user32
    for vk in keys:
        u.keybd_event(vk, 0, 0, 0)
        time.sleep(0.01)
    for vk in reversed(keys):
        u.keybd_event(vk, 0, 2, 0)      # KEYEVENTF_KEYUP
        time.sleep(0.01)
    return f"按下 {combo}"


if IS_WIN:
    KEYEVENTF_UNICODE = 0x0004
    KEYEVENTF_KEYUP = 0x0002
    INPUT_KEYBOARD = 1
    ULONG_PTR = ctypes.c_ulonglong if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_ulong

    class _KEYBDINPUT(ctypes.Structure):
        _fields_ = [("wVk", ctypes.c_ushort), ("wScan", ctypes.c_ushort),
                    ("dwFlags", ctypes.c_ulong), ("time", ctypes.c_ulong),
                    ("dwExtraInfo", ULONG_PTR)]

    class _MOUSEINPUT(ctypes.Structure):
        _fields_ = [("dx", ctypes.c_long), ("dy", ctypes.c_long),
                    ("mouseData", ctypes.c_ulong), ("dwFlags", ctypes.c_ulong),
                    ("time", ctypes.c_ulong), ("dwExtraInfo", ULONG_PTR)]

    class _HARDWAREINPUT(ctypes.Structure):
        _fields_ = [("uMsg", ctypes.c_ulong), ("wParamL", ctypes.c_ushort),
                    ("wParamH", ctypes.c_ushort)]

    class _INPUT(ctypes.Structure):
        class _U(ctypes.Union):
            # 三个成员都要列：INPUT 的 sizeof 由最大的 MOUSEINPUT 决定，
            # 只写 KEYBDINPUT 会让 cbSize 偏小，SendInput 直接返回 0（实测踩过）。
            _fields_ = [("ki", _KEYBDINPUT), ("mi", _MOUSEINPUT), ("hi", _HARDWAREINPUT)]
        _anonymous_ = ("u",)
        _fields_ = [("type", ctypes.c_ulong), ("u", _U)]


def type_text(text: str, interval: float = 0.0) -> str:
    """输入文本（中文也行）。

    SendInput 的 KEYEVENTF_UNICODE 走的是「字符」而不是「按键」，
    所以中文、emoji、任意符号都能打出来，且不碰用户剪贴板。
    """
    text = str(text or "")
    if not text:
        return "（没有要输入的文字）"
    if not IS_WIN:
        return _lx.type_text(text, interval)
    # 先展开成 UTF-16 码元，再按「码元 × (按下 + 抬起)」分配数组
    units: list[int] = []
    for ch in text:
        code = ord(ch)
        if code > 0xFFFF:                      # 超出 BMP：拆成代理对
            code -= 0x10000
            units += [0xD800 + (code >> 10), 0xDC00 + (code & 0x3FF)]
        else:
            units.append(code)
    arr = (_INPUT * (len(units) * 2))()
    for i, cp in enumerate(units):
        for j, flags in ((0, KEYEVENTF_UNICODE),
                         (1, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP)):
            it = arr[i * 2 + j]
            it.type = INPUT_KEYBOARD
            it.ki.wVk = 0
            it.ki.wScan = cp
            it.ki.dwFlags = flags
            it.ki.time = 0
            it.ki.dwExtraInfo = 0
    u = ctypes.windll.user32
    u.SendInput.argtypes = [ctypes.c_uint, ctypes.POINTER(_INPUT), ctypes.c_int]
    u.SendInput.restype = ctypes.c_uint
    sent = u.SendInput(len(units) * 2, arr, ctypes.sizeof(_INPUT))
    if sent != len(units) * 2:
        raise RuntimeError(f"SendInput 只送出 {sent}/{len(units) * 2} 个事件"
                           "（可能有更高权限的窗口在拦截输入）")
    head = text if len(text) <= 40 else text[:40] + "…"
    return f"输入了 {len(text)} 个字符：{head}"


# ---------------------------------------------------------------------------
# 窗口
# ---------------------------------------------------------------------------
def list_windows(limit: int = 40) -> list[dict]:
    """列出可见的顶层窗口（标题 + 进程名）。"""
    if not IS_WIN:
        return _lx.list_windows(limit)
    out: list[dict] = []
    if IS_WIN:
        from ctypes import wintypes
        u = ctypes.windll.user32
        # 必须写 argtypes：64 位下不声明，HWND 会被当成 32 位整数截断，
        # 回调一个窗口都收不到（实测返回空列表，且不报错）。
        u.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        u.IsWindowVisible.argtypes = [wintypes.HWND]
        u.GetWindowThreadProcessId.argtypes = [wintypes.HWND,
                                              ctypes.POINTER(wintypes.DWORD)]
        CB = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        u.EnumWindows.argtypes = [CB, wintypes.LPARAM]

        def _cb(hwnd, _lp):
            try:
                if not u.IsWindowVisible(hwnd):
                    return True
                buf = ctypes.create_unicode_buffer(512)
                u.GetWindowTextW(hwnd, buf, 512)
                title = buf.value.strip()
                if not title:
                    return True
                pid = wintypes.DWORD()
                u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                out.append({"hwnd": int(hwnd), "title": title, "pid": int(pid.value),
                            "exe": _exe_name(int(pid.value))})
            except Exception:
                pass
            return True

        u.EnumWindows(CB(_cb), 0)
    return out[:limit]


def _exe_name(pid: int) -> str:
    if not IS_WIN:
        return _lx._exe_of(pid)
    if pid <= 0:
        return ""
    try:
        import ctypes
        from ctypes import wintypes
        k = ctypes.windll.kernel32
        PROCESS_QUERY_LIMITED = 0x1000
        h = k.OpenProcess(PROCESS_QUERY_LIMITED, False, pid)
        if not h:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(1024)
            size = wintypes.DWORD(1024)
            if k.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                return os.path.basename(buf.value)
        finally:
            k.CloseHandle(h)
    except Exception:
        pass
    return ""


def activate(title_part: str) -> str:
    """把标题里含 title_part 的窗口提到前台。找不到就报错，不瞎点。"""
    part = str(title_part or "").strip().lower()
    if not part:
        return "需要给出窗口标题的一部分"
    if not IS_WIN:
        return _lx.activate(part)
    wins = list_windows(80)
    # 窗口标题常常是中文（「无标题 - 记事本」），而模型拿到的是程序名（notepad）。
    # 只比标题会全军覆没，所以 exe 名也一起比（去掉 .exe，避免 "notepad" 匹配不到 "notepad.exe"）。
    def _hit(w: dict) -> bool:
        return (part in w["title"].lower()
                or (w.get("exe") and part in str(w["exe"]).lower().replace(".exe", "")))

    hit = next((w for w in wins if _hit(w)), None)
    if hit is None:
        near = "；".join(f"{w['title'][:24]}[{w['exe']}]" for w in wins[:8])
        return f"没找到标题含「{title_part}」的窗口。现在的窗口有：{near}"
    import ctypes
    u = ctypes.windll.user32
    hwnd = hit["hwnd"]
    # 最小化的窗口先还原，否则 SetForegroundWindow 只是把任务栏按钮闪一下
    if u.IsIconic(hwnd):
        u.ShowWindow(hwnd, 9)      # SW_RESTORE
        time.sleep(0.35)
    try:
        u.SetForegroundWindow(hwnd)
    except Exception:
        pass
    time.sleep(0.2)
    return f"已切到「{hit['title'][:40]}」"


def foreground_title() -> str:
    if not IS_WIN:
        return _lx.foreground_title()
    import ctypes
    u = ctypes.windll.user32
    h = u.GetForegroundWindow()
    n = u.GetWindowTextLengthW(h)
    buf = ctypes.create_unicode_buffer(n + 1)
    u.GetWindowTextW(h, buf, n + 1)
    return buf.value


APP_ALIAS = {
    "记事本": "notepad", "notepad": "notepad", "文本编辑器": "notepad",
    "计算器": "calc", "计算": "calc",
    "画图": "mspaint", "画笔": "mspaint", "paint": "mspaint",
    "命令提示符": "cmd", "终端": "cmd", "cmd": "cmd", "powershell": "powershell",
    "资源管理器": "explorer", "文件资源管理器": "explorer", "我的电脑": "explorer",
    "任务管理器": "taskmgr", "控制面板": "control",
    "设置": "ms-settings:", "系统设置": "ms-settings:",
    "截图工具": "ms-screenclip:", "注册表": "regedit",
    "浏览器": "msedge", "edge": "msedge",
}


def open_app(name: str) -> str:
    """打开程序或文件（走系统 shell，比模拟按键可靠）。"""
    raw = str(name or "").strip()
    if not raw:
        return "需要给出程序名或文件路径"
    if not IS_WIN:
        # Linux 的程序名和 Windows 完全两套（没有 notepad/calc），
        # 由 screen_linux 按桌面环境猜（gedit/nautilus/gnome-terminal…）
        return _lx.open_app(raw)
    target = APP_ALIAS.get(raw.lower(), APP_ALIAS.get(raw, raw))
    tried = [target]
    last_err = None
    for cand in (target, raw if target != raw else None):
        if not cand:
            continue
        try:
            os.startfile(cand)       # type: ignore[attr-defined]
            time.sleep(1.2)
            return f"已打开「{raw}」，当前前台窗口：{foreground_title()}"
        except Exception as e:
            last_err = e
            if cand != raw:
                tried.append(raw)
    return (f"打不开「{raw}」（{last_err}）。试过：{', '.join(str(t) for t in tried)}。"
            "Windows 上中文名经常不是程序名，试试英文名（notepad / calc / mspaint / explorer），"
            "或者给完整路径（如 C:\\Windows\\System32\\notepad.exe）")


def describe() -> str:
    if not IS_WIN:
        return _lx.describe()
    w, h = size()
    wins = list_windows(8)
    titles = "；".join(f"{x['title'][:26]}" for x in wins) or "（没有可见窗口）"
    return (f"平台 {platform.system()}，屏幕 {w}×{h}，前台窗口「{foreground_title()[:40]}」。\n"
            f"可见窗口：{titles}")


if __name__ == "__main__":           # 手动试一下：python -m app.screen
    print(describe())
    p = save_screenshot(os.path.join("workspace", "_shot.png"))
    print("截图：", p, os.path.getsize(p), "bytes")
