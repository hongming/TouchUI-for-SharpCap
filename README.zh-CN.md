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

## 本次更新（0.1.0-preview-20261220）

- **真实拍摄与录制**：支持原始 PNG/FITS 单帧与有最长时长的 AVI/SER 录制，明确区分「保存画面」与「原始拍摄」，自动切换保存格式，停止确认绑定当前相机身份。
- **更多可控设备**：新增电动调焦器与实时预览内「快捷对焦」（±10/±100）、相机温度与制冷、对 SharpCap 已开启的实时叠加执行暂停/继续/重置/保存，以及 SharpCap 目标名称、原生夜视、保持唤醒与恢复实时画面快捷项。
- **触控控制台改进**：默认单列布局（可选宽屏多列演示）、折叠卡片与状态摘要、优先活跃任务条、顶栏「跳转」导航、深红夜视与仅影响显示的预览红色滤镜、页面内确认对话框、可见的禁用原因，并修复窄屏顶栏重叠。
- **可靠性与安全加固**：拍摄、GoTo、Jog 与调焦统一准入并检查原生状态，停止后失效未完成的 GoTo，相机/调焦器的停止与到达需匹配身份并读回确认；SharpCap 仍拥有设备控制权，TouchUI 绝不自动更改 Tracking。

## 在望远镜旁能做什么？

- **找目标**　离线浏览 Messier、NGC、IC 和亮星星表。可展开目标卡片中默认折叠的「SharpCap 目标名称」把所选名称写入 SharpCap；底座在 SharpCap 选择并连接（随相机配置加载；TouchUI 不提供底座列表、切换、连接或断开）；连接后可用 GoTo 指向目标，按住方向键微调，松开即发出停止指令。
- **调画面**　用大滑块调整曝光和增益，在 SharpCap 检测到的摄像头之间切换，选择相机支持的位深与 PNG/FITS/AVI/SER 输出格式，并缩放 SharpCap 显示画面。若相机公开温度/制冷控件，可查看传感器温度并显式设置目标温度或制冷开关；不支持制冷的相机保持只读，不会收到制冷指令。还可展开默认折叠的「SharpCap 原生快捷项」卡片切换 SharpCap 自身的夜视模式、保持唤醒或恢复原生实时画面。在 SharpCap 中开始实时叠加后，可展开默认折叠的「实时叠加」卡片查看已叠加/总帧数与对齐漂移、暂停/继续、确认后重置、请求自动拉伸或自动白平衡，并保存 16 位叠加或所见画面；TouchUI 仅控制 SharpCap 已开启的叠加，不会启动或停止叠加。目视对焦需要时，实时预览卡片内提供默认折叠的「快捷对焦」，页面底部保留「电动调焦」页脚，均只对 SharpCap 已选中的 ASCOM 调焦器执行显式绝对位置移动、步进与停止读回；未证明支持绝对移动的调焦器保持只读。天黑后，切换到深红夜视或红色夜视模式并调低屏幕亮度；可在显示设置中为实时预览开启仅影响浏览器显示的红色滤镜，也可显式开启默认关闭的宽屏多列演示。长页面可用顶栏「跳转」菜单快速定位（只滚动页面，不发送设备命令）。
- **拍下来**　按需开启低帧率预览，确认构图后点顶栏「保存画面」保存当前显示拉伸画面（当前为视频格式时会自动切换到 PNG/FITS）；需要真实原始帧（PNG/FITS）或有最长时长的 AVI/SER 视频录制时，展开默认折叠的「真实拍摄与录制」卡片，使用「原始拍摄」或「开始录制」（会自动切换到所需保存格式），文件由 SharpCap 保存到电脑。单帧、录制、预览或实时叠加进行中时，顶栏显示优先任务条：录制、拍摄与调焦移动保持展开，叠加与预览合并为可展开的单行摘要。

<p align="center">
  <img src="assets/readme/control-desktop.png" width="68%" alt="桌面控制台">
  <img src="assets/readme/control-mobile.png" width="23%" alt="手机控制台">
</p>

*桌面与手机界面，使用模拟设备展示。*

## 开始体验

需要 64 位 Windows 10/11 和已启用脚本功能的 64 位 SharpCap 4.1。**需要 SharpCap Pro**——SharpCap 官方将 Python Scripting 列为 Pro 功能，而 TouchUI 以 SharpCap Python 脚本运行；部分 SharpCap 功能同样仅在 Pro 版本中提供。本地运行，无需云账号或手机 App。

1. [下载 Windows 预览版](https://github.com/hongming/TouchUI-for-SharpCap/releases)，运行安装程序并打开 TouchUI，无需另装 Python。
2. 若 SharpCap 尚未运行，点击 **一键启动**。已打开时按启动器提示操作。
3. 选择 **本机控制**，浏览器会自动打开并登录控制台，无需输入连接码。使用 **手机控制** 时，仅在可信的家庭或私人局域网开启访问，然后扫码。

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
