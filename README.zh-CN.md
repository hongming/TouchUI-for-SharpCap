> [!NOTE]
> **实验分支 — ESP32 Finder**
>
> 本分支包含实验性的 ESP32 触控屏支持。
> 现有 TouchUI for SharpCap 正式发布版本请使用 main 分支。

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

## 本次更新（0.1.0-preview-20261223）

- **原生控制台精简优化**：Windows 原生控制台改用更短的标题与说明、单行 ✓/× 状态栏、曝光与增益快捷预设、更大的调焦按钮和分段星表分类，卡片顺序调整为 相机 → 底座 → 解析与标注 → 星表 → 拍摄 → 调焦器；启动器设置页在 150% Windows 缩放下也无需滚动即可完整显示。

## 当前功能进展

**当前可用（Control 体验：桌面/手机 `/control` 与 Windows 原生控制台）：**

- **控制控制台**：相机曝光/增益/Binning/色彩空间/输出格式；可选低帧率只读实时预览；显示拉伸、缩放与夜视模式；`保存画面` 所见画面保存；原始 PNG/FITS 单帧与有界 AVI/SER 录制；相机公开温度/制冷时的温度与制冷控制；SharpCap 目标名称、夜视模式、保持唤醒与原生实时画面快捷项；已运行 Live Stacking 会话（暂停/继续/重置/自动拉伸/自动白平衡/保存，绝不启动或停止叠加）；SharpCap 中已连接 ASCOM/ASCOM Alpaca 底座的 Tracking、GoTo、Sync、Stop 与按住移动；SharpCap 已选中的 ASCOM 电动调焦器绝对移动/步进/停止；离线 Messier/OpenNGC/亮星星表与 SharpCap 解析/深空标注。
- **Windows 启动器与原生控制台**：触控优先启动器（本机/手机配对、可选无屏主机启动标志，全部默认关闭且仅 Level 1 登录后启动）以及深色原生 Tk 控制台（相机、底座、解析/标注、星表、拍摄、调焦器）。
- **可选 ESP32-P4 USB 触摸寻星器**：仓库包含固件与主机 USB 中继，已实现离线星表、4" 触摸优先界面、夜视主题、相机选择、解析/Solve Assist、目标锁定、预览性能优化与模拟可靠性/长稳工具；仍属**开发中、非默认开箱工作流**。默认产品仍是 Windows 启动器 + 浏览器 `/control` + 可选原生控制台。

*以下为仍在验证中的工程进展，尚未成为公开发布功能。*

- **Phase 15 Find & Sync（寻星器）**：模拟级实现了窄命令 `finder.stop` STOP 路径与显式主镜中心 Solve & Sync（`finder.sync.prepare/confirm/cancel/status`），包含受保护的一次性 `SyncTo` 写入、WCS/校准/新鲜度绑定、STOP/Sync 竞态与固件 `SIM ONLY` UI。默认固件、中继、适配器与 Gateway 写入口保持**关闭**；生产真机启用**未开启**，仍需单独设计与批准（生产开关、生产优先级通道、真实配对/会话绑定、回滚方案）。
- **验证状态**：Phase 15 通过 L1 模拟/离线验收；在隔离 Windows 10 测试主机（SharpCap 4.1.14211 + Test Camera 1 + ASCOM OmniSim，合成绑定）完成主机侧 L2：默认关闭、经模拟通道 STOP、求解中 STOP、真实 Test Camera 盲解、Tracking=false 的 Sync 拒绝路径，以及在隔离夹具中成功主镜 Solve & Sync（一次原生模拟驱动 `SyncTo`，重放被消费，解算失效）。另有一块 ESP32-P4 实板已烧录 **SIM-only** 固件，真实 USB 产品链路完成配对/认证与普通请求（真实 Windows 串口）；板子物理触摸点击 SIM STOP / Solve & Sync 按钮、真实相机/赤道仪/真星空主镜精度以及生产真机启用仍**未验证**。详见 [当前验证状态](docs/DEVELOPMENT.md)；内部 L2 证据与工程记录不随包发布。

## ESP32 Finder（实验分支）

本分支新增 **ESP32 Finder**：面向目视天文观测辅助的小型触控屏——一块 4 英寸 USB 触摸屏放在望远镜旁，显示运行 SharpCap 的电脑提供的实时画面。ESP32 **不会直接连接相机**：图像采集、解析与底座仍由 Windows 电脑上的 SharpCap、TouchUI Bridge（即 `main` 分支的现有产品）和 USB 中继完成。目前没有发布用固件镜像，请按源码构建。

**已实现并通过离线验证（仅主机模拟、浏览器与固件编译检查；未做实板或真实天空验证）：**

- **Live Preview**：显示 SharpCap 的有界只读实时预览帧，支持触摸缩放/平移、双击缩放与沉浸视图
- **Exposure / Gain**：曝光/增益预设并回读；**Camera Selection**：仅按 SharpCap 自身相机列表选择，且需屏幕显式确认
- **Plate Solving**（`Solve`）与离线星表的**对象识别** / 天区标注叠加；Solve Assist（有界临时曝光）
- **Electronic Finder Alignment**（电子同轴校准）：在设置页记录寻星相机视野中的哪个点对应主望远镜光轴
- **Target Lock**：锁定目标并显示偏移；**Angular Reticles**：十字、Telrad 式 0.5° / 2° / 4° 与精密 0.25° / 0.5° / 1° 角距环，比例来自可信解析结果
- **Night / Deep Night**：夜视/深夜晚间主题与红色单色预览、亮度与自动息屏选项
- **USB connection**：经本机回环中继连接，使用一次性配对码与每设备独立密钥

**历史实板验证（早期版本，非当前源码）：**

- 核心触控屏与预览功能在较早的 ESP32-P4 固件版本上做过实板验证；早期 SIM-only 镜像曾在真实 Windows USB 串口链路上完成配对与认证。

**当前版本实板未验证：**

- 当前源码只完成离线回归测试与固件编译验证；最终实板烧录、物理触摸、真实 SharpCap/相机/底座联调、真实星空与长时间运行仍待验证。
- STOP 与主镜 Solve & Sync 只是仅在模拟构建中存在的代码，**默认配置关闭**，**不可用于真实赤道仪/底座**。

**未来规划（尚未实现）：** 生产环境底座控制启用、最终实板验证及更多硬件的兼容性测试。

详见 [docs/ESP32_FINDER.md](docs/ESP32_FINDER.md)（硬件、固件构建步骤、配对、限制与反馈建议）。固件源码（含工程说明与第三方声明）位于本分支的 `firmware/` 目录，不属于 Windows 产品包。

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
