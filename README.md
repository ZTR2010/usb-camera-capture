# USB 摄像头拍照 · USB Camera Capture

一个开箱即用的 Windows 桌面拍照小工具：实时预览 USB 摄像头、一键拍照、手动/自动对焦、亮度调节、全屏与面板折叠。
A lightweight Windows desktop photo app for USB cameras. Live preview, one-key capture, manual/auto focus, brightness control and fullscreen. Built with Python + Tkinter + OpenCV — no GUI framework, no installer.

> 针对罗技 C922 Pro Stream 做过对焦/曝光调优，其他 UVC 摄像头一般也能直接用。

## 功能

- **实时预览**：MSMF 后端 + MJPG，1280×720 可达 30fps；画面按比例缩放，两边留黑边不变形
- **一键拍照**：空格键或侧边栏大按钮；照片存到 `照片/年-月-日/时间.jpg`
- **对焦**：
  - 手动焦距滑杆（带实时清晰度数值，越大越清楚）
  - 「自动校准对焦」（F）：粗扫 0~250 → 细扫最佳点 ±20，约 3~5 秒锁定最清晰点并记忆
  - 自动对焦模式：画面变糊时自动重启相机自动对焦（带防抖）
- **亮度调节**：右侧「画面」卡片，实时调相机曝光；拖动即接管，点「自动」交还自动压暗
- **全屏（F11）** + **收起/展开面板（P）**
- **设置窗口**：摄像头切换与重新扫描、照片保存位置、自动对焦开关、7 个动作的快捷键（可改、可清空，退出除外）
- **零第三方 GUI 依赖**：只用 tkinter + OpenCV + numpy

## 运行环境

- Windows 10 / 11（x64）
- Python 3.10+（推荐 3.11）
- 一个 UVC 摄像头（内置摄像头、USB 摄像头都行）

## 快速开始

```bat
py -3.11 -m pip install -r requirements.txt
py -3.11 camera_app.py
```

也可以双击 `启动拍照软件.bat`（会调用 `python camera_app.py`）。

首次运行会在程序目录生成 `settings.json`、`focus.json` 和 `照片/` 文件夹。

## 快捷键

| 按键 | 作用 |
| --- | --- |
| 空格 | 拍照（选了延时则开始倒计时，再按取消） |
| F | 自动校准对焦 |
| M | 画面镜像开/关 |
| O | 打开照片文件夹 |
| F11 | 全屏 / 退出全屏 |
| P | 收起 / 展开右侧控制栏 |
| Esc | 全屏时先退出全屏；非全屏时退出软件 |

> 以上 7 个键都可以在「设置 → 快捷键」里修改；除 Esc（退出）外都能清空成「无」。

## 用法要点

- **照片目录**：默认 `照片/当天日期/`，可在设置里改；点「打开照片文件夹」直接在资源管理器打开
- **对焦**：手动模式下拖滑杆看「清晰度」数值挑最大值；懒人直接按 F 自动校准
- **亮度**：拖动后标签变「手动」，自动压暗停止；点「自动」交还
- **摄像头切换**：设置里列出所有可用摄像头，选中即切换（相机独占，同一时间只能一个程序用）
- **全屏**：F11 进入后画面铺满屏幕，Esc 先退全屏再退出

## 下载便携版（免安装）

源码仓库不含二进制。便携版（解压即用，无需 Python / OpenCV 环境）发布在：

- **GitHub Releases**：见仓库右侧 Releases（网络允许时）
- **国内网盘**：<链接待填>

> 也可以自己打包，见下一节。

## 打包便携版（无需 Python 环境）

```bat
build_portable.bat
```

流程：安装 pyinstaller/pefile → PyInstaller onedir 构建 → 把 exe 的 PE 子系统从 3 改成 2（去掉黑框）→ 输出到 `dist_portable\USB摄像头拍照-便携版\`（约 180MB，含 `_internal`）。

**一键自检**（需要真实摄像头）：

```bat
python verify.py            # 验证便携版 exe
python verify.py --source   # 验证源码
```

自检共 24 项，覆盖：打开摄像头、拍照落盘、采集存活、面板折叠无残影、对焦下发延迟、设置窗口、照片目录切换、快捷键默认/改键/冲突/清空/拒绝清空、自动对焦不被曝光覆盖、最大化下折叠面板恢复时间等。

## 项目结构

```
camera_app.py            主程序（单文件，约 2200 行）
verify.py                一键冒烟自检（源码 / 便携版）
启动拍照软件.bat          双击运行的启动脚本
build_portable.bat       打包便携版
requirements.txt         Python 依赖
_tools/
  kill_strays.py         结束遗留的旧实例（相机独占会打不开）
  patch_subsystem.py     把 exe 的 console 子系统改回 windows（pip 安装的 pefile）
  rename_portable.py     构建产物换名、保留上一版、复制 README
  check_maximize.py      最大化 + 折叠面板的手动检查脚本
```

## 已知限制

- 全屏预览约 13~20fps（tkinter 图像刷新瓶颈），窗口模式可达 30fps
- 相机控制属性（对焦/曝光/自动对焦）在 MSMF 后端下**必须在主线程写**，采集线程写会静默失效 —— 源码里已按此处理
- 改曝光后相机会把焦距复位，程序会自动补一次焦距
- 焦距只接受 5 的倍数（0、5…250），这是 C922 的特性，其他相机可能支持更细

## 开发

- 代码全部在 `camera_app.py`，按注释分节：配置常量 → 摄像头采集线程 → 界面 → 拍照 → 对焦 → 曝光 → 设置 → 自检
- 提交前请确保 `python verify.py --source` 全部 PASS
- 自检依赖真实摄像头；没有摄像头时请只跑语法检查：`python -m py_compile camera_app.py`

## 许可

本项目使用 **GNU General Public License v3.0**（GPL-3.0）开源。
在 GitHub 上新建仓库时选择 License「GNU General Public License v3.0」，GitHub 会自动生成 `LICENSE` 文件；已有仓库可在 `Add file → Create new file` 里输入文件名 `LICENSE` 并从模板选择 GPL-3.0。

```
Copyright (C) 2026 usb-camera-capture contributors
```

本程序依赖：OpenCV（Apache-2.0）、NumPy（BSD-3-Clause）、PyInstaller（GPL-2.0 with exception）、pefile（MIT）。详见 `requirements.txt` 与各项目许可证。

## 贡献

欢迎提交 Issue 和 Pull Request。改动请说明：改了什么、怎么验证、影响范围；能跑 `verify.py --source` 更好。
