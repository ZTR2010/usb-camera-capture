# -*- coding: utf-8 -*-
"""USB 摄像头拍照 v1.5

只用 Python 自带库 + 已安装的 opencv/numpy（本机无网络，装不了别的库）。
画面上/照片里不再白茫茫：关闭相机自动曝光，改由软件闭环压暗 + 高光软滚降。
"""

import ctypes
import datetime
import glob
import json
import re
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
from tkinter import ttk, messagebox

# 打包成无控制台的 exe 时 sys.stdout/stderr 是 None，print 会直接报错
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8", errors="ignore")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8", errors="ignore")


import cv2
import numpy as np

APP_VERSION = "1.8.13"
TARGET_FPS = 30                 # 相机与预览的目标帧率
FRAME_MS = max(10, int(1000 / TARGET_FPS))
TARGET_W, TARGET_H = 1280, 720  # 采集分辨率（相机不支持会自动退回）
FOURCC = "MJPG"

def _app_dir():
    """程序所在目录：源码运行时是脚本目录，打包成 exe 后是 exe 所在目录。"""
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


BASE_DIR = _app_dir()
SAVE_ROOT = os.path.join(BASE_DIR, "照片")
DEFAULT_PHOTO_DIR = SAVE_ROOT
DEFAULT_BINDINGS = {
    "capture": "space",
    "mirror": "m",
    "open_folder": "o",
    "autofocus": "f",
    "fullscreen": "F11",
    "panel": "p",
    "exit": "Escape",
}
ACTION_LABELS = {
    "capture": "拍照",
    "mirror": "镜像开关",
    "open_folder": "打开照片文件夹",
    "autofocus": "自动校准对焦",
    "fullscreen": "全屏切换",
    "panel": "收起/展开面板",
    "exit": "退出（全屏时先退全屏）",
}
# 允许「设为无」的动作（v1.8.12）：「退出」必须保留一个键，否则全屏时可能没有出口
CLEARABLE_ACTIONS = tuple(a for a in DEFAULT_BINDINGS if a != "exit")
_KEY_RE = re.compile(
    r"^(?:[a-z0-9]|space|Up|Down|Left|Right|Escape|F(?:[1-9]|1[0-2])"
    r"|Control-[a-z0-9])$")
SETTINGS_FILE = os.path.join(BASE_DIR, "settings.json")
PREVIEW_FILE = os.path.join(tempfile.gettempdir(), "usbcam_preview.ppm")
FOCUS_FILE = os.path.join(BASE_DIR, "focus.json")
DEFAULT_FOCUS = 60          # 本机 C922 实测：20~40cm 桌面拍摄最清楚在 55~60 附近
FOCUS_CROP = 0.6            # 清晰度只算画面中央 60%，避免背景干扰
FOCUS_STEP = 5              # C922 实测：焦距只接受 5 的倍数（0,5,…,250），其他值会被相机拒绝
FOCUS_MAX = 250

# ---- 曝光（v1.5 自动压暗）----
AUTO_EXPOSURE = True        # 实时测亮度，过曝就降曝光
EXPOSURE_MIN = -11.0        # 本机 C922 实测有效范围 -11 ~ -1（越小越暗）
EXPOSURE_MAX = -1.0
TARGET_MEAN = 112.0         # 目标平均亮度（0~255）
EXPOSURE_LO, EXPOSURE_HI = 85.0, 135.0   # 死区：落在这个范围就不动，避免来回抖
CLIP_LIMIT = 1.5            # 过曝像素（>240）占比超过这个百分比就压暗
EXPOSURE_SLEW = 0.5         # 每次调整步长，避免画面忽明忽暗
DEFAULT_EXPOSURE = -5.0     # 首次启动/恢复默认时的曝光值

CANVAS_W, CANVAS_H = 800, 450
MAX_INDEX = 4
JPEG_QUALITY = 95

BG = "#1b1b1b"          # 窗口底色
CARD = "#242424"        # 控制卡片底色
ACCENT = "#2e8b57"      # 主按钮底色
TEXT = "#dddddd"
MUTED = "#8a8a8a"


def quantize_focus(value) -> int:
    """把任意数值对齐到相机接受的焦距刻度（5 的倍数）。"""
    v = int(round(float(value) / FOCUS_STEP)) * FOCUS_STEP
    return max(0, min(FOCUS_MAX, v))


def imwrite_unicode(path: str, image, quality: int = JPEG_QUALITY) -> None:
    """保存 JPG，兼容中文路径（cv2.imwrite 在 Windows 上对中文路径不友好）。"""
    ok, buf = cv2.imencode(".jpg", image, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
    if not ok:
        raise IOError("图片编码失败，请重试")
    with open(path, "wb") as f:
        f.write(buf.tobytes())


def focus_score(frame, crop: float = FOCUS_CROP) -> float:
    """清晰度评分：画面中央区域的拉普拉斯方差，越大越清楚。"""
    h, w = frame.shape[:2]
    if 0 < crop < 1.0:
        ch, cw = int(h * crop), int(w * crop)
        y0, x0 = (h - ch) // 2, (w - cw) // 2
        frame = frame[y0:y0 + ch, x0:x0 + cw]
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    return float(cv2.Laplacian(gray, cv2.CV_64F).var())


def frame_stats(frame):
    """返回 (平均亮度, 过曝像素占比%)，缩小后统计，速度够快。"""
    small = cv2.resize(frame, (160, 90), interpolation=cv2.INTER_AREA)
    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    return float(gray.mean()), float((gray > 240).mean() * 100.0)


def tone_map(frame, mean: float = -1.0, clip: float = -1.0):
    """高光软滚降：把接近 255 的死白压回可看细节，正常亮度画面基本不变。"""
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    p = float(np.percentile(gray, 99.0))
    scale = 236.0 / max(p, 1.0)
    if scale >= 1.0:
        return frame
    return cv2.convertScaleAbs(frame, alpha=scale, beta=0)


def load_settings():
    """读取 settings.json：照片保存位置、自动对焦开关。"""
    data = {}
    try:
        with open(SETTINGS_FILE, "r", encoding="utf-8") as fh:
            data = json.load(fh) or {}
    except Exception:
        data = {}
    photo = str(data.get("photo_dir") or DEFAULT_PHOTO_DIR)
    if not os.path.isdir(photo):
        try:
            os.makedirs(photo, exist_ok=True)
        except Exception:
            photo = DEFAULT_PHOTO_DIR
    raw = data.get("bindings") if isinstance(data.get("bindings"), dict) else {}
    bindings = dict(DEFAULT_BINDINGS)
    used = set()
    for action in DEFAULT_BINDINGS:
        spec = raw.get(action)
        if action in CLEARABLE_ACTIONS and spec == "":
            bindings[action] = ""       # 已清空：不占任何键
            continue
        if isinstance(spec, str) and _KEY_RE.match(spec) and spec not in used:
            bindings[action] = spec
            used.add(spec)
        else:
            used.add(DEFAULT_BINDINGS[action])
    try:
        exp_ev = float(data.get("brightness_ev", DEFAULT_EXPOSURE))
    except Exception:
        exp_ev = DEFAULT_EXPOSURE
    exp_ev = max(EXPOSURE_MIN, min(EXPOSURE_MAX, exp_ev))
    return {"photo_dir": photo,
            "autofocus": bool(data.get("autofocus", False)),
            "bindings": bindings,
            "brightness_ev": exp_ev,
            "brightness_manual": bool(data.get("brightness_manual", False))}


def load_focus_config():
    try:
        with open(FOCUS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        value = int(data.get("focus", DEFAULT_FOCUS))
        manual = bool(data.get("manual", True))
        return max(0, min(255, value)), manual
    except Exception:
        return DEFAULT_FOCUS, True


def frame_to_photo(tk_root: tk.Misc, frame, mirror: bool, out_w: int = CANVAS_W,
                   out_h: int = CANVAS_H) -> tk.PhotoImage:
    """把 OpenCV 画面等比缩放铺到 out_w×out_h 的黑底上（两边黑边，不变形）。"""
    if mirror:
        frame = cv2.flip(frame, 1)
    out_w = max(2, int(out_w))
    out_h = max(2, int(out_h))
    h, w = frame.shape[:2]
    scale = min(out_w / w, out_h / h)
    nw, nh = max(1, int(round(w * scale))), max(1, int(round(h * scale)))
    interp = cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR
    # 先转 RGB 再缩放：缩放是线性运算，结果一样，但只需转换 1280×720，
    # 全屏时省掉对 200 万像素做一次 cvtColor（约 5~8ms）
    rgb_src = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
    rgb = cv2.resize(rgb_src, (nw, nh), interpolation=interp)
    if nw == out_w and nh == out_h:
        # 画面和画布比例一致（全屏 16:9）时直接输出，省一次 7MB 的黑底拷贝
        canvas_img = rgb
    else:
        canvas_img = np.zeros((out_h, out_w, 3), dtype=np.uint8)
        x0 = (out_w - nw) // 2
        y0 = (out_h - nh) // 2
        canvas_img[y0:y0 + nh, x0:x0 + nw] = rgb
    with open(PREVIEW_FILE, "wb") as f:
        f.write(b"P6\n%d %d\n255\n" % (out_w, out_h))
        f.write(canvas_img.tobytes())
    return tk.PhotoImage(file=PREVIEW_FILE)


class CameraReader(threading.Thread):
    """独立线程持续抓帧，只保留最新一帧；对焦/曝光指令也在这里执行，避免和 read 打架。"""

    def __init__(self, cap, api_name: str, index: int):
        super().__init__(daemon=True)
        self.cap = cap
        self.api_name = api_name
        self.index = index
        self.lock = threading.Lock()
        self.frame = None
        self.seq = 0
        self.fps = 0.0
        self.running = True
        self.read_errors = 0
        self.pending_focus = None
        self.pending_af = None
        self.focus_ok = None
        self.focus_applied = None
        self.pending_exposure = None
        self.exposure_ok = None
        self.exposure_applied = None
        self.brightness = -1.0
        self.clip = 0.0
        self.tone_on = False
        # 设焦距/曝光后要暂停几十毫秒不读帧，MSMF 才会真正把控制下发到镜头
        self._pause_until = 0.0

    def set_focus(self, value: int) -> None:
        self.pending_focus = int(value)

    def set_autofocus(self, on: bool) -> None:
        self.pending_af = 1 if on else 0

    def set_exposure(self, value: float) -> None:
        self.pending_exposure = float(value)

    def run(self):
        t_last = time.perf_counter()
        n = 0
        while self.running:
            ok, frame = self.cap.read()
            if not ok or frame is None:
                self.read_errors += 1
                time.sleep(0.005)
                continue
            if n % 3 == 0:
                mean, clip = frame_stats(frame)
                self.brightness = mean
                self.clip = clip
                if clip > CLIP_LIMIT or mean > 150.0:
                    frame = tone_map(frame, mean, clip)
                    self.tone_on = True
                else:
                    self.tone_on = False
            with self.lock:
                self.frame = frame
                self.seq += 1
            n += 1
            now = time.perf_counter()
            if now - t_last >= 1.0:
                self.fps = n / (now - t_last)
                n = 0
                t_last = now

    def latest(self):
        with self.lock:
            return self.seq, self.frame

    def stop(self):
        self.running = False
        self.join(timeout=1.5)


class CameraApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("USB 摄像头拍照 v%s" % APP_VERSION)
        self.root.configure(bg=BG)
        self.root.resizable(True, True)
        self.s = max(1.0, self.root.winfo_fpixels("1i") / 96.0)   # DPI 缩放系数
        self.root.geometry("%dx%d" % (self.sx(CANVAS_W + 322),
                                      self.sx(CANVAS_H + 55)))
        self.root.minsize(self.sx(640), self.sx(400))
        self.fullscreen = False
        self.panel_visible = True
        self._canvas_size = (CANVAS_W, CANVAS_H)

        self.cap = None
        self.reader = None
        self.index = 0
        self.api_name = "-"
        self.last_seq = -1
        self.last_frame = None
        self.photo_img = None
        self.video_item = None
        self.mirror = False   # v1.6.4：默认不镜像，按 M 可切换
        self.count = 0
        self.last_path = ""
        self.delay_ms = 0

        self.size_text = "-"
        self.ui_fps = 0.0
        self._ui_n = 0
        self._ui_t = time.perf_counter()
        self._render_ms = 0.0
        self._sharp_now = 0.0
        self._next_due = time.perf_counter()

        self.focus_value, self.manual_focus = load_focus_config()
        self.focus_value = quantize_focus(self.focus_value)
        self.settings = load_settings()
        self.photo_dir = self.settings["photo_dir"]
        self.autofocus = bool(self.settings["autofocus"])
        self.exposure_ev = float(self.settings.get("brightness_ev", DEFAULT_EXPOSURE))
        self.manual_exp = bool(self.settings.get("brightness_manual", False))
        self.auto_exp = AUTO_EXPOSURE and not self.manual_exp
        self._exp_pending = None
        self.bindings = dict(self.settings.get("bindings") or DEFAULT_BINDINGS)
        self._bound_specs = set()       # v1.8.12：上一轮实际绑定的键，用于清空时解绑
        self._bind_rows = {}
        self._bind_win = None
        if self.autofocus:
            self.manual_focus = False
        self.manual_focus = True   # v1.4：取消自动对焦选项，始终手动锁定
        self._focus_pending_apply = None
        self._focus_apply_job = None
        self._focus_last_apply = 0.0
        self._af_locked = False
        self._save_job = None
        self._calibrating = False
        self._progress_msg = ""
        self._flash_item = None
        self._flash_job = None
        self._countdown_job = None
        self._countdown_left = 0
        self._stats_job = None
        self._closed = False
        self._switching = False
        self._cam_names = None
        self._cam_count = 0
        self._other_indices = None
        self._probe_time = 0.0
        self._toast = None

        self._setup_style()
        self._build_ui()
        self._bind_keys()

        self.root.after(50, self._start_camera)
        self.root.after(FRAME_MS, self._tick)
        self.root.after(600, self._auto_exposure_tick)
        self.root.after(1200, self._autofocus_watch)
        self.root.after(2000, self._print_stats)

    def sx(self, px):
        """按 DPI 把设计用的像素换算成实际像素。"""
        return int(round(px * self.s))

    def _camera_set(self, prop, value):
        """在主线程设置相机参数（采集线程里设 C922 会「接受但不执行」）。"""
        if self.cap is None:
            return False
        try:
            return bool(self.cap.set(prop, float(value)))
        except Exception as exc:
            print("设置相机参数失败: %r" % (exc,), flush=True)
            return False

    def _save_settings(self):
        try:
            with open(SETTINGS_FILE, "w", encoding="utf-8") as fh:
                json.dump({"photo_dir": self.photo_dir,
                           "autofocus": bool(self.autofocus),
                           "bindings": dict(self.bindings),
                           "brightness_ev": float(self.exposure_ev
                                                  if self.exposure_ev is not None
                                                  else DEFAULT_EXPOSURE),
                           "brightness_manual": bool(getattr(self, "manual_exp", False))},
                          fh)
        except Exception as exc:
            print("保存设置失败: %r" % (exc,), flush=True)

    def _apply_autofocus(self, enabled):
        """开关自动对焦：打开时锁住焦距滑杆，关闭时恢复手动焦距。"""
        self.autofocus = bool(enabled)
        self.manual_focus = not self.autofocus
        if enabled:
            try:
                self._manual_box.pack_forget()      # 隐藏滑杆+校准按钮
            except Exception:
                pass
            self._af_locked = False
            self._af_on = False
            self._ensure_autofocus()
            self._af_best = 0.0
            self._af_weak_since = 0.0
            self.root.after(150, self._kick_autofocus)   # 先给一次“重新对焦”
            self._flash_msg("已开启自动对焦", 2500)
        else:
            try:
                self._manual_box.pack(fill="x", before=self._sharp_row)
            except Exception:
                pass
            self._af_on = False
            self._af_locked = False
            self._apply_focus(self.focus_value)
            self._flash_msg("已切回手动对焦", 2500)
        try:
            self.sharp_label.configure(text=self._sharp_text())
        except Exception:
            pass
        self._save_settings()
        self._status()

    def _choose_photo_dir(self):
        from tkinter import filedialog
        picked = filedialog.askdirectory(
            title="选择照片保存位置", initialdir=self.photo_dir,
            mustexist=False)
        if not picked:
            return
        picked = os.path.normpath(picked)
        try:
            os.makedirs(picked, exist_ok=True)
        except Exception as exc:
            messagebox.showwarning("无法使用该目录", "%s\n\n%r" % (picked, exc))
            return
        self.photo_dir = picked
        self._save_settings()
        if getattr(self, "_dir_label", None) is not None:
            self._dir_label.configure(text=self.photo_dir)
        self._flash_msg("照片将保存到：%s" % self.photo_dir, 4000)

    def _reset_photo_dir(self):
        self.photo_dir = DEFAULT_PHOTO_DIR
        try:
            os.makedirs(self.photo_dir, exist_ok=True)
        except Exception:
            pass
        self._save_settings()
        if getattr(self, "_dir_label", None) is not None:
            self._dir_label.configure(text=self.photo_dir)
        self._flash_msg("已恢复默认保存位置", 2500)

    def _apply_focus(self, value):
        if self.cap is None:
            return
        if getattr(self, "autofocus", False):
            # 自动对焦期间绝不能写 FOCUS，否则相机会被拉回固定焦距、不再自动对焦
            self._ensure_autofocus()
            return
        if not self._af_locked:
            # 只在首次（或换摄像头后）锁一次自动对焦，省掉每次拖动的额外命令
            self._camera_set(cv2.CAP_PROP_AUTOFOCUS, 0)
            self._af_locked = True
        ok = self._camera_set(cv2.CAP_PROP_FOCUS, value)
        self._focus_writes = getattr(self, "_focus_writes", 0) + 1
        if self.reader is not None:
            self.reader.focus_ok = ok
            self.reader.focus_applied = int(value) if ok else None

    def _ensure_autofocus(self):
        """确保相机处于自动对焦状态（幂等，设置一次就记住）。"""
        if self.cap is None or not getattr(self, "autofocus", False):
            return
        if getattr(self, "_af_on", False):
            return
        self._camera_set(cv2.CAP_PROP_AUTOFOCUS, 1)
        self._af_on = True

    def _kick_autofocus(self):
        """边缘场景：相机卡住不再对焦时，先关再开一次自动对焦逼它重新走一遍。"""
        if self.cap is None or not getattr(self, "autofocus", False):
            return
        self._camera_set(cv2.CAP_PROP_AUTOFOCUS, 0)
        self.root.after(120, lambda: self._camera_set(cv2.CAP_PROP_AUTOFOCUS, 1))
        self._af_on = True
        self._af_kick_ts = time.time()

    def _apply_exposure(self, value):
        if self.cap is None:
            return
        ok = self._camera_set(cv2.CAP_PROP_EXPOSURE, value)
        if self.reader is not None:
            self.reader.exposure_ok = ok
            self.reader.exposure_applied = float(value) if ok else None
        # C922 换曝光后会把焦距复位：手动模式补一次焦距，自动模式重新声明自动对焦
        if getattr(self, "autofocus", False):
            self._af_on = False
            self.root.after(120, self._ensure_autofocus)
        else:
            self.root.after(120, lambda v=self.focus_value: self._apply_focus(v))

    # ---------- 亮度（曝光） ----------
    def _refresh_exposure_ui(self, reset_scale=True):
        if getattr(self, "exp_scale", None) is None:
            return
        ev = self.exposure_ev if self.exposure_ev is not None else DEFAULT_EXPOSURE
        # ttk.Scale.set() 会触发 command 回调，用 busy 标记避免自己把自己的模式改回去
        self._exp_ui_busy = True
        try:
            if reset_scale:
                self.exp_scale.set(ev)
        except Exception:
            pass
        finally:
            self._exp_ui_busy = False
        self.exp_label.configure(text="%.1f" % ev)
        if getattr(self, "manual_exp", False):
            self.exp_hint.configure(text="手动")
            self.exp_auto_btn.configure(text="自动", state="normal")
        else:
            self.exp_hint.configure(text="自动压暗")
            self.exp_auto_btn.configure(text="已自动", state="disabled")

    def _on_exposure_scale(self, value):
        """拖动亮度滑杆：接管曝光，关掉自动压暗。"""
        if getattr(self, "_exp_ui_busy", False):
            return                  # 程序内部 set 滑杆，不算用户拖动
        try:
            ev = round(float(value) * 2.0) / 2.0
        except Exception:
            return
        ev = max(EXPOSURE_MIN, min(EXPOSURE_MAX, ev))
        self.exp_label.configure(text="%.1f" % ev)
        if self._exp_pending is not None and abs(ev - self._exp_pending) < 0.24:
            return                  # 同一个值不重复下发
        self._exp_pending = ev
        self.exposure_ev = ev
        self.manual_exp = True
        self.auto_exp = False
        self._apply_exposure(ev)
        self._save_settings()
        # 拖动过程中不要回写滑杆，否则会和鼠标拉扯
        self._refresh_exposure_ui(reset_scale=False)
        self._status()

    def _set_exp_auto(self, event=None):
        """交还给自动压暗。"""
        self.manual_exp = False
        self.auto_exp = AUTO_EXPOSURE
        self._exp_pending = None
        self._save_settings()
        self._refresh_exposure_ui()
        self._flash_msg("亮度已交给自动压暗", 2500)
        self._status()

    # ---------- 样式 ----------
    def _setup_style(self):
        style = ttk.Style()
        try:
            style.theme_use("clam")
        except Exception:
            pass
        style.configure("Primary.TButton", font=("Microsoft YaHei", 13, "bold"),
                        padding=(8, 10))
        style.map("Primary.TButton",
                  background=[("active", "#37a86a"), ("!active", ACCENT)],
                  foreground=[("active", "#ffffff"), ("!active", "#ffffff")])
        style.configure("Tool.TButton", font=("Microsoft YaHei", 9), padding=(4, 4))
        style.configure("Calib.TButton", font=("Microsoft YaHei", 9), padding=(4, 4))
        style.configure("TCombobox", padding=(4, 2))

    # ---------- 界面 ----------
    def _section(self, parent, title):
        """右侧一张卡片：标题 + 内容区，返回内容区控件。"""
        card = tk.Frame(parent, bg=CARD, bd=0, highlightthickness=0)
        card.pack(fill="x", pady=(0, 4))
        tk.Label(card, text=title, bg=CARD, fg=MUTED, anchor="w",
                 font=("Microsoft YaHei", 9, "bold")).pack(fill="x", padx=10,
                                                           pady=(6, 2))
        body = tk.Frame(card, bg=CARD)
        body.pack(fill="x", padx=10, pady=(0, 8))
        return body

    def _build_ui(self):
        self.wrap = wrap = tk.Frame(self.root, bg=BG)
        wrap.pack(fill="both", expand=True)

        left = tk.Frame(wrap, bg=BG)
        left.grid(row=0, column=0, sticky="nsew")
        self.right = right = tk.Frame(wrap, bg=BG, width=self.sx(286))
        right.grid(row=0, column=1, sticky="nsew", padx=(10, 10), pady=(10, 0))
        right.pack_propagate(False)
        wrap.grid_rowconfigure(0, weight=1)
        wrap.grid_columnconfigure(0, weight=1)
        wrap.grid_columnconfigure(1, minsize=self.sx(286))

        # 底部固定项先 pack，免得被上方内容挤掉
        ttk.Button(right, text="退出（Esc）", style="Tool.TButton",
                   command=self.close, takefocus=0).pack(side="bottom",
                                                         fill="x", pady=(6, 10))
        ttk.Button(right, text="设置", style="Tool.TButton",
                   command=self.open_settings, takefocus=0).pack(
            side="bottom", fill="x", pady=(6, 0))
        tk.Label(right, text="照片保存位置：照片\\当天日期\\", bg=BG, fg=MUTED,
                 anchor="w", font=("Microsoft YaHei", 8)).pack(side="bottom",
                                                              fill="x")

        # --- 拍照 ---
        body = self._section(right, "拍照")
        ttk.Button(body, text="拍照（空格键）", style="Primary.TButton",
                   command=self.on_capture, takefocus=0).pack(fill="x")
        row = tk.Frame(body, bg=CARD)
        row.pack(fill="x", pady=(6, 0))
        tk.Label(row, text="延时", bg=CARD, fg=TEXT,
                 font=("Microsoft YaHei", 9)).pack(side="left")
        self.delay_var = tk.StringVar(value="无延时")
        self.delay_box = ttk.Combobox(
            row, textvariable=self.delay_var, width=7, state="readonly",
            values=["无延时", "3 秒", "5 秒", "10 秒"])
        self.delay_box.pack(side="left", padx=6)
        self.delay_box.bind("<<ComboboxSelected>>", self._on_delay_change)
        tk.Label(row, text="倒计时中再按空格取消", bg=CARD, fg=MUTED,
                 font=("Microsoft YaHei", 8)).pack(side="left")

        # --- 对焦 ---
        body = self._section(right, "对焦")
        self._manual_box = tk.Frame(body, bg=CARD)
        self._manual_box.pack(fill="x")
        row = tk.Frame(self._manual_box, bg=CARD)
        row.pack(fill="x")
        tk.Label(row, text="焦距", bg=CARD, fg=TEXT,
                 font=("Microsoft YaHei", 9)).pack(side="left")
        self.focus_scale = ttk.Scale(row, from_=0, to=FOCUS_MAX, orient="horizontal",
                                     length=self.sx(150),
                                     command=self._on_focus_scale)
        self.focus_scale.pack(side="left", padx=6)
        self.focus_label = tk.Label(row, text=str(self.focus_value), width=3, bg=CARD,
                                    fg="#9fe3a0", font=("Consolas", 10, "bold"))
        self.focus_label.pack(side="left")
        self.focus_scale.set(self.focus_value)
        if getattr(self, "autofocus", False):
            try:
                self.focus_scale.configure(state="disabled")
            except Exception:
                pass
        self.calib_btn = ttk.Button(self._manual_box, text="自动校准对焦（F）",
                                    style="Calib.TButton",
                                    command=self.auto_focus, takefocus=0)
        self.calib_btn.pack(fill="x", pady=(6, 0))
        self._sharp_row = row = tk.Frame(body, bg=CARD)
        row.pack(fill="x", pady=(6, 0))
        self.sharp_label = tk.Label(row, text="清晰度 -", bg=CARD, fg="#ffd75e",
                                    font=("Microsoft YaHei", 9))
        self.sharp_label.pack(side="left")

        # --- 画面（亮度）---
        body = self._section(right, "画面")
        row = tk.Frame(body, bg=CARD)
        row.pack(fill="x")
        tk.Label(row, text="亮度", bg=CARD, fg=TEXT,
                 font=("Microsoft YaHei", 9)).pack(side="left")
        self.exp_scale = ttk.Scale(row, from_=EXPOSURE_MIN, to=EXPOSURE_MAX,
                                   orient="horizontal", length=self.sx(150),
                                   command=self._on_exposure_scale)
        self.exp_scale.pack(side="left", padx=6)
        self.exp_label = tk.Label(row, text="", width=5, bg=CARD, fg="#9fe3a0",
                                  font=("Consolas", 10, "bold"))
        self.exp_label.pack(side="left")
        row = tk.Frame(body, bg=CARD)
        row.pack(fill="x", pady=(6, 0))
        self.exp_auto_btn = ttk.Button(row, text="自动", style="Tool.TButton",
                                       command=self._set_exp_auto, takefocus=0)
        self.exp_auto_btn.pack(side="left")
        self.exp_hint = tk.Label(row, text="", bg=CARD, fg=MUTED,
                                 font=("Microsoft YaHei", 8))
        self.exp_hint.pack(side="left", padx=6)
        self._refresh_exposure_ui()

        # --- 工具 ---
        body = self._section(right, "工具")

        def tool(text, cmd):
            b = ttk.Button(body, text=text, style="Tool.TButton", command=cmd,
                           takefocus=0)
            b.pack(fill="x", pady=(0, 2))
            return b

        tool("镜像（M）", self.toggle_mirror)
        tool("照片文件夹（O）", self.open_folder)

        # --- 左侧：状态行（底部先 pack）+ 可伸缩画布 ---
        self.status = tk.Label(left, text="", bg=BG, fg=MUTED, anchor="w",
                               font=("Microsoft YaHei", 9))
        self.status.pack(side="bottom", fill="x", pady=(8, 8), padx=12)
        self.canvas = tk.Canvas(left, width=self.sx(CANVAS_W),
                                height=self.sx(CANVAS_H), bg="#000000",
                                highlightthickness=0, bd=0)
        self.canvas.pack(side="top", fill="both", expand=True, padx=10, pady=(10, 0))
        self.placeholder = self.canvas.create_text(
            self.sx(CANVAS_W) // 2, self.sx(CANVAS_H) // 2,
            text="正在打开摄像头…",
            fill="#dddddd", font=("Microsoft YaHei", 14))
        # 收起/展开控制栏的开关：24×24 小图标，尽量不挡画面
        self.panel_btn = tk.Button(
            self.canvas, text="\u25c0", command=self.toggle_panel,
            bg="#2b2b2b", fg="#d0d0d0", activebackground="#3d3d3d",
            activeforeground="#ffffff", bd=0, padx=0, pady=0, cursor="hand2",
            font=("Microsoft YaHei", 9, "bold"), takefocus=0,
            width=2, height=1, relief="flat", overrelief="flat")
        self.panel_btn.place(relx=1.0, x=-self.sx(8), y=self.sx(6), anchor="ne")
        self.canvas.bind("<Configure>", self._on_canvas_configure, add="+")
        self._status()

    KEY_ACTIONS = {
        "capture": "on_capture",
        "mirror": "toggle_mirror",
        "open_folder": "open_folder",
        "autofocus": "auto_focus",
        "fullscreen": "toggle_fullscreen",
        "panel": "toggle_panel",
        "exit": "on_escape",
    }

    def _key_label(self, spec):
        if not spec:
            return "（无）"
        if spec == "space":
            return "空格"
        if spec.startswith("Control-"):
            return "Ctrl+" + spec.split("-", 1)[1].upper()
        if spec == "Escape":
            return "Esc"
        if len(spec) == 1:
            return spec.upper()
        return spec

    @staticmethod
    def _key_spec(event):
        """把按键事件规整成内部键名；返回 None 表示不支持。"""
        ks = getattr(event, "keysym", "")
        if not ks or ks in ("Control_L", "Control_R", "Shift_L", "Shift_R",
                            "Alt_L", "Alt_R", "Super_L", "Super_R",
                            "Caps_Lock", "Num_Lock"):
            return None
        base = ks.lower() if len(ks) == 1 else ks
        ctrl = bool(getattr(event, "state", 0) & 0x4)
        if ctrl and (len(base) == 1 or base == "space"):
            spec = "Control-" + base
        else:
            spec = base
        return spec if _KEY_RE.match(spec) else None

    def _unbind_spec(self, spec):
        """解除一个键的所有绑定（含大小写变体）。"""
        if not spec:
            return
        for s in {spec, spec.upper() if len(spec) == 1 else spec}:
            try:
                self.root.bind_all("<%s>" % s, "")
            except Exception:
                pass

    def _apply_bindings(self):
        # 先解绑上一轮实际绑过的键 + 全部默认键；否则清空某个动作后，旧键仍然会触发
        for spec in getattr(self, "_bound_specs", set()):
            self._unbind_spec(spec)
        self._bound_specs = set()
        for spec in DEFAULT_BINDINGS.values():
            self._unbind_spec(spec)
        for action, method_name in self.KEY_ACTIONS.items():
            spec = self.bindings.get(action, DEFAULT_BINDINGS[action])
            if not spec:
                continue            # 清空后不绑定任何键
            handler = getattr(self, method_name, None)
            if handler is None:
                continue
            try:
                self.root.bind_all("<%s>" % spec, handler)
                if len(spec) == 1:
                    self.root.bind_all("<%s>" % spec.upper(), handler)
                self._bound_specs.add(spec)
            except Exception as exc:
                print("绑定快捷键失败 %s: %r" % (spec, exc), flush=True)

    def _bind_keys(self):
        self._apply_bindings()

    def _set_binding(self, action, spec):
        """改一个动作的快捷键；spec 传空字符串表示「设为无」。返回 (是否成功, 说明)。"""
        if action not in DEFAULT_BINDINGS:
            return False, "未知动作"
        label = ACTION_LABELS.get(action, action)
        if not spec:
            if action not in CLEARABLE_ACTIONS:
                return False, "「%s」必须保留一个键，不能清空" % label
            self.bindings[action] = ""
            self._apply_bindings()
            self._save_settings()
            self._refresh_binding_rows()
            return True, "已清除「%s」的快捷键（现为无）" % label
        if not _KEY_RE.match(spec):
            return False, "这个键不支持，请换字母/数字/F 键/方向键/空格/Ctrl+字母"
        for other, cur in self.bindings.items():
            if other != action and cur == spec:
                return False, "已被「%s」占用" % ACTION_LABELS.get(other, other)
        self.bindings[action] = spec
        self._apply_bindings()
        self._save_settings()
        self._refresh_binding_rows()
        return True, "「%s」已改为 %s" % (ACTION_LABELS.get(action, action),
                                        self._key_label(spec))

    def _reset_bindings(self):
        self.bindings = dict(DEFAULT_BINDINGS)
        self._apply_bindings()
        self._save_settings()
        self._refresh_binding_rows()
        self._flash_msg("快捷键已恢复默认", 2500)

    def ask_binding(self, action):
        """弹一个 5 秒倒计时的小窗，捕获用户按下的键。"""
        if self._bind_win is not None:
            return "break"
        parent = getattr(self, "_settings_win", None) or self.root
        win = tk.Toplevel(parent)
        win.title("按下新快捷键")
        win.configure(bg=BG)
        win.transient(parent)
        win.resizable(False, False)
        tk.Label(win, text="请按下「%s」的新快捷键"
                          % ACTION_LABELS.get(action, action),
                 bg=BG, fg=TEXT, font=("Microsoft YaHei", 12, "bold")).pack(
            padx=26, pady=(18, 4))
        tk.Label(win, text=("5 秒内无操作自动取消；按 Esc 取消；按 Delete 清除"
                            if action in CLEARABLE_ACTIONS
                            else "5 秒内无操作自动取消；按 Esc 取消"),
                 bg=BG, fg=MUTED, font=("Microsoft YaHei", 9)).pack(
            padx=26, pady=(0, 10))
        if action in CLEARABLE_ACTIONS:
            ttk.Button(win, text="清除快捷键（设为无）", style="Tool.TButton",
                       command=lambda: do_clear(), takefocus=0).pack(
                padx=26, pady=(0, 16))
        else:
            tk.Label(win, text="「退出」必须保留一个键，不能清空",
                     bg=BG, fg=MUTED, font=("Microsoft YaHei", 9)).pack(
                padx=26, pady=(0, 16))
        state = {"done": False}

        def finish(msg=None):
            if state["done"]:
                return
            state["done"] = True
            try:
                win.destroy()
            except Exception:
                pass
            self._bind_win = None
            if msg:
                self._flash_msg(msg, 3000)

        def do_clear():
            if state["done"]:
                return
            ok, msg = self._set_binding(action, "")
            if ok:
                finish(msg)
            else:
                messagebox.showwarning("无法清空", msg, parent=win)
                finish()

        def on_key(event):
            if state["done"]:
                return "break"
            if event.keysym == "Escape":
                finish("已取消修改快捷键")
                return "break"
            if event.keysym in ("Delete", "BackSpace"):
                if action in CLEARABLE_ACTIONS:
                    do_clear()
                else:
                    messagebox.showwarning(
                        "不能清空", "「退出」必须保留一个键，请按其他键",
                        parent=win)
                return "break"
            spec = self._key_spec(event)
            if spec is None:
                return "break"
            ok, msg = self._set_binding(action, spec)
            if ok:
                finish(msg)
            else:
                messagebox.showwarning("快捷键冲突", msg + "，请重新点「修改」",
                                       parent=win)
                finish()
            return "break"

        win.bind("<KeyPress>", on_key)
        win.protocol("WM_DELETE_WINDOW", lambda: finish())
        win.after(5000, lambda: finish("改键超时，已取消"))
        win.update_idletasks()
        x = parent.winfo_rootx() + (parent.winfo_width() - win.winfo_width()) // 2
        y = parent.winfo_rooty() + (parent.winfo_height() - win.winfo_height()) // 2
        win.geometry("+%d+%d" % (max(0, x), max(0, y)))
        win.focus_force()
        self._bind_win = win
        return "break"

    def _refresh_binding_rows(self):
        for action, label in getattr(self, "_bind_rows", {}).items():
            try:
                label.configure(text=self._key_label(
                    self.bindings.get(action, DEFAULT_BINDINGS[action])))
            except Exception:
                pass

    # ---------- 全屏 / 面板 ----------
    def toggle_fullscreen(self, event=None):
        self.fullscreen = not self.fullscreen
        try:
            if self.fullscreen:
                self._win_state = self.root.geometry()
                # 本进程是 DPI 非感知的，-fullscreen 会让窗口按物理像素放大后
                # 左上角只铺满一部分；改成「无边框 + 铺满逻辑屏幕」最稳
                self.root.overrideredirect(True)
                self.root.geometry("%dx%d+0+0" % (self.root.winfo_screenwidth(),
                                                  self.root.winfo_screenheight()))
            else:
                self.root.overrideredirect(False)
                geo = getattr(self, "_win_state", None)
                if geo:
                    self.root.geometry(geo)
        except Exception:
            try:
                self.root.attributes("-fullscreen", self.fullscreen)
            except Exception:
                pass
        self._status()
        return "break"

    def _system_camera_names(self):
        """读系统设备名（失败就返回空列表，界面退回「摄像头 #N」）。"""
        if self._cam_names is not None:
            return self._cam_names
        names = []
        try:
            flags = 0x08000000   # CREATE_NO_WINDOW
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command",
                 "Get-PnpDevice -Class Camera,Image -Status OK | "
                 "Select-Object -ExpandProperty FriendlyName"],
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, timeout=8, creationflags=flags,
                text=True, encoding="utf-8", errors="ignore")
            names = [ln.strip() for ln in (proc.stdout or "").splitlines()
                     if ln.strip()]
        except Exception as exc:
            print("读取摄像头名称失败: %r" % (exc,), flush=True)
        self._cam_names = names
        return names

    def scan_cameras(self):
        """探测可用摄像头，返回 [(序号, 显示名)]；当前在用的直接算可用。"""
        names = self._system_camera_names()
        found = []
        for idx in range(MAX_INDEX):
            ok = (idx == self.index) or self._probe_index(idx)
            if not ok:
                continue
            label = names[idx] if idx < len(names) else "摄像头 #%d" % idx
            suffix = "（使用中）" if idx == self.index else ""
            found.append((idx, "#%d  %s%s" % (idx, label, suffix)))
        return found

    def switch_to(self, idx):
        """直接切到指定序号的摄像头（先开新的成功再关旧的）。"""
        if self._closed or idx == self.index or self._switching:
            return "break"
        self._switching = True
        try:
            cap, frame, name = self._open_camera(idx)
            if cap is None:
                self._flash_msg("摄像头 #%d 打不开，请检查连接" % idx, 3000)
                return "break"
            self._release_camera()
            self._attach_camera(cap, frame, name, idx)
            self._flash_msg("已切换到摄像头 #%d" % idx, 2500)
        finally:
            self._switching = False
        return "break"

    def _fill_camera_list(self):
        for child in self._cam_list_frame.winfo_children():
            child.destroy()
        devices = self.scan_cameras()
        self._cam_count = len(devices)
        if not devices:
            tk.Label(self._cam_list_frame, text="（没有检测到摄像头）", bg=BG,
                     fg="#dd7777", font=("Microsoft YaHei", 9)).pack(anchor="w")
            return
        for idx, label in devices:
            ttk.Radiobutton(self._cam_list_frame, text=label, value=idx,
                            variable=self._cam_var, takefocus=0,
                            command=lambda i=idx: self.switch_to(i)).pack(anchor="w")

    def _refresh_camera_list(self):
        self._cam_names = None
        self._cam_var.set(self.index)
        self._fill_camera_list()
        self._flash_msg("摄像头已重新扫描：%d 个" % getattr(self, "_cam_count", 0), 2500)

    def _close_settings(self, event=None):
        self._next_due = time.perf_counter()
        win = getattr(self, "_settings_win", None)
        if win is not None:
            try:
                win.destroy()
            except Exception:
                pass
        self._settings_win = None
        self._cam_names = None
        return "break"

    def open_settings(self, event=None):
        """打开设置窗口（当前只有占位说明，后续往里加选项）。"""
        win = getattr(self, "_settings_win", None)
        if win is not None:
            try:
                if win.winfo_exists():
                    win.lift()
                    win.focus_force()
                    return "break"
            except Exception:
                pass
        win = tk.Toplevel(self.root)
        win.title("设置")
        win.configure(bg=BG)
        win.resizable(False, False)
        win.transient(self.root)
        body = tk.Frame(win, bg=BG, padx=16, pady=14)
        body.pack(fill="both", expand=True)
        tk.Label(body, text="设置", bg=BG, fg=TEXT, anchor="w",
                 font=("Microsoft YaHei", 12, "bold")).pack(fill="x")
        tk.Label(body, text="摄像头", bg=BG, fg=MUTED, anchor="w",
                 font=("Microsoft YaHei", 10, "bold")).pack(fill="x", pady=(8, 2))
        self._cam_list_frame = tk.Frame(body, bg=BG)
        self._cam_list_frame.pack(fill="x")
        self._cam_var = tk.IntVar(value=self.index)
        self._fill_camera_list()
        ttk.Button(body, text="重新扫描", style="Tool.TButton",
                   command=self._refresh_camera_list, takefocus=0).pack(
            anchor="w", pady=(6, 0))

        tk.Label(body, text="照片保存位置", bg=BG, fg=MUTED, anchor="w",
                 font=("Microsoft YaHei", 10, "bold")).pack(fill="x", pady=(12, 2))
        self._dir_label = tk.Label(body, text=self.photo_dir, bg=BG, fg="#bbbbbb",
                                   anchor="w", justify="left",
                                   font=("Microsoft YaHei", 9), wraplength=420)
        self._dir_label.pack(fill="x")
        dir_row = tk.Frame(body, bg=BG)
        dir_row.pack(fill="x", pady=(4, 0))
        ttk.Button(dir_row, text="选择文件夹…", style="Tool.TButton",
                   command=self._choose_photo_dir, takefocus=0).pack(side="left")
        ttk.Button(dir_row, text="恢复默认", style="Tool.TButton",
                   command=self._reset_photo_dir, takefocus=0).pack(side="left",
                                                                     padx=(6, 0))

        tk.Label(body, text="对焦", bg=BG, fg=MUTED, anchor="w",
                 font=("Microsoft YaHei", 10, "bold")).pack(fill="x", pady=(12, 2))
        self._af_var = tk.BooleanVar(value=bool(self.autofocus))
        ttk.Checkbutton(body, text="自动对焦",
                        variable=self._af_var, takefocus=0,
                        command=lambda: self._apply_autofocus(self._af_var.get())).pack(anchor="w")
        tk.Label(body, text=("选中的摄像头会立刻切换；照片目录选完立即生效。\n\n"
                             "后续可加：启动时自动校准、默认镜像/延时、预览分辨率。"),
                 bg=BG, fg="#bbbbbb", justify="left", anchor="w",
                 font=("Microsoft YaHei", 9)).pack(fill="x", pady=(10, 12))
        tk.Label(body, text="快捷键", bg=BG, fg=MUTED, anchor="w",
                 font=("Microsoft YaHei", 10, "bold")).pack(fill="x", pady=(10, 4))
        keys_box = tk.Frame(body, bg=BG)
        keys_box.pack(fill="x")
        self._bind_rows = {}
        for action in DEFAULT_BINDINGS:
            row = tk.Frame(keys_box, bg=BG)
            row.pack(fill="x", pady=1)
            tk.Label(row, text=ACTION_LABELS[action], bg=BG, fg=TEXT, width=16,
                     anchor="w", font=("Microsoft YaHei", 9)).pack(side="left")
            val = tk.Label(row, text=self._key_label(
                self.bindings.get(action, DEFAULT_BINDINGS[action])),
                bg=BG, fg="#9fe3a0", width=9, anchor="w",
                font=("Consolas", 10, "bold"))
            val.pack(side="left")
            ttk.Button(row, text="修改", style="Tool.TButton",
                       command=lambda a=action: self.ask_binding(a),
                       takefocus=0).pack(side="left", padx=(4, 0))
            self._bind_rows[action] = val
        ttk.Button(body, text="恢复默认快捷键", style="Tool.TButton",
                   command=self._reset_bindings, takefocus=0).pack(
            anchor="w", pady=(6, 0))
        ttk.Button(body, text="关闭", style="Tool.TButton",
                   command=self._close_settings).pack(side="bottom", anchor="e")
        self._next_due = time.perf_counter()
        win.bind("<Escape>", self._close_settings)
        win.protocol("WM_DELETE_WINDOW", self._close_settings)
        win.update_idletasks()
        x = self.root.winfo_rootx() + (self.root.winfo_width() - win.winfo_width()) // 2
        y = self.root.winfo_rooty() + (self.root.winfo_height() - win.winfo_height()) // 2
        win.geometry("+%d+%d" % (max(0, x), max(0, y)))
        self._settings_win = win
        return "break"

    def _drop_preview_item(self, keep_seq=False):
        """删掉旧画面，下一帧按新尺寸重画（绝不在这里跑事件循环，避免重入卡死）。"""
        item = getattr(self, "video_item", None)
        if item is not None:
            try:
                self.canvas.delete(item)
            except Exception:
                pass
        self.video_item = None
        if not keep_seq:
            self.last_seq = -1
        self._preview_cleared = True
        self._need_redraw = True

    def _on_canvas_configure(self, event=None):
        if self._closed:
            return
        size = (event.width, event.height) if event is not None else (
            self.canvas.winfo_width(), self.canvas.winfo_height())
        if size[0] < 3 or size[1] < 3:
            return
        size = self._safe_size(size)
        if size == getattr(self, "_canvas_size", None):
            return
        self._canvas_size = size
        self._drop_preview_item()
        # 去抖：拖动窗口时只记最后一次尺寸，稳定后再重画一帧
        job = getattr(self, "_resize_job", None)
        if job is not None:
            try:
                self.root.after_cancel(job)
            except Exception:
                pass
        self._resize_job = self.root.after(80, self._redraw_once)

    def _redraw_once(self):
        """按当前画布尺寸立刻重画一帧（自愈入口，可在任何时机安全调用）。"""
        self._resize_job = None
        if self._closed or self.reader is None:
            return
        _, frame = self.reader.latest()
        if frame is None:
            return
        size = (self.canvas.winfo_width(), self.canvas.winfo_height())
        if size[0] < 3 or size[1] < 3:
            return
        try:
            size = self._safe_size(size)
            self._canvas_size = size
            self._paint(frame, size)
        except Exception as exc:
            print("重绘失败: %r" % (exc,), flush=True)

    def _safe_size(self, size):
        """钳制尺寸：窗口最大化过渡期 Tk 可能报出几万像素，直接画会卡十几秒。"""
        sw = max(640, self.root.winfo_screenwidth())
        sh = max(480, self.root.winfo_screenheight())
        cw = max(64, min(int(size[0]), int(sw * 1.2)))
        ch = max(48, min(int(size[1]), int(sh * 1.2)))
        return cw, ch

    def _paint(self, frame, size):
        """把一帧画到画布上（统一入口，供 tick 与自愈重绘共用）。"""
        cw, ch = self._safe_size(size)
        self.photo_img = frame_to_photo(self.root, frame, self.mirror, cw, ch)
        if self.video_item is None or not self.canvas.find_withtag("preview"):
            self.video_item = self.canvas.create_image(
                cw // 2, ch // 2, image=self.photo_img, tags="preview")
        else:
            self.canvas.coords(self.video_item, cw // 2, ch // 2)
            self.canvas.itemconfigure(self.video_item, image=self.photo_img)
        self._need_redraw = False

    def toggle_panel(self, event=None):
        self.panel_visible = not self.panel_visible
        if self.panel_visible:
            self.right.grid()
            self.wrap.grid_columnconfigure(1, minsize=self.sx(286))
            self.panel_btn.configure(text="\u25c0")
        else:
            self.right.grid_remove()
            self.wrap.grid_columnconfigure(1, minsize=0)
            self.panel_btn.configure(text="\u25b6")
        self.root.after_idle(self._on_canvas_configure)
        self.root.after(120, self._redraw_once)
        return "break"

    def on_escape(self, event=None):
        if self.fullscreen:
            self.toggle_fullscreen()
        else:
            self.close()

    def _sharp_text(self, value=None):
        v = self._sharp_now if value is None else value
        if getattr(self, "autofocus", False):
            return "清晰度 %.0f · 自动对焦中" % v
        return "清晰度 %.0f · 越大越清楚" % v

    def _flash_msg(self, text, ms=3000):
        """在左下角状态行临时显示一条提示，几秒后自动恢复。"""
        self._toast = (text, time.time() + ms / 1000.0)
        self.status.configure(text=text)

    def _status(self):
        toast = getattr(self, "_toast", None)
        if toast and time.time() < toast[1]:
            self.status.configure(text=toast[0])
            if getattr(self, "sharp_label", None) is not None:
                self.sharp_label.configure(text=self._sharp_text())
            return
        collect = self.reader.fps if self.reader is not None else 0.0
        if getattr(self, "_calibrating", False) and self._progress_msg:
            self.status.configure(text=self._progress_msg)
        else:
            text = ("◆ %s · 采集 %.1f · 预览 %.1f fps · 已拍 %d 张 · 镜像 %s"
                    % (self.size_text, collect, self.ui_fps, self.count,
                       "开" if self.mirror else "关"))
            if self.exposure_ev is not None:
                text += " · 曝光 %.1f%s" % (
                    self.exposure_ev, "" if self.auto_exp else "（手动）")
            if self.last_path:
                text += " · 刚拍 %s" % os.path.basename(self.last_path)
            self.status.configure(text=text)
        if getattr(self, "sharp_label", None) is not None:
            self.sharp_label.configure(text=self._sharp_text())

    # ---------- 曝光（自动压暗）----------
    def _autofocus_watch(self):
        """自动对焦看门狗：画面长时间发虚（远近景切换后没重新合焦）就重启一次自动对焦。"""
        if self._closed:
            return
        try:
            if getattr(self, "autofocus", False) and self.reader is not None:
                sharp = self._sharp_now
                if sharp > getattr(self, "_af_best", 0.0):
                    self._af_best = sharp
                best = getattr(self, "_af_best", 0.0)
                now = time.time()
                if best > 30 and sharp < best * 0.35:
                    if not self._af_weak_since:
                        self._af_weak_since = now
                    elif now - self._af_weak_since > 1.2:
                        self._kick_autofocus()
                        self._af_weak_since = 0.0
                        self._af_best = sharp
                else:
                    self._af_weak_since = 0.0
        finally:
            self.root.after(700, self._autofocus_watch)

    def _auto_exposure_tick(self):
        if self._closed:
            return
        try:
            if self.reader is not None and self.auto_exp:
                mean, clip = self.reader.brightness, self.reader.clip
                if mean >= 0:
                    cur = self.exposure_ev if self.exposure_ev is not None else -5.0
                    new = cur
                    if clip > CLIP_LIMIT:
                        new = cur - max(EXPOSURE_SLEW, min(3.0, clip / 3.0))
                    elif mean > EXPOSURE_HI:
                        new = cur - EXPOSURE_SLEW
                    elif mean < EXPOSURE_LO:
                        new = cur + EXPOSURE_SLEW
                    new = max(EXPOSURE_MIN, min(EXPOSURE_MAX, new))
                    if abs(new - cur) >= EXPOSURE_SLEW * 0.5:
                        self.exposure_ev = new
                        self._apply_exposure(new)
                        self._refresh_exposure_ui()
                        self._status()
        finally:
            self.root.after(400, self._auto_exposure_tick)

    # ---------- 对焦 ----------
    def _on_focus_scale(self, value):
        v = quantize_focus(value)
        self.focus_label.configure(text=str(v))
        if v == self._focus_pending_apply or (v == self.focus_value
                                              and self._focus_pending_apply is None):
            return          # 同一个值不重复下发（去重）
        self._focus_pending_apply = v
        if self._focus_apply_job is not None:
            return          # 已有排队的下发任务，等它执行最新值即可
        # 节流（不是防抖）：距离上次下发满 40ms 就立刻执行，否则补一次尾程，
        # 这样拖动过程中画面能实时跟随，松手也不会丢最后一格
        wait = self._focus_last_apply + 0.04 - time.perf_counter()
        delay = max(1, int(wait * 1000)) if wait > 0 else 0
        self._focus_apply_job = self.root.after(delay, self._apply_pending_focus)

    def _apply_pending_focus(self):
        self._focus_apply_job = None
        v = self._focus_pending_apply
        if v is None:
            return
        self._focus_pending_apply = None
        if v == self.focus_value and self.reader is not None \
                and self.reader.focus_applied == v:
            return          # 镜头已经在目标位置，省掉一次无意义下发
        self._focus_last_apply = time.perf_counter()
        self.focus_value = v
        self.manual_focus = True
        self._apply_focus(v)
        self._schedule_save()

    def _schedule_save(self):
        if self._save_job is not None:
            try:
                self.root.after_cancel(self._save_job)
            except Exception:
                pass
        self._save_job = self.root.after(900, self._save_focus_config)

    def _save_focus_config(self):
        self._save_job = None
        try:
            with open(FOCUS_FILE, "w", encoding="utf-8") as f:
                json.dump({"focus": int(self.focus_value),
                           "manual": bool(self.manual_focus)}, f)
        except Exception as exc:
            print("保存对焦配置失败: %r" % (exc,), flush=True)

    def _measure_focus(self, value):
        """设置焦距 → 等镜头到位 → 丢掉旧帧 → 返回清晰度。"""
        reader = self.reader
        if reader is None or self._closed:
            return 0.0
        self.root.after(0, lambda v=value: self._apply_focus(v))
        time.sleep(0.2)
        seq0 = reader.seq
        deadline = time.perf_counter() + 1.5
        while reader.seq - seq0 < 4 and time.perf_counter() < deadline:
            time.sleep(0.01)
        if reader is not self.reader or reader is None:
            return 0.0
        seq, frame = reader.latest()
        if frame is None:
            return 0.0
        return focus_score(frame)

    def _sweep_range(self, lo, hi, step, phase):
        values = list(range(int(lo), int(hi) + 1, int(step)))
        done = 0
        best = (0.0, None)
        for v in values:
            if not self._calibrating or self._closed:
                return None
            score = self._measure_focus(v)
            done += 1
            if score > best[0]:
                best = (score, v)
            self.root.after(0, lambda i=done, v=v, s=score, n=len(values), p=phase:
                            self._sweep_progress(i, n, v, s, p))
        return best

    def _sweep_progress(self, done, total, value, score, phase="校准"):
        if not self._calibrating:
            return
        self._progress_msg = ("正在%s：%d/%d  焦距 %d  清晰度 %.0f"
                              % (phase, done, total, value, score))
        self._status()

    def _sweep_worker(self):
        coarse = self._sweep_range(0, FOCUS_MAX, 20, "粗扫")
        best = coarse
        if self._calibrating and coarse and coarse[1] is not None:
            c = int(coarse[1])
            lo, hi = max(0, c - 20), min(FOCUS_MAX, c + 20)
            fine = self._sweep_range(lo, hi, FOCUS_STEP, "细扫")
            if fine and fine[1] is not None:
                best = fine
        if self._calibrating:
            self.root.after(0, lambda: self._sweep_done(best))

    def auto_focus(self, event=None):
        if self.reader is None:
            return
        if self._calibrating:
            messagebox.showinfo("提示", "自动校准正在进行，请等它结束。")
            return
        self._calibrating = True
        self._progress_msg = "正在准备校准…"
        self.calib_btn.configure(state="disabled")
        self.status.configure(text="正在自动校准对焦：把镜头对着你要拍的东西，别动…")
        threading.Thread(target=self._sweep_worker, daemon=True).start()

    def _sweep_done(self, best):
        self._calibrating = False
        self._progress_msg = ""
        self.calib_btn.configure(state="normal")
        if best is None:
            self._status()
            messagebox.showwarning(
                "自动校准失败",
                "没有找到能变清楚的对焦范围。\n"
                "可能是这台摄像头不支持软件调焦（固定焦距）。")
            return
        score, value = best
        self.focus_value = quantize_focus(value)
        self.focus_scale.set(self.focus_value)
        self.focus_label.configure(text=str(self.focus_value))
        self._apply_focus(self.focus_value)
        self.manual_focus = True
        self._save_focus_config()
        self._status()
        print("对焦校准完成 focus=%d 清晰度=%.0f" % (value, score), flush=True)

    # ---------- 摄像头 ----------
    def _open_camera(self, index):
        order = ((cv2.CAP_MSMF, "MSMF"), (cv2.CAP_DSHOW, "DSHOW"),
                 (cv2.CAP_ANY, "ANY"))
        for api, name in order:
            cap = cv2.VideoCapture(index, api)
            if not cap.isOpened():
                cap.release()
                continue
            cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*FOURCC))
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, TARGET_W)
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, TARGET_H)
            cap.set(cv2.CAP_PROP_FPS, TARGET_FPS)
            try:
                cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
            except Exception:
                pass
            try:
                # v1.5：一次性关掉相机自动曝光，之后由软件闭环控制曝光值
                cap.set(cv2.CAP_PROP_AUTO_EXPOSURE, 1.0)
            except Exception:
                pass
            try:
                if self.manual_focus:
                    cap.set(cv2.CAP_PROP_AUTOFOCUS, 0)
                    cap.set(cv2.CAP_PROP_FOCUS, float(self.focus_value))
                else:
                    cap.set(cv2.CAP_PROP_AUTOFOCUS, 1)
            except Exception:
                pass
            ok, frame = cap.read()
            if ok and frame is not None:
                return cap, frame, name
            cap.release()
        return None, None, None

    def _start_camera(self):
        cap, frame, name = self._open_camera(self.index)
        if cap is None:
            self.canvas.itemconfigure(self.placeholder, state="normal")
            self.canvas.itemconfigure(
                self.placeholder,
                text="未检测到摄像头\n插好 USB 后到「设置」里重新扫描")
            self.status.configure(text="◆ 未检测到摄像头")
            return
        self._attach_camera(cap, frame, name, self.index)

    def _attach_camera(self, cap, frame, name, index):
        self.cap, self.index, self.api_name = cap, index, name
        self.reader = CameraReader(cap, name, index)
        self.reader.start()
        self._af_locked = False        # 新摄像头需要重新锁一次自动对焦
        self._af_on = False
        self._af_best = 0.0
        self._af_weak_since = 0.0
        if getattr(self, "autofocus", False):
            self._ensure_autofocus()
        # v1.5：自动压暗；v1.8.13：手动亮度沿用 settings.json 里的值
        if self.exposure_ev is None:
            self.exposure_ev = DEFAULT_EXPOSURE
        self.auto_exp = AUTO_EXPOSURE and not self.manual_exp
        self._apply_exposure(self.exposure_ev)
        self._refresh_exposure_ui()
        if self.manual_focus:
            self._apply_focus(self.focus_value)
        self.last_seq = -1
        self.last_frame = frame
        self.canvas.itemconfigure(self.placeholder, state="hidden")
        self._update_size(frame)
        print("摄像头已打开 index=%d backend=%s size=%s 对焦=%s %d"
              % (index, name, self.size_text,
                 "手动" if self.manual_focus else "自动", self.focus_value),
              flush=True)
        self._status()

    def _update_size(self, frame):
        h, w = frame.shape[:2]
        self.size_text = "%d×%d" % (w, h)

    def _release_camera(self):
        if self.reader is not None:
            self.reader.stop()
            self.reader = None
        if self.cap is not None:
            try:
                self.cap.release()
            except Exception:
                pass
            self.cap = None

    def _probe_index(self, idx):
        """快速试探某个摄像头序号能不能打开（打开后立刻释放）。"""
        cap = None
        try:
            cap = cv2.VideoCapture(idx, cv2.CAP_MSMF)
            return bool(cap.isOpened())
        except Exception:
            return False
        finally:
            if cap is not None:
                cap.release()

    def _show_no_camera(self):
        self.canvas.delete("all")
        self.placeholder = self.canvas.create_text(
            CANVAS_W // 2, CANVAS_H // 2,
            text="未检测到摄像头\n插好 USB 后到「设置」里重新扫描",
            fill="#dddddd", font=("Microsoft YaHei", 14))
        self.status.configure(text="◆ 未检测到摄像头")

    def switch_camera(self, event=None):
        """切换到下一个摄像头。

        v1.7.4：旧实现先关掉当前摄像头再去找下一个，只有一个摄像头时
        会把自己关掉、又来不及重开，于是出现黑屏/「未检测到摄像头」。
        现在先探测有没有别的摄像头，没有就保持画面；切换失败也会恢复原摄像头。
        """
        if self._closed or self._switching:
            return "break"
        self._switching = True
        try:
            if self._other_indices is None or (
                    not self._other_indices
                    and time.time() - self._probe_time > 5.0):
                self._flash_msg("正在检查其他摄像头…", 1500)
                self.root.update_idletasks()
                self._other_indices = [i for i in range(MAX_INDEX)
                                       if i != self.index and self._probe_index(i)]
                self._probe_time = time.time()
            if not self._other_indices:
                self._flash_msg("只检测到 1 个摄像头，已保持当前画面", 3000)
                return "break"

            cur = self.index
            # 先尝试直接打开另一个（成功后再关旧的，避免出现空档）
            for idx in self._other_indices:
                cap, frame, name = self._open_camera(idx)
                if cap is not None:
                    self._release_camera()
                    self._attach_camera(cap, frame, name, idx)
                    self._other_indices = None
                    self._flash_msg("已切换到摄像头 #%d" % idx, 2500)
                    return "break"

            # 直接打开失败：释放当前设备后重试，最后兜底恢复原摄像头
            self._flash_msg("切换中，请稍等…", 2000)
            self._release_camera()
            for idx in self._other_indices:
                for _ in range(4):
                    time.sleep(0.4)
                    cap, frame, name = self._open_camera(idx)
                    if cap is not None:
                        self._attach_camera(cap, frame, name, idx)
                        self._other_indices = None
                        self._flash_msg("已切换到摄像头 #%d" % idx, 2500)
                        return "break"

            cap, frame, name = None, None, None
            for _ in range(6):
                cap, frame, name = self._open_camera(cur)
                if cap is not None:
                    break
                time.sleep(0.5)
            if cap is not None:
                self._attach_camera(cap, frame, name, cur)
                self._flash_msg("没有其他可用摄像头，已恢复摄像头 #%d" % cur, 3500)
            else:
                self._show_no_camera()
        finally:
            self._switching = False
        return "break"

    # ---------- 拍照 ----------
    def _on_delay_change(self, event=None):
        label = self.delay_var.get()
        self.delay_ms = {"无延时": 0, "3 秒": 3000, "5 秒": 5000, "10 秒": 10000}.get(
            label, 0)

    def on_capture(self, event=None):
        if self.reader is None:
            messagebox.showwarning("提示", "摄像头还没打开，先插好 USB。")
            return
        if self._countdown_job is not None:
            self._cancel_countdown()
            return
        if self.delay_ms > 0:
            self._countdown_left = int(self.delay_ms / 1000)
            self._countdown_tick()
            return
        self._do_capture()

    def _countdown_tick(self):
        if self._countdown_left <= 0:
            self._countdown_job = None
            self._do_capture()
            return
        self.status.configure(text="◆ 倒计时 %d 秒…（再按空格取消）"
                              % self._countdown_left)
        self._countdown_left -= 1
        self._countdown_job = self.root.after(1000, self._countdown_tick)

    def _cancel_countdown(self):
        if self._countdown_job is not None:
            try:
                self.root.after_cancel(self._countdown_job)
            except Exception:
                pass
        self._countdown_job = None
        self._countdown_left = 0
        self._status()

    def _do_capture(self, _retry=0):
        if self.reader is None:
            return
        _, frame = self.reader.latest()
        if frame is None:
            # 刚打开摄像头时第一帧可能还没到，等一下再拍，别静默失败
            if _retry < 12:
                self.root.after(150, lambda: self._do_capture(_retry + 1))
            else:
                self._flash_msg("还没取到画面，稍等一下再按空格", 2500)
            return
        img = cv2.flip(frame, 1) if self.mirror else frame.copy()
        now = datetime.datetime.now()
        folder = os.path.join(self.photo_dir, now.strftime("%Y-%m-%d"))
        try:
            os.makedirs(folder, exist_ok=True)
        except Exception as exc:
            messagebox.showerror("保存失败", "创建目录失败：\n%r" % (exc,))
            return
        path = os.path.join(folder, now.strftime("%Y-%m-%d_%H%M%S_") +
                            "%03d.jpg" % (now.microsecond // 1000))
        self._flash()
        threading.Thread(target=self._save_photo, args=(path, img),
                         daemon=True).start()

    def _save_photo(self, path, img):
        try:
            imwrite_unicode(path, img)
        except Exception as exc:
            self.root.after(0, lambda e=exc: messagebox.showerror(
                "保存失败", "照片保存失败：\n%r" % (e,)))
            return
        self.root.after(0, lambda: self._after_saved(path))

    def _after_saved(self, path):
        self.count += 1
        self.last_path = path
        self._status()
        print("已保存 %s" % path, flush=True)

    def _flash(self):
        if self._flash_item is not None:
            try:
                self.canvas.delete(self._flash_item)
            except Exception:
                pass
        self._flash_item = self.canvas.create_rectangle(
            0, 0, max(2, self.canvas.winfo_width()),
            max(2, self.canvas.winfo_height()), fill="#ffffff", outline="")
        if self._flash_job is not None:
            try:
                self.root.after_cancel(self._flash_job)
            except Exception:
                pass
        self._flash_job = self.root.after(70, self._clear_flash)

    def _clear_flash(self):
        self._flash_job = None
        if self._flash_item is not None:
            try:
                self.canvas.delete(self._flash_item)
            except Exception:
                pass
            self._flash_item = None

    # ---------- 其它按钮 ----------
    def toggle_mirror(self, event=None):
        self.mirror = not self.mirror
        self._status()

    def _log_open(self, text):
        """把打开过程记到程序目录，方便排查（打包后没有控制台）。"""
        try:
            with open(os.path.join(BASE_DIR, "打开文件夹记录.txt"), "a",
                      encoding="utf-8") as fh:
                fh.write("%s %s\n" % (datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), text))
        except Exception:
            pass

    def _open_in_explorer(self, target):
        """按可靠性依次尝试四种方式，返回 (成功, 最后一次错误, 用的方法)。"""
        last = ""

        def try_startfile():
            os.startfile(target)

        def try_shellexecute():
            # 最可靠：直接调 shell，不依赖子进程句柄
            rc = ctypes.windll.shell32.ShellExecuteW(None, "open", target, None, None, 1)
            if int(rc) <= 32:
                raise OSError("ShellExecuteW 返回 %d" % int(rc))

        def try_explorer_process():
            # 打包成 --windowed 后父进程没有标准句柄，必须显式给 DEVNULL，
            # 否则 CreateProcess 会报 [WinError 6] 句柄无效
            subprocess.Popen(
                ["explorer.exe", target],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
            )

        def try_cmd_start():
            subprocess.Popen(
                'start "" "%s"' % target,
                shell=True,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

        for name, fn in (("os.startfile", try_startfile),
                         ("ShellExecuteW", try_shellexecute),
                         ("explorer.exe", try_explorer_process),
                         ("cmd start", try_cmd_start)):
            try:
                fn()
                return True, "", name
            except Exception as exc:
                last = "%s: %r" % (name, exc)
                self._log_open("失败 %s" % last)
        return False, last, ""

    def open_folder(self, event=None):
        folder = os.path.join(self.photo_dir, datetime.datetime.now().strftime("%Y-%m-%d"))
        target = folder
        try:
            os.makedirs(target, exist_ok=True)
        except Exception as exc:
            self._log_open("创建目录失败 %r" % (exc,))
            target = self.photo_dir
            try:
                os.makedirs(target, exist_ok=True)
            except Exception:
                pass
        if not os.path.isdir(target):
            messagebox.showwarning("打开文件夹失败", "照片目录不存在：\n%s" % target)
            return "break"
        target = os.path.normpath(target)
        ok, err, how = self._open_in_explorer(target)
        if ok:
            self._log_open("已打开(%s) %s" % (how, target))
            self._flash_msg("已在资源管理器打开：%s" % target, 3500)
        else:
            self._log_open("全部失败 最后错误 %s" % err)
            messagebox.showwarning(
                "打开文件夹失败",
                "打不开：\n%s\n\n手动打开方式：复制上面的路径，粘贴到资源管理器地址栏。\n"
                "（详细记录已写入程序目录的「打开文件夹记录.txt」）" % target)
        return "break"

    # ---------- 预览循环 ----------
    def _preview_interval_ms(self):
        """设置窗开着的时候降低预览帧率，把 CPU 让给设置窗（修拖动卡顿）。"""
        if getattr(self, "_settings_win", None) is not None:
            try:
                if self._settings_win.winfo_exists():
                    return 250
            except Exception:
                pass
        return FRAME_MS

    def _tick(self):
        if self._closed:
            return
        try:
            if self.reader is not None:
                seq, frame = self.reader.latest()
                size = (self.canvas.winfo_width(), self.canvas.winfo_height())
                resized = size != self._canvas_size and size[0] > 2 and size[1] > 2
                if frame is not None and (seq != self.last_seq or resized):
                    self.last_seq = seq
                    self.last_frame = frame
                    if resized:
                        self._canvas_size = size
                        self._drop_preview_item()
                    cw, ch = self._canvas_size
                    t0 = time.perf_counter()
                    try:
                        self._paint(frame, (cw, ch))
                    except Exception as exc:
                        print("绘制失败: %r" % (exc,), flush=True)
                        self.video_item = None
                        self._need_redraw = True
                    self._render_ms = (time.perf_counter() - t0) * 1000.0
                    if self.video_item is None:
                        # 自愈：这一帧没画上，80ms 后单独补画，不让黑屏一直存在
                        self.root.after(80, self._redraw_once)
                    if self._preview_interval_ms() == FRAME_MS:
                        self._sharp_now = focus_score(frame)
                    self.sharp_label.configure(text=self._sharp_text())
                    self._ui_n += 1
                    tnow = time.perf_counter()
                    if tnow - self._ui_t >= 1.0:
                        self.ui_fps = self._ui_n / (tnow - self._ui_t)
                        self._ui_n = 0
                        self._ui_t = tnow
                    self._status()
        finally:
            now = time.perf_counter()
            interval = self._preview_interval_ms() / 1000.0
            self._next_due += interval
            if self._next_due < now:
                self._next_due = now
            delay = max(1, int((self._next_due - now) * 1000))
            self.root.after(delay, self._tick)

    def _print_stats(self):
        try:
            if self.reader is not None:
                print("统计: 采集 %.1f fps / 预览 %.1f fps / 单帧渲染 %.1f ms / "
                      "清晰度 %.0f / 焦距 %d"
                      % (self.reader.fps, self.ui_fps, self._render_ms,
                         self._sharp_now, self.focus_value), flush=True)
        finally:
            if not self._closed:
                self.root.after(2000, self._print_stats)

    # ---------- 退出 ----------
    def close(self, event=None):
        if self._closed:
            return
        self._closed = True
        self._save_focus_config()
        self._release_camera()
        try:
            self.root.destroy()
        except Exception:
            pass


def _count_photos():
    n = 0
    for root_dir, _dirs, files in os.walk(SAVE_ROOT):
        n += sum(1 for f in files if f.lower().endswith(".jpg"))
    return n


def _measure_focus_latency(app, timeout=1.0):
    """把滑杆设成另一个值，测「界面事件 → 真正下发到镜头」的延迟（秒）。"""
    if app.reader is None:
        return None
    target = 20 if app.focus_value != 20 else 100
    t0 = time.perf_counter()
    app._on_focus_scale(target)
    while time.perf_counter() - t0 < timeout:
        if app.reader.focus_applied == target:
            return time.perf_counter() - t0
        app.root.update()
        time.sleep(0.005)
    return None


def run_maximize_check(app, result_path):
    """独立进程跑「最大化 + 收起面板」：避开主自检 update 循环被 Tk 卡死。"""
    state = {"t0": 0.0}

    def previews():
        try:
            return len(app.canvas.find_withtag("preview"))
        except Exception:
            return 0

    def finish(ok, ms, note):
        try:
            app.root.state("normal")
        except Exception:
            pass
        try:
            with open(result_path, "w", encoding="utf-8") as fh:
                json.dump({"ok": bool(ok), "ms": ms, "note": note,
                           "version": APP_VERSION}, fh, ensure_ascii=False)
        except Exception:
            pass
        app.close()

    def wait_recover():
        if previews() > 0:
            ms = (time.time() - state["t0"]) * 1000
            print("最大化收起后 %.0fms 恢复画面" % ms, flush=True)
            finish(ms <= 3000, ms, "canvas=%d" % app.canvas.winfo_width())
            return
        if time.time() - state["t0"] > 6:
            finish(False, 99999, "超过 6 秒仍黑屏")
            return
        app.root.after(40, wait_recover)

    def do_toggle():
        state["t0"] = time.time()
        app.toggle_panel()
        app.root.after(40, wait_recover)

    def zoom():
        try:
            app.root.state("zoomed")
        except Exception:
            pass
        app.root.after(1200, do_toggle)

    def ready():
        if not state.get("t_ready"):
            state["t_ready"] = time.time()
        if time.time() - state["t_ready"] > 10:
            finish(False, -1, "摄像头未就绪")
            return
        if app.reader is None or previews() == 0:
            app.root.after(200, ready)
            return
        app.root.after(300, zoom)

    app.root.after(1500, ready)


def run_selftest(app, result_path):
    """自动冒烟：摄像头 → 拍照落盘 → 切换摄像头 → 面板折叠 → 写出结果 JSON。"""
    checks = []
    st = {"photos": 0, "seq": -1, "waited": 0.0, "t0": time.time()}

    def add(name, ok, detail=""):
        checks.append({"name": name, "ok": bool(ok), "detail": str(detail)[:160]})

    def step1():
        alive = app.reader is not None and app.reader.seq > 0
        if not alive and time.time() - st["t0"] < 14:
            st["waited"] += 0.3
            app.root.after(300, step1)     # 等相机真正出第一帧再测
            return
        st["photos"] = _count_photos()
        st["seq"] = app.reader.seq if app.reader else -1
        add("camera_open", alive, "backend=%s size=%s waited=%.1fs"
            % (app.api_name, app.size_text, st["waited"]))
        app.on_capture()
        app.root.after(2000, step2)

    def step2():
        now = _count_photos()
        add("capture_saved", now > st["photos"],
            "photos %d -> %d, last=%s" % (st["photos"], now,
                                          os.path.basename(app.last_path or "")))
        app.switch_camera()
        app.root.after(1500, step3)

    def step3():
        alive = app.reader is not None
        add("switch_keeps_camera", alive, (app.status.cget("text") or "")[:80])
        seq = app.reader.seq if alive else -1
        add("stream_alive", alive and seq > st["seq"], "seq %s -> %s" % (st["seq"], seq))
        w0 = app.canvas.winfo_width()
        app.toggle_panel()
        app.root.update_idletasks()
        w1 = app.canvas.winfo_width()
        app.toggle_panel()
        app.root.update_idletasks()
        add("panel_toggle", w1 != w0, "canvas %d -> %d" % (w0, w1))
        # 收起/展开后应只剩一张预览图，且中心对齐画布中心（否则会叠加残影）
        app.root.update()
        time.sleep(0.3)
        app.root.update()
        items = [i for i in app.canvas.find_all()
                 if app.canvas.type(i) == "image"]
        ok_center = False
        if len(items) == 1:
            xy = app.canvas.coords(items[0])
            cw, ch = app.canvas.winfo_width(), app.canvas.winfo_height()
            ok_center = abs(xy[0] - cw // 2) <= 2 and abs(xy[1] - ch // 2) <= 2
        add("panel_ghost_free", len(items) == 1 and ok_center,
            "images=%d center_ok=%s" % (len(items), ok_center))
        app.root.after(300, step4)

    def step4():
        add("focus_applied", app.reader is None or app.reader.focus_applied is not None,
            "focus=%s exposure=%s" % (app.reader.focus_applied if app.reader else None,
                                      app.exposure_ev))
        lat = _measure_focus_latency(app)
        add("focus_latency", lat is not None and lat <= 0.35,
            "%.0fms" % (lat * 1000) if lat is not None else "timeout")
        try:
            app.open_settings()
            app.root.update_idletasks()
            win = getattr(app, "_settings_win", None)
            shown = win is not None and bool(win.winfo_exists())
            app._close_settings()
            add("settings_window", shown, "settings toplevel %s"
                % ("shown" if shown else "not shown"))
            devices = app.scan_cameras()
            add("camera_list", len(devices) >= 1,
                "found %d: %s" % (len(devices),
                                  "; ".join(d[1] for d in devices)[:90]))

            # 照片保存位置：切到临时目录拍一张，能落盘再切回
            import tempfile
            old_dir = app.photo_dir
            tmp_dir = tempfile.mkdtemp(prefix="usbcam_selftest_")
            app.photo_dir = tmp_dir
            app._save_settings()
            before = len(glob.glob(os.path.join(tmp_dir, "**", "*.jpg"),
                                   recursive=True))
            app.on_capture()
            t0 = time.time()
            while time.time() - t0 < 6:
                app.root.update()
                if glob.glob(os.path.join(tmp_dir, "**", "*.jpg"), recursive=True):
                    break
                time.sleep(0.1)
            got = glob.glob(os.path.join(tmp_dir, "**", "*.jpg"), recursive=True)
            add("photo_dir_applied", len(got) > before,
                "%s -> %d file(s)" % (tmp_dir, len(got)))
            app.photo_dir = old_dir
            app._save_settings()

            # 自动对焦开关：开→滑杆禁用、关→恢复手动
            app._af = False
            app._apply_autofocus(True)
            on_ok = (bool(app.autofocus)
                     and app._manual_box.winfo_manager() == ""
                     and "自动对焦中" in app.sharp_label.cget("text"))
            app._apply_autofocus(False)

            # 快捷键：默认值 / 改键生效 / 冲突拦截 / 恢复默认
            add("keybind_defaults", app.bindings == DEFAULT_BINDINGS,
                "capture=%s" % app.bindings.get("capture"))
            ok1, msg1 = app._set_binding("capture", "k")
            add("keybind_apply",
                ok1 and app.bindings.get("capture") == "k", msg1)
            ok2, msg2 = app._set_binding("mirror", "k")
            add("keybind_conflict", (not ok2) and app.bindings.get("mirror") == "m",
                msg2)
            # 清空：可清空的动作能设为无；「退出」拒绝清空
            ok3, msg3 = app._set_binding("panel", "")
            unbound = "p" not in getattr(app, "_bound_specs", set())
            add("keybind_clear",
                ok3 and app.bindings.get("panel") == "" and unbound,
                "%s | unbound=%s" % (msg3, unbound))
            ok4, msg4 = app._set_binding("exit", "")
            add("keybind_clear_exit",
                (not ok4) and app.bindings.get("exit") == "Escape", msg4)
            app._reset_bindings()
            add("keybind_reset", app.bindings == DEFAULT_BINDINGS,
                "capture=%s" % app.bindings.get("capture"))
            off_ok = (not app.autofocus) and app._manual_box.winfo_manager() == "pack"
            add("autofocus_toggle", on_ok and off_ok,
                "on=%s off=%s" % (on_ok, off_ok))

            # 设置窗打开时应把预览降到 250ms（4 帧/秒），关闭后恢复 33ms
            app.open_settings()
            app.root.update_idletasks()
            slow = app._preview_interval_ms()
            app._close_settings()
            app.root.update_idletasks()
            fast = app._preview_interval_ms()
            add("settings_throttle", slow >= 200 and fast <= 50,
                "open=%sms closed=%sms" % (slow, fast))

            # 亮度：拖动接管自动、点「自动」恢复、写进 settings.json
            app._set_exp_auto()
            auto_ok = app.auto_exp and not app.manual_exp
            app._on_exposure_scale(-8.0)
            app.root.update()
            man_ok = ((not app.auto_exp) and app.manual_exp
                      and abs(app.exposure_ev + 8.0) < 0.01)
            add("brightness_manual", auto_ok and man_ok,
                "auto_exp=%s manual=%s ev=%s"
                % (app.auto_exp, app.manual_exp, app.exposure_ev))
            saved = load_settings()
            add("brightness_saved",
                abs(float(saved.get("brightness_ev", 0.0)) + 8.0) < 0.01
                and bool(saved.get("brightness_manual")),
                "saved_ev=%s manual=%s"
                % (saved.get("brightness_ev"), saved.get("brightness_manual")))
            app._set_exp_auto()
            add("brightness_auto", app.auto_exp and not app.manual_exp,
                "auto_exp=%s" % app.auto_exp)
            # 自检结束后把亮度恢复默认，别把自检值写进用户的设置
            app.exposure_ev = DEFAULT_EXPOSURE
            app._apply_exposure(DEFAULT_EXPOSURE)
            app._save_settings()

            # 自动对焦开启时，曝光闭环不得再写 FOCUS（否则相机被拉回固定焦距）
            app._apply_autofocus(True)
            w0 = getattr(app, "_focus_writes", 0)
            for ev in (-6.0, -7.0, -5.0):
                app._apply_exposure(ev)
                app.root.update()
                time.sleep(0.25)
            app.root.update()
            w1 = getattr(app, "_focus_writes", 0)
            af_ok = bool(app.autofocus) and w1 == w0
            add("autofocus_not_overridden", af_ok,
                "focus_writes %d -> %d, autofocus=%s" % (w0, w1, app.autofocus))
            app._apply_autofocus(False)
        except Exception as exc:
            add("settings_window", False, repr(exc))

        # 最大化后收起面板：子进程跑，主自检不受影响
        try:
            max_result = os.path.join(BASE_DIR, "maximize_result.json")
            try:
                os.remove(max_result)
            except Exception:
                pass
            app._release_camera()   # 摄像头独占，子进程要自己打开
            time.sleep(0.5)
            if getattr(sys, "frozen", False):
                cmd = [sys.executable, "--selftest-max"]
            else:
                cmd = [sys.executable, os.path.join(BASE_DIR, "camera_app.py"),
                       "--selftest-max"]
            proc = subprocess.Popen(cmd, cwd=BASE_DIR,
                                    stdin=subprocess.DEVNULL,
                                    stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL)
            t0 = time.time()
            while time.time() - t0 < 35:
                if os.path.exists(max_result) or proc.poll() is not None:
                    break
                time.sleep(0.2)
            if proc.poll() is None:
                proc.kill()
            data = {}
            if os.path.exists(max_result):
                with open(max_result, encoding="utf-8") as fh:
                    data = json.load(fh)
            add("panel_recover_maximized", bool(data.get("ok")),
                "%.0fms %s" % (data.get("ms", -1), data.get("note", "无结果")))
            try:
                os.remove(max_result)
            except Exception:
                pass
        except Exception as exc:
            add("panel_recover_maximized", False, repr(exc))

        result = {"version": APP_VERSION,
                  "ok": all(c["ok"] for c in checks),
                  "checks": checks}
        try:
            with open(result_path, "w", encoding="utf-8") as fh:
                json.dump(result, fh, ensure_ascii=False, indent=2)
        except Exception as exc:
            print("自检结果写入失败: %r" % (exc,), flush=True)
        app.close()

    app.root.after(2500, step1)


def backup_source():
    if getattr(sys, "frozen", False):
        return   # exe 没有源码可备份
    """首次启动时留一份源码备份，之后不再覆盖——改坏了随时能拿回这一版。"""
    try:
        src = os.path.join(BASE_DIR, "camera_app.py")
        bak = os.path.join(BASE_DIR, "camera_app.py.bak")
        if os.path.exists(src) and not os.path.exists(bak):
            shutil.copyfile(src, bak)
    except Exception:
        pass


def enable_dpi_awareness():
    """让 Tk 按物理像素渲染，全屏时文字才清晰（不设会被系统放大 1.25 倍发虚）。"""
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def main():
    backup_source()
    enable_dpi_awareness()
    root = tk.Tk()
    try:
        # 按真实 DPI 设置字体缩放，保持界面大小不变
        root.tk.call("tk", "scaling", root.winfo_fpixels("1i") / 72.0)
    except Exception:
        pass
    app = CameraApp(root)
    root.protocol("WM_DELETE_WINDOW", app.close)
    if "--selftest-max" in sys.argv:
        out = os.path.join(BASE_DIR, "maximize_result.json")
        try:
            if os.path.exists(out):
                os.remove(out)
        except Exception:
            pass
        run_maximize_check(app, out)
    elif "--selftest" in sys.argv:
        result = os.path.join(BASE_DIR, "selftest_result.json")
        try:
            if os.path.exists(result):
                os.remove(result)
        except Exception:
            pass
        run_selftest(app, result)
    root.mainloop()


def _crash_report(exc):
    """把启动异常写进 exe 同目录的错误日志，并弹窗提示（打包后没有控制台）。"""
    import traceback
    text = traceback.format_exc()
    path = os.path.join(BASE_DIR, "运行错误.txt")
    try:
        with open(path, "a", encoding="utf-8") as f:
            f.write("\n===== %s =====\n%s" % (
                datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), text))
    except Exception:
        path = "（无法写入错误日志）"
    try:
        box = tk.Tk()
        box.withdraw()
        messagebox.showerror(
            "USB 摄像头拍照 — 启动失败",
            "%s\n\n错误信息：\n%s\n\n详细信息已写入：\n%s"
            % (exc, text.strip().splitlines()[-1], path))
        box.destroy()
    except Exception:
        pass


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:      # noqa: BLE001 - 打包后必须让用户看到原因
        _crash_report(exc)
        raise
