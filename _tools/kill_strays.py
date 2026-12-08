# -*- coding: utf-8 -*-
"""结束仍在运行的 USB 摄像头拍照 实例（否则打包改动 exe 会 PermissionError）。"""
import ctypes
import time
from ctypes import wintypes

PREFIX = "USB 摄像头拍照"
u = ctypes.windll.user32
k = ctypes.windll.kernel32


def kill():
    killed = 0

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(hwnd, lp):
        nonlocal killed
        b = ctypes.create_unicode_buffer(256)
        u.GetWindowTextW(hwnd, b, 256)
        if b.value.startswith(PREFIX):
            pid = wintypes.DWORD()
            u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            h = k.OpenProcess(0x0001, False, pid.value)
            if h:
                k.TerminateProcess(h, 0)
                k.CloseHandle(h)
                killed += 1
        return True

    u.EnumWindows(cb, 0)
    return killed


n = kill()
time.sleep(1.5)
print("closed %d running instance(s)" % n)
