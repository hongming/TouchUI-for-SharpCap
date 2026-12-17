<p align="center">
  <img src="assets/pockethc.svg" width="132" height="132" alt="TouchUI for SharpCap 标志">
</p>

# TouchUI for SharpCap

**Same SharpCap. A more touch-friendly experience.**

**同样的 SharpCap，更顺手的触控体验。**

在触控屏、平板或手机上，用大按钮和滑块调整相机、选择观测目标并拍摄当前画面。让 SharpCap 继续在你的 Windows 电脑上运行，把 TouchUI 当作顺手可靠的触控伙伴。

**开源 · 代码 MIT · 本地优先 · 无需云账号**

[English](README.md) · 简体中文 · [繁體中文](README.zh-TW.md)

[这是什么？](#这是什么) · [我能做什么？](#我能做什么) · [设备兼容](#我的设备能用吗) · [下载与开始](#在哪里下载) · [文档](#文档)

## 这是什么？

TouchUI for SharpCap 是一个独立、非官方的 SharpCap 触控伴随界面。SharpCap 仍在你的 Windows 电脑上负责相机、实时画面和图像采集；TouchUI 提供大按钮的浏览器控制台和 Windows 启动器，让你在触控屏、平板或手机上都能顺手操作，并支持适合暗夜观测的红色夜视模式。

> **公开预览版。** TouchUI for SharpCap 目前是早期公开预览版（GitHub Pre-release）。自动测试和 Windows 验证已通过，并已在 **2026-12-17 真机现场测试** 中通过：**iOptron HAE 29C EC 底座（AA 模式）**、**ZWO ASI585MC 摄像头** 与 **Surface Go 3**，完成底座与相机连接、GoTo、Tracking、解析、标注、离线星表与拍照；实体 **iPhone Safari** 的局域网配对和页面方向控制也已验证。更多底座型号与模式、相机长时间运行、真实星空下的显式 Solve + Sync 与更多光学配置、部分 iPhone Safari 边界场景以及代码签名仍不在已验证范围内。详细状态见[发布评审记录](docs/RELEASE_REVIEW.md)。

## 我能做什么？

| | |
|---|---|
| 📷 **相机** | 调整曝光、增益和受支持的相机设置 |
| 🔭 **底座** | 按住移动 / 松开停止的方向键、停止按钮、Tracking 以及已连接 ASCOM / ASCOM Alpaca 底座的 GoTo / Sync 控制 |
| 🎯 **十字准线** | 在底座卡片角落一键开关 SharpCap 原生 `Alternative Crosshair` 准线，不发送相机、底座移动或 Tracking 命令 |
| 🌌 **目标** | 离线浏览 Messier、OpenNGC 深空、Bright Star Catalog 亮星和 SharpCap 太阳系目标；有站点数据时按 30° 高度角门限筛选 |
| 🖼️ **预览** | 可选的低频只读预览，默认关闭；标签页隐藏、页面关闭或断网时自动停止 |
| 💾 **拍摄** | 通过 SharpCap 自身的保存路径，把当前画面保存到电脑 |
| 🌙 **夜视与触控** | 默认触控优先大控件、红色夜视主题、可调亮度、高对比度按钮和可选紧凑模式 |
| 📱 **手机** | 可选的同一 Wi-Fi / 局域网一次性二维码配对，二维码中不含长期连接凭证 |
| 🌐 **多语言** | English、简体中文和繁體中文 |

## 界面预览

桌面 / 大屏的 `/control` 控制台（使用模拟相机与模拟底座示意）：

![TouchUI for SharpCap 桌面控制台](assets/readme/control-desktop.png)

<p align="center">
  <img src="assets/readme/control-mobile.png" width="280" alt="TouchUI for SharpCap 手机竖屏控制台">
  &nbsp;&nbsp;&nbsp;
  <img src="assets/readme/control-login.png" width="430" alt="TouchUI for SharpCap 连接码登录界面">
</p>
<p align="center"><sub>左：触控优先的手机竖屏布局　右：本机连接码登录页</sub></p>

## 我的设备能用吗？

- Windows 10 或 11（64 位）
- SharpCap 4.1（64 位），并已启用脚本功能
- 现代浏览器：Edge、Chrome 或 Safari

**目前已验证：** 自动测试和初步 Windows 检查、SharpCap Test Camera、**ZWO ASI585MC**、ASCOM OmniSim 模拟底座、**iOptron HAE 29C EC 底座（AA 模式）**（相机使用 **Sky Simulator** 模拟）、**2026-12-17 真机现场测试**（**iOptron HAE 29C EC 底座（AA 模式）** + **ZWO ASI585MC 摄像头** + **Surface Go 3**，底座连接、相机功能、GoTo、Tracking、解析、标注、星表与拍照），以及实体 **iPhone Safari** 局域网配对和方向按钮控制。**仍在现场验收：** 其他 iOptron 型号/连接模式/固件及长时间运行或断开等边界、相机长时间运行、真实星空下的显式 Solve + Sync 与更多光学配置、部分 iPhone Safari 边界场景（切后台/锁屏/断网停止、预览恢复）以及 Windows 安装包代码签名。TouchUI 不会自动修改底座的 Tracking、GoTo、Sync 或移动状态。

完整列表与已知限制见[兼容性](docs/COMPATIBILITY.md)。

## 在哪里下载？

从 [GitHub Releases](https://github.com/hongming/TouchUI-for-SharpCap/releases) 下载最新预览版：运行 `TouchUI-for-SharpCap-Setup-0.1.0-preview-20261217.exe` 安装每用户 Windows 版本，或下载源码 ZIP。每个发布页会列出 SHA-256 校验值。预览安装包尚未进行代码签名，Windows 可能显示未知发布者或 SmartScreen 提示。完整安装、升级、卸载与源码运行步骤见[快速开始](docs/QUICK_START.md)。

## 如何开始？

1. 在 Windows 电脑上安装 TouchUI for SharpCap（或按[快速开始](docs/QUICK_START.md)中的源码预览步骤运行）。
2. 启动 **TouchUI for SharpCap**。
3. 如果 SharpCap 尚未运行，在启动器点击 **一键启动**。SharpCap 与本地服务就绪后，启动器提供 **本机控制** 与 **手机控制** 两个大入口：选择本机控制会在浏览器中打开控制台，选择手机控制开始扫码配对。
4. 在启动器的本机登录页查看或复制 **6 位连接码**，输入浏览器控制台后点击 **连接 SharpCap**。
5. 开始观测：调整曝光或增益、选择目标、按需打开预览，或点击 **拍摄**。

- **手机连接**需要手机与电脑处于同一 Wi-Fi / 局域网，在启动器中主动开启局域网访问，并扫描一次性二维码。详细步骤、防火墙说明以及如何关闭见[手机连接](docs/MOBILE_CONNECTION.md)。
- **界面语言**：启动器与控制台默认英文。启动器顶部栏始终显示地球图标语言按钮，点击可从 **简体中文 / 繁體中文 / English** 中直接选择；切换立即生效，不重启服务也不重新签发二维码。
- **启动器设置**通过齿轮按钮集中提供局域网访问、本机连接码、连接诊断、日志、故障排查与高级操作；主界面随运行状态变化，平时只显示当前需要的操作。
- **夜视与触控模式**可通过控制台右上角的 **夜视** 按钮打开；说明见[快速开始 — 夜视与触控模式](docs/QUICK_START.md#night-and-touch-modes)。
- 遇到问题请查看[故障排查](docs/TROUBLESHOOTING.md)。

## 进阶探索：Observing（实验性）

> **实验性功能 · 未完成 · 不受支持 · 不保证稳定性 · 仅供手动探索。**

Observing 是随同一产品包附带、默认不启用、仅供手动进入的高级观测工作区，适合希望继续探索实时画面、深空标注和高级观测流程的用户。它默认不启用、不由启动器启动，也不属于正式支持范围。尝试前请阅读 [Observing 实验性说明](docs/OBSERVING_EXPERIMENTAL.md)。

<p align="center">
  <img src="assets/readme/observing-experimental.png" width="460" alt="Observing 实验性模块登录页与警告提示">
</p>

## 文档

**用户指南**

- [快速开始](docs/QUICK_START.md) — 安装、首次连接和控制台使用
- [手机连接](docs/MOBILE_CONNECTION.md) — 同一局域网手机扫码配对
- [兼容性](docs/COMPATIBILITY.md) — 支持的系统、已测试设备和限制
- [故障排查](docs/TROUBLESHOOTING.md) — 常见问题与安全恢复步骤
- [安全说明](docs/SECURITY.md) — 本地优先的安全模型和凭证处理

**项目文档**

- [架构](docs/ARCHITECTURE.md) — 组件、数据流以及 Control / Observing 边界
- [开发指南](docs/DEVELOPMENT.md) — 测试、打包与开发流程
- [参与贡献](CONTRIBUTING.md) — 如何反馈问题、提交修改并报告验证结果
- [安全策略](SECURITY.md) — 私下报告安全问题与版本支持范围
- [Observing（实验性）](docs/OBSERVING_EXPERIMENTAL.md)
- [发布评审记录](docs/RELEASE_REVIEW.md) — 许可、来源与现场验收状态

## 许可与致谢

- 项目源代码采用 **MIT License**，详见 [LICENSE](LICENSE)。
- OpenNGC/Messier 派生数据采用 **CC BY-SA 4.0**（Mattia Verga）；Bright Star Catalog 派生数据保留上游 Public Domain 声明。完整来源与随包运行时许可见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
- 特别感谢 Robin Glover 创造 SharpCap，并向社区提供脚本能力。
- TouchUI for SharpCap 是独立社区项目，**与 SharpCap 及其开发者无关联，也未获其背书**（not affiliated with or endorsed by SharpCap or its developer）。

## 关于这个项目

TouchUI 由一位业余天文爱好者创建，目的是让使用 SharpCap 观测更方便。

本软件在开发过程中大量使用了 AI 编程工具。它的设计与功能源于实际观测需求，并持续在真实天文设备上进行测试。

欢迎贡献、硬件报告和独立代码审查。
