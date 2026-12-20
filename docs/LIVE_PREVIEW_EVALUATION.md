# 实时预览方案评估（TouchUI for SharpCap / 统一产品包）

日期：2026-12-15  
状态：**Phase 1 已实现并进入默认 Control；Observing 作为同一产品包内的实验性、默认未启用的手动模块随包附带**（2026-12-16 架构统一）；真实相机长时间与实体 iPhone Safari 后台/锁屏/预览恢复等边界仍待补。

## 1. 背景与现状

- 项目公开名称采用 **TouchUI for SharpCap**；当前采用单一产品包/单一代码库（`packaging/package-files.txt`），默认入口（`scripts/sharpcap_start.py`、`bridge/gateway_control.py`、`bridge/control_panel.html`）为 **Control-only + 受控最小实时预览 Phase 1**（`bridge/control_preview.py`）。
- 默认 Control 边界：仅 `/control` 中默认折叠/关闭的只读预览卡片、`live_preview.start/status/stop/frame` 白名单命令与 `GET /api/live/frame`（Bearer + `X-Preview-Session`，不把 token/session 放 URL）；默认上限 240 帧 / 60 秒，最大边 960，JPEG 质量 72，单帧 ≤2 MiB，保留 ≤120 个临时帧文件；隐藏标签页/离开页面/断网/关闭卡片立即停止会话。
- 默认 Control Gateway 不注册/不接受内部 `preview.*` 命令、`/api/preview*` 路由、MJPEG/WebSocket/WebRTC、`<canvas>` 叠加、Observing/annotation 页面、全分辨率 still 下载、录像，也不导入 `bridge.observing`/`bridge.stream`/`bridge.annotation` 等 Observing 模块；包内测试会检查这些路由/命令被拒绝且默认入口不导入 Observing 模块。
- Observing 代码与页面随同一产品包分发，但为**实验性、不受支持、默认未启用、不保证稳定性、仅供手动探索**的高级模块：须由操作者手动在 SharpCap 运行 `scripts/sharpcap_observing_start.py` 并运行 `scripts/start_observing_gateway.ps1`（默认端口 8081）；页面与文档均带明确警告。Observing 实现包含：
  - `bridge/observing.py` 的预览快照/静帧与 `preview.session.start/status/stop`；
  - `bridge/stream.py` 的单生产者共享最新帧、有限预览会话（≤1800 帧 / 600 s）和慢客户端保护；
  - `bridge/frame_identity.py` 的帧身份、过期/断开识别（不把旧帧伪装成实时帧）；
  - `bridge/observing_panel.html` 的实时查看、缩放/平移、求解、标注、全分辨率静帧与移动端布局；
  - 已有模拟器/真实 ASI585 室内测试与实体 iPhone Safari 旧版验收，以及 `application/octet-stream` 规避 WebKit MJPEG 限制等修复记录。
- 这些实现保留在统一产品包内作为实验性手动模块，不进入默认 Control 入口、不由启动器启动，也未完成与默认 Control 同等的稳定性/安全验收与现场验证；不得将其视为正式支持功能。

## 2. 目标与约束

默认 Control 加入受控实时预览时应满足：

1. **Same SharpCap**：SharpCap 仍是相机、采集和显示主程序；浏览器只做伴随式触控界面，不修改 SharpCap 设置。
2. **真实预览体验**：目标至少 1280×720、约 5 fps 可用的低延迟画面；明确显示帧龄/会话状态，断连不得继续显示旧帧为实时。
3. **触控优先**：横屏三栏与手机竖屏可用；大按钮/停止键不被预览画布挤压。
4. **安全边界**：默认仅 `127.0.0.1`；token 不放入 URL/日志/浏览器存储；预览接口同样校验认证、参数和大小上限；GoTo/Sync/Tracking 的确认与不自动修改 Tracking 语义不变；预览不发送任何底座移动命令。
5. **可退出与资源有界**：预览会话有限时长/帧数、单生产者、并发查看者上限、停轮询/关页面即释放；相机断开结束会话且不自动恢复。
6. **可维护**：统一包边界测试（默认 Control 隔离 Observing 路由/命令/模块导入）、预览生命周期测试、Windows 真机与实体手机验证；不把实验性 Observing 接口暴露在默认入口。

## 3. 方案比较

| 方案 | 内容 | 优点 | 风险/缺点 | 工作量 |
|---|---|---|---|---|
| A. 维持无图控制（对照项） | 仅 `/control` 大按钮/滑块，图像留在 SharpCap 窗口 | 最轻、最快、攻击面和性能风险最低；与纯触控“遥控器”定位一致 | 与 TouchUI 等带 live view 的方案相比功能缺口明显；平板/手机不能直接看画面 | 0 |
| B. Observing 作为默认入口（不采用） | 把 `/observing`、预览、标注、静帧、全部内部命令设为默认并暴露给启动器 | 功能最全，已有大量实现与部分现场证据 | 默认安全边界被打破；需重新审计认证、预览、标注、图像导出、性能、并发、错误处理；发布阻塞和测试面显著扩大 | 高；现改为随包实验性手动模块 |
| C. 受控最小实时预览（推荐，Phase 1 已实现） | 默认 Control 新增只读、有限会话的预览能力，嵌入 `/control` 默认关闭的可选卡片 | 保留 Control 安全边界，同时补齐 live view 核心体验；独立实现 `bridge/control_preview.py`，不依赖 Observing 模块 | 需要真机长时间性能/手机验证；后续 Phase 2 流式预览另行评估 | 中 |
| D. 直接调用 SharpCap 自带浏览器/远程桌面 | 继续用 SharpCap 窗口或 RDP | 无新图像链路 | 触控体验差（也是触摸 UI 需求的来源） | 0 |

### 方案 C 的传输子方案

| 传输方式 | 说明 | 优点 | 缺点 | 建议 |
|---|---|---|---|---|
| 单帧 JPEG 轮询（fetch + Blob URL） | 页面按 2–5 fps 取最新帧，每次校验 token，响应带帧号/帧龄/状态 | 实现最简单；复用普通 `fetch` 认证，token 不进 URL；无长连接释放问题；Safari/移动端风险低；易设内存与带宽上限 | 帧率较低、请求数较多；快速拖动/精细对焦时流畅度不如 MJPEG | **Phase 1 优先** |
| MJPEG / 流式 JPEG | 复用随包实验性 Observing 的 `stream.py` 单生产者最新帧流，`fetch` + ReadableStream 读取 | 5–12 fps 流畅；已有实现与部分 WebKit 规避经验 | 长连接生命周期、并发客户端、慢消费者、后台标签、断网恢复复杂；默认 Control 若采用需严格审计 | **Phase 2，仅在轮询体验不足时** |
| WebSocket 二进制 JPEG | 二进制帧推送 | 延迟与流量可控 | 新增服务端协议、认证/重连/背压测试；无现成收益 | 不优先 |
| WebRTC / H.264 | 浏览器视频编码 | 带宽低 | SharpCap 脚本接口无法直接提供编码视频流，依赖和复杂度高 | 不采用 |

## 4. 推荐路线

**推荐先做方案 C 的 Phase 1：只读最小实时预览，单帧 JPEG 轮询。**

- 后端：
  - 仅暴露有限预览会话和最小编码帧读取，复用内部已验证的有限帧数/时长、单生产者与帧身份/帧龄逻辑；
  - 新接口需独立命名和参数白名单，包含认证、大小上限、超时、会话自动过期、离开/停止释放；
  - 不默认开启浏览器图像导出、叠加标注、完整 Observing 命令；不改变 `/control` 现有命令与 mount 安全校验。
- 前端：
  - 优先做成 `/control` 中的可选预览卡片/区域（默认关闭或可折叠）或独立 `/preview` 页面；预览不挤占 Stop/紧急停止、Tracking 提示和 GoTo 确认按钮；
  - 显示“实时 / 等待 / 过期 / 已断开”状态与帧龄；禁止把旧帧显示为新帧；
  - 隐藏标签页/离开页面/网络失败自动停止轮询并释放会话。
- 验收/测试（Phase 1 已补本地模拟/统一包边界测试，真机长时间与实体手机待补）：
  - 统一包边界测试检查默认 Control 仅允许最小预览模块，拒绝/不导入 Observing 路由、命令与模块；Observing 随包存在且默认不启用；
  - 认证失败、非法参数、大小上限、会话过期、并发查看者、断网、相机断开、页面隐藏释放；
  - 帧身份/帧龄/过期标签测试；
  - Windows 真机 SharpCap + 真实 ASI585（或可用相机）性能/CPU/内存测量；实体 iPhone Safari 触控与后台切换；`/control` 原有 363+101 项测试不回归。
- 升级路径：若 Phase 1 实测帧率/延迟不足，再评估 Phase 2 接入流式 JPEG；实验性 Observing 的标注/静帧等高级功能仅保留在随包实验性手动入口，不并入默认 Control。

## 5. 风险清单

1. **性能**：预览会占用 SharpCap CPU、内存和桥接带宽；历史室内 60 s 测试 5 fps 实测约 4.7 fps，不能承诺更高帧率或 4K 流畅预览。
2. **安全边界变化**：默认 Control 从“无图”变为“有图”，必须重新评审预览路由、认证、图像缓存和 SharpCap 宿主交互；token 不得进入 URL/日志/浏览器存储。
3. **浏览器兼容**：Safari/WebKit 对 MJPEG/流式响应有已知限制；轮询 JPEG 风险更低，仍需真机验证。
4. **公开预览限制**：许可与星名来源评审已由项目所有者于 2026-12-16 确认（见 `docs/RELEASE_REVIEW.md`）；2026-12-17 真机现场测试在 iOptron HAE 29C EC（AA 模式）+ ZWO ASI585MC + Surface Go 3 上通过 SharpCap 底座与相机连接、相机功能、GoTo、Tracking、解析、标注、星表与拍照，实体 iPhone Safari 的局域网配对与方向控制也已确认，安装包已在同一主机完成干净安装；当前以 `public-preview`（GitHub Pre-release）发布，仍记录真实相机长时间/异常路径、其他真实底座型号与模式、显式 Solve + Sync 与更多光学配置、iPhone Safari 后台/锁屏/断网停止与预览恢复等部分边界、安装包代码签名与升级等限制。
5. **命名与兼容**：软件对外名为 TouchUI for SharpCap，安装包与发布包文件名为 `TouchUI-for-SharpCap-*`；安装目录 `%LOCALAPPDATA%\Programs\PocketHC`、数据目录 `%LOCALAPPDATA%\PocketHC` 与 token 路径仍沿用 PocketHC 以兼容既有部署和凭证；彻底更改数据目录需单独做迁移方案。

## 6. Phase 1 已确定的实现决策

- 预览放在 `/control` 单列流程中的可折叠卡片（目标卡片之后、实时叠加之前），**默认折叠且关闭**，需用户手动点击“开始预览”。
- 仅只读低频 JPEG 轮询（目标约 3–4 fps；单帧 JPEG，不包含标注/still/录像/手机端图像下载）；顶栏“保存画面”仍只调用 SharpCap `SaveAsViewed()` 保存到观测主机，原始拍摄与录制在单独的折叠卡片中。显示设置可开启仅在浏览器端生效的深红预览滤镜，不修改保存文件或 SharpCap 原始画面。
- 传输先采用单帧 JPEG 轮询，Phase 2 再根据 Windows 真机/真实相机/实体手机实测决定是否做 MJPEG/流式。
- 服务端会话硬限制：默认 240 帧/60 s、硬上限 600 帧/120 s；最大边 640/960/1280；质量 50–85；会话绑定相机与设备代次，冲突/过期/耗尽/重连立即失效。
- 验证进展（2026-12-16）：Windows 真机 + SharpCap + Test Camera 1（1280×960，曝光 50 ms）+ 真实 Edge 实测 960×720 预览约 3.46 fps（平均间隔 288.6 ms，18/18 新鲜帧，帧龄约 146–167 ms）；真实 ZWO ASI585MC（曝光 250 ms、Gain 200、Binning 2）+ 真实 Edge 热态 12 秒窗口实测 960×540 预览 3.46 fps（平均间隔 288.9 ms，43/43 新鲜 JPEG，11.9–12.1 KB，帧龄 263→105 ms），服务端 WPF/WIC 编码约 37–48 ms；重启后首次 5 秒窗口因首帧等待约 3.45 s 约 1.91 fps。首次预览冷启动等待已通过修复 WPF 导入顺序 + 适配器启动后台预热优化（build `...20261216b`）：冷 SharpCap 服务端首帧 171.5 ms，真实 Edge 首次 `/api/live/frame` 201 ms（此前 3456 ms）。长时间预览稳定性与实体 iPhone Safari 触控/后台切换仍待复验。
