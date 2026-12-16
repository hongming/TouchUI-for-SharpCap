# 开发日志（按天）

按天汇总功能进展与 bug 修复，风格类似代码历史。详细测试证据与内部记录保留在本地开发环境，不随仓库发布。

## 2026-12-06 — S0 通信骨架

- **功能**：SharpCap 内适配脚本、loopback TCP Gateway、probe 与端到端测试落地，原型部署到 Windows `C:\SharpCap-Bridge`。
- **功能**：一次性完整视场预览样图（原生 SaveAsViewed，1280×960 PNG），.NET JPEG 编码检查通过。
- **修复**：SharpCap 原生导出会自动修改文件名，改为受控输出路径。
- **验证**：Windows Python 3.13.5 端到端 5 项通过；SharpCap 4.1.14325 64-bit 能加载脚本，TCP ping、UI 线程调度、Test Camera 的 Exposure/Gain 读取通过。
- **边界**：写入、连续帧、解析未验；未进入正式 GUI。

## 2026-12-07 — S1 技术验证（Round 1–11）

### 控制、解析与协议

- **功能**：Exposure/Gain 写入/读回/恢复；Binning 整数到驱动选项映射；`camera.format.set`；RAW16/RAW8 完整显示帧导出（3840×2160 → 1280×720）。
- **功能**：原生 SharpSolve 解析（M42，1.066 s，视场 1.5337°×1.1502°）；协议 0.2 异步 `solve.start/status/cancel`。
- **修复**：socket 提前关闭——用 select 就绪检查绕开 IronPython 超时 accept；取消被原生实现吞掉——取消令牌已请求且结果为 None 时返回 `cancelled`；离散 Binning 读取错误访问 `Minimum` 导致整个 `camera.get` 失败。

### 预览与并发

- **功能**：本机/网络 MJPEG 预览、双客户端共享序号、慢客户端不阻塞、停轮询自动释放；生产 Gateway 切换为单生产者 build `round5-single-producer-20261207`。
- **修复**：第 4 帧在 `File.Replace` 挂起 → 改为每帧直接写独立文件；固定 `preview.jpg` 在慢读+多写者下截断 → 改为 `frames/preview-<uuid>.jpg` 并读取 metadata 精确路径；重叠采集改为非阻塞 busy；首次 ASI 物理断开/重连路径通过。
- **边界**：60 秒 5 fps 实测 4.747（RAW8）/4.594（RAW16），未严格达标；1 小时稳定性按用户要求中止；高并发静默退出根因未定位。

### 底座与居中框架

- **功能**：OmniSim 只读发现；`mount.inspect/status/goto/stop/sync`（白名单、设备指纹、RA/Dec 单位、J2000/JNOW、异步单任务、运动中 Stop、Sync）；`recenter.start/status/cancel` 框架。
- **修复**：失败 GoTo 的未观察 Task 触发 SharpCap finalizer 崩溃 → 增加后台 `Task.Wait()` watcher/异常链；设备断开或指纹变化后旧任务 `invalidated`，Stop 不再操作新设备。
- **边界**：非法坐标与 `Tracking=false` 在驱动前拒绝，从不自动修改 Tracking；真实 iOptron 未参与。

### 天体标注

- **功能**：`annotation.frame`（只读当前显示帧身份）、`annotation.overlay`（provider WCS + TAN 交叉检查，stale 不返回像素）、`frame_id`/`calibration_id` 绑定；浏览器同帧 JPEG+overlay 事务；静态 DSS2 原型完成缩放/平移/碰撞标签。
- **修复**：gateway 在 overlay 帧不匹配或 stale 时强制 `targets=[]`，页面不显示旧标签。
- **验证**：实时标注一次有界 2 帧试验，M42 TAN 差 0.044 px、M43 0.018 px；伪造/旧 `frame_id` 返回 `frame_changed`。

### 现场观测页 MVP（Round 8–11）

- **功能**：`/observing` 同源页面（桌面三面板、手机标签页、Stop 常驻）；有限预览会话（≤1800 帧/600 s，单生产者共享）；显示拉伸；jog 按住/松开/租约看门狗；异步识别/标定/连续标签；本地迷你星表（OpenNGC/IAU WGSN/Hipparcos-2）；Binning 2 流畅/1 高清；4K 静帧。
- **修复**：`annotation.calibrate` solve_mapping 分支缺少局部导入；停止后“移动中”状态滞留；识别/标定期间预览看门狗误停；旧 MJPEG 流竞态停掉新会话；WebKit 取消 `multipart/x-mixed-replace` → 流 Content-Type 改为 `application/octet-stream`。
- **验证**：实体 iPhone 16/Safari 8 项通过；桌面/手机布局、曝光/增益恢复、双指缩放、按住移动、移动后 `pointing_changed` 与重新识别恢复均通过；测试数 5 → 111。

## 2026-12-08 — 联动、候选与冻结（Round 12–16）

- **Round 12（功能）**：Sky Simulator 相机+模拟底座联动验收；驱动精确身份加入白名单；识别 M45 并绑定 provider WCS；四方向移动、松开停止、旧标签隐藏、重新识别恢复；静帧/返回实时通过。
- **Round 12 修复**：SharpCap 的“采集区域”与 Binning 分开保存，B2→B1 后帧仍 1920×1080；写入 Binning 后按 `Resolution.FullArea` 写回 `WxH`，`camera.set` 报告 `capture_area`；控制命令/4K 静帧超时放宽；预览流世代号防止旧流误停新会话；静帧标签绑定晚 6–8 s 的提示。测试 123 项通过。
- **Round 13 修复**：首次预览无图（旧 idle 快照停掉新会话）→ `sessionGen` 世代校验 + idle 二次确认 + 有界首帧超时；Binning 改为 ID 化 `camera.mode.start/status/confirm`；静帧标签 `binding/done/no_calibration/failed` 有界状态；jog 心跳/停止顺序与目录读取重试。完整 Sky Simulator 回归通过，测试 135 项。
- **Round 14（阻塞）**：桌面模拟器通过、iPhone 用户报告通过；但底座断开后旧 `MoveAxis` 继续，`mount.stop` 返回已停却未停 → 存在不可见残余移动，不能冻结。
- **Round 15 修复**：断开/租约到期时保留停止义务（`stop_pending`），心跳不可续租；同一已验证模拟器重连后 `MoveAxis(axis,0)+Stop()` 归零，`last_stop.reconnected=true`；页面显示“停止待确认”。测试 144 项；实机断开→重连归零通过。
- **Round 16（功能/验收）**：Windows 轻量启动器（状态/启动/复用/停止 Gateway、打开页面）；修复 Stop/断开后在途 overlay 重绘导致标签残留；实体 iPhone 自然到期、标签可见时关闭/重连相机两项人工验收通过；冻结为“模拟器桌面＋实体手机候选版”。测试 162 项。

## 2026-12-09 — 新主机部署与帧身份实验

- **部署**：在一台全新 Windows 11 主机部署启动栈（路径改写、token 权限配置、启动器自检 9 场景通过），`pytest` 162 项通过；当时 SharpCap 未安装，Bridge 不可达为预期。
- **实验（不合并候选）**：拆分 source identity（相机+采集时间戳+几何/格式）与 presentation identity（显示/渲染）；修正 `GetDisplayedFrame().frame_index` 被当成新帧计数；引入缓存/发布门控与三个独立序号。
- **结果**：ASI 1 s 曝光新采集约 0.93/s，旧路径发布约 10.9/s；新门控帧龄 P50/P95 81/128 ms（旧 536/1011 ms）；模拟器慢源 CPU −22%、写入 −98.6%；46m02s 资源长稳通过（275 采样、7 阶段、无 abort）。
- **边界**：实验代码只在 `experiment/backend-eco`，未提交；测试后恢复冻结候选。

## 2026-12-10 — 门控复核、合并评审、重连语义与统一交付

- **门控复核**：MJPEG 心跳改为 `X-Heartbeat=1`（不再伪装新帧）；新增源状态 `live/waiting/stalled/identity_unavailable`；修正旧 B2 11 fps 实为 960×540 的几何标签；短回归 179 项通过。
- **合并评审**：整理 A 帧身份/门控（+623/−63）、B Binning 全幅（+55/−7）、C 测试（+426/−7）三个生产补丁与评审包；物理拔插首轮未通过——标签未隐藏、插回同会话自动继续。
- **重连语义（修复）**：`camera.get` 增加 `device_open/device_state/device_generation`；会话绑定设备代次，代次变化返回 `camera_reconnected` 并清空会话；`stalled` 立即隐藏标签并明确非实时，超过自身阈值 2 s 且无占用操作才停止会话，绝不自动重启；启动带 `trigger`，网关日志含 `user_agent`/`referer`；曝光写入导致误停 → 流端重新起算帧龄。物理拔插与 iPhone 复验通过，测试 189 项。
- **统一交付**：四补丁合并进候选工作树，build marker `unified-candidate-20261210`（Gateway `/health` 与 adapter `camera.get.build` 一致）；Mac/Windows 各 189 项通过；完成 ASI585 桌面、物理拔插、iPhone 验收；更新内部状态、验收与部署文档，并刷新回滚备份。
- **联动模拟器运动**：jog/停止/租约通过（`mount.stop` 662 ms，停止后无残余移动）。
- **标签验收修复**：标定指纹包含随跟踪漂移的 provider WCS 中心 `CRVAL1/CRVAL2`，标定完成后立即被判 `calibration_changed` → 指纹改为只绑定几何+CD/CRPIX/NAXIS，指向仍由 0.02° 守卫；页面增加 15 s 标定宽限与 `!grace` 停止条件；Windows 页面测试文件同步部署。修复后目视通过：识别显示 M45 标签，RA +0.32° 移动后隐藏，重新识别恢复，页面 Stop。
- **最终状态**：ASI585MC 50 ms/Gain 200/B1/RAW8/4K，显示 0/0.5/1，预览 idle、viewers=0，jog idle，Tracking=true、Slewing=false；临时测试服务与隧道关闭。真实星场、真实 iOptron 与人工签字仍待现场。

## 2026-12-12 — 预览停滞窗口适配实测节奏

- **修复**：预览源状态根据最近最多 5 个实测帧间隔自适应扩大停滞窗口（上限 10 s），首个真实间隔前使用 15 s 启动宽限；曝光变化时清除旧节奏；状态新增 `observed_interval_ms`。
- **验证**：Mac 193 项测试通过；避免慢速模拟器在曝光很短但成帧较慢时被误判为 stalled。

## 2026-12-14 — 双页面、一键启动、短码登录与 Tracking 控制

- **无图控制页**：新增 `/control` 作为 Windows 启动器默认页面，不传输图像；提供相机状态、曝光/增益/Binning、显示拉伸、底座 jog/急停/速率、本地星表与 SharpCap 功能按钮（解析、深空标注开关、解析并同步、GoTo 选中目标），沿用白名单、Tracking=true 前置和页面二次确认；控制页不请求预览/静帧/图像叠加。
- **观测页同步**：`/observing` 同步新 UI 与功能：移除顶部品牌文字、状态居中、桌面与手机“画面/底座/目标/功能”标签、侧栏吸顶内部滚动、Light/Dark 主题、显示拉伸三滑块并排、SharpCap 功能面板，急停移到顶部右侧。观测页保留实时预览、模式切换、静帧、识别与连续标签，并在 Tracking 切换后立即失效旧标定标签。
- **交互修复**：曝光/增益滑块与数字框同步；移动端移除独立“应用”确认按钮，滑块松手即写入，数字框回车或失焦写入；修复“深空标注”解算成功但原生窗口未打开的问题：先调用 `DeepSkyAnnotation.Activate()`，再次按下调用 `Deactivate()` 关闭；适配器热重载补齐功能模块。
- **短码登录**：完整 token 仍是 token 文件的唯一根密钥；启动器由 token 经 SHA-256 派生稳定 6 位数字短码，默认显示 `••••••`，可显示与复制。`/control`、`/observing` 登录框接受短码或完整 token。Gateway 仅对 loopback 客户端接受短码，并拒绝非 loopback 浏览器 `Origin` 的短码请求；转发适配器前替换为完整 token。`--allow-lan` 的非环回直连仍要求完整 token。
- **一键启动**：新增启动器“一键启动”按钮与 `scripts/windows_one_click.cmd`（`--start-all`）：SharpCap 未运行时通过官方 `/runscript` 参数加载固定脚本，等待 Bridge ping 正常，再启动/复用 Gateway 并打开 `/control`。SharpCap 已运行但 Bridge 未加载时拒绝注入脚本或启动第二实例；Gateway 端口被占用时在启动 SharpCap 前拒绝；启动器不停止 SharpCap。SharpCap 不会自动选择相机或连接底座。
- **Tracking 控制**：两个页面的底座面板新增显式、带确认的 Tracking 按钮（开启/关闭）。新增 `mount.tracking.set`：仅允许白名单模拟器、驱动支持 `CanSetTracking` 且底座空闲（无 jog/任务、非 slewing）时执行；写入后校验回读。GoTo、Sync、Stop、jog 仍不会自动改变 Tracking。
- **验证**：Mac 243 项、Windows 239 项测试通过；Test Camera + ASCOM OmniSim 现场验证解析并同步、目录 GoTo、深空标注开关、短码真实 Chromium 登录、两页面 Tracking 按钮关闭/开启与状态同步；Windows 桌面双击一键启动冷启动通过，Bridge ping 正常（protocol 0.2），Gateway build `control-panel-20261214b`，adapter build `sharpcap-features-20261214d`。
- **边界**：真实 ASI585 本轮未重新验收；真实 iOptron、真实星场、真实星场人工签字、慢速真实底座上的 GoTo 中途取消仍待现场；SharpCap 菜单动作未加入。


## 2026-12-15 — 静态星表、控制页整理与“拍摄一张”

- **静态星表**：110 个梅西耶天体单独成表（M102 采用 NGC 5866 并注明争议）、13,262 个非梅西耶 OpenNGC 深空天体、118,218 个 Hipparcos 恒星（J1991.25 位置按自行推算到 J2000），并保留常用亮星名称映射。数据文件随仓库保存于 `bridge/catalog_data/`，含 OpenNGC CC BY-SA 4.0 许可与来源/重建说明；不调用 SharpCap 私有 API。`catalog.query` 新增 `messier` 类型，Gateway 在本地延迟加载并处理查询；搜索改为字段边界感知，数字查询按独立编号匹配（例如 Messier 输入 `42` 只返回 `M42`）。
- **暗夜与控制页交互**：`/control` 与 `/observing` 移除 GoTo 二次确认框；Tracking 未开启时点击 GoTo 仅提示“请先开启 Tracking 再 GoTo”且不发送底座命令，Tracking 已开启时直接执行。控制页主题切换与状态胶囊改为随页面滚动，停止移动改为右上角固定圆形急停；目标查询前置、深空标注提升为主按钮，显示拉伸与 Binning 折叠；移除主视图重复说明文字，空提示自动隐藏，卡片标题与按钮精简；显示拉伸标签改为“黑点/中间调/白点”。
- **一键拍摄**：`/control` 左下角新增固定圆形按钮“拍摄一张”，调用 SharpCap 公开 `DisplayStretch.SaveAsViewed()` 触发原生“Save image exactly as shown”；保存文件夹、日期/时间子目录与文件名完全沿用 SharpCap 自身捕获设置，不修改相机、曝光或底座状态。
- **验证**：Mac 与 Windows 各 257 项测试通过；Windows Test Camera 现场验证静态星表、GoTo 交互、控制页布局及 SharpCap 原生拍摄文件生成。

## 2026-12-16 — 名称统一、统一产品包与预览优化

- **名称与图标**：对外可见名称统一为 TouchUI for SharpCap；加入横屏触控场景应用图标并集成到安装器、快捷方式与启动器窗口；安装目录、数据目录、token 路径与 `POCKETHC_TOKEN` 等兼容标识保留。
- **Logo 展示**：将确认的横屏长臂触控 Logo 加入 README 顶部，以及 `/control`、`/observing`、`/live_annotation` 的登录卡片/页头和 favicon（内嵌 SVG data URI），并补充包内测试与打包清单（`assets/pockethc.svg`）。
- **README 重写与截图**：README 改为面向普通用户的先导结构（Logo、定位、功能亮点、当前构建截图、快速开始、简化版实验性 Observing 入口、安全与兼容、限制与许可）；新增 4 张最新截图到 `assets/readme/`（桌面 `/control`、手机竖屏 `/control`、登录页、Observing 实验性警告页），打包清单纳入截图（66 文件）。
- **统一产品包**：合并为单一产品包、单一代码库与单一数据目录；默认入口只启动 Control 并提供受控最小实时预览，Observing 随包附带但默认未启用、仅通过手动脚本进入，页面与文档明确标注实验性、不受支持、不保证稳定性。
- **许可与来源**：项目源代码采用 MIT License；OpenNGC/Messier 派生数据采用 CC BY-SA 4.0，Bright Star Catalog 数据保留上游 Public Domain 声明；恒星专名来源与第三方声明随包记录，内置 CPython/Tcl-Tk 运行时保留许可文件。
- **构建与验证**：新增统一打包清单与 Windows per-user 安装包准备脚本；实时预览使用更快的 WPF/WIC 编码路径并支持首次预览预热。内部测试、干净统一包测试与浏览器行为测试均通过；正式发布状态仍为候选验收，真实星空、真实 iOptron、真实相机长时间运行、实体 iPhone Safari 与最终生产主机升级验证尚未完成。
