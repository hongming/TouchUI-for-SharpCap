# TouchUI for SharpCap

<p align="center">
  <img src="assets/pockethc.svg" width="160" height="160" alt="TouchUI for SharpCap logo">
</p>

**Same SharpCap. A more touch-friendly experience.**

TouchUI for SharpCap is a lightweight, unofficial touch-friendly companion interface built around SharpCap's scripting capabilities. It is designed to make SharpCap more convenient to use on touchscreens, tablets, and smartphones, particularly during visual astronomy sessions.

Rather than replacing SharpCap, this project adds a responsive browser-based control surface alongside it. SharpCap remains the application that talks to the camera, captures frames, and displays the main image.

This is one unified product package and one codebase: the default, supported entry is the touch console **`/control`** with an optional, default-off, bounded read-only live preview card. The advanced Observing workspace is included in the same package as an **experimental, disabled-by-default, manual-only module** with no stability guarantee.

Special thanks to Robin Glover for creating SharpCap and providing the scripting capabilities that make this project possible.

This is an independent community project and is not affiliated with or endorsed by SharpCap or its developer.

> **状态：候选验收包（internal-acceptance-only）。** 许可与来源评审已由项目所有者于 2026-12-16 确认（见 `docs/RELEASE_REVIEW.md`）；真实星空、真实 iOptron、长时间运行、实体 iPhone Safari 与最终生产主机升级等现场验收尚未完成，在完成前仍不应视为正式公开发布版本。Observing 为随包附带但默认未启用的实验性模块。详见 `THIRD_PARTY_NOTICES.md` 与 `docs/OBSERVING_EXPERIMENTAL.md`。

> 命名/兼容说明：软件对外名称为 **TouchUI for SharpCap**，安装包文件名为 `TouchUI-for-SharpCap-Setup-<版本>.exe`，发布包为 `TouchUI-for-SharpCap.zip`，开始菜单与桌面快捷方式使用 `TouchUI for SharpCap`。为兼容既有部署、升级与 token，安装目录 `%LOCALAPPDATA%\Programs\PocketHC`、数据目录 `%LOCALAPPDATA%\PocketHC`、token 路径、环境变量 `POCKETHC_TOKEN`、安装器 AppId 与 `pockethc` 内部资源标识仍沿用 `PocketHC`；它们不代表对外产品名称。

## What it does / 当前能力

- 大按钮、滑块的触控控制：曝光、增益、Binning、显示拉伸（黑点/中间调/白点、自动、恢复默认）。
- SharpCap 原生 **拍摄一张 / SaveAsViewed**：由 SharpCap 按其采集目录与文件名规则保存当前显示画面；不经浏览器下载，不创建、移动或重命名图像文件。
- 底座状态、速度、手动移动（按压租赁与释放保护）、Tracking 显式开关、GoTo、停止、解析、同步、SharpCap 原生深空标注的打开/状态/关闭。
- **GoTo 高度角预检**：从已连接的 ASCOM 底座自动读取站点经纬度和本机恒星时，使用与 GoTo 预检相同的历元转换计算目标高度角；低于 30° 或无法读取站点/恒星时数据时，目标显示但禁用且不可选中。此预检不依赖用户手填经纬度，也不会自动修改 Tracking。
- **只读站点位置显示**：底座状态区只读显示站点纬度/经度及来源（`N/S`、`E/W`）；读取失败时显示“站点位置不可用”，不提供写入或以页面定位值覆盖驱动的功能。
- 本地离线星表：完整 Messier M1–M110、OpenNGC 深空 13,262 项、Bright Star Catalog HR 星 9,096 项，以及 SharpCap `application.Catalog` 的太阳系动态目标。Messier、深空、恒星与太阳系类型自动列出完整列表并按编号/固定顺序排列；每项显示预测高度角，低于 30° 或无法读取站点/恒星时不可选中；太阳系 GoTo 前重新读取当前坐标并再次预检。
- Windows 一键启动、真实状态检测、复用匹配的 Control Gateway、6 位页面短码/完整 token 登录、默认仅 `127.0.0.1`、明暗主题、简体中文/繁體中文/English 界面。
- 所有底座安全校验与允许列表保持不变；GoTo/Sync/移动不会自动修改 Tracking。底座移动当前仅限明确验证过的模拟器驱动允许列表；真实 iOptron/真实星空、真实相机长时间曝光和真实底座 GoTo/Sync 尚未完成实机验收。请先无设备风险测试，并保留底座自身停止手段。

## 两个页面，一个统一产品包

### `/control` — 默认 Control 页面

默认入口、默认启动器与默认 Gateway 只运行 Control：无图大按钮/滑块触控控制，默认折叠、默认关闭的可选只读实时预览，本地离线星表与底座安全控制。

### `/observing` — Observing（实验性高级模块，默认未启用）

> **实验性功能 · 未完成 · 不受支持 · 不保证稳定性 · 仅供手动探索。**

Observing 代码、页面与手动启动脚本随同一个产品包分发，但**默认不启用**：

- 默认安装器、一键启动与启动器只加载 `scripts\sharpcap_start.py`（Control 适配器）并启动 `bridge.gateway_control`（默认端口 8080）。
- 默认 Control Gateway 不暴露 `/observing`、`/annotation` 或内部 `preview.*` 命令/路由。
- Observing 页面与内部标注页面顶部显示实验性警告；界面与文档均明确其不受支持、不保证稳定性。
- 需要手动进入：在 SharpCap 中运行 `scripts\sharpcap_observing_start.py`，再运行 `scripts\start_observing_gateway.ps1 -Port 8081`（默认仅回环），打开 `http://127.0.0.1:8081/observing`，使用与 Control 相同的 token/短码。完整步骤与边界见 `docs/OBSERVING_EXPERIMENTAL.md`。
- Observing 与 Control 共用同一个 token 和数据目录：`%LOCALAPPDATA%\PocketHC\token`（或 `POCKETHC_TOKEN`）。

## 实时预览方案评估与 Phase 1（Live Preview Evaluation）

默认 Control 包已实现评估结论中的 **受控最小实时预览 Phase 1**；Observing 作为同一包内的实验性高级模块随包附带，但默认不加载：

1. **保持无图控制（对照项）**：最轻、最安全，但无法在浏览器中直接看到实时画面。
2. **Observing 实时画面工作区（随包实验性、默认关闭）**：功能最全，但认证、预览、标注、图像导出、性能、并发与手机端验证面较大，因此不作为默认入口、不受支持且不保证稳定性。
3. **受控最小实时预览 Phase 1（默认 Control 已实现）**：`/control` 相机列顶部新增默认折叠、默认关闭的“实时预览”卡片；用户手动点击“开始预览”后，页面以约 3–4 fps 单帧轮询 `GET /api/live/frame`（`fetch` 使用 `Authorization: Bearer` 与 `X-Preview-Session` 请求头，token 与 session 不放进 URL）；窗口/标签页隐藏、离开页面、断网、关闭卡片或点击停止时立即停止并释放会话。显示“实时 / 等待新帧 / 画面停顿 / 已过期 / 已断开 / 错误”等真实状态及帧龄、曝光、剩余帧数。
4. **WebRTC/H.264 等编码视频流（不采用）**：当前 SharpCap 脚本接口与包规模下复杂度过高。

Phase 1 的硬边界（均可由包内测试验证）：

- 只读有限会话：默认上限 240 帧、60 秒（硬上限 600 帧、120 秒）；仅允许 `max_edge` 640/960/1280 与 `jpeg_quality` 50–85；控制器按相机身份/设备代次校验并拒绝采集/解析/手动移动冲突；会话过期或耗尽即失效；相机重连/切换即停止。
- 仅输出单帧 JPEG（每帧独立文件，最多保留 120 个预览文件，单帧上限 2 MiB）；`/api/live/frame` 要求认证与合法 `X-Preview-Session`，校验路径必须位于本机 artifact 目录内，返回 `Cache-Control: no-store` 与状态/帧龄/剩余帧头。
- 默认 Control 适配器与 Gateway 不注册/接受 Observing 的预览会话、MJPEG、`<canvas>` 叠加、全分辨率 still 等命令或路由；Observing 代码虽随包提供，但只在手动加载实验性脚本后才可访问。
- 既有控制、星表、底座安全校验、GoTo 高度角预检、Tracking 显式开关与 SharpCap 原生拍摄一张保持不变；预览不会自动修改 Tracking 或发起任何底座动作。

## 系统要求

- Windows 10/11，已安装并启用脚本功能的 SharpCap 4.1（64 位）。
- 推荐使用 per-user 安装包：已内置 64 位 CPython 3.13 与 tkinter，**无需另行安装 Python、tkinter 或设置 PATH**。
- 手动解压使用源码包时，需要 CPython 3.11 或更新版本（含标准库 tkinter）。
- 同一台主机上的现代浏览器（Chrome/Edge/Safari 等）。默认只绑定本机回环地址，不需要互联网连接。
- 当前包支持按当前用户安装（默认目录 `%LOCALAPPDATA%\Programs\PocketHC`，无需管理员权限）。`scripts\sharpcap_start.py`、`scripts\start_gateway.ps1`、手动 Observing 脚本与三个 `.cmd` 脚本均按自身位置解析项目目录，不依赖固定安装路径。

## 安装与初始化

### 推荐：Windows per-user 安装包

运行 `TouchUI-for-SharpCap-Setup-<版本>.exe`。安装程序使用当前用户权限（无需管理员），默认安装到 `%LOCALAPPDATA%\Programs\PocketHC`（兼容既有安装目录），开始菜单文件夹与桌面快捷方式使用 `TouchUI for SharpCap` 名称（桌面图标默认勾选，可在安装器中取消），安装程序、快捷方式与启动器窗口统一使用内置 `assets\pockethc.ico` 图标；并调用安装包内置的 `runtime\python\python.exe` 执行 `scripts\windows_prepare.py`，初始化 `%LOCALAPPDATA%\PocketHC\token`。安装包已内置便携 CPython 运行时（含 tkinter），不依赖系统 Python 或 PATH；安装包不会停止 SharpCap、相机或底座，也不修改防火墙。

### 手动解压安装

手动解压包不包含内置 Python 运行时，需要本机已有 CPython 3.11+ 与 tkinter。

1. 将候选包解压到任意当前用户可写目录。
2. 打开命令行，在解压目录为当前 Windows 用户生成随机长 token（不会在屏幕打印 token）：

```bat
cd /d <解压目录>
python scripts\windows_prepare.py
```

token 保存在 `%LOCALAPPDATA%\PocketHC\token`，属于本机凭证，不要提交、截图或分享。请勿把 token 放进 URL、日志或浏览器存储。

3. 可选手动验证核心测试：

```bat
cd /d <解压目录>
python -m unittest discover -s tests -t tests -q
```

## Windows 启动

### 推荐：一键启动（默认 Control）

双击 `scripts\windows_one_click.cmd`，或在启动器窗口点击 **一键启动**：

- 启动器查找 SharpCap.exe，用 SharpCap 的 `/runscript` 参数加载 `scripts\sharpcap_start.py`（仅 Control 适配器）；
- 等待本机适配器服务（默认 `127.0.0.1:8765`）；
- 启动或复用匹配的 Control Gateway（默认 `127.0.0.1:8080`）；
- 打开 `http://127.0.0.1:8080/control`。

若 SharpCap 已运行但未加载适配器脚本，启动器不会注入脚本，也不会启动第二个 SharpCap 或强制结束它；请按提示在 SharpCap 中执行 **Scripting → Run Script**，或关闭 SharpCap 后重新一键启动。若检测到旧版/不匹配的 Gateway 或适配器，启动器只显示明确提示，不会自动结束外部进程。启动器只停止由它自己启动的 Gateway（关闭启动器窗口时也会自动停止该 Gateway），从不停止 SharpCap、相机或底座。

### 手动启动默认 Control

1. 在 SharpCap 中执行 **Scripting → Run Script**，选择安装目录下的 `scripts\sharpcap_start.py`（默认 `%LOCALAPPDATA%\Programs\PocketHC\scripts\sharpcap_start.py`）。
2. 在命令行启动 Control Gateway（安装包版本使用内置运行时；手动解压版本使用 PATH 中的 `python`）：

```bat
cd /d <安装目录>
runtime\python\python.exe -u -m bridge.gateway_control --host 127.0.0.1 --port 8080
```

或运行 `scripts\windows_launcher.cmd`，在启动器的高级选项中单独启动 Gateway。

### 手动进入实验性 Observing

仅在明确理解“实验性、不受支持、不保证稳定性”后使用，详见 `docs/OBSERVING_EXPERIMENTAL.md`：

1. 停止/关闭默认 Control Gateway，或在端口 8081 运行；
2. 在 SharpCap 中执行 **Scripting → Run Script**，选择 `scripts\sharpcap_observing_start.py`；
3. 在安装目录运行 `powershell -NoProfile -ExecutionPolicy Bypass -File scripts\start_observing_gateway.ps1 -Port 8081`；
4. 浏览器打开 `http://127.0.0.1:8081/observing`，使用同一个 token/短码登录。

## 登录与短码

在浏览器打开 `http://127.0.0.1:8080/control`。在登录框输入：

- 启动器中显示的 **6 位页面短码**（默认隐藏为 `••••••`，可用“显示”查看、“复制短码”复制）；或
- 完整长 token。

短码由长 token 经 SHA-256 派生，仅在回环客户端且浏览器 `Origin` 为本机（或缺失）时接受；Gateway 转发给 SharpCap 前会替换为完整 token。非回环访问需要显式 `--allow-lan` 并使用完整 token；本版本不修改防火墙，也不建议暴露到互联网。凭证只保存在页面内存中，不写入 URL、浏览器存储或日志；仅明暗主题偏好保存在本地。

## 触控与预览工作方式

- `/control` 面向手机/平板和触控屏：大按钮、滑块、固定底部 **拍摄一张**、底座按压移动区、独立 **停止** 按钮。
- 主画面始终在 SharpCap 窗口中；`/control` 的“实时预览”卡片默认折叠且关闭，只有用户手动点击“开始预览”才请求低频 JPEG 帧，并会在标签页隐藏、离开页面、断网或关闭卡片时停止。
- **拍摄一张** 调用 SharpCap 原生 `SaveAsViewed()`，由 SharpCap 按其采集目录、日期子文件夹和命名规则保存当前显示画面；本服务不接收该保存文件内容。实时预览的临时 JPEG 仅保存在本机 artifact `frames` 目录且数量受限。
- 曝光/增益/显示拉伸等控制沿用既有输入校验与设备范围检查；底座移动和 GoTo 受允许列表及 Tracking 前置条件限制。

## 故障排除

- **启动器提示找不到 SharpCap / 脚本**：确认 SharpCap 4.1 已安装；检查脚本路径与安装目录一致。
- **SharpCap 已运行但适配器未加载**：在 SharpCap 中运行 Scripting → Run Script 选择 `scripts\sharpcap_start.py`，或关闭后重新一键启动；启动器不会注入脚本。
- **端口被占用**：关闭其他服务或改用其他 `--port`；启动器不会结束非本启动器创建的进程。实验性 Observing 默认使用 8081 以避免与默认 Control 冲突。
- **版本/能力不匹配**：说明发现不同构建版本或不匹配服务。请由操作者手动停止旧实例或使用匹配版本；启动器不会自动结束它。
- **无法读取 token**：先运行 `python scripts\windows_prepare.py`，并确认 `%LOCALAPPDATA%` 指向当前用户目录。
- **适配器不在线**：确认 SharpCap 中脚本运行正常，且没有弹出脚本错误或防火墙提示。
- **找不到保存的图片**：检查 SharpCap 自身设置的采集目录和文件名模板；本服务不管理图像文件。

## 当前限制与未验证项

- 这是候选验收版，仅完成本地模拟/单元验证和有限的 Windows 真机验证；以下现场验收阻塞项关闭前不应视为正式公开发布版本：
  - 真实现场星空、真实光学系统下的解析、深空标注、Solve + Sync 与星表 GoTo 尚未完成实机验收；
  - 真实赤道仪（例如 iOptron）尚未完成站点/恒星时、30° 高度角、Tracking、GoTo/Sync、手动移动/停止/租约/断连保护实机验收；底座移动仍严格限制在明确验证过的模拟器驱动允许列表中；
  - 真实相机长时间运行、异常路径、Binning 切换后重新识别、会话到期/耗尽与临时文件清理尚未完成长时间验收；
  - 实体 iPhone Safari 对 `/control` 的触控、长按移动、后台/锁屏/断网停止与预览恢复尚未复验；
  - 当前构建尚未同步到生产主机完成最终升级验证。
- Observing 为随包实验性、不受支持的模块，默认不启用，不提供稳定性、性能、兼容性或维护承诺。
- Windows 不同 DPI 缩放（100%/150%/175%）下的视觉细节与物理触控设备尚未逐一人工验收。
- 默认仅监听 `127.0.0.1`；任何局域网暴露都需要操作者自行评估网络与防火墙风险。
- 当前采用的许可声明：本项目代码采用 MIT 许可证。本项目使用的 OpenNGC 数据采用 CC BY-SA 4.0 许可证，版权归 Mattia Verga 所有。Bright Star Catalog 派生数据保留上游 README 的 Public Domain 声明；恒星专名来源已记录在 `bridge/catalog_data/star_names_sources.md`；整包按源码 MIT、数据各自许可、内置运行时 PSF/Tcl-Tk 许可的分许可证方式分发。详见 `THIRD_PARTY_NOTICES.md`、`docs/RELEASE_REVIEW.md` 与 `bridge/catalog_data/README.md`。

## 测试

在安装目录执行：

```bat
python -m unittest discover -s tests -t tests -q
```

包内测试覆盖 Control 核心、默认 Control 隔离、实验性 Observing 随包存在/默认不启用、手动入口与警告标识、协议与认证边界；完整开发测试与研发材料保留在源码仓库中。

## 致谢与声明

SharpCap 由 Robin Glover 开发；TouchUI for SharpCap 是独立的非官方项目，与 SharpCap 及其开发者无隶属、认可或官方支持关系。星表数据来源及署名见 `THIRD_PARTY_NOTICES.md` 和 `bridge/catalog_data/README.md`。

项目源代码版权：Copyright (c) 2026 Chu Hongming (褚红明) <hongming@gmail.com>；源代码按 `LICENSE` 中的 MIT License 授权，第三方数据与内置运行时适用各自的独立许可条件。
