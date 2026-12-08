# -*- coding: utf-8 -*-
"""把 PyInstaller 构建产物换到便携版目录（中文命名放这里，避免写进 .bat 造成乱码）。"""
import ctypes
import os
import shutil
import sys
import time
from ctypes import wintypes

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(BASE, "build_out", "app_build")
DIST = os.path.join(BASE, "dist_portable")
CUR = os.path.join(DIST, "USB摄像头拍照-便携版")
PREV = os.path.join(DIST, "USB摄像头拍照-上一版")


def kill_strays():
    u = ctypes.windll.user32
    k = ctypes.windll.kernel32
    n = 0

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(hwnd, lp):
        b = ctypes.create_unicode_buffer(256)
        u.GetWindowTextW(hwnd, b, 256)
        if b.value.startswith("USB 摄像头拍照"):
            pid = wintypes.DWORD()
            u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            h = k.OpenProcess(0x0001, False, pid.value)
            if h:
                k.TerminateProcess(h, 0)
                k.CloseHandle(h)
                n += 1
        return True

    u.EnumWindows(cb, 0)
    return n


def move_dir(src, dst, retries=5):
    for i in range(retries):
        try:
            os.replace(src, dst)
            return True
        except Exception as exc:
            if i == retries - 1:
                print("MOVE FAILED %s -> %s: %r" % (src, dst, exc))
                return False
            time.sleep(1.0)
    return False


def main():
    if not os.path.isdir(SRC):
        print("MISSING build dir: %s" % SRC)
        return 1
    exe = os.path.join(SRC, "app_build.exe")
    if not os.path.isfile(exe):
        print("MISSING exe: %s" % exe)
        return 1
    print("closed stray app instances: %d" % kill_strays())
    time.sleep(0.5)
    os.makedirs(DIST, exist_ok=True)
    if os.path.isdir(CUR):
        if os.path.isdir(PREV):
            shutil.rmtree(PREV, ignore_errors=True)
        if not move_dir(CUR, PREV):
            return 1
        print("previous kept: %s" % PREV)
    if not move_dir(SRC, CUR):
        return 1
    new_exe = os.path.join(CUR, "app_build.exe")
    target = os.path.join(CUR, "USB摄像头拍照.exe")
    if os.path.exists(target):
        os.remove(target)
    os.replace(new_exe, target)
    print("new portable: %s (%d bytes)" % (target, os.path.getsize(target)))
    readme = os.path.join(BASE, "README.md")
    if os.path.isfile(readme):
        try:
            shutil.copyfile(readme, os.path.join(CUR, "README.md"))
            print("docs copied: README.md")
        except Exception as exc:
            print("COPY README FAILED: %r" % (exc,))
    return 0


if __name__ == "__main__":
    sys.exit(main())
