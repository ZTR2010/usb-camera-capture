# -*- coding: utf-8 -*-
"""最大化后收起面板的恢复检测：应为几百毫秒内恢复画面。

用法：python _tools/check_maximize.py      （在项目根目录执行）
"""
import os
import sys
import time
import tkinter as tk

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
import camera_app as ca  # noqa: E402

root = tk.Tk()
app = ca.CameraApp(root)
state = {}


def imgs():
    return len(app.canvas.find_withtag("preview"))


def s1():
    root.state("zoomed")
    root.after(1200, s2)


def s2():
    print("最大化后: canvas=%d previews=%d"
          % (app.canvas.winfo_width(), imgs()), flush=True)
    app.toggle_panel()
    state["t0"] = time.time()
    root.after(120, s3)


def s3():
    if imgs() > 0:
        print("收起后 %.0fms 恢复, canvas=%d"
              % ((time.time() - state["t0"]) * 1000, app.canvas.winfo_width()),
              flush=True)
        app.toggle_panel()
        root.after(900, s4)
    elif time.time() - state["t0"] > 5:
        print("FAIL 超过 5 秒黑屏", flush=True)
        app.close()
    else:
        root.after(80, s3)


def s4():
    print("展开后 previews=%d" % imgs(), flush=True)
    app.close()


root.after(2500, s1)
root.mainloop()
