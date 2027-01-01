# TouchUI Finder（ESP32-P4 USB 触控寻星器）

TouchUI for SharpCap · [English](../README.md) · [简体中文](../README.zh-CN.md) · [繁體中文](../README.zh-TW.md)

TouchUI Finder 是运行在 **Waveshare ESP32-P4-WIFI6-Touch-LCD-4B** 上的实验性 USB 触控寻星器：一块 4 英寸触摸屏放在望远镜旁，显示 SharpCap 的实时预览、调节曝光/增益、解析与标注，并显示寻星准线或目标偏移。

> **实验分支 / 实验版预览（`v0.2.0-finder.alpha.1`），面向开发者与测试者，不用于无人值守或应急停止。** 本分支是 `main` 分支现有 TouchUI for SharpCap 产品之外的新增实验支持；默认固件、中继、适配器与 Gateway 的 STOP / 主镜 Solve & Sync 写入口保持关闭，**不可用于真实赤道仪/底座**。当前版本只做过离线回归与固件编译验证；最终实板烧录、物理触摸、真实 SharpCap/相机/底座与真实天空验证仍未完成。

## 状态总览

文档中的状态含义：

| 状态 | 含义 |
|---|---|
| **已实现** | 源码中存在并有自动化测试覆盖；不等于已通过实板或真实天空验证 |
| **已离线验证** | 在开发主机上用模拟设备（假 Gateway/适配器/底座、宿主编译的真实固件 C 代码、离线 LVGL 替身、无头浏览器）通过 |
| **历史实板验证** | 在早期固件版本上做过实板 / 隔离 Windows 主机验证；**不代表当前源码** |
| **当前版本实板未验证** | 当前 `v0.2.0-finder.alpha.1` 源码没有经过实板、真实 SharpCap 或真实天空验证 |
| **未来规划** | 尚未实现 |

| 能力 | 状态 | 说明 |
|---|---|---|
| Live Preview（有界只读预览、缩放/平移/双击/沉浸） | 已实现、已离线验证、历史实板验证 | 当前源码：历史实板验证待重做 |
| Exposure / Gain 预设与回读 | 已实现、已离线验证 | 当前版本实板未验证 |
| Camera Selection（SharpCap 相机列表 + 屏幕确认） | 已实现、已离线验证、历史实板验证 | 当前版本实板未验证；不会自动选择/打开相机 |
| Plate Solving（`Solve`）与 Solve Assist | 已实现、已离线验证 | 依赖 SharpCap 解析；真实天空解析精度未验证 |
| Object Identification / 天区标注叠加 | 已实现、已离线验证 | 离线星表在主机侧；当前版本实板未验证 |
| Electronic Finder Alignment（电子同轴校准） | 已实现、已离线验证、历史实板验证 | 每台相机/配置需在现场重新校准；真实天空指向精度未验证 |
| Target Lock 与 Angular Reticles（角距环） | 已实现、已离线验证（纯 C 数学/几何 + 主机缓存） | 环尺度来自可信解析 WCS 或已验证缓存或显式估计；实板视觉检查未做 |
| Night / Deep Night 主题与红色单色预览 | 已实现、已离线验证 | 当前版本实板未验证 |
| USB 连接、一次性配对码与每设备密钥 | 已实现、已离线验证 | 2026-12-30 的 SIM-only 旧镜像曾在真实 Windows 串口传输上配对/认证；当前源码未烧录 |
| 诊断页（System Status）、主机侧诊断（Phase 11） | 已实现（固件页未烧录验证） | 固件端 System Status 页尚未在实板验证 |
| 预览低延迟与性能诊断（Phase 14） | 已实现（默认关闭的诊断构建） | 历史实板矩阵测试属于早期镜像，不是当前源码 |
| Finder 顶部 STOP（`finder.stop`） | 已实现，仅 SIM-only 模拟构建 | 默认构建不含按钮、任务或请求；**不可用于真实底座**；物理触摸 STOP 闭环未验证 |
| 主镜 Solve & Sync（`finder.sync.*`） | 已实现，仅 SIM-only 模拟构建 | 默认 relay/Gateway/adapter 拒绝；**不可用于真实赤道仪**；未做真实天空 Sync |
| 真实硬件急停 / 生产底座控制 | 未来规划 | 需要单独设计、批准与验证 |

## 硬件与连接

- **开发板**：Waveshare ESP32-P4-WIFI6-Touch-LCD-4B（ESP32-P4 rev1.x，32 MB Flash、32 MB PSRAM，4" 720×720 ST7703 MIPI-DSI 屏，GT911 触摸）。
- **连接**：使用 **USB OTG Type-C** 端口连接 Windows 电脑（原生 USB CDC-ACM，程序侧显示为 Espressif USB 串口）。ESP32-C6 Wi-Fi 协处理器不参与 Finder 工作，Finder 不使用 Wi-Fi、蓝牙、OTA 或云端连接。
- **烧录/调试**：开发时另用 CH343 “USB TO UART” Type-C 端口连接 ESP-IDF 监视器；两个 Type-C 端口可同时连接。普通使用只需要 USB OTG 产品链路。

## 主要功能

- **实时预览**：显示 SharpCap 提供的有界只读预览帧；支持触摸缩放/平移、单指拖动、双击 1×/2×、沉浸式全屏以及预览超时后的自动恢复。
- **相机控制**：显示相机连接状态和实际选中的相机；顶部 `EXP` / `GAIN` 可直接打开按 SharpCap 公布范围过滤的曝光/增益预设，并通过 `camera.set` 回读确认。相机选择支持 SharpCap 自身的相机列表、逐项确认、上次使用相机提示；不会在启动、重连或掉线时自动选择/打开相机。
- **解析与标注**：`Solve` 让 SharpCap 执行单次解析；解析结果有效时 `Overlay` 显示离线星表目标与天区标注；过期、未知或解析失败时会隐藏旧标注，不把历史坐标当作当前位置。
- **Solve Assist**：长按底部 `Solve` 约 800 ms 打开 `SOLVE ASSIST`，仅在主机侧临时设置更长曝光、解析并恢复原曝光；选择、恢复与失败状态由 PC 端事务管理。
- **角准线与目标锁定**：预览上的 `RETICLE` 可切换关闭 / 十字准线 / Telrad（0.5° / 2° / 4°）/ Precision（0.25° / 0.5° / 1°）等固定角尺度准线；点选可见目标可锁定并查看偏移摘要。角尺度来自可信 WCS、已验证缓存或显式估计，并在状态中明确区分。
- **夜视与触控显示**：Day / Dusk / Night / Deep Night 四种主题，亮度调节，自动息屏（OFF / 15 / 30 / 60 s），长按状态栏 1 s 休眠，触摸唤醒；Night / Deep Night 使用红色单色预览。`Settings` 中提供 Overlay 密度/星等限制、光学对准（Optical Alignment）、图像方向/翻转（Image Orientation）和 `System Status` 诊断页。
- **应用状态**：状态栏和 `System Status` 区分 USB、Relay、认证、Gateway、SharpCap、Adapter、相机与预览状态；长曝光显示等待曝光，断链/离线不会被误报为冻结或已求解。

## 快速使用

### 1. 准备 Windows 主机

1. 安装 TouchUI for SharpCap，并在 Windows 上启动 **TouchUI for SharpCap** 启动器。
2. 在 SharpCap 4.1 中启用脚本并加载 `scripts\sharpcap_start.py`（**Scripting → Run Script**；已运行 SharpCap 时不要强行重开或注入脚本，按启动器提示操作）。
3. 启动或确认本机控制服务已运行；默认地址为 `http://127.0.0.1:8080/control`，不需要开启局域网即可使用 USB 触控屏。
4. 在 SharpCap 中选择并连接相机；底座/调焦器等设备仍由 SharpCap 管理。Finder 可以显示相机与解析/预览状态，但不会发送底座或调焦器连接、跟踪、GoTo、Sync、Jog 或移动命令。

### 2. 连接 ESP32-P4

1. 用 USB Type-C 线把开发板的 **USB OTG** 端口接到 Windows 电脑；在 Windows 设备管理器中确认出现 Espressif USB CDC 串口（如 `COMx`）。
2. 开发阶段可使用 ESP-IDF 5.5.6 构建并烧录固件（开发依赖，普通用户无需操作）：

   ```sh
   cd firmware
   python -m pip install esp-bmgr-assist
   idf.py bmgr -b esp32_p4_wifi6_touch_lcd_4b
   idf.py set-target esp32p4
   idf.py build
   idf.py -p COMx flash monitor
   ```

   macOS 上把 `COMx` 换成 `/dev/cu.usbmodemXXXX`；更详细的固件构建、配置和烧录说明见仓库中的 `firmware/README.md`。

### 3. 首次配对（必须人工确认）

1. 在 Windows 启动器的本机/桌面页面点击 **USB 触控屏配对…**（English: **USB touch display pairing…**；繁體中文: **USB 觸控屏配對…**）。启动器会启动并拥有 USB 中继（relay），配对窗口只用于设备身份管理。
2. 保持 ESP32-P4 已连接 USB OTG，等待配对窗口显示 6 位一次性配对码；屏幕状态栏也会显示 `Pair <6 位配对码>`。等待过程中可以设置设备标签，点击 **确认配对**（Confirm pairing）。
3. 看到配对窗口提示已确认配对，且设备状态显示已连接后，即可开始预览/解析。配对码一次性有效、会过期；不要把配对码、设备密钥或长期 Gateway token 截图、复制或写入日志。
4. 不需要配对时可在配对窗口点击 **移除**（Remove）撤销设备；撤销后屏幕需要重新配对。配对记录保存在 `%LOCALAPPDATA%\PocketHC\usb_devices.json`，中继启用状态保存在同目录的 `settings.json`（`usb_relay_enabled`）。

### 4. 开始使用

1. 配对成功后，SharpCap 中的相机应已打开；若没有可用相机，Finder 预览区显示 `SELECT CAMERA`，按页面提示从 SharpCap 相机列表选择并确认，设备不会自动打开上次相机。若无相机，先按 SharpCap 的常规流程连接/打开相机。
2. 在 Finder 顶部查看状态与相机状态；点 `EXP` / `GAIN` 选择预设，点 `Solve` 解析，点 `Overlay` 开关标注；在预览上单指点选目标、双击缩放或拖动平移，点左上 `RETICLE` 切换准线。
3. 长按 `Solve` 约 800 ms 打开 Solve Assist（0.5 / 1 / 2 / 3 / 5 s，受相机范围限制，默认 2 s）；`Settings` 中可调整主题、亮度、自动息屏、Overlay 密度、光学对准、图像方向和系统状态。
4. 需要更完整的控制时继续使用 Windows 原生控制台或浏览器 `/control`；Finder 的预览会话只拥有并停止自己的 `touchui-finder` 会话，不会停止其他浏览器或拍摄会话。

## 常见状态与排查

| 现象 | 处理 |
|---|---|
| 启动器显示 `USB 中继已关闭` | 在启动器 USB 状态行点击 **启用 USB 中继**，或打开配对窗口后点击启用。默认不会自动扫描串口。 |
| 状态一直 `等待 USB 触控屏` | 检查 USB OTG 线缆和串口驱动；确认没有其他程序占用该 COM 口。启动器不会抢占或结束占用程序。 |
| 设备显示 `Pair xxxxxx` / 启动器显示 `USB 触控屏等待确认` | 在配对窗口核对同一 6 位码并点击 **确认配对**；过期或不一致时重新插拔/重新打开配对流程。 |
| 状态显示 `USB 串口被占用` | 关闭占用串口的串口监视器/其他工具后重试；Finder 只重连自己拥有的中继，不杀其他进程。 |
| `Gateway offline` / `SharpCap offline` / `Adapter unavailable` | 启动本机 Gateway、打开 SharpCap 并确保已运行 `scripts\sharpcap_start.py`；可在 Finder `Settings → System Status` 查看分层状态并点 `Retry preview` 只重启 Finder 自己的预览。 |
| 相机未打开或 `SELECT CAMERA` | 在 SharpCap 中连接/打开相机，或在 Finder 中按提示从 SharpCap 相机列表选择并确认；Finder 不会自动选择相机或连接底座/调焦器。 |
| Phase 15R 修复（仅离线模拟） | 2026-12-30 在开发主机上完成了 Phase 15R 的离线修复：隐藏 STOP 热区、模拟能力改为签名主诊断应答中的显式绑定（不再来自 HELLO 会话）、迟到回包在锁内按截止时间判定为未确认、扩展了 STOP 抢占与 Sync 竞态用例；SIM-only 构建加入固定容量计数器与脱敏摘要（默认构建不含）。实板阶段（物理触摸、UART 采集、隔离 Test Camera + OmniSim 闭环）与最终打包**未执行**，仍需操作员授权和实际触摸；不要把模拟结果当作实板验收。 15R4A-0…15R4A-6 离线回归（2027-01-01）补充：挑战应答改为真实中继线帧往返验证（早期基于自造同 seq 回包的结论不作为验收，见 43 号文档勘误）；100+100 正式串联链（同一宿主单调时钟，UI 提交与 FakeMount.Stop 入口 P95 均在预算内）；默认配置编译修复（`usb_link.c` SIM 守卫、`finder_obs.c` 的 `ESP_PLATFORM` `obs_enter`），隔离构建默认/SIM 均通过且默认镜像不含 STOP/Sync 控件、任务、请求或捕获代码。已烧录的旧 SIM-only 镜像早于这些修复；15R5 实板阶段仍未执行。 |
| 寻星器右上角显示 `SIM ONLY` / `STOP` | 说明当前运行的是 `CONFIG_TOUCHUI_FINDER_SIM_STOP=y` 的模拟固件（默认生产固件不包含该按钮）；该控件位于顶部右侧空闲区（预览顶部/各设置页顶部保留区域，Settings 的 Close 及二级设置页的 Back 均已左移，不遮挡设置内容）。2026-12-30 已烧录该布局并验证启动，但物理 GT911 触摸到 STOP 并产生 `finder.stop` 的闭环仍需在模拟 STOP 绑定环境实测；它只用于模拟/隔离验证，不代表生产真机急停已启用；默认固件不发送 `finder.stop` 或任何底座停止写入。 |
| 预览过期、空白或标注消失 | 确认相机仍在采图、解析仍为有效（FRESH）状态；重新 `Solve`，或 `Settings → System Status` 查看 Frame age、Update FPS、Source FPS 与 Preview 状态。 |
| 需要重新配对/撤销设备 | 在配对窗口点击设备的 **移除**；设备记录会立即失效，设备屏幕需要重新配对。 |

## 安全边界

- **仅 USB**：Finder 通过 USB CDC-ACM 与本机中继通信；不使用 Wi-Fi、蓝牙、OTA 或云端。
- **不接触长期凭据**：ESP32 不会收到 Gateway 的长期 token；仅持有一次性配对后生成的每设备密钥。配对、认证与请求均受一次性配对码、HMAC、命令白名单和序列/迟到响应保护。
- **只读/显式操作**：Finder 通过中继访问有限命令白名单；相机选择只有在用户在屏幕上确认后才调用 SharpCap 列表/选择命令。默认固件没有底座/调焦器连接、Tracking、GoTo、Sync、Jog 或移动写入口。
- **模拟边界**：STOP 与主镜 Solve & Sync 的 Phase 15 路径只在 `CONFIG_TOUCHUI_FINDER_SIM_STOP` 模拟固件中可用，并带有 `SIM ONLY` 标识；默认生产固件不启用。2026-12-30 已重新烧录顶部右侧布局的 SIM-only 构建（app 1,670,064 B / SHA-256 `b8b64a0f…`）并验证启动；真实板卡物理触摸到 STOP 按钮的 GT911 触点与 `finder.stop` 闭环仍需在启用模拟 STOP 绑定的隔离环境或带日志构建下实测，当前未宣称已完成。真实底座/相机和真星空仍需人工验证。 15R4A-6 离线收尾补充：默认配置（`CONFIG_TOUCHUI_FINDER_SIM_STOP` 未启用）已修正为可编译且只含 no-op 桩，默认 relay/Gateway/adapter 继续拒绝 `finder.stop` 与 `finder.sync.*`；15R 整体仍为 PARTIAL，15R5–15R7、Windows/SharpCap L2、真实 USB、物理触摸、真实相机/赤道仪、晴夜与长测均 **NOT_RUN**，不得标记为可用于真实设备。


## 软件依赖（SharpCap 与 Bridge）

ESP32 Finder **不是独立的相机控制器**：ESP32-P4 不直接连接相机、底座或调焦器，也不能脱离电脑工作。完整链路为：

```text
ESP32-P4 Finder ──USB CDC-ACM──► Windows 电脑
    TouchUI 启动器 + USB 中继（bridge/usb_link.py, bridge/usb_session.py）
        └─ loopback HTTP ─► TouchUI Control Gateway（默认 127.0.0.1:8080）
                              └─ loopback TCP ─► SharpCap 4.1 内的 TouchUI 适配器脚本
                                                  └─ SharpCap 相机 / 解析 / 星表 / 底座
```

- **Windows 10/11 + SharpCap 4.1**（脚本功能需要 SharpCap Pro；运行 `scripts\sharpcap_start.py` 后适配器才存在）。
- **TouchUI 启动器**（Windows 桌面程序）启动并拥有 USB 中继；Gateway 保持默认的回环绑定，不需要开启局域网访问即可使用 USB 触控屏。
- **当前实验分支并不分发新的 Windows 安装包**：本实验版只提供源码。使用 `main` 分支的现有安装或源码，加上本分支的 `bridge/`、`scripts/` 代码时，请由开发者自行从源码运行；STOP / Sync 相关命令需要重新加载 SharpCap 适配器脚本（Scripting → Run Script → `scripts\sharpcap_start.py`）后才会进入白名单。
- **固件依赖**：ESP-IDF v5.5.6 与 `esp-bmgr-assist`（仅在构建固件时需要；普通用户无需安装）。

## 当前软硬件架构

- **固件（`firmware/main/`）**：单个 ESP-IDF 应用 `touchui_touch_display`。UI 由 LVGL 9.3 绘制 720×720 屏；触摸由 GT911 提供；预览 JPEG 由 ESP32-P4 JPEG 解码器解码后经整数图像变换（缩放/旋转/翻转）与红单色转换显示；USB CDC-ACM 由 TinyUSB 提供。各功能以纯 C 模块拆分（坐标、视场、准线、目标锁定、新鲜度、校准、性能、预览策略、图像变换、相机存储、健康和诊断等），并有对应的主机 C 单元测试（`firmware/host_tests/`）。
- **主机中继（`bridge/usb_link.py`）**：只在本机使用的 USB 串口中继，用自定义分帧协议与固件通信，把白名单命令（相机读取/设置、解析、标注、星表、预览帧、光学配置、诊断等）转发到本机 Gateway 的 `/api/command`；长期 Gateway token 只留在主机内存中。设备只持有一次性配对后生成的每设备密钥。
- **光学校准 / 角距环数据**：保存在电脑上的 `%LOCALAPPDATA%\PocketHC\optics_profiles.json`（与 token、USB 设备库分开）；固件只保存显示与偏好设置（NVS），不保存相机 profile 或设备密钥以外的凭据。
- **只读与写入边界**：固件默认只发送白名单内的读取与显式用户操作命令；`finder.stop` 与主镜 `finder.sync.*` 只在 `CONFIG_TOUCHUI_FINDER_SIM_STOP=y` 的模拟构建、显式的 `FinderStopSimulationChannel` 绑定会话和仅用于测试的模拟适配器下可用。

## USB OTG 与调试串口的区别

Waveshare ESP32-P4-WIFI6-Touch-LCD-4B 板上有两个 Type-C 端口：

| 端口 | 用途 | 何时使用 |
|---|---|---|
| **USB OTG**（ESP32-P4 原生 USB，经 TinyUSB CDC-ACM） | **产品链路**：Finder ↔ Windows USB 中继。Windows 设备管理器里显示为 Espressif USB CDC 串口（如 `COMx`）。 | 正常使用、首次配对、日常预览/解析 |
| **USB TO UART**（CH343 调试串口） | **烧录与监视**：ESP-IDF `idf.py flash monitor`、串口启动日志 | 仅开发/调试；普通用户不需要 |

- 两个端口可以同时连接；产品中继只使用 USB OTG 端口，`COMx` 在 OTG 端口上出现后才可用。
- 调试串口输出的是固件日志，启动日志里的配对状态（如 `paired=1`）只是日志文字，不能当作配对成功的证据；配对是否完成只以启动器配对窗口显示为准。
- 配对、设备密钥和 Gateway token 不会出现在日志、截图或报告中；提交反馈日志前请先脱敏。

## 电子同轴校准原理

视觉观测时，主望远镜用于目视，辅助相机（寻星相机）用于在屏幕上显示更大视场。两者不一定严格同轴，因此需要在寻星相机画面中标出**主镜光轴所对应的像素位置**：

1. 在主望远镜目镜中把一颗亮星置于目镜视场中心。
2. 在 Finder 的 `Settings → Optical Alignment…` 中进入 `Calibrate` 模式，触摸寻星预览里同一颗星的位置（可双指缩放/平移，或用方向按钮按 2 个相机帧像素步进微调）。
3. 保存后，该点被记录为当前相机、图像尺寸、ROI、Binning 组合（几何绑定键）下的校准结果；之后的准线中心、目标锁定与标注偏移都以它为主镜光轴参考。

电子同轴校准只是**把辅助相机视野中的某个像素点定义为主镜光轴**，不移动任何机械部件，也不修正光轴本身的机械偏差（支架/相机松动或挠性需要机械解决）。相机、分辨率、ROI 或 Binning 变化时，校准显示为需要重新校准，旧点不会被套用到新几何上。校准后的实际指向精度取决于星点选择、解析 WCS 质量、观察时间与机械状态，**本文档不承诺真实天空的定位精度**，当前版本也未做真实天空精度验证。

## 角距环说明

`RETICLE` 按钮在预览左上角循环切换：

| 模式 | 内容 |
|---|---|
| OFF | 不显示准线（星表叠加不受影响） |
| CROSSHAIR | 细空心十字，默认 |
| TELRAD | 三个同心环：直径 0.5° / 2° / 4°（类 Telrad 视场搜索） |
| PRECISION | 三个同心环：直径 0.25° / 0.5° / 1°（精细定位） |

- 角距环是**真实天空角度**，不是目镜真实视场的模拟；环的像素半径由 `r_px = diameter_deg × 3600 / (2 × arcsec_per_px)` 计算。
- 像素比例来源按优先级为：新鲜可信的解析 WCS → 同一几何绑定下已验证的缓存比例 → 用户显式填写的估计值（用强调色显示并标注 `Estimated scale`）→ 未知（不画环，只显示十字并提示 `Scale unavailable` / `Solve for scale`）。
- 环的位置以校准的主镜光轴为中心，并随缩放/旋转/镜像一起变换；解析结果过期或相机几何变化后不会用旧坐标画环。环形比例来自解析结果，因此其真实精度同样未在当前版本做真实天空验证。

## 默认配置的源码构建说明

完整固件工程说明见本仓库的 `firmware/README.md`（不属于 Windows 产品包）。从全新检出恢复默认（生产关闭 STOP/Sync）构建的最短步骤：

```sh
cd firmware
# 需要 ESP-IDF v5.5.6 已 source export.sh
python -m pip install esp-bmgr-assist
idf.py bmgr -b esp32_p4_wifi6_touch_lcd_4b   # 每个检出一次，生成 components/gen_bmgr_codes
idf.py set-target esp32p4
idf.py build
```

- `sdkconfig.defaults` 为 ESP32-P4 rev1.x、32 MB Flash、720×720 ST7703、GT911、TinyUSB CDC 和 LVGL 9.3 提供默认配置；`CONFIG_TOUCHUI_FINDER_SIM_STOP` 默认未设置（`is not set`）。
- 首次 configure 会通过 ESP-IDF Component Manager 下载托管组件（见 `firmware/THIRD_PARTY_NOTICES.md` 的版本清单）；生成物 `components/gen_bmgr_codes`、`managed_components/`、`dependencies.lock`、`sdkconfig*`、`build/` 不进入 Git。
- 默认构建的固件版本号为 `0.2.0-finder.alpha.1`（`main/finder_config.h` 的 `FINDER_FIRMWARE_VERSION`）；链路固件 ID 继续使用兼容标识 `touchui-p4-0.2`。
- 只有显式把 `CONFIG_TOUCHUI_FINDER_SIM_STOP=y` 设为模拟构建时才会编译 STOP / Sync 模拟代码；**本实验版不提供任何预制固件二进制（BIN）**，请不要把模拟构建用于真实设备。

## 核心交互操作

- **看**：单指拖动平移、双指缩放、双击 1×/2×、单击预览切换沉浸视图；`Settings` 中的 `Reset view` 可重置缩放与平移。
- **调**：顶部 `EXP` / `GAIN` 打开范围过滤后的预设列表，点选后经 SharpCap 回读确认。
- **解析**：`Solve` 单次解析；长按约 800 ms 打开 `SOLVE ASSIST`，在主机侧临时使用更长曝光，并始终由主机事务负责恢复原曝光。
- **标注与锁定**：`Overlay` 开关离线星表目标叠加；单击预览中可见的目标可锁定并显示偏移摘要（目标锁定）。
- **准线与校准**：`RETICLE` 循环切换准线模式；`Settings → Optical Alignment…` 进行电子同轴校准；`Settings → Image Orientation…` 调整显示旋转/水平/垂直镜像（只影响显示，不改 SharpCap 原图与保存文件）。
- **夜视**：`Settings` 中选择 Day / Dusk / Night / Deep Night、亮度、自动息屏；长按状态栏 1 s 休眠，触摸唤醒。
- **异常排查**：`Settings → System Status` 查看 USB / Relay / Gateway / SharpCap / Adapter / 相机 / 预览各层状态；`Gateway offline` 时只有 `Retry preview` 会重启 Finder 自己的预览。

## 当前限制与已知问题

- 当前实验版（`v0.2.0-finder.alpha.1`）**只完成离线验证与固件编译验证**：未做最终烧录、真实 GT911 物理触摸、真实 USB 长稳、真实 SharpCap/相机/底座联调、真实星空与 8 小时以上长测。
- 早期镜像的物理触摸 STOP 验证没有在 UART 日志中捕获到 GT911 触摸/STOP 事件，因此“物理按下 STOP → `finder.stop` → 底座停止并回读确认”的闭环 **仍未验证**。
- Phase 15 STOP / Sync 只是模拟级实现：默认配置关闭，不得对真实赤道仪使用主镜 Sync 或把模拟 STOP 当作急停。
- 电子同轴校准、角距环和目标锁定的真实指向精度未验证；必要时请用主镜目镜本身复核。
- 宿主软件的停止入口（STOP）从按下到显示 `Stopping` 的首次反馈、底座 `Stop` 入口延迟只在离线替代环境中测量过，真实 LCD 扫描、GT911 采样和 USB 时序没有实测。
- Windows 安装程序、Surface 部署、L2 隔离主机验证与真实设备结果属于历史阶段记录，不代表当前源码状态。
- 固件 `System Status` 页、摄像头/底座断开重连边界、长时间预览稳定性仍需实板测试。

## 测试反馈建议

- 使用仓库中的 ESP32 Finder 反馈模板（`.github/ISSUE_TEMPLATE/esp32-finder-feedback.yml`，GitHub 新建 Issue 时可选 “ESP32 Finder experimental feedback”）提交问题。
- 请写明：Finder 版本（`Settings → About` 或 `0.2.0-finder.alpha.1`）、板卡型号与硬件 revision、Windows 版本、SharpCap 版本、使用的相机、USB 连接方式、复现步骤、预期与实际结果、能否稳定复现。
- 日志请先脱敏：**不要上传 Gateway token、配对码、设备密钥、真实设备标识（相机/底座序列号）、真实网络地址或未经检查的完整运行日志/截图**。
- 本实验版不用于真实观测安全依赖场景：不要在无人值守、自动化或需要可靠急停的情况下使用。

## 相关文档

- [TouchUI 架构与 USB 中继生命周期](ARCHITECTURE.md#usb-touch-display-relay-lifecycle)
- [安全模型](SECURITY.md#usb-touch-display-relay)
- [快速开始](QUICK_START.md) · [故障排查](TROUBLESHOOTING.md) · [全部文档](README.md)
- 固件工程说明与阶段细节：本仓库 `firmware/README.md`（不属于 Windows 产品包）
- 第三方组件与许可：`firmware/THIRD_PARTY_NOTICES.md`
- 反馈模板：`.github/ISSUE_TEMPLATE/esp32-finder-feedback.yml`
