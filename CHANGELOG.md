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
- **技术文档独立整理**：新增 `docs/QUICK_START.md`、`MOBILE_CONNECTION.md`、`COMPATIBILITY.md`、`TROUBLESHOOTING.md`、`SECURITY.md`、`ARCHITECTURE.md`、`DEVELOPMENT.md`，并将 `OBSERVING_EXPERIMENTAL.md`、`RELEASE_REVIEW.md` 更新为英文；三语 README 精简为普通用户关心的“是什么 / 能做什么 / 设备兼容 / 在哪里下载 / 如何开始”，安装、手机配对、夜视、故障排查、安全、架构与开发细节移入对应 `docs/` 文档；`.gitignore` 仅放行公共文档，打包清单与安装器检查纳入全部公共文档。
- **README 三语版本**：README 改为面向全球用户的英文主页 `README.md`，新增简体中文 `README.zh-CN.md` 与繁體中文 `README.zh-TW.md`，三页互相链接；首页移除 CPython/Gateway/token/build e/内部主机与验收状态等工程术语，改为定位、Why TouchUI、功能表、截图、快速开始、手机扫码、夜视模式、兼容性、FAQ、实验性 Observing 摘要与许可致谢；源码预览和开发命令折叠在末尾；三份 README 随源码包分发。
- **登录页文案去术语化（P1）**：`/control` 登录页将主输入框改为“输入启动器上显示的 6 位连接码”、主按钮改为“连接 SharpCap”、副标题改为“在浏览器中控制 SharpCap，照片保存在电脑上”，消除“不保存图像”与拍摄按钮的语义冲突；完整连接凭证收进入默认折叠的“高级连接选项”，认证错误与校验提示同步改为连接码表述，三种界面语言同步更新；新增登录页截图并更新 README 与浏览器行为测试。
- **天文夜视与触控适配（P2）**：`/control` 新增“夜视”面板：深色 / 红色夜视（低亮度红黑配色，Logo 同步红色处理）/ 浅色主题；整体亮度 45%–100%；高对比度大按钮模式；戴手套模式（放大按钮、方向键、滑块热区并放宽方向键按住滑出容错）。偏好仅保存在浏览器 localStorage（主题、亮度、两个开关），不写入 token 或服务器，不改变相机/底座状态；首屏启动与登录页同步应用，含三语翻译与行为测试。
- **手机扫码配对（P0 首次连接）**：保持默认仅本机回环与 6 位短码本机限制；启动器高级选项新增用户主动开启的“允许同一局域网设备连接”及 Tk 二维码对话框（纯 Python QR 编码，无新依赖）。仅在显式开启时 Gateway 监听 `0.0.0.0 --allow-lan`；本机回环用长期 token 申请一次性配对码（10 分钟有效、单次兑换，不出现在日志），二维码 URL 只携带 #pair 临时配对码；`/control` 页面加载后立即从地址栏移除该片段并兑换为仅存内存的临时会话（约 2 小时），不写入 localStorage/sessionStorage；重启 Gateway 或关闭局域网开关后配对码与会话失效，启动器不会自动修改防火墙，也不会停止非本启动器启动的 Gateway。
- **AI 与贡献者指引**：新增 `AGENTS.md`（项目概览、仓库地图、运行环境、架构、开发与测试流程、硬件安全、安全、打包、已知限制与贡献规则，含设备白名单、Tracking、局域网默认关闭、凭证保护、实验性 Observing 边界、三语界面与模拟测试等维护原则）、`CONTRIBUTING.md`、根目录 `SECURITY.md`（GitHub 私下漏洞报告策略，与 `docs/SECURITY.md` 技术安全模型区分）；新增 `.github/ISSUE_TEMPLATE/` 的 Bug、硬件兼容性、功能请求表单，以及 `.github/workflows/tests.yml`（Ubuntu 系统 Python + Tk/Xvfb、Windows Python 3.11/3.13 测试、无头浏览器行为测试与干净包测试）；新文件同步纳入打包清单与安装器必需检查。
- **测试发现配置**：新增 `pytest.ini`，以 `testpaths = tests` 将默认 pytest 收集范围限制在 `tests/`，在仓库根目录直接运行 `python -m pytest -q` 不再误收集被忽略的 `artifacts/` Windows 现场脚本；`docs/DEVELOPMENT.md` 同步更新测试说明与目录表。
- **项目背景说明**：三语 README 底部新增简短的项目介绍（由业余天文爱好者创建、开发中大量使用 AI 编程工具、设计与功能源于实际观测需求并在真实天文设备上持续测试），并说明欢迎贡献、硬件报告与独立代码审查；中文与繁体中文版本同步加入对应译文。
- **CI 修复**：Ubuntu 工作流补装 `python3-pytest`（系统 Python 环境）；新增 `.gitattributes` 保持 `assets/pockethc.svg` 原始 LF 字节，并在测试中统一 SVG 换行后再校验内嵌 data URI，修复 Windows 检出 CRLF 导致的 favicon 断言失败。
- **底座支持策略调整**：按项目维护者决定，移除 ASCOM / ASCOM Alpaca 底座的厂商驱动白名单；所有已连接、暴露 ASCOM/ASCOM Alpaca 接口的底座默认支持（OmniSim 与 Sky Simulator 的实测 jog 方向/速率约定保留为精确覆盖，通用驱动采用 ASCOM 默认配置）。仍保留连接/接口/能力校验、30° 高度角门槛、显式 Tracking、停止租约与设备变更保护；非 ASCOM 原生底座仍不支持。同步更新 Control/Observing 提示文案、公共文档、`AGENTS.md` 与测试，adapter build 升至 `pockethc-adapter-20261216f` / `sharpcap-features-20261216f`。
- **目标卡片操作区调整**：`/control` 目标卡片把“前往目标”主按钮移到结果列表上方左侧并占据主要宽度，“刷新列表/搜索”按钮缩到同一行右侧，在直接列表模式下以弱化次要样式显示；结果列表仍保持卡片内滚动，减少选中靠前天体后需向下滚动才能 GoTo 以及途中误触其他目标的问题。补充静态与浏览器响应式布局测试，并刷新桌面截图。
- **控制页触控与浏览器定制**：`/control` 全局禁用非输入区域的长按菜单、文本选择与图片拖拽（`-webkit-touch-callout`、`user-select` 与 `contextmenu`/`selectstart`/`dragstart` 守卫），保留 6 位连接码/完整凭证/搜索框等输入框的原生粘贴与选择，并保留诊断文本的可复制性；SharpCap 功能卡片从右侧栏移到相机卡片正下方（移动端顺序为相机后紧接着 SharpCap，再显示目标）；新增按主题配色的更宽滚动条（普通模式 18px、戴手套模式 22px，含轨道/滑块/hover/active 状态，Firefox 标准属性回退），结果列表、诊断区与夜视面板内部滚动条同步加宽；iOS Safari 滚动条为系统覆盖式，无法由页面改变宽度。补充静态与浏览器行为测试并刷新桌面截图。
- **浏览器触控补充**：`html`/`body` 增加 `overscroll-behavior: contain`，减少手机端误触下拉刷新与整页回弹；新增 `theme-color` 元数据，登录前首屏脚本按已保存主题、运行中按深色/浅色/红色夜视实时同步浏览器顶栏颜色。补充静态与浏览器行为测试。

## 2026-12-17 — 底座十字准线开关

- **十字准线状态按钮**：只在 `/control` 底座卡片标题角落保留一个“十字准线 / Crosshair”状态按钮，不引入其他准线模式。按下启用 SharpCap 原生 `Alternative Crosshair` 十字准线，再按一下切回 SharpCap 内置 `No Reticule` 关闭；使用 SharpCap 公开 `Reticules` API（`sharpcap.reticule.status` / `sharpcap.reticule.set`，仅接受布尔 `enabled`），以 `aria-pressed` 显示当前选中且可见状态。页面加载、轮询刷新不会自动切换准线，也不发送任何相机或底座运动/Tracking 命令；状态不可用或操作失败时按钮禁用或报错，不虚报成功。三语界面、静态与浏览器行为测试、模拟后端单元测试同步更新，Control adapter build 升至 `pockethc-adapter-20261217b`。
- **文档与边界**：同步更新架构/兼容性文档中的准线 API 说明。准线开关已用 SharpCap 公开接口与模拟/浏览器测试验证，真实光学同轴校准场景仍待现场使用确认。
- **真实底座验证**：在 **iOptron HAE 29C EC（AA 模式）** 真实底座上测试通过，相机仍使用 **Sky Simulator** 模拟；随后修正准线目标为 SharpCap `Alternative Crosshair`，按钮与提示按语言简化为 `Crosshair` / `十字准线` / `十字準線`（adapter build `pockethc-adapter-20261217b`）。同步更新三语 README、兼容性、发布评审、快速开始、故障排查与贡献者文档：HAE 29C EC AA 模式列为已验证，真实星空/光学、其他 iOptron 型号与模式/固件、真实相机长稳、实体 iPhone Safari 与最终安装包仍待验收。
- **启动器手机配对入口**：将“允许同一局域网设备连接”开关与“显示手机配对二维码”按钮从折叠的“高级选项”移到默认展开的“手机扫码配对”区块，启动器打开即可看到；同步更新手机连接文档与界面测试。旧 `.132` 部署为早期 build e，尚未包含局域网配对界面，推送最新包后恢复。
- **默认触控优先布局与紧凑模式**：`/control` 默认采用原戴手套模式的大触控尺寸（主要按钮/方向键/滑块热区/滚动条与方向键滑出容差），并补齐显示设置行、诊断折叠标题、高级登录选项与十字准线按钮的触控高度；显示面板原“戴手套模式”改为“紧凑模式”（默认关闭，适合鼠标与高密度桌面）。偏好键改为 `compact`，旧 `glove` 偏好不再启用紧凑布局；同步更新三语翻译、静态与浏览器行为测试及 README 截图。
- **启动器 V2（状态驱动极简界面）**：按 `Claude-Launcher-V2.md` 与 `prototypes/TouchUI.html` 重构 Tkinter 启动器（原型保持未改动，不引入新依赖）。主界面随真实运行状态变化：IDLE 只保留星空望远镜插画与唯一主按钮；STARTING 显示真实阶段（SharpCap → Bridge → Gateway → 控制台），不伪造进度或固定时长；READY 提供“本机控制 / 手机控制”双入口大卡片，并保留 `--start-all` / `windows_one_click.cmd` 的一键直达行为；SharpCap 已运行但未加载脚本时进入明确引导页，不注入脚本也不启动第二实例。新增 `scripts/launcher_theme.py`（配色、字体、DPI 缩放）、`scripts/launcher_widgets.py`（触控按钮、星空插画、旋转加载、矢量图标与 Logo）与 `scripts/launcher_ui.py`（本机登录、手机授权/启用/二维码/配对成功/过期/帮助、诊断、日志、设置、关闭 LAN 确认、高级操作等页面），模块已纳入打包清单与安装器必需文件检查。
- **手机配对与证据化确认**：手机入口先展示隐私与连接影响说明，只有用户明确确认后才启用局域网并在验证健康状态后自动请求真实一次性配对码；已启用时直接进入二维码页。二维码 Canvas 内存绘制、显示 `mm:ss` 倒计时、过期隐藏并支持刷新；新请求/刷新/取消/关闭通过 generation 与 flow ID 丢弃迟到结果。仅回环 + 同源 + 完整长期凭证 + 已开启局域网可查询新增 `GET /api/pair/status?flow_id=...`：返回非敏感 `flow_id`（不返回配对码、会话或长期凭证）、仅 `pending/redeemed/unknown` 与剩余时间，有界且 10 分钟过期，Gateway 重启后变为 `unknown`；只有收到 `redeemed` 才显示“手机配对成功”。旧一次性兑换与临时会话逻辑保持兼容，`GATEWAY_BUILD` 升至 `pockethc-control-20261217a` 并新增 `pairing-status` 特性标记。
- **三语言与视觉回归**：简体中文源文案与英文、繁体中文表补齐全部新页面、错误与提示字符串，键集与占位符一致；运行中切换语言即时更新可见文本并保留当前页面、忙碌状态、配对状态与倒计时，不重启服务也不重新签发二维码。开发用 `tools/launcher_visual_review.py`（不随正式包发布，全部使用合成凭证、配对 URL 与假后端）生成三语言 × 1.0/1.25/1.5 缩放 × 18 页面共 162 张截图与三语言总览到 `artifacts/launcher-v2-review/`，已检查无截断、重叠或布局溢出。
- **所有权与可移植性**：保留仅停止本启动器启动并经 PID/进程身份校验的 Gateway、外部服务拒绝重启/停止、关闭时局域网警告、SharpCap 引导和 Observing 手动入口等安全边界；POSIX 主机缺少 `psutil` 时使用只读 `lsof` 回退解析监听 PID。另修复 Tk 字体对象在工作线程被回收时调用 Tcl 造成潜在死锁的问题（按 root 复用字体并禁止跨线程终结调用）。
- **文档与验证**：同步更新三语 README、快速开始、手机连接、安全、架构、开发、故障排查与贡献者指引。内部 `python -m pytest -q` 501 项通过；`tests/test_windows_launcher.py tests/test_i18n.py tests/test_control_package.py tests/test_package_build.py` 186 项通过；浏览器行为回归 42/42 场景通过；`windows_launcher.py --self-test` 9 项场景通过、`--ui-smoke` 通过并验证停止自启动 Gateway；干净源码包构建扫描 0 问题，临时副本运行 `python -m unittest discover -s tests -t tests -q` 122 项通过。以上均为自动化/模拟验证；Windows 原生界面与高 DPI 实机、最终安装包、实体手机扫码与真实触控、真实天文硬件未在本轮新增验证，仍按原状态待现场验收。

- **启动器交互修正（不提前打开 Web）**：`--start-all` / `windows_one_click.cmd` 仍会自动启动 SharpCap、Bridge 与 Gateway，但成功后只进入 READY 双入口页，不再提前自动打开浏览器；只有用户在本机控制页点击 **打开本机控制台** 时才调用 `webbrowser.open`，避免浏览器已提前打开、复制连接码后再次点击又出现第二个页面。桌面快捷方式与普通启动器使用同一明确流程；新增测试覆盖 start-all → READY → 本机入口均不打开浏览器、确认按钮仅打开一次。
- **TouchUI 构建标识**：`GATEWAY_BUILD` 改为 `touchui-control-20261217b`，Control `ADAPTER_BUILD` 改为 `touchui-adapter-20261217c`，设置页“关于”和连接诊断中的构建信息不再出现 PocketHC 字样。兼容标识（`PocketHC` 数据目录、`POCKETHC_TOKEN`、安装器 AppId、`assets/pockethc.ico`/`.svg`）按约束保持不变。

- **全局默认英文与顶部栏语言按钮**：共享语言偏好默认值由 `zh-CN` 改为 `en`（`bridge/config.py`、启动器 `read_token` 与 `launcher_i18n` 回退同步），新安装或无效设置下启动器与 `/control` 均默认英文；已保存的语言偏好保持不变。语言选择从设置页移到启动器顶部栏常驻地球语言按钮，所有页面（含首页、错误、SharpCap 未加载脚本、二维码、设置、忙碌状态）均可见；点击展开三选一菜单（原生名称 `简体中文 / 繁體中文 / English`），当前语言高亮，支持键盘焦点与 Esc 关闭，选择后立即切换并保持当前页面、忙碌状态、配对状态、二维码对象与倒计时，不重启服务、不重新签发二维码。设置页移除语言分组；更新三语 README、快速开始、故障排查、架构、开发说明与视觉回归场景（新增 `language_menu`）。

- **真机现场验收通过（2026-12-17）**：项目所有者在 **iOptron HAE 29C EC（AA 模式）** + **ZWO ASI585MC** + **Surface Go 3** 上完成真机现场测试：连接赤道仪、相机功能、GoTo、Tracking、解析、标注、天体列表与拍照均成功，判定真机测试通过；同日通过 Inno Setup 安装包 `0.1.0-preview-20261217` 在 Surface Go 3 上完成干净安装，随包运行 122 项测试与启动器自检通过。同步更新三语 README、兼容性、发布评审、快速开始、开发与实验性说明以及真机验证清单；仍待验证：真实星空下的显式 Solve + Sync 与更多光学配置、其他 iOptron 型号/连接模式/固件及长时或断连边界、相机长时间运行、实体 iPhone Safari 与安装包原地升级。

- **Windows 内置运行时监听 PID 回退修复**：内置 Python 运行时不含 `psutil` 时，启动器 `listener_pid` 在 Windows 返回 `None`，导致启动器无法确认自己启动的 Gateway 所有权，开启手机局域网/二维码时误报 `external_gateway`（“运行中的 Gateway 不是本启动器启动的”）。新增只读 `netstat -ano -p tcp` 回退解析监听 PID（按本地端口与远端端口 0，不依赖 Windows 显示语言），补充 Windows 路径与失败/杂数据回归测试；不改动 Gateway、SharpCap 或设备逻辑。

- **方向键标签与真实 iOptron 转向修复**：`/control` 与实验性 Observing 方向键不再标注 RA/Dec、东西南北，仅保留箭头（无障碍标签改为向上/下/左/右移动），移动状态文字同步使用方向箭头，避免 AltAz/地平模式误导。2026-12-17 在 iOptron HAE 29C EC（AA/AltAz 模式）+ ASCOM V10.02 真机测试确认上下与左右都需要按轴校正：新增该 iOptron 驱动的精确覆盖，轴 1（上下）为标准正向 `+1.0`、轴 0（左右）为 `-1.0`；通用 ASCOM 默认仍为标准正向 `+1.0`（OmniSim/Sky Simulator 的已测覆盖保持 `-1.0`），并补充真实 iOptron 身份与四方向正负映射回归测试。

- **公开预览发布准备（0.1.0-preview-20261217）**：版本默认值统一为 `0.1.0-preview-20261217`，`release-manifest.json` 的 `distribution_status` 切换为 `public-preview`（保留已知限制字段）；安装器 Inno 脚本更新默认版本，并将发布者/支持/更新链接修正为 `https://github.com/hongming/TouchUI-for-SharpCap`、`/issues`、`/releases`。三语 README、Quick Start、兼容性、发布评审、第三方许可说明、开发/实验性说明与 AGENTS 同步改为公开预览状态，加入 GitHub Releases 下载与 SHA-256 校验说明、未签名安装包 SmartScreen 提示、升级/卸载与用户数据保留说明、实体 iPhone Safari 与方向键修复结果及剩余预览限制。更新实机验证清单记录实体 iPhone Safari 验证、Gateway 所有权修复与 iOptron 按轴方向校正结果；干净包测试 123 项通过、发布扫描 0 问题。

- **README 实机照片与截图更新**：三语 README 新增 2026-12-17 真机现场照片小节，选用 PC 端星点解析与标注、实体 iPhone Safari 夜视实时预览与底座控制两张照片；已去除设备序列号、本机用户路径与局域网地址等可识别信息并压缩为 PNG。同步用当前箭头版界面重新生成桌面与手机模拟截图，替换旧的 N/S/E/W、RA/Dec 方向键截图；新增图片纳入打包清单与包测试。

## 2026-12-18 — 首页与文档导航

- 三语首页前置下载与实机照片，登录和实验界面截图移入对应指南。新增文档索引、无硬件开发入门、代码索引及实机反馈指南。
