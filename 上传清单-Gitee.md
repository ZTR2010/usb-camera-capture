# Gitee 上传清单（国内直连，实测 0.2s 能打开）

目标：先把项目完整放到 Gitee，再决定是否同步到 GitHub。
**11 个代码文件、总共约 144 KB**（本清单 `上传清单-Gitee.md` 不用上传）。

> 实测（本机）：`https://gitee.com/` 直连 **0.23 秒**返回 200，`/login`、`/help` 同样秒开 —— 不需要加速器。
> 官方配额：免费个人 **单文件 100MB / 仓库 5GB / 发行版附件单文件 100MB、单仓库 1GB**（[Gitee 配额说明](https://help.gitee.com/questions/Gitee%E4%BA%A7%E5%93%81%E9%85%8D%E9%A2%9D%E8%AF%B4%E6%98%8E)），我们的 68MB 便携版 zip 放得下。

> **审核被卡怎么办**：Gitee 建公开仓库要实名认证，人工审核可能要 1~2 天。
> 想马上开工就先建**私有**仓库（不需要实名）把代码传上去，等实名通过后
> 仓库 → 管理 → 基本信息 → 改成「公开」即可，代码不用重传。

## 第 0 步：账号与实名

1. 打开 https://gitee.com/signup ，用**手机号**注册（收验证码），设置账号名（建议 `你的id`）和密码。
2. 登录后点右上角头像 → **设置** → **实名认证**。
   - Gitee 创建公开仓库要求实名认证（二选一：支付宝授权 / 上传身份证）。
   - 只做开源公开仓库才需要；先认证再建仓库，否则建公开仓库会被拦。
3. 记下你的**账号名**（URL 里的那段，如 `https://gitee.com/zhangsan`）。

## 第 1 步：新建仓库

1. 右上角 **+ → 新建仓库**
2. 仓库名称：`usb-camera-capture`
3. 路径：自动同步为 `usb-camera-capture`
4. 是否开源：**公开**
5. **不要勾**「使用 Readme 初始化」「.gitignore 模板」「许可证模板」（我们自带文件，勾了会冲突）
6. 点 **创建**

## 第 2 步：上传 11 个文件

Gitee 的网页上传对多文件支持良好，弱网也比 GitHub 稳：

1. 进入仓库 → 点 **上传文件**（或 **+ → 上传文件**）
2. 把 `C:\Users\DARK BLUE\Desktop\001\github_repo` 里的**所有内容**拖进去：
   `.gitignore`、`requirements.txt`、`启动拍照软件.bat`、`build_portable.bat`、`verify.py`、`README.md`、`camera_app.py`、`_tools` 文件夹
3. 提交信息填 `Initial commit` → **提交**
4. 如果一次拖拽失败，就分 3 批传：先顶层 3 个小文件 → 再 `verify.py/README.md` → 最后 `camera_app.py` 和 `_tools`

> 如果网页上传一直失败，Gitee 也支持「新建文件」逐个粘贴，做法同 GitHub。

## 第 3 步：对照检查

仓库文件应正好是这 11 个（目录 `_tools` 里有 4 个 `.py`）：

```
.gitignore   requirements.txt   启动拍照软件.bat   build_portable.bat
verify.py    README.md          camera_app.py
_tools/kill_strays.py  _tools/patch_subsystem.py
_tools/rename_portable.py      _tools/check_maximize.py
```

## 第 4 步：便携版 68 MB 放「发行版」

1. 仓库页 → **发行版（Releases）** → **创建发行版**
2. 标签：`v1.8.13`，标题：`v1.8.13 亮度调节版`
3. 说明：
   ```
   - 侧边栏「画面」卡片：亮度滑杆 + 自动按钮，调真实曝光
   - 快捷键可清空为「无」（退出除外）
   - 自检 24 项全部通过
   ```
4. 上传附件：`dist_portable\USB摄像头拍照-便携版-v1.8.13.zip`（68 MB，Gitee 单文件上限 100 MB）
5. 发布。如果附件上传失败，改用蓝奏云（≤100 MB、免客户端），把链接写进 README。

## 第 5 步（可选）：镜像到 GitHub

Gitee 上的公开仓库可以直接搬到 GitHub：

1. GitHub → 右上角 **+ → Import repository**
2. Your old repository's clone URL 填：`https://gitee.com/你的账号/usb-camera-capture.git`
3. 起名 `usb-camera-capture`，选 Public → **Begin import**

> 这一步由 GitHub 的服务器去拉 Gitee，**不经过你本机的烂网络**，通常几分钟完成。
> 前提：Gitee 仓库是公开的，且已实名。
