# -*- coding: utf-8 -*-
"""
privacy_shield_watcher.py —— 防窥屏守护进程的守望者（Windows，纯标准库，零第三方依赖）

解决的问题：privacy_shield 守护若中途退出（人为停止 / 崩溃 / 系统清理），
Windows 注册表 Run 自启只在登录那一刻触发一次，不会自动补回 → 防窥屏静默掉线。
这个守望进程每 30 秒探活，发现隐私屏守护不在就自动拉起，实现「掉了自己补回来」。

配合：
  - privacy_shield.py 守护启动会写 privacy_shield.pid 并做单实例保护，
    避免守望者与手动启动产生多个副本。
  - 守望者自身的动作写入 watcher.log。

用法：
  pythonw privacy_shield_watcher.py   # 常驻守望（建议作为开机自启入口）
      — 首次运行时会自动拉起 privacy_shield.py，之后循环探活。

退出：Ctrl+C（或任务管理器结束进程）。
"""
import ctypes
import os
import subprocess
import sys
import time

APP_DIR = os.path.dirname(os.path.abspath(__file__))
SHIELD = os.path.join(APP_DIR, "privacy_shield.py")
PID_PATH = os.path.join(APP_DIR, "privacy_shield.pid")
WATCH_LOG = os.path.join(APP_DIR, "watcher.log")

INTERVAL = 30         # 探活间隔（秒）
WAIT_AFTER_SPAWN = 3  # 拉起后等待它写 pid 的时间（秒）


def wlog(msg):
    """守望者自身日志，与防窥屏 runtime.log 分开，方便区分是谁写的。"""
    try:
        with open(WATCH_LOG, "a", encoding="utf-8") as f:
            f.write("%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg))
    except Exception:
        pass


def pid_alive(pid):
    """纯 ctypes 判定进程是否仍运行（STILL_ACTIVE=259），避免依赖 psutil。"""
    try:
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(0x1000, False, pid)   # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        try:
            code = ctypes.c_ulong()
            ok = k32.GetExitCodeProcess(h, ctypes.byref(code))
            return bool(ok and code.value == 259)
        finally:
            k32.CloseHandle(h)
    except Exception:
        return False


def shield_pid():
    """读防窥屏 pid 文件；缺失/损坏返回 None。"""
    try:
        return int(open(PID_PATH, encoding="utf-8").read().strip())
    except Exception:
        return None


def shield_running():
    pid = shield_pid()
    return pid is not None and pid_alive(pid)


def spawn_shield():
    """拉起防窥屏守护（与守望者同一解释器 pythonw，无窗口）。"""
    wlog("探活失败：防窥屏守护不在，重新拉起 …")
    try:
        subprocess.Popen([sys.executable, SHIELD])
    except Exception as e:
        wlog("拉起失败：%r" % e)
        return False
    time.sleep(WAIT_AFTER_SPAWN)
    ok = shield_running()
    wlog("重新拉起后 pid=%s，状态=%s" % (shield_pid(), "在跑" if ok else "仍未在跑"))
    return ok


def main():
    if sys.platform != "win32":
        print("仅支持 Windows。")
        sys.exit(1)
    for name in ("stdout", "stderr"):
        if getattr(sys, name) is None:
            setattr(sys, name, open(os.devnull, "w"))
    wlog("守望进程启动（解释器=%s，探活间隔 %s 秒）" % (sys.executable, INTERVAL))

    if not shield_running():
        spawn_shield()

    while True:
        try:
            if not shield_running():
                spawn_shield()
        except Exception as e:
            wlog("探活循环异常：%r" % e)
        time.sleep(INTERVAL)


if __name__ == "__main__":
    main()