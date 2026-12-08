# -*- coding: utf-8 -*-
"""一键冒烟验证：跑便携版 --selftest，输出 PASS/FAIL 表。

用法：
  python verify.py                 # 验证便携版 exe
  python verify.py --source        # 验证源码（python camera_app.py --selftest）
  python verify.py --exe 路径.exe   # 验证指定 exe
退出码 0=全部通过，1=有失败。
"""
import ctypes
import json
import os
import subprocess
import sys
import time
from ctypes import wintypes

BASE = os.path.dirname(os.path.abspath(__file__))
PORTABLE = os.path.join(BASE, "dist_portable", "USB摄像头拍照-便携版", "USB摄像头拍照.exe")
TIMEOUT = 120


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


def main():
    args = sys.argv[1:]
    if "--source" in args:
        exe = None
        cmd = [sys.executable, os.path.join(BASE, "camera_app.py"), "--selftest"]
        cwd = BASE
        result = os.path.join(BASE, "selftest_result.json")
        label = "源码"
    else:
        exe = PORTABLE
        if "--exe" in args:
            exe = os.path.abspath(args[args.index("--exe") + 1])
        if not os.path.isfile(exe):
            print("FAIL 找不到 exe：%s" % exe)
            return 1
        cwd = os.path.dirname(exe)
        result = os.path.join(cwd, "selftest_result.json")
        cmd = [exe, "--selftest"]
        label = "便携版 %s" % os.path.basename(exe)

    print("== 冒烟验证：%s ==" % label, flush=True)
    print("清理旧实例：%d" % kill_strays(), flush=True)
    if os.path.exists(result):
        os.remove(result)
    t0 = time.time()
    proc = subprocess.Popen(cmd, cwd=cwd)
    data = None
    while time.time() - t0 < TIMEOUT:
        if os.path.exists(result):
            time.sleep(0.3)
            try:
                with open(result, encoding="utf-8") as fh:
                    data = json.load(fh)
                break
            except Exception:
                pass
        if proc.poll() is not None and not os.path.exists(result):
            break
        time.sleep(0.5)

    if data is None:
        print("FAIL 自检未产出结果（耗时 %.0fs, exit=%s）" % (time.time() - t0, proc.poll()))
        if proc.poll() is None:
            proc.kill()
        return 1

    ok_all = True
    for c in data.get("checks", []):
        ok = c.get("ok")
        ok_all = ok_all and ok
        print("%-4s %-22s %s" % ("PASS" if ok else "FAIL", c.get("name"), c.get("detail")))
    print("版本 %s · 耗时 %.1fs · 结论 %s"
          % (data.get("version"), time.time() - t0, "全部通过" if ok_all else "有失败"))
    if proc.poll() is None:
        proc.kill()
    return 0 if ok_all else 1


if __name__ == "__main__":
    sys.exit(main())
