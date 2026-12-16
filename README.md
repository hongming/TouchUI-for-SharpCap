<p align="center">
  <img src="assets/pockethc.svg" width="132" height="132" alt="TouchUI for SharpCap logo">
</p>

# TouchUI for SharpCap

**Same SharpCap. A more touch-friendly experience.**

TouchUI for SharpCap 是一个独立、非官方的 SharpCap 触控伴随界面：让手机、平板和触控电脑也能顺手地调整相机、控制底座、选择观测目标，并按需查看低频实时预览。SharpCap 仍然是负责相机、采集和主显示的程序，本工具只提供触控友好的浏览器控制台和 Windows 启动器。

**状态：候选预览版（Preview / Candidate）。** 本地自动测试和部分 Windows 真机验证已完成；真实星空、真实 iOptron、真实相机长时间运行、实体 iPhone Safari 及最终生产主机升级等现场验收仍在进行，详见[发布评审记录](docs/RELEASE_REVIEW.md)。当前 GitHub Releases 尚未上传二进制安装包，待 build e 安装包完成 Windows 编译与验证后会提供下载和校验信息。

## 它能帮你做什么

- **触控优先的控制台**：大按钮、滑块和清晰的按压反馈，适合手机竖屏、平板横屏和触控电脑。
- **一键“拍摄一张”**：调用 SharpCap 原生 `SaveAsViewed()` 保存当前显示画面，保存目录、日期子目录和文件名沿用 SharpCap 自身设置。
- **安全的底座控制**：显式 Tracking 开关、按住移动/松开停止、独立停止按钮和 GoTo/Sync；不会自动修改 Tracking。
- **星表与目标辅助**：离线 Messier、OpenNGC 深空、Bright Star Catalog 亮星和 SharpCap 太阳系目标；低于 30° 或站点信息不可用时禁用目标。
- **可选低频实时预览**：默认折叠且关闭，手动点击“开始预览”后以约 3–4 fps 只读轮询单帧 JPEG；帧数/时限有界，隐藏标签页、离页或断网自动停止。
- **省心的本机登录**：使用启动器显示的 6 位短码或完整 token；默认只绑定 `127.0.0.1`，token 只保存在页面内存，不写入 URL、日志或浏览器存储。
- **多语言界面**：简体中文、繁體中文、English。

## 界面预览

桌面 / 大屏的 `/control` 控制台（使用模拟相机与模拟底座示意）：

![TouchUI for SharpCap 桌面控制台](assets/readme/control-desktop.png)

<p align="center">
  <img src="assets/readme/control-mobile.png" width="280" alt="手机竖屏控制台">
  &nbsp;&nbsp;&nbsp;
  <img src="assets/readme/control-login.png" width="430" alt="短码或 token 登录界面">
</p>
<p align="center"><sub>左：手机竖屏触控布局　右：本机短码 / token 登录页</sub></p>

## 快速开始

### 系统要求

- Windows 10 / 11（64 位）
- SharpCap 4.1（64 位），并已启用脚本功能
- 现代浏览器（Edge / Chrome / Safari 等）
- 推荐使用 Windows per-user 安装包：内置裁剪 CPython 3.13 运行时和 tkinter，无需另装 Python 或配置 PATH，也不请求管理员权限

### 使用 Windows 安装包

> 当前仓库仍是候选预览阶段，GitHub Releases 尚未提供二进制安装包下载。build e 安装包完成 Windows 构建与验证后，会在此处补充正式下载链接与 SHA-256 校验值。以下为安装包发布后的标准流程。

1. 下载并运行 `TouchUI-for-SharpCap-Setup-<版本>.exe`。默认会安装到 `%LOCALAPPDATA%\Programs\PocketHC`，并初始化 `%LOCALAPPDATA%\PocketHC\token`（不会在屏幕显示 token）。
2. 从开始菜单或桌面启动 **TouchUI for SharpCap**（或 **一键启动 TouchUI for SharpCap**）。
3. 启动器会找到 SharpCap、加载控制脚本、启动本机控制服务并打开 `http://127.0.0.1:8080/control`。
4. 在浏览器登录页输入启动器显示的 **6 位短码**（默认遮蔽为 `••••••`，可点“显示”或“复制短码”）或完整 token，即可进入控制台。

如果 SharpCap 已经在运行但尚未加载脚本，启动器不会注入脚本或强制结束它；请在 SharpCap 中执行 **Scripting → Run Script**，选择 `scripts\sharpcap_start.py`，或正常关闭 SharpCap 后重新一键启动。

<details>
<summary>从源码包运行（当前技术预览方式）</summary>

源码包不包含内置 Python 运行时，需要本机已有 CPython 3.11+（含 tkinter）。

1. 解压源码包，在解压目录运行 `python scripts\windows_prepare.py`，生成 `%LOCALAPPDATA%\PocketHC\token`。
2. 在 SharpCap 中执行 **Scripting → Run Script →** `scripts\sharpcap_start.py`（默认 Control 适配器）。
3. 在终端进入解压目录，运行 `powershell -NoProfile -ExecutionPolicy Bypass -File scripts\start_gateway.ps1 -Port 8080`，或直接运行 `python -u -m bridge.gateway_control --host 127.0.0.1 --port 8080`。
4. 浏览器打开 `http://127.0.0.1:8080/control` 并登录。

安装包版本会自动优先使用内置的 `runtime\python\python.exe`；启动器只停止由它自己启动的 Gateway，不会停止 SharpCap、相机或底座，也不会修改防火墙。

</details>

## 进阶探索：Observing（实验性）

> **实验性功能 · 未完成 · 不受支持 · 不保证稳定性 · 仅供手动探索。**

Observing 是随同一产品包附带、默认不启用、仅供手动进入的高级观测工作区，适合希望继续探索实时画面、深空标注、解析和高级观测流程的用户。默认的 `/control`、一键启动和 Gateway 不会启动或暴露它；它也不属于正式支持范围。

<p align="center">
  <img src="assets/readme/observing-experimental.png" width="460" alt="Observing 实验性模块登录页与警告提示">
</p>

如需手动进入，请阅读 [Observing 实验性说明](docs/OBSERVING_EXPERIMENTAL.md)。该模块不提供稳定性、性能、兼容性或长期维护承诺。

## 安全与兼容说明

- **默认仅本机回环**：服务只监听 `127.0.0.1`；任何局域网访问都必须由操作者显式开启 `--allow-lan` 并自行评估网络和防火墙风险。
- **不自动改变底座状态**：GoTo、Sync 和手动移动沿用安全校验；GoTo 前按站点/恒星时检查 30° 高度角门限，不会自动修改 Tracking；当前手动移动严格限制在已验证的模拟器驱动允许列表。
- **token 安全**：完整 token 存在 `%LOCALAPPDATA%\PocketHC\token`（或环境变量 `POCKETHC_TOKEN`），短码由 token 派生且仅接受回环与本机 Origin；不要把 token 放进 URL、日志、截图或公开分享中。
- **兼容标识**：为兼容既有部署和凭证，安装目录 `%LOCALAPPDATA%\Programs\PocketHC`、数据目录 `%LOCALAPPDATA%\PocketHC`、`POCKETHC_TOKEN`、安装器 AppId 与图标资源文件名 `pockethc` 保持不变。

## 当前限制与验收状态

- 真实星空与真实光学系统下的解析、深空标注、Solve + Sync、星表 GoTo 和 Tracking 边界尚未完成实机验收。
- 真实 iOptron 底座的站点/恒星时读取、30° 高度角、Tracking、小范围 GoTo/Sync、手动移动/停止/租约/断连保护尚未实机验收。
- 真实相机长时间运行、异常路径、Binning 切换后重新识别、预览会话到期/耗尽与临时文件清理尚未完成长时验收。
- 实体 iPhone Safari 对 `/control` 的触控、后台/锁屏/断网停止与预览恢复尚未复验；不同 Windows DPI 与物理触控设备也待人工确认。
- 最终 build e 安装包尚未在 Windows 构建主机编译验证，`.31.70` 生产主机仍待最终升级验证。

在上述现场验收阻塞项关闭前，整体分发状态保持 `internal-acceptance-only`。完整记录见 [docs/RELEASE_REVIEW.md](docs/RELEASE_REVIEW.md)。

## 开发与文档

- 包内测试（安装目录或解压目录）：`python -m unittest discover -s tests -t tests -q`
- 统一打包：`python tools/build_package.py --out dist/TouchUI-for-SharpCap`
- [实时预览方案评估与 Phase 1 技术说明](docs/LIVE_PREVIEW_EVALUATION.md)
- [Observing 实验性说明](docs/OBSERVING_EXPERIMENTAL.md)
- [发布评审记录](docs/RELEASE_REVIEW.md)
- [第三方数据与许可说明](THIRD_PARTY_NOTICES.md)

## 许可与致谢

- 项目源代码采用 **MIT License**，详见 [LICENSE](LICENSE)；版权声明为 Copyright (c) 2026 Chu Hongming (褚红明) `<hongming@gmail.com>`。
- OpenNGC/Messier 派生数据采用 **CC BY-SA 4.0**（Mattia Verga），Bright Star Catalog 派生数据保留上游 Public Domain 声明；具体来源、署名与修改说明见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) 和 `bridge/catalog_data/README.md`。
- Windows 安装包附带的裁剪 CPython/Tcl-Tk 运行时保留各自许可文件；项目代码、第三方数据和运行时按各自许可分别分发。
- 特别感谢 Robin Glover 创造 SharpCap 并提供脚本能力。TouchUI for SharpCap 是独立社区项目，**not affiliated with or endorsed by SharpCap or its developer**。
