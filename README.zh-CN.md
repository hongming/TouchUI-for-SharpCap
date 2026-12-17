<p align="center">
  <img src="assets/pockethc.svg" width="76" height="76" alt="TouchUI for SharpCap 标志">
</p>

# TouchUI for SharpCap

**Same SharpCap. A more touch-friendly experience.**

**同样的 SharpCap，更顺手的触控体验。**

站在望远镜旁，用手机或平板调曝光、找目标、拍下眼前的星空。相机和图像采集仍由电脑上的 SharpCap 负责。

TouchUI 通过 SharpCap 内置的 [IronPython 脚本接口](docs/ARCHITECTURE.md)，把浏览器里的触控操作转成 SharpCap 命令。

**⬇ [下载 Windows 预览版](https://github.com/hongming/TouchUI-for-SharpCap/releases)** · [快速开始](docs/QUICK_START.md) · [设备兼容性](docs/COMPATIBILITY.md)

预览版安装包尚未签名，Windows 可能显示 SmartScreen 提示。

[English](README.md) · 简体中文 · [繁體中文](README.zh-TW.md)

**[▶ 观看 YouTube 演示 · 用手机或平板控制 SharpCap](https://www.youtube.com/watch?v=455gsVhDP5k)**

<p align="center">
  <a href="https://www.youtube.com/watch?v=455gsVhDP5k"><img src="assets/readme/field-pc-plate-solve.png" width="560" alt="真机现场测试：SharpCap 星点解析与标注和 TouchUI 相机面板"></a>
  &nbsp;&nbsp;&nbsp;
  <a href="https://www.youtube.com/watch?v=455gsVhDP5k"><img src="assets/readme/field-mobile-liveview.png" width="220" alt="真机现场测试：实体 iPhone Safari 夜视实时预览与底座控制"></a>
</p>

*2026-12-17 · 实机观测，Surface Go 3 上的 SharpCap 星空解析与 iPhone Safari 夜视控制 · ZWO ASI585MC · iOptron HAE 29C EC (AA)*

## 在望远镜旁能做什么？

- **找目标**　离线浏览 Messier、NGC、IC 和亮星星表。连接 ASCOM 或 Alpaca 底座后，可用 GoTo 指向目标，按住方向键微调，松开即发出停止指令。
- **调画面**　用大滑块调整曝光和增益。天黑后，切换到红色夜视模式，调低屏幕亮度。
- **拍下来**　按需开启低帧率预览，确认构图后点「拍摄」，SharpCap 会将照片保存到电脑。

<p align="center">
  <img src="assets/readme/control-desktop.png" width="68%" alt="桌面控制台">
  <img src="assets/readme/control-mobile.png" width="23%" alt="手机控制台">
</p>

*桌面与手机界面，使用模拟设备展示。*

## 开始体验

需要 64 位 Windows 10/11 和已启用脚本功能的 64 位 SharpCap 4.1。本地运行，无需云账号或手机 App。

1. [下载 Windows 预览版](https://github.com/hongming/TouchUI-for-SharpCap/releases)，运行安装程序并打开 TouchUI，无需另装 Python。
2. 若 SharpCap 尚未运行，点击 **一键启动**。已打开时按启动器提示操作。
3. 选择 **本机控制**，在浏览器输入 6 位连接码。使用 **手机控制** 时，仅在可信的家庭或私人局域网开启访问，然后扫码。

想先试试手感？在 SharpCap 里选 Test Camera，拖动曝光滑块，看看画面如何变化。

[快速开始](docs/QUICK_START.md) · [手机连接](docs/MOBILE_CONNECTION.md) · [故障排查](docs/TROUBLESHOOTING.md) · [全部文档](docs/README.md)

## 关于这个项目

一位业余天文爱好者做了 TouchUI，希望少花点时间找鼠标，多花点时间看星空。开发过程中大量使用了 AI 编程工具。欢迎分享设备使用体验，也欢迎独立代码审查。

[反馈问题](https://github.com/hongming/TouchUI-for-SharpCap/issues) · [开发者入门](docs/developer/first-change.md) · [参与贡献](CONTRIBUTING.md) · [报告安全问题](SECURITY.md)

<details>
<summary>Observing · 默认关闭</summary>

> **实验性功能 · 未完成 · 不受支持 · 不保证稳定性 · 仅供手动探索。**

[Observing](docs/OBSERVING_EXPERIMENTAL.md)

</details>

## 许可与致谢

- 项目源代码采用 **MIT License**，详见 [LICENSE](LICENSE)。
- OpenNGC/Messier 派生数据采用 **CC BY-SA 4.0**（Mattia Verga）；Bright Star Catalog 派生数据保留上游 Public Domain 声明。完整来源与随包运行时许可见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
- 特别感谢 Robin Glover 创造 SharpCap，并向社区提供脚本能力。
- TouchUI for SharpCap 是独立社区项目，**与 SharpCap 及其开发者无关联，也未获其背书**（not affiliated with or endorsed by SharpCap or its developer）。
