# -*- coding: utf-8 -*-
"""
privacy_shield.py —— 本地屏幕防窥工具（Windows，纯标准库，零第三方依赖）

用法：
  python privacy_shield.py            # daemon：空闲 N 分钟自动进防窥，常驻后台
  python privacy_shield.py --lock     # 立刻进防窥
  python privacy_shield.py --off      # 物理关闭显示器（一次）
  python privacy_shield.py --config   # 查看当前配置

原理（当前版本 v6）：
  视觉层 —— 一个全屏置顶、无边框、不进任务栏的纯灰窗体盖在桌面上，挡住
          真实桌面内容。全灰、无文字、无任何 UI。锁定期间吞掉 Alt+Tab/Win/Alt+F4
          并每秒压顶，杜绝切换看内容；鼠标箭头用空光标隐藏到不可见。
  永久解锁 —— 不设口令：按约定的全局热键（默认 Ctrl+Alt+S）一下即解除灰屏，
          不限时。热键保密性即"钥匙"。真正的解锁只能发生在你这一端。
  临时解锁 —— 锁定态长按空格满 temp_hold_seconds(默认2s)即临时解锁，
          30 分钟(temp_relock_minutes)后自动重锁；不会把永久热键透露给借用者。
          【一次性】临时跳过只能成功解锁一次：解锁即写 temp_consumed.flag 标记，
          此后长按空格不再生效（防借用者反复白嫖）。重新启用只能由本机/远程
          执行 --reset-temp 清除标记，即真正解锁只能发生在你这端。
  锁定 —— daemon 模式开机即锁 + 本机物理空闲达到阈值自动进防窥。
  健壮性 —— 用 GetTickCount64 做空闲判定（>数十天不回绕）；WM_DISPLAYCHANGE
          分辨率变化自动重铺满；pythonw 下 stdio 为空不崩溃。
  Ctrl+C 随时可退出进程（灰窗随之销毁、屏幕恢复），不会死锁。

注：Win+Shift+S 被 Windows 自带截图工具占用，全局注册会失败/冲突，
    故默认改用 Ctrl+Alt+S（可在 config 里说明，注册值固定为此组合）。
"""
import ctypes
import json
import os
import sys
import time
from ctypes import wintypes

APP_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(APP_DIR, "config.json")
STATE_PATH = os.path.join(APP_DIR, "temp_consumed.flag")   # 一次性临时解锁已消耗标记
LOG_PATH = os.path.join(APP_DIR, "runtime.log")             # 调试溯源日志（守望进程也复用它追溯掉线）
PID_PATH = os.path.join(APP_DIR, "privacy_shield.pid")      # 守护进程 pid（守望进程靠它定位监听副本）

user32 = ctypes.windll.user32
gdi32 = ctypes.windll.gdi32
kernel32 = ctypes.windll.kernel32

# ---- Win32 常量 -----------------------------------------------------------
CS_HREDRAW, CS_VREDRAW = 0x0001, 0x0002
WS_POPUP = 0x80000000
WS_EX_TOPMOST, WS_EX_TOOLWINDOW = 0x00000008, 0x00000080
HWND_TOPMOST = wintypes.HWND(-1)
SWP_NOSIZE, SWP_NOMOVE, SWP_NOACTIVATE = 0x0001, 0x0002, 0x0010
SW_HIDE, SW_SHOW = 0, 5
WM_PAINT, WM_DESTROY = 0x000F, 0x0002
WM_TIMER = 0x0113
WM_HOTKEY = 0x0312
WM_DISPLAYCHANGE = 0x007E
WM_KEYDOWN, WM_KEYUP = 0x0100, 0x0101
WM_SYSKEYDOWN, WM_SYSKEYUP = 0x0104, 0x0105
TIMER_ID = 1
HOTKEY_ID = 1

# 伪锁屏：锁定态要吞掉的系统切换键
WH_KEYBOARD_LL = 13
VK_TAB, VK_F4 = 0x09, 0x73
VK_LWIN, VK_RWIN = 0x5B, 0x5C
VK_RETURN = 0x0D

# 默认解锁热键：Ctrl+Alt+S（永久）；临时解锁：长按空格 2 秒（30 分钟自动重锁）
MOD_ALT, MOD_CONTROL = 0x0001, 0x0002
VK_S = 0x53
HOTKEY_LABEL = "Ctrl+Alt+S"
TEMP_HOLD_VK = 0x20        # 空格 = 长按触发临时解锁
TEMP_HOLD_LABEL = "长按空格2秒"

CFG = None
HWND = None
S = None            # ShieldState


class ShieldState:
    def __init__(self):
        self.locked = False
        self.last_unlock = 0.0
        self.full_w = 0
        self.full_h = 0
        self.kbuf = ""            # 备用；临时口令已改长按，不再用
        self.temp_until = None    # 临时解锁的到期时刻（None=非临时解锁）
        self.space_down = False
        self.space_down_at = 0.0


def _cfg():
    return CFG


# ---- 基础系统调用 ---------------------------------------------------------
class LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]


def get_idle_seconds():
    lii = LASTINPUTINFO()
    lii.cbSize = ctypes.sizeof(LASTINPUTINFO)
    if not user32.GetLastInputInfo(ctypes.byref(lii)):
        return 0.0
    return _elapsed_ms(kernel32.GetTickCount64(), lii.dwTime) / 1000.0


def _elapsed_ms(tick64, last_input_tick):
    """把 32 位的 last-input-ticks 扩展到 64 位并处理回绕，避免超长运行后空闲误判。"""
    last64 = (tick64 & 0xFFFFFFFF00000000) | (last_input_tick & 0xFFFFFFFF)
    if last64 > tick64:
        last64 -= 0x100000000
    return tick64 - last64


kernel32.GetTickCount64.argtypes = []
kernel32.GetTickCount64.restype = ctypes.c_ulonglong


def monitor_off():
    HWND_BROADCAST, WM_SYSCOMMAND, SC_MONITORPOWER, OFF = 0xFFFF, 0x0112, 0xF170, 2
    user32.SendMessageW(HWND_BROADCAST, WM_SYSCOMMAND, SC_MONITORPOWER, OFF)


# ---- 溯源工具（日志 + pid，供守望进程与人工排障） -----------------------
def log(msg):
    """追加一行带时间戳的日志；防窥屏被异常杀掉前通常会留下最后一条事件。"""
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write("%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg))
    except Exception:
        pass


def write_pid():
    try:
        with open(PID_PATH, "w", encoding="utf-8") as f:
            f.write(str(os.getpid()))
    except Exception:
        pass


def _pid_alive(pid):
    """纯 ctypes 判定进程是否仍在运行，避免依赖 psutil。STILL_ACTIVE=259。"""
    try:
        K32 = ctypes.windll.kernel32
        h = K32.OpenProcess(0x1000, False, pid)   # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        try:
            code = ctypes.c_ulong()
            ok = K32.GetExitCodeProcess(h, ctypes.byref(code))
            return bool(ok and code.value == 259)
        finally:
            K32.CloseHandle(h)
    except Exception:
        return False


def claim_single_instance():
    """守护启动写 pid；若已有存活守护实例则早退，避免与守望进程拉起的副本重复多开。"""
    if os.path.exists(PID_PATH):
        try:
            old = int(open(PID_PATH, encoding="utf-8").read().strip())
            if old != os.getpid() and _pid_alive(old):
                log("已有存活实例 pid=%d，本次退出（单实例）" % old)
                return False
        except Exception:
            pass
    write_pid()
    log("守护启动 pid=%d" % os.getpid())
    return True


# ---- 配置 ----------------------------------------------------------------
def default_config():
    return {
        "idle_minutes": 3,
        "auto_monitor_off": False,
        "grey_color": "#3d3d3d",
        "unlock_hotkey": HOTKEY_LABEL,   # 展示用；实际注册固定 Ctrl+Alt+S（热键即解锁）
        "lock_on_startup": True,        # 守护启动时立即锁一次（不等空闲）
        "temp_hold_seconds": 2,         # 临时解锁：长按空格该秒数触发（30 分钟后自动重锁）
        "temp_relock_minutes": 30,      # 临时解锁后多少分钟自动重新锁定
    }


def load_config():
    if not os.path.exists(CONFIG_PATH):
        cfg = default_config()
        save_config(cfg)
        return cfg
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            return {**default_config(), **json.load(f)}
    except Exception:
        return default_config()


def save_config(cfg):
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)


def _hex_to_colorref(hexstr):
    v = int(hexstr.lstrip("#"), 16)
    r, g, b = (v >> 16) & 0xFF, (v >> 8) & 0xFF, v & 0xFF
    return r | (g << 8) | (b << 16)


# ---- 一次性临时解锁状态 ------------------------------------------------
# 临时解锁成功过一次即写标记文件永久关闭该通道（防借用者反复偷用）。
# 只有你本机/通过 Trae 远程执行 --reset-temp 清除标记后才重新可用。
def temp_consumed():
    return os.path.exists(STATE_PATH)


def mark_temp_consumed():
    try:
        with open(STATE_PATH, "w", encoding="utf-8") as f:
            f.write("consumed")
    except Exception:
        pass


def clear_temp_consumed():
    try:
        os.remove(STATE_PATH)
    except OSError:
        pass


# ---- Windows 结构 ---------------------------------------------------------
WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT,
                             wintypes.WPARAM, wintypes.LPARAM)


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("style", wintypes.UINT),
                ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int), ("hInstance", wintypes.HINSTANCE),
                ("hIcon", wintypes.HICON), ("hCursor", ctypes.c_void_p),
                ("hbrBackground", ctypes.c_void_p), ("lpszMenuName", wintypes.LPCWSTR),
                ("lpszClassName", wintypes.LPCWSTR), ("hIconSm", wintypes.HICON)]


class PAINTSTRUCT(ctypes.Structure):
    _fields_ = [("hdc", wintypes.HDC), ("fErase", wintypes.BOOL),
                ("rcPaint", wintypes.RECT), ("fRestore", wintypes.BOOL),
                ("fUpdate", wintypes.BOOL), ("rgbReserved", ctypes.c_ubyte * 32)]


class MSG(ctypes.Structure):
    _fields_ = [("hwnd", wintypes.HWND), ("message", wintypes.UINT),
                ("wParam", wintypes.WPARAM), ("lParam", wintypes.LPARAM),
                ("time", wintypes.DWORD), ("pt", wintypes.POINT)]


class RECT(ctypes.Structure):
    _fields_ = [("left", wintypes.LONG), ("top", wintypes.LONG),
                ("right", wintypes.LONG), ("bottom", wintypes.LONG)]


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("vkCode", wintypes.DWORD), ("scanCode", wintypes.DWORD),
                ("flags", wintypes.DWORD), ("time", wintypes.DWORD),
                ("dwExtraInfo", wintypes.PULONG)]


HOOKPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int,
                              wintypes.WPARAM, wintypes.LPARAM)

# 低级键盘钩子的句柄与回调 python 引用（模块级，防止 GC / 供回调跨函数使用）
_HOOK_HANDLE = None
_HOOK_CB = None


user32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR,
                                   wintypes.DWORD, ctypes.c_int, ctypes.c_int,
                                   ctypes.c_int, ctypes.c_int, wintypes.HWND,
                                   wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]
user32.CreateWindowExW.restype = wintypes.HWND
user32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
user32.RegisterClassExW.restype = wintypes.ATOM
user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT,
                                  wintypes.WPARAM, wintypes.LPARAM]
user32.DefWindowProcW.restype = ctypes.c_ssize_t
user32.GetSystemMetrics.restype = ctypes.c_int
user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, wintypes.HINSTANCE,
                                     wintypes.DWORD]
user32.SetWindowsHookExW.restype = ctypes.c_void_p
user32.CallNextHookEx.argtypes = [ctypes.c_void_p, ctypes.c_int,
                                  wintypes.WPARAM, wintypes.LPARAM]
user32.CallNextHookEx.restype = ctypes.c_ssize_t
user32.UnhookWindowsHookEx.argtypes = [ctypes.c_void_p]
user32.UnhookWindowsHookEx.restype = ctypes.c_int
user32.CreateCursor.argtypes = [wintypes.HINSTANCE, ctypes.c_int, ctypes.c_int,
                                ctypes.c_int, ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p]
user32.CreateCursor.restype = ctypes.c_void_p
user32.LoadCursorW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR]
user32.LoadCursorW.restype = ctypes.c_void_p
user32.SetCursor.argtypes = [ctypes.c_void_p]
user32.SetCursor.restype = ctypes.c_void_p
user32.GetKeyState.argtypes = [ctypes.c_int]
user32.GetKeyboardState.argtypes = [ctypes.POINTER(ctypes.c_ubyte)]
user32.ToUnicodeEx.argtypes = [wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_ubyte),
                               wintypes.LPWSTR, ctypes.c_int, wintypes.UINT, ctypes.c_void_p]
user32.ToUnicodeEx.restype = ctypes.c_int
kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
kernel32.GetModuleHandleW.restype = wintypes.HINSTANCE


# ---- 伪锁屏键盘钩子 -------------------------------------------------------
def _on_hold_key(wm, vk):
    """锁定态跟踪长按空格：按下记时、松开复位。按住满 temp_hold_seconds 由定时器触发临时解锁。"""
    if S is None:
        return
    if wm == WM_KEYDOWN and vk == TEMP_HOLD_VK:
        if not S.space_down:                 # 仅边沿(第一次按下)记时；连发不重置
            S.space_down = True
            S.space_down_at = time.time()
        return True         # 吞掉空格，使其成为专用临时解锁键
    if wm == WM_KEYUP and vk == TEMP_HOLD_VK:
        S.space_down = False
        S.space_down_at = 0.0
        return True
    return False


def _key_hook(nCode, wParam, lParam):
    """WH_KEYBOARD_LL 低级键盘钩子：锁定态吞掉系统切换键，并采集长按空格做临时解锁。"""
    if nCode >= 0 and S is not None and S.locked:
        kbd = ctypes.cast(lParam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
        vk, wm = int(kbd.vkCode), int(wParam)
        if wm in (WM_KEYDOWN, WM_SYSKEYDOWN, WM_KEYUP, WM_SYSKEYUP):
            if vk in (VK_TAB, VK_F4, VK_LWIN, VK_RWIN):
                return 1              # 吞掉 Alt+Tab / Alt+F4 / Win 键
            if _on_hold_key(wm, vk):
                return 1              # 吞掉空格，供长按临时解锁
    return user32.CallNextHookEx(_HOOK_HANDLE, nCode, wParam, lParam)


def _install_keyhook(hinst):
    global _HOOK_HANDLE, _HOOK_CB
    _HOOK_CB = HOOKPROC(_key_hook)
    _HOOK_HANDLE = user32.SetWindowsHookExW(WH_KEYBOARD_LL, _HOOK_CB, hinst, 0)
    return _HOOK_HANDLE


def _uninstall_keyhook():
    global _HOOK_HANDLE, _HOOK_CB
    if _HOOK_HANDLE:
        user32.UnhookWindowsHookEx(_HOOK_HANDLE)
    _HOOK_HANDLE = None
    _HOOK_CB = None


# ---- 窗口过程 -------------------------------------------------------------
def _on_wm_paint(hwnd):
    ps = PAINTSTRUCT()
    user32.BeginPaint(hwnd, ctypes.byref(ps))
    user32.EndPaint(hwnd, ctypes.byref(ps))
    return 0


def _create_empty_cursor(hinst):
    """创建一个 1x1 透明光标，用作灰窗类光标，锁定态下鼠标不可见。"""
    and_mask = (ctypes.c_ubyte * 1)(0xFF)
    xor_mask = (ctypes.c_ubyte * 1)(0x00)
    return user32.CreateCursor(hinst, 0, 0, 1, 1, and_mask, xor_mask)


def _restore_arrow_cursor():
    """解锁时恢复系统箭头光标。"""
    hcur = user32.LoadCursorW(None, ctypes.cast(32512, wintypes.LPCWSTR))  # IDC_ARROW
    user32.SetCursor(hcur)


def _show_shield(hwnd):
    S.locked = True
    log("进入防窥（屏幕已盖灰）")
    S.kbuf = ""            # 备用；临时口令已改长按，不再用
    S.space_down = False   # 重新锁定复位长按状态
    S.space_down_at = 0.0
    user32.ShowWindow(hwnd, SW_SHOW)
    user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0,
                        SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE)
    if CFG["auto_monitor_off"]:
        monitor_off()


def _unlock(hwnd, temp=False):
    """解除灰屏。temp=True 表示临时解锁（30 分钟后自动重锁，且仅能用一次）。"""
    S.locked = False
    S.last_unlock = time.time()
    log("解除防窥（%s）" % ("临时解锁" if temp else "永久热键解锁"))
    S.temp_until = (time.time() + CFG["temp_relock_minutes"] * 60) if temp else None
    if temp:
        mark_temp_consumed()   # 一次性临时解锁：用掉即关闭该通道
    user32.ShowWindow(hwnd, SW_HIDE)
    _restore_arrow_cursor()   # 恢复系统箭头光标


def _start_lock():
    _show_shield(HWND)   # 直接显示，无需经过消息循环


def _resize_fullscreen(hwnd):
    """分辨率变化时把灰窗重新铺满整个主屏。"""
    S.full_w = user32.GetSystemMetrics(0)
    S.full_h = user32.GetSystemMetrics(1)
    user32.MoveWindow(hwnd, 0, 0, S.full_w, S.full_h, True)


def _wnd_proc(hwnd, msg, wparam, lparam):
    if msg == WM_TIMER and wparam == TIMER_ID:
        if S.locked:
            # 每秒把灰窗重新压到最上，抵御 Alt+Tab 等切换把焦点抢走
            user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0,
                                SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE)
            # 长按空格满额 → 临时解锁(30 分钟自动重锁)。一次性：已消费则不再生效
            if (S.space_down
                    and time.time() - S.space_down_at >= CFG["temp_hold_seconds"]):
                S.space_down = False
                if not temp_consumed():
                    _unlock(hwnd, temp=True)
                return 0
        else:
            # 临时解锁到期 → 自动重新锁定
            if S.temp_until is not None and time.time() >= S.temp_until:
                S.temp_until = None
                _start_lock()
                return 0
        if (not S.locked
                and time.time() - S.last_unlock > 5
                and get_idle_seconds() >= CFG["idle_minutes"] * 60):
            log("空闲 %s 分钟触发自动锁定" % CFG["idle_minutes"])
            _start_lock()
        return 0
    if msg == WM_DISPLAYCHANGE:
        _resize_fullscreen(hwnd)   # 分辨率/显示变化时自动重铺满
        return 0
    if msg == WM_HOTKEY and wparam == HOTKEY_ID:
        _unlock(hwnd, temp=False)   # 永久热键 Ctrl+Alt+S：一下解除，不限时
        return 0
    if msg == WM_PAINT:
        return _on_wm_paint(hwnd)
    if msg == WM_DESTROY:
        _uninstall_keyhook()
        user32.PostQuitMessage(0)
        return 0
    return user32.DefWindowProcW(hwnd, msg, wparam, lparam)


# ---- 装配与消息循环 ------------------------------------------------------
def run(cfg, lock_now=False):
    global CFG, HWND, S
    CFG = cfg
    S = ShieldState()
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            user32.SetProcessDPIAware()
        except Exception:
            pass

    S.full_w = user32.GetSystemMetrics(0)
    S.full_h = user32.GetSystemMetrics(1)

    wnd_proc_handler = WNDPROC(_wnd_proc)
    hinst = kernel32.GetModuleHandleW(None)
    wc = WNDCLASSEXW()
    wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
    wc.style = CS_HREDRAW | CS_VREDRAW
    wc.lpfnWndProc = wnd_proc_handler
    wc.hInstance = hinst
    wc.lpszClassName = "ShieldGreyPanel"
    wc.hCursor = _create_empty_cursor(hinst)   # 灰窗上鼠标不可见
    wc.hbrBackground = gdi32.CreateSolidBrush(_hex_to_colorref(cfg["grey_color"]))
    if not user32.RegisterClassExW(ctypes.byref(wc)):
        return "注册窗口类失败"

    hwnd = user32.CreateWindowExW(
        WS_EX_TOPMOST | WS_EX_TOOLWINDOW, "ShieldGreyPanel", "",
        WS_POPUP, 0, 0, S.full_w, S.full_h, None, None, hinst, None)
    if not hwnd:
        return "创建灰窗失败"
    HWND = hwnd
    _install_keyhook(hinst)   # 装低级键盘钩子，锁定态吞 Alt+Tab / Win / Alt+F4

    ok = user32.RegisterHotKey(hwnd, HOTKEY_ID, MOD_CONTROL | MOD_ALT, VK_S)
    if not ok:
        # 热键被占用时并不致命（灰屏仍可锁定，只是无法热键解锁）
        log("警告：全局热键 %s 注册失败，本机无法用热键解锁" % HOTKEY_LABEL)
        print(f"警告：全局热键 {HOTKEY_LABEL} 注册失败，本机无法用热键解锁")

    user32.SetTimer(hwnd, TIMER_ID, 1000, None)
    if lock_now or cfg.get("lock_on_startup", False):
        log("启动即锁（lock_on_startup=true）")
        _start_lock()   # 守护启动立即锁一次（不等空闲）

    msg = MSG()
    while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) != 0:
        user32.TranslateMessage(ctypes.byref(msg))
        user32.DispatchMessageW(ctypes.byref(msg))
    log("守护退出（消息循环结束）")
    return "已退出"


def main():
    if sys.platform != "win32":
        print("仅支持 Windows。")
        sys.exit(1)
    # pythonw（无控制台）运行时 stdout/stderr 为 None，避免 print 崩溃
    for _n in ("stdout", "stderr"):
        if getattr(sys, _n) is None:
            setattr(sys, _n, open(os.devnull, "w"), )
    cfg = load_config()
    arg = sys.argv[1] if len(sys.argv) > 1 else ""

    if arg == "--off":
        monitor_off()
        print("显示器已关闭（任意键/鼠标点亮）。")
    elif arg == "--config":
        print(f"配置文件：{CONFIG_PATH}")
        print(f"状态文件：{STATE_PATH}")
        print(f"热键解锁：{cfg['unlock_hotkey']}   空闲锁定：{cfg['idle_minutes']} 分钟    "
              f"自动关屏：{cfg['auto_monitor_off']}")
        print(f"临时解锁：{'已消耗（需 --reset-temp 恢复）' if temp_consumed() else '可用（一次）'}")
    elif arg == "--reset-temp":
        clear_temp_consumed()
        print("临时解锁额度已重置：可用一次（长按空格2秒解锁）。")
        print("本命令只有你能执行——你在本机或通过 Trae 远程运行时授权它。")
    elif arg == "--lock":
        print(f"已锁定灰屏。按 {HOTKEY_LABEL} 解除；Ctrl+C 退出。")
        run(cfg, lock_now=True)
    else:
        if not claim_single_instance():
            sys.exit(0)   # 已有存活守护实例，不重复多开
        print(f"防窥守护启动：空闲 {cfg['idle_minutes']} 分钟自动进入；"
              f"按 {HOTKEY_LABEL} 解除；Ctrl+C 退出。")
        run(cfg, lock_now=False)


if __name__ == "__main__":
    main()