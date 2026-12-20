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

## 2026-12-19 — 文档补充 SharpCap Pro 要求

- **SharpCap Pro 许可说明**：SharpCap 官方文档将 Python Scripting 列为 SharpCap Pro 功能，而 TouchUI 适配层通过 SharpCap Python 脚本加载；三语 README、Quick Start、Compatibility 与贡献者指引明确列出运行 TouchUI 需要 SharpCap Pro，并注明部分 SharpCap 原生功能也可能仅 Pro 版本提供；TouchUI 读取实际能力并交由 SharpCap 执行许可检查，不绕过授权。

- **低风险第一批：位深、保存格式与 SharpCap 缩放**：`/control` 新增“位深与保存格式”折叠卡片：从 SharpCap `ColourSpace.AvailableValues` 读取并选择相机实际支持的色彩空间/位深（`camera.format.set`），从 `OutputFormat` 读取并仅列出 SharpCap 实际提供的 PNG / FITS 静态保存格式（`camera.output_format.set`），写入后以 SharpCap 读回值显示；AVI/SER 视频录制不纳入本批。“显示与缩放”折叠卡片新增 SharpCap 显示缩放（`display.zoom.set`，写 `SharpCap.ZoomPercent`，0=自动，最高 1600%），自动适应、±25% 调整、100% 复位与滑块均以读回值更新；缩放为纯显示操作，不改变相机、保存内容、底座或 Tracking。新增命令已纳入 Control 白名单与 Gateway 长超时集合；三语界面、适配器与浏览器模拟测试同步更新，Control adapter build 升至 `touchui-adapter-20261219a`，Gateway build 升至 `touchui-control-20261219a`。
- **验证**：本机 `python3 -m pytest -q` 512 项通过；无头 Chrome 行为测试 43/43 场景通过；干净源码包构建 89 文件、扫描 0 问题，临时副本 `python3 -m unittest discover -s tests -t tests -q` 124 项通过。以上均为自动化或模拟验证；SharpCap 真实相机/驱动下的 `ColourSpace`、`OutputFormat` 与 `ZoomPercent` 读写尚未在本轮真机复核。

- **中风险第二批：摄像头列表与切换**：`/control` 相机卡片新增“摄像头选择”折叠区，读取 SharpCap `Cameras` 列表并通过 `camera.list` 返回索引、设备名与当前选中标记；用户显式点击“切换”才发送 `camera.select`（同时携带索引与设备名，列表变化时返回 `camera_list_changed` 拒绝误选）。切换前要求无相机采集、无实时预览会话、无解析/识别、无 SharpCap 深空标注、无底座 jog/任务/运动；底座仅处于 Tracking 静止状态不会阻止切换，且切换不会发送任何 Tracking、GoTo、Sync、jog 或底座命令。成功后校验 SharpCap 读回的选中设备，清空预览/求解缓存与旧终止结果（Observing 扩展同时清除标注标定与预览会话绑定），再刷新相机与格式面板；本批不提供关闭相机（`SelectedCamera = None`）操作。新命令已纳入 Control 白名单，`camera.select` 使用 45 秒长超时；三语界面、适配器/浏览器模拟测试同步更新，Control adapter build 升至 `touchui-adapter-20261219b`，Gateway build 升至 `touchui-control-20261219b`。
- **验证（第二批）**：本机 `python3 -m pytest -q` 514 项通过；无头 Chrome 行为测试 44/44 场景通过；干净源码包构建 89 文件、扫描 0 问题，临时副本 `python3 -m unittest discover -s tests -t tests -q` 124 项通过。以上均为自动化或模拟验证；真实 SharpCap 多摄像头切换、设备占用报错与热插拔/列表重排尚未在本轮真机复核。

- **高风险第三批：底座列表与显式连接/断开**：`/control` 底座卡片新增“底座连接”折叠区，通过 `mount.list` 只读列出 SharpCap `Mounts`（当前选中与连接状态），并通过 `mount.connection.set` 对 SharpCap 当前选中的 ASCOM / ASCOM Alpaca 底座执行显式连接或断开。请求携带 `connected` 与当前底座的稳定身份字段；后端校验身份不匹配（`mount_changed`）、ASCOM 身份、状态可读性与空闲条件，拒绝在任务、jog/`stop_pending`、slewing、解析/识别或控制占用期间操作，且断开前要求 Tracking 已关闭且 Tracking/Slewing 回读可读，绝不发送 Stop、GoTo、Sync、Park/Unpark、Tracking 或 jog 命令。仅写入 SharpCap 底座代理的 `Connected` 属性；成功以代理/ASCOM 回读证据为准，异步驱动未立即变化时返回 `confirmed: false` 并由页面轮询 `mount.status`，不虚报成功。三语确认/提示与状态说明同步补齐；`mount.connection.set` 纳入 Gateway 45 秒长超时集合；Control adapter build 升至 `touchui-adapter-20261219c`，Gateway build 升至 `touchui-control-20261219c`。
- **验证（第三批）**：本机 `python3 -m pytest -q` 523 项通过；无头 Chrome 行为测试 45/45 场景通过；干净源码包构建 89 文件、扫描 0 问题，临时副本 `python3 -m unittest discover -s tests -t tests -q` 131 项通过。以上均为自动化或模拟验证；真实 SharpCap + 真实 ASCOM 驱动的端口打开/关闭、异步完成与重连行为尚未在本轮真机复核，仍需现场验证。

- **第四批：真实单帧拍摄与原生 AVI/SER 录制**：保留顶栏「拍摄」为较轻的 `DisplayStretch.SaveAsViewed()` 当前显示拉伸画面保存路径，并在 `/control` 相机侧新增“真实拍摄与录制”卡片，明确区分真实拍摄：
  - 位深与保存格式卡片现在列出 SharpCap 实际提供的 PNG、FITS、AVI、SER；顶栏「拍摄」仅在 PNG/FITS 且无真实拍摄/录制时可用，后端同样拒绝视频格式与繁忙状态。
  - `camera.capture.still` 通过 SharpCap 公开单帧接口（优先 `CaptureSingleFrameToAsync`，带取消令牌；回退同步 `CaptureSingleFrameTo`）写入 SharpCap `CaptureFolder` 下的唯一 `TouchUI_*` 文件；仅当任务完成且文件存在且非空时报告 `saved`，支持 `camera.capture.cancel` 与 `camera.capture.status` 轮询读回（路径、大小、错误、原生状态）。同步采集失败、格式不符、相机未开、是否支持静帧、实时预览/解析/标注/底座运动/其他拍摄占用均拒绝。
  - `camera.recording.start` / `camera.recording.stop` 使用 SharpCap 原生 `CaptureConfig.CaptureLimitType.TimeLimited`（1–3600 秒）、`PrepareToCapture`、`RunCapture`、`StopCapture` 录制 AVI/SER；状态读取 `Capturing`、帧数、最后文件名；停止最多等待约 3 秒确认 `Capturing == False`，未确认保持 `stopping` 并显示等待提示，不虚报已停止；SharpCap 外部启动的录制也会被识别并可停止。所有新增命令都在 Control 白名单，写操作使用 45 秒 Gateway 长超时；新增 `bridge/capture.py` 纯 CPython 状态机与适配器/浏览器模拟测试。
  - 真实拍摄/录制期间会阻止相机切换、参数/格式写入、底座连接变更、标注/解析/识别、实时预览、保存显示画面与手动 jog；取消/停止/状态查询保持可调度，且新增动作不发送任何 Tracking、GoTo、Sync 或底座移动命令。Gateway HTTP 服务器监听队列提升到 64，避免浏览器一次刷新并发请求达到连接上限时丢连接。
  - Control adapter build 升至 `touchui-adapter-20261219d`，Gateway build 升至 `touchui-control-20261219d`；三语界面与翻译同步更新，打包清单加入 `bridge/capture.py` 与 `tests/test_capture.py`。
- **验证（第四批）**：本机 `python3 -m pytest -q` 548 项通过；无头 Chrome 行为测试 46/46 场景通过；干净源码包构建 91 文件、扫描 0 问题，临时副本 `python3 -m unittest discover -s tests -t tests -q` 154 项通过。以上均为自动化或模拟验证；真实相机上 FITS/PNG 单帧写入、AVI/SER 编码器/驱动差异、取消时序、侧车文件、长时录制与外部 SharpCap 录制交互尚未在本轮真机复核，仍需现场验证。

- **第五批：相机温度/制冷、TargetName 与 SharpCap 原生快捷项**：
  - 相机侧新增“温度与制冷”折叠卡片：`camera.thermal.status` 读取 SharpCap 相机公开的 `Temperature`、`HeatSinkTemperature`、`CoolerOnOff`、`CoolerPower`、`TargetTemperature` 控件（含 `FindByName` 回退）；`camera.thermal.set` 仅在对应控件存在、`Available`/`Connected`、非只读、手动可用、非自动模式且目标温度在设备范围内时才写入 `target_temperature` 或 `cooler_on`（支持字符串/布尔/选项值映射与读回确认）。相机不支持制冷、仅有只读温度或控件不可用时返回结构化 `unsupported`/`read_only` 拒绝，页面禁用目标温度和制冷按钮并明确提示，绝不强行发送制冷指令；新增纯 CPython 模块 `bridge/thermal.py` 及 15 项单元测试。
  - 目标卡片新增“SharpCap 目标名称”：显式输入或点击“使用所选目标”（自动清理星表名称中的保留文件名字符）后调用 `scope.target_name.set` 写 `SharpCap.TargetName`，拒绝空值、超长、控制字符与路径保留字符，并显示读回确认。
  - 新增“SharpCap 原生快捷项”折叠卡片：`scope.night_mode.set` 切换 `NightModeControl.Enabled`，`scope.keep_awake.set` 切换 `KeepAwake`，`scope.live_view.restore` 使用相机 `LiveView`/`StartPreview`（不使用语义未明确的 `StartInLiveView` 偏好项）恢复原生实时画面；`scope.status` 轮询读回状态。实时画面恢复在采集/录制、实时预览会话、解析/识别、深空标注、底座 jog/任务或繁忙时拒绝，并显示未确认状态；这些动作均不发送 Tracking、GoTo、Sync 或底座移动命令。
  - 新命令纳入 Control 白名单，`camera.thermal.set` 与 `scope.live_view.restore` 使用 45 秒 Gateway 长超时；三语界面与翻译同步更新，打包清单加入 `bridge/thermal.py` 与 `tests/test_thermal.py`。Control adapter build 升至 `touchui-adapter-20261219e`，Gateway build 升至 `touchui-control-20261219e`。
- **验证（第五批）**：本机 `python3 -m pytest -q` 565 项通过；无头 Chrome 行为测试 48/48 场景通过；干净源码包构建 93 文件、扫描 0 问题，临时副本 `python3 -m unittest discover -s tests -t tests -q` 169 项通过。以上均为自动化或模拟验证；真实相机/驱动上的温度与制冷控件命名、离散值/异步读回、无制冷相机行为，以及 SharpCap 4.1 下的 TargetName、原生夜视模式、保持唤醒与实时画面恢复尚未在本轮真机复核，仍需现场验证。

- **第六批：电动调焦（页脚非重要位置、能力门控）**：
  - 在 `/control` 页面底部新增默认折叠的「电动调焦 / Electric focuser」页脚卡片（位于主三列网格之外，不挤占目视主操作区）：显示 SharpCap 已选中调焦器的名称、当前位置/移动中状态、温度（如公开）与行程范围；提供步进输入、± 步进按钮、显式目标位置移动与「停止调焦」。
  - 新增纯 CPython 模块 `bridge/focuser.py` 与 `focuser.status` / `focuser.move` / `focuser.stop` 命令，仅操作 `SharpCap.Focusers.SelectedFocuser`，绝不自动选择或连接调焦器。仅当调焦器存在、已连接、支持绝对定位、位置/行程（`MaxStep`）/运动状态（`IsMoving`）可读且空闲时允许 `Move(position)`（整数 `0..MaxStep`）；相对定位、断开、缺少停止接口或读回不可用的调焦器在界面禁用并返回结构化拒绝。
  - 停止接口按能力探测（包装器 `Halt`/`Stop`/`StopMove`/`Abort`，再回退 `AscomFocuser.Halt`/`Stop`/`Abort`）；没有停止接口时按钮禁用且拒绝。到达与停止均以读回确认，停止未确认不会虚报成功；针对 SharpCap `IsMoving` 在内部回程/过冲阶段可能短暂报 false 的问题，控制器维护 30 秒待确认目标窗口，超时后标记为未确认且不会把第二次移动排入队列。演示/模拟测试覆盖待确认、迟到到达、超时未确认、停止确认/未确认/不支持、连接丢失与调焦器切换。
  - 实时只读预览会话保持开启时允许调焦（便于目视对焦）；采集/录制、解析/识别、深空标注、底座 jog/任务或繁忙准入时拒绝移动；停止不排在移动/解析之后。调焦命令不发送任何 Tracking、GoTo、Sync 或底座移动命令，也不写入温度补偿（`TempComp`）。新命令纳入 Control 白名单，`focuser.move` 使用 45 秒 Gateway 长超时；三语界面/翻译同步更新，打包清单加入 `bridge/focuser.py` 与 `tests/test_focuser.py`。Control adapter build 升至 `touchui-adapter-20261219f`，Gateway build 升至 `touchui-control-20261219f`。
- **验证（第六批）**：本机 `python3 -m pytest -q` 587 项通过；无头 Chrome 行为测试 49/49 场景通过（新增 1M）；干净源码包构建 95 文件、扫描 0 问题，临时副本 `python3 -m unittest discover -s tests -t tests -q` 189 项通过。以上均为自动化或模拟验证；真实 SharpCap 4.1/ASCOM 调焦器上的 `IsMoving` 回程/过冲时序、`MaxStep`/停止接口差异、温度补偿行为、实际机械移动与停止读回尚未在本轮真机复核，仍需现场验证。

- **修复（2026-12-19 真机发现）**：`camera.select` 在请求线程持有 `solves.lock` 时调用 SharpCap Dispatcher，UI 回调内又调用 `solves.clear_terminal()` 重新获取同一把非跨线程可重入的锁，导致 SharpCap UI 主线程永久死锁（界面看似已打开相机但页面无响应、Bridge 超时）。已将 `clear_terminal()` 移到 Dispatcher 回调返回之后、仍在本请求线程持锁期间执行，并让契约测试的假 Dispatcher 使用独立 UI 线程（带死锁超时）来覆盖此问题。Control adapter build 升至 `touchui-adapter-20261219g`。

- **修复（启动器残留/无响应 SharpCap 误报“已连接”）**：`bridge_ping` 在 `ping` 成功后追加一次经 SharpCap UI 调度线程的 `display.get` 探测；若 Bridge 监听线程仍能回 `ping`，但 SharpCap 界面线程无响应（如卡死或残留后台进程），启动器不再显示“系统已就绪/复用现有实例”，而是进入「SharpCap 未响应」状态并提示在任务管理器中结束 `SharpCap.exe` 后重新检查；`start_sharpcap`/`start_all` 同样拒绝复用无响应实例且不自动结束 SharpCap。诊断页显示“ping 正常，但 SharpCap 界面无响应”。新增三语提示与基于独立 UI 线程/超时的测试。

- **修复（启动器在无相机/空 SharpCap 时误报“SharpCap 未响应”且未启动 Gateway）**：真机 2026-12-19 发现全新启动 SharpCap 尚未选择相机时，`display.get` 经 UI 线程返回结构化拒绝 `unsupported`（`Display control BlackLevelControl is unavailable`）。旧的 UI 探测把所有非 `ok` 响应当作界面无响应，导致启动器 `start_sharpcap` 在超时后放弃、`start_all` 不继续启动 Gateway，界面同时显示「SharpCap 未响应」与 Gateway 未运行。现改为：只要 `display.get` 在 UI 调度线程内返回结构化响应（成功或适配器回调内拒绝，如 `unsupported`/`backend_error`）即证明界面线程可响应；仅超时、连接关闭/探测错误及 `unknown_command`/`unauthorized` 等监听层错误判为无响应。补充无相机 `unsupported` 与监听层错误两类回归测试。

- **修复/体验（拍摄按钮变灰；本机启动自动登录）**：
  - 真机发现 SharpCap 保存格式停留在上次录制使用的 `SER file (*.ser)` 时，顶栏「拍摄」与「真实单帧」按钮都会变灰不可用。新增页面态格式适配：只要相机公开 PNG/FITS（或 AVI/SER）任一兼容格式，静态拍摄与录制按钮保持可用；点击时若当前 `OutputFormat` 与操作不匹配，先通过 `camera.output_format.set` 自动切换到首选兼容格式（静态：PNG→FITS；视频：SER→AVI）并显示「保存格式已切换为 {format}」，再执行拍摄/录制。适配器与 Gateway 仍对直接 API 调用严格校验当前格式，未放宽后端保护；三语提示、文档与浏览器行为场景同步更新。
  - 新增本机自动登录：启动器点击「本机控制」时以完整凭证经回环 `POST /api/local/create` 申请一次性本机登录码（5 分钟有效、仅存 Gateway 内存、永不记录日志），打开 `http://127.0.0.1:8080/control#local=<一次性码>`；页面立即从地址栏移除片段并经同源回环 `POST /api/local/redeem` 换成仅限回环使用的内存会话（最长 2 小时，Gateway 重启失效），本机启动无需再手动输入连接码。创建需完整凭证，兑换需回环+同源+一次性码；长期凭证不进入任何 URL。该机制独立于局域网配对，未开启 `--allow-lan` 时 `/api/pair/*` 仍返回 `lan_disabled`；自动登录不可用或过期时仍回退到原登录页（6 位码/高级凭证），手动本机登录方式保留。Gateway build 升至 `touchui-control-20261219g`（新增特性 `local-auto-login`）。
- **验证（2026-12-19 拍摄格式适配与本机自动登录）**：本机 `python3 -m pytest -q` 600 项通过；无头 Chrome 行为测试 50/50 场景通过（更新 1J，新增 1N）；干净源码包构建 95 文件、扫描 0 问题，临时副本 `python3 -m unittest discover -s tests -t tests -q` 193 项通过。以上为自动化/模拟验证；真机上的自动格式切换与自动登录链路待部署后在 `.31.70` 核对。

- **修复（2026-12-19 真机发现：保存格式应用/真实单帧提示“保存格式设置失败”）**：根因是 SharpCap 保存的相机配置把 `OutputFormat` 置于自动模式（`Output Format=SER file (*.ser)(Auto)`），`bridge/controls.py` 对所有 automatic 控件一律以 `auto_enabled` 拒绝写入，导致格式应用、无相机格式自动切换和真实单帧都失败。现对离散格式控件 `OutputFormat`、`ColourSpace`、`Binning` 的显式人工写入先关闭 SharpCap 自动模式再校验/写入（若驱动拒绝关闭仍返回 `auto_enabled`）；Exposure、Gain 与制冷/温度控件保持 strict automatic-mode 拒绝。适配器 build 升至 `touchui-adapter-20261219h`。真机热重载到 PID 12712 后实测：`camera.output_format.set` PNG/FITS/SER 均成功，`output_automatic` 由 true 变为 false；经 Gateway 发起 `camera.capture.still` 实际保存 PNG 971,233 字节（`C:\Users\admin\Desktop\SharpCap Captures\TouchUI_20261219_211820_4b37ae32.png`）。新增单元测试覆盖自动模式关闭及驱动拒绝场景。本机 `python3 -m pytest -q` 602 项通过；干净包测试 195 项通过；远端自带运行时 330 tests OK (skipped=4)。

- **调整（2026-12-19：移除底座列表 UI，仅保留显式连接/断开）**：底座由 SharpCap 配置/选择并随相机启动加载（默认不连接），因此 `/control` 的「底座连接」不再显示底座列表和「刷新底座列表」按钮，页面也不再轮询或调用 `mount.list`；仅显示当前选中底座的连接状态，保留单一「连接底座 / 断开底座」显式操作。后端只读 `mount.list` 命令保留为诊断接口，不再由界面暴露。原有安全约束全部保留：仅操作 SharpCap `SelectedMount`、校验身份字段、任务/jog/`stop_pending`/slewing/解析识别/繁忙时拒绝、Tracking 开启或状态不可读时拒绝断开、以回读确认并轮询 `mount.status`、绝不自动发送 Tracking/GoTo/Sync/Stop/Park 或移动命令。三语说明改为“底座在 SharpCap 中选择并随相机配置加载；TouchUI 仅连接或断开当前选中底座，不切换底座”，并同步更新测试与文档。
- **验证（移除底座列表 UI）**：本机 `python3 -m pytest -q` 602 项通过；无头 Chrome 行为测试 50/50 场景通过（更新 1D，验证列表元素/轮询和 `mount.list` 调用消失，连接/断开及其防护保留）；干净源码包构建 95 文件、扫描 0 问题，临时副本 `python3 -m unittest discover -s tests -t tests -q` 195 项通过。以上均为自动化/模拟验证；随后已覆盖部署至 `.31.70` 安装目录（备份 `C:\PocketHC-installed-backup-20261219-pre-mount-ui-removal`，97/97 SHA 校验通过，运行时文件 1783 个保持不变，随包测试 330 OK/skipped 4），并用已安装运行时在回环临时端口 18083 启动临时 Gateway 后核对线上 `/control`：HTTP 200、响应字节与磁盘文件 SHA-256 一致、无 `mountList`/`mountListRefresh`/`mount.list`/旧刷新按钮文案、保留 `mountConnectionApply` 与新三语说明；`/health` 为 `touchui-control-20261219g`（loopback-only），`/observing` 404；临时 Gateway 已停止且远端临时文件已清理。

- **功能（2026-12-19：Live Stacking 已开启会话控制）**：`/control` 在 SharpCap 卡片下方新增默认折叠的「实时叠加」卡片，仅通过 SharpCap 公开的 `IApplication.IsLiveStacking` / `IApplication.LiveStacking`（`ILiveStackTransform` / `ILiveStackActions`）控制**已在 SharpCap 中开启**的实时叠加会话；SharpCap 公开脚本接口没有 Start/Stop 方法，TouchUI 不提供开始/停止，也不使用 UI 点击模拟、键盘注入或 AvalonDock 内部状态。卡片显示叠加状态（叠加中/已暂停/未开启/不可用）、已叠加帧数、已处理总帧数和当前对齐漂移；提供显式暂停/继续、确认后重置、自动拉伸与自动白平衡，以及「保存叠加（16 位）」和「保存为所见画面」。
  - 新增纯 CPython 模块 `bridge/livestack.py` 与 `livestack.status` / `livestack.action` / `livestack.save` 命令。暂停/继续与重置以 SharpCap 读回确认；自动拉伸/白平衡只报告已发送（公开接口无读回，不虚报确认）；保存使用 `SaveFrame(16, null)` 或 `SaveFrameAsSeen(null)`（回退 `SaveImageWithDisplayStretch(null)`），始终使用 SharpCap 默认文件名/位置且不接受调用方路径，仅当 SharpCap 报告新增保存文件且该文件存在、非空时返回 `confirmed: true`，否则如实报告未确认。未开启、变换对象不可用、已叠加帧数不可读或为 0、采集/录制、解析/识别、底座 jog/任务或繁忙准入时拒绝操作；不发送 Tracking、GoTo、Sync、底座移动、相机控制或叠加开始/停止命令。
  - 修复通用 Bridge `Router` 热重载时只替换适配器、未刷新命令白名单的问题：当 Router 使用适配器声明的白名单时，`bridge.reload_adapter` 现会刷新为替换后的声明白名单，同时保留调用方传入的更窄显式白名单。Control adapter build 升至 `touchui-adapter-20261219i`，Gateway build 升至 `touchui-control-20261219h`（新增特性 `live-stacking`）；`livestack.action`/`livestack.save` 纳入 Gateway 45 秒长超时集合；三语界面/翻译同步更新，打包清单加入 `bridge/livestack.py` 与 `tests/test_livestack.py`。
- **验证（Live Stacking）**：本机 `python3 -m pytest -q` 625 项通过；无头 Chrome 行为测试 51/51 场景通过（新增 1O，覆盖未开启只读、暂停/继续、自动调整、16 位叠加与所见保存、未确认保存、确认后重置、变换不可用与后端繁忙拒绝，并断言从未发送 `livestack.start/stop` 或底座/相机/调焦命令）；干净源码包构建 97 文件、扫描 0 问题，临时副本 `python3 -m unittest discover -s tests -t tests -q` 216 项通过。以上为自动化/模拟验证。随后将最终包覆盖部署到 `.31.70` 安装目录（ZIP SHA-256 `39295abb00dcda986673bfcbde3009c22d0f096921449078cb9e850409c71db5`，备份 `C:\PocketHC-installed-backup-20261219-pre-livestack`，99/99 SHA 校验通过，运行时文件 1785 个保持不变，随包运行时测试 351 OK/skipped 4）；用已安装运行时启动回环临时端口 18084 的临时 Gateway 核对：`/health` 为 `touchui-control-20261219h`、loopback-only、含 `live-stacking`，线上 `/control` 与磁盘文件 SHA-256 一致、含 `liveStackCard` 且无 `livestack.start`，`/observing` 404；热重载后适配器 ping 已列出 `livestack.action/save/status`，但当前已在运行的 SharpCap 进程启动于新命令加入之前，其内存 Router 白名单仍是旧集合，`livestack.status` 在临时 Gateway 上返回 `unknown_command`，需重启 SharpCap/重新运行 `scripts\sharpcap_start.py` 并重新打开 TouchUI 才能加载新 Gateway 与 Router 白名单。真实 SharpCap 4.1 活跃 Live Stacking 会话上的暂停/继续/重置读回、自动调整以及 `GetSavedFiles`/`SaveFrame`/`SaveFrameAsSeen` 实际写入行为尚未完成真机验证；临时 Gateway 已停止，远端临时文件已清理，证据保存在本机 `artifacts/deploy-192.168.31.70-20261219-livestack/`。

- **体验（2026-12-19：启动器默认使用小窗口）**：启动器仅用于一键启动 SharpCap、打开本机控制台或展示扫码入口，不再以偏大窗口启动。默认逻辑尺寸由 `560×540` 调整为 `420×420`（仍按 Windows DPI 缩放，最小 `400×380`），窗口可手动放大；初始化时若窗口管理器给出最大化/zoomed 等状态会先恢复为普通窗口，并在窗口映射后（idle、80 ms 与 400 ms）再次检查：若 Windows 快捷方式/`.cmd` 包装在窗口映射后才套用最大化状态或窗口尺寸大于紧凑尺寸，则恢复为普通窗口与默认尺寸。Windows 上同时直接查询 Win32 `IsZoomed(hwnd)` 并在必要时调用 `ShowWindow(SW_RESTORE)`，以覆盖启动显示状态已最大化但 Tk `wm state` 仍报告 `normal`（仅设置 `wm geometry` 无法还原）的情况；后台/隐藏状态启动时不主动弹出窗口。扫码页按实际可用高度计算二维码尺寸，在默认小窗口内保留 5 像素模块（默认 `225` 逻辑像素），窗口更小时自动收缩；缺失脚本、手机访问许可、手机打不开帮助等较长页面改为可滚动，避免在小窗口内截断操作按钮。三语界面与现有安全/进程规则不变。
- **验证（启动器小窗口）**：本机 `python3 -m pytest -q` 628 项通过（新增窗口尺寸/非最大化/DPI、窗口映射后延迟恢复最大化的测试与可滚动引导页测试）；`python3 scripts/windows_launcher.py --self-test --port 18091` 9 场景通过且无凭证泄漏，`--ui-smoke --port 18092` 退出码 0；合成数据三语多倍率截图复核 `idle` / `ready` / `phone_qr` / `missing_bridge` / `phone_permission` / `phone_help` 等页面（macOS Tk 合成渲染，不代表 Windows 原生显示）；干净源码包构建 97 文件、扫描 0 问题，临时副本 `python3 -m unittest discover -s tests -t tests -q` 216 项通过。上述均为自动化/模拟验证；Windows 真机（含高 DPI Surface Go 3）上的窗口外观与实际扫码清晰度待部署后复核。

## 2026-12-20 — 移除底座与调焦器的连接/断开操作

- **调整（设备选择与连接归 SharpCap）**：底座和电动调焦器由 SharpCap 选择并连接（随相机配置加载；调焦器本就没有连接/断开命令与界面）。按要求从 `/control` 移除底座「底座连接」折叠区、连接/断开按钮、确认框、轮询等待及相关三语翻译；移除 `mount.connection.set` 的 Control 白名单、Gateway 长超时集合、适配器 handler（`mount_connection_set` 及扩展钩子）、`MountController.connection_set` 与仅服务于它的身份校验辅助代码，观察模式的连接后钩子覆盖一并移除。后端只读诊断命令 `mount.list` 保留但界面不暴露；`mount.status` 与 `focuser.status` 及既有 Tracking、GoTo、Sync、急停、jog/租约、30° 高度门控、能力/身份与显式 Tracking 安全规则全部保留，调焦器仍只有 `focuser.status` / `focuser.move` / `focuser.stop`，不发送任何设备连接变更。界面提示改为明确说明底座/调焦器需在 SharpCap 中选择并连接，本页不提供连接或断开。Control adapter build 升至 `touchui-adapter-20261220a`，Gateway build 升至 `touchui-control-20261220a`；同步更新 AGENTS、架构/兼容性/快速开始/发布评审/疑难排查/README 与打包限制说明。
- **验证（移除连接/断开）**：本机 `python3 -m pytest -q` 622 项通过；无头 Chrome 行为测试 51/51 场景通过（改写 1D 断言在线页面无底座/调焦器连接控件、无 `mount.connection.set` 或调焦器连接命令、不轮询 `mount.list`，并保留其余底座/调焦器安全场景）；干净源码包构建 97 文件、扫描 0 问题，临时副本 `python3 -m unittest discover -s tests -t tests -q` 210 项通过。以上均为自动化/模拟验证；本轮未部署真机。

- **体验（2026-12-20：control 页面 P0 单列优先）**：将 `/control` 默认布局统一为单列触控流，取消原先 `>999px` 三列与 `600–999px` 两列的自动规则，手机、平板与触控屏电脑都使用同一顺序；单列卡片、顶栏内容与电动调焦页脚统一限制在最大 `760px` 并居中，手机保留 8px 安全边距。按现场操作依赖重排 DOM：**相机状态与选择（紧凑）→ 底座 → 曝光与增益 → 目标 → 实时预览 → 实时叠加 → 真实拍摄与录制 → SharpCap 解析/标注 → 显示与缩放 → Binning → 位深与保存格式 → 温度与制冷 → SharpCap 原生快捷项 → 诊断**，电动调焦仍在页脚。原「相机」卡片拆为顶部「相机」状态/摄像头选择卡与 `area-camera-controls`「曝光与增益」卡（新三语标题 `曝光与增益`），保留全部原有元素 ID、命令、事件绑定与安全防护。这样在 390×844 手机上首屏可见相机状态与完整底座方向区，在 1280 触控屏上内容不再落入三列失衡布局；卡片宽度实测 740px（≥760 视口）、620px（640 视口）、374px（390 视口），均无横向溢出，所有可见触控目标仍 ≥44px。Gateway build 升至 `touchui-control-20261220b`；同步更新控制页/浏览器行为/i18n 测试及 AGENTS、架构、快速开始、兼容性与发布前评估文档。
- **验证（control 页面 P0 单列）**：本机 `python3 -m pytest -q` 623 项通过（新增「曝光与增益」翻译断言）；无头 Chrome 行为测试 51/51 场景通过（重写 1C 验证 1280/820/640/390 宽度下均为单列同一顺序、居中 760px 顶栏与卡片同宽、无 `.column` 容器、无横向溢出；更新 1O 的实时叠加位置断言）；此外实测 390/820/640/1280 宽度无小于 44px 的可见交互控件；干净源码包构建 97 文件、扫描 0 问题（扫描 98 项），临时副本 `python3 -m unittest discover -s tests -t tests -q` 210 项通过。以上均为自动化/模拟验证，本轮未部署真机。

- **体验（2026-12-20：control 页面 P1 折叠减负与活跃任务条）**：「真实拍摄与录制」「SharpCap（解析/标注）」卡片改为默认折叠，摘要行实时显示拍摄/录制状态（如 `空闲`、`单帧采集中`、`录制中 · 帧数 N`、`已停止`）与解析状态（`深空标注不可用` / `待解析` / `已解析` / `已解析 · 标注已打开`）；「SharpCap 目标名称」折叠进目标卡片并在摘要行显示当前读回名称，目标卡片不再被输入框长期占据。顶栏新增活跃任务条（`#activeTasks`），仅在真实单帧、原生录制、实时预览或活跃实时叠加进行中显示，分别提供取消单帧、停止录制、暂停/继续叠加、保存叠加（叠加模式）、停止预览按钮，全部复用原有显式命令与安全防护，不新增命令、不自动操作任何设备；实时叠加在变换不可用或未激活时不显示任务条。顶栏小屏状态胶囊字号/内边距略微增大以提升可读性；`ResizeObserver` 监听吸顶顶栏高度并动态写入 `scrollPaddingTop`，确保任务条出现后滚动定位不被顶栏遮挡。新增三语翻译 `活跃任务`、`保存叠加`；保留全部既有元素 ID、显式动作、取消/停止确认与底座/相机/调焦器/叠加安全防护。Gateway build 升至 `touchui-control-20261220c`（Control adapter build 保持 `touchui-adapter-20261220a`）；同步更新 AGENTS、架构、快速开始、兼容性、三语 README 与打包说明。
- **验证（control 页面 P1）**：本机 `python3 -m pytest -q` 624 项通过（新增 P1 控制页静态断言与三语翻译断言）；无头 Chrome 行为测试 52/52 场景通过（新增 1P 验证 5 个默认折叠状态、SharpCap 摘要读回变化、目标名称折叠展开可见性、390px 下状态胶囊 11.5px/4px 8px、吸顶顶栏高度变化时 `scrollPaddingTop` 跟随更新且无横向溢出；扩展 1J/1E/1K/1O 通过活跃任务条执行取消单帧、停止录制、停止预览、暂停/继续叠加与保存叠加，并验证任务条随状态显示/隐藏）；在 390/820/640/1280 宽度实测默认折叠摘要行高 64px、无小于 44px 的可见交互控件、无横向溢出；390px 活跃预览任务条约 188px 高时 `scrollPaddingTop` 为 197px，任务按钮高 64px。干净源码包构建 97 文件、扫描 0 问题（扫描 98 项），临时副本 `python3 -m unittest discover -s tests -t tests -q` 210 项通过。以上均为自动化/模拟验证；本轮未部署真机，真机触控与 iPhone Safari 实机表现仍待复核。

- **体验（2026-12-20：control 页面 P2 演示多列与细节）**：保留单列为所有宽度的默认布局，并在显示/夜视设置新增显式「宽屏多列（演示）」开关（`#demoColumnsToggle`，默认关闭，存入既有 `sharpcap-control-display` 显示偏好，不涉及任何凭证）。窗口宽度 ≥1024px 时开启后，使用同一 DOM 与数据逻辑以三列 CSS 分栏展示，DOM 顺序、折叠状态、命令与全部安全防护不变，卡片不跨列拆分（`break-inside: avoid`），触控尺寸不回退；<1024px 时开关禁用并自动回退单列，重新拉宽后按已存偏好恢复，顶栏与调焦页脚在演示模式下与三列总宽对齐。新三语文案包括「宽屏多列（演示）」及说明。底座卡片顶部新增相机依赖提示 `#mountCameraNotice`：当 SharpCap 没有已打开相机时显示「相机未连接，底座控制不可用；请先在 SharpCap 中连接相机」，相机恢复后自动清除；不改变底座命令与安全校验。目标列表移除 `.results.direct-list` 的 360px 固定高度内嵌滚动，所有直接列表与搜索统一每页 8 条并通过「显示更多（剩余 N）」继续展开，避免长单列页面中的嵌套滚动冲突。Gateway build 升至 `touchui-control-20261220d`（Control adapter build 保持 `touchui-adapter-20261220a`）；同步更新 AGENTS、架构、快速开始、兼容性、三语 README、控制页/三语静态测试与浏览器行为测试。
- **验证（control 页面 P2）**：本机 `python3 -m pytest -q` 626 项通过（新增 P2 静态断言与三语翻译断言）；无头 Chrome 行为测试 53/53 场景通过（新增 1Q：验证 1280px 默认仍为单列且演示开关默认关闭；显式开启后同一 DOM 顺序以三列排列、卡片 `break-inside: avoid`、顶栏/页脚与布局等宽、无横向溢出、页面可见交互控件均 ≥44px；偏好刷新后保留、640px 自动回退单列且开关禁用、恢复宽屏后自动回到三列并可关闭；模拟相机关闭后底座顶部显示相机依赖提示、恢复后清除；10 条 Messier 直接列表首屏 8 条、`显示更多（剩余 2）` 展开至 10 条，结果区 `overflow-y: visible` 且无内部滚动）。实测 1023px 不开演示、1024px 可启用三列，1024/1280 三列与 390 单列均无横向溢出。干净源码包构建 97 文件、扫描 0 问题（扫描 98 项），临时副本 `python3 -m unittest discover -s tests -t tests -q` 210 项通过。以上均为自动化/模拟验证；P2 第 9 项真机复核（Surface Go 3 与实体 iPhone Safari 触控体验）仍需部署后在实机完成，本轮未部署真机、未提交 Git。
- **部署（2026-12-20：Surface Go 3 `.31.70` 真机）**：将 P2 干净源码包（ZIP SHA-256 `0cc573a8f6e66ee56ed3384c3e61e8e1c1ef549448137d228413e3de0d9f1a11`）覆盖部署到 `192.168.31.70`（HONGMING）的每用户安装目录 `C:\Users\admin\AppData\Local\Programs\PocketHC`，备份为 `C:\PocketHC-installed-backup-20261220-pre-single-column-p2`（2144 文件）；99/99 `SHA256SUMS` 校验通过，运行时文件 1785 个保持不变，Gateway build `touchui-control-20261220d`、Control adapter build `touchui-adapter-20261220a`。随包运行时干净副本 `unittest discover` 210 项通过；安装目录启动器 `--self-test` 9/9 场景通过且 `token_leaked=false`。临时回环端口 18084 的备用 Gateway 核对：`/health` 为 `touchui-control-20261220d`/control/loopback-only/含 `live-stacking`，线上 `/control` 200 且 SHA-256 与磁盘一致（`fef0dfa7…5487e`），含活跃任务条、演示多列、相机依赖提示与星表分页，无 `livestack.start` 或 `mount.connection.set`，`/observing` 404，未认证 `/api/live/frame` 401。真实 Windows Edge 159 无头环境针对已安装页面运行行为测试 53/53 通过；同一 Edge 在 Surface Go 3 逻辑尺寸 1280×800 与手机 390×844 复核：默认单列 760px 居中、显式演示三列 1258px 且顶栏/页脚对齐、无横向溢出、无小于 44px 的可见交互控件，并保存截图与报告。部署时主机上没有运行中的 SharpCap、TouchUI 启动器或 Gateway（仅有用户已打开的 Edge）；部署后未启动这些 GUI，物理触控与实体 iPhone Safari 复核仍需用户打开桌面快捷方式后进行。证据：本地 `artifacts/deploy-192.168.31.70-20261220-single-column-p2/`，远端 `C:\Users\admin\touchui-single-column-p2-evidence\`；临时上传脚本与测试目录已清理。

## 2026-12-20 — Launcher 长条形布局与功能回顾

- **体验（Launcher 长条形布局）**：默认逻辑尺寸由 `420×420` 调整为竖长条 `360×720`（最小 `340×600`，仍按 DPI 缩放、不最大化、可手动调整）；`Settings` 页收紧分组标题、卡片与返回链接的垂直间距，并把设置行左右内边距压窄、对较长英文副标题自动降一级字号，使“连接 / 帮助与诊断 / 关于”全部行在默认 360×720 与三种语言下无需滚动即可完整显示（实测内容高 661 px，可用高 663 px）。空状态页在长窗口内增大夜空插图并把主按钮区域垂直居中；“在哪里控制？”页垂直居中并使用更高的本机/手机卡片；窗口宽度低于 356 逻辑像素时顶栏标题自动缩写为 `TouchUI`，避免与语言/设置按钮重叠；手机扫码页二维码仍按可用高度计算。启动器仍只负责启动/复用/停止自有 Gateway、打开本机控制台与局域网配对，安全与进程规则未变。
- **验证**：本机 `python3 -m pytest -q` 627 项通过（其中 `tests/test_windows_launcher.py` 147 项、`tests/test_i18n.py` 30 项，新增顶栏自适应标题与三语设置页无滚动适配测试）；`python3 tools/control_behavior_test.py` 53/53 场景通过；开发用 `tools/launcher_visual_review.py` 渲染 zh-CN / zh-TW / en 全部 19 个场景共 57 张长条布局页面截图（`artifacts/launcher-tall-review/`），核对顶栏、设置页、空闲/就绪页、扫码页、诊断/高级/帮助/日志/故障排除等页面无遮挡与横向溢出；干净源码包 `artifacts/TouchUI-for-SharpCap-launcher-tall` 构建 97 文件并生成 ZIP，临时副本 `python3 -m unittest discover -s tests -t tests -q` 210 项通过。以上为自动化与 macOS Tk 合成截图验证，Windows 真机长条窗口与实体触控尚未复核；未部署、未提交 Git。
- **功能回顾**：Launcher 现有启动/复用/停止自有 Gateway、本机自动登录、二维码配对与状态确认、语言、设置、诊断、日志、高级选项流程均已实现并由 147 项启动器测试覆盖；Web `/control` 当前卡片与命令覆盖相机选择、曝光/增益、底座、离线星表、目标、实时预览、实时叠加、真实拍摄/录制、SharpCap 解析/标注、显示/缩放、位深/格式、温度/制冷、原生快捷项、诊断、电调焦、显示/夜视。真机发现并在随后修复：控制页在相机/底座尚未就绪时登录后，底座就绪不会重新获取 `mount.jog.rates`，速度下拉框停在“读取中…”且方向键保持禁用（见下条修复）；其余字段已在 2026-12-20 真机页面核对。


- **修复（控制页底座速度刷新）**：`/control` 登录时若 SharpCap 相机/底座尚未就绪，`mount.jog.rates` 失败后状态不会再请求，导致底座随后就绪仍停在“读取中…”。现在每次轮询应用 `mount.status` 后调用 `ensureMountRates()`：仅当底座已选择且 `identity.allowed` 时触发，带进行中互斥、同一底座 5 秒失败退避与令牌/连接校验，底座就绪后自动读取速度并启用速度下拉和方向键；SharpCap 切换到底座身份变化时也会重新读取。`renderMount()` 在底座不可用或尚无速度时禁用速度下拉，并在底座未选择/不可用时显示“速度不可用”而非一直停留在“读取中…”，同时清除旧速度缓存以便底座就绪后重新读取。新增浏览器行为场景 `1R`（登录时底座未就绪 → 自动显示不可用 → 就绪后自动刷新 → 切换底座身份再刷新，期间不发 jog/stop 命令）及静态断言。Gateway build 升至 `touchui-control-20261220e`（Control adapter build 保持 `touchui-adapter-20261220a`）。验证：`pytest -q` 627 项通过；无头 Chrome 行为测试 54/54 通过。


- **修复（Launcher Settings 150% Windows DPI 适配与最终真机部署）**：在 Surface Go 3（1920×1280 物理屏、Windows 150% 缩放、Tk `theme.scale≈1.4985`）用已安装代码的合成数据渲染复核发现，Settings 内容所需高度 1041 px 超出可用 994 px，且英文/繁中“连接诊断/排障/高级选项”等较长副标题在 150% 下换行后与标题重叠。修复：`TouchButton._draw_row()` 改为用 `bbox()` 测量标题/副标题实际高度后垂直居中排布（不再用固定 `h*0.36/0.70`），换行文本不再重叠；Settings 收紧垂直节奏（`pad_y=4`、标题用 `heading`、分组标题 `pady=(3,1)`、行间距 4、关于卡片 `pady=6`，触控目标仍保持 58 逻辑像素行高/87 物理像素），并缩短三语较长副标题（英文 Connection details/Troubleshooting/Advanced，简中与繁中“连接诊断”）。验证：本机 `python3 -m pytest -q` 627 项通过；`python3 tools/control_behavior_test.py` 54/54 场景通过（含新增 1R）；`python3 tools/launcher_visual_review.py` 57 张三语截图生成于 `artifacts/launcher-tall-review-final/`；干净源码包 97 文件、随包运行时干净副本 `unittest discover` 210 项通过。最终包（ZIP SHA-256 `7f848ea3fbc72da9caec95964fc9b4ed7d11ed89075ed100d013d2a696564406`）覆盖部署到 `192.168.31.70`（HONGMING）每用户安装目录 `C:\Users\admin\AppData\Local\Programs\PocketHC`，保留回滚备份 `C:\PocketHC-installed-backup-20261220-pre-tall-rates`；99/99 `SHA256SUMS` 校验通过，运行时 1785 文件不变，Gateway build `touchui-control-20261220e`、Control adapter build `touchui-adapter-20261220a`、`control_panel.html` SHA-256 `7dd97974…66fd`；安装包内 `unittest discover` 210 OK、启动器 `--self-test` 9/9 场景 OK 且 `token_leaked=false`。真机启动器复用已有 SharpCap PID 9992，新启动器 PID 14448、其自有 Gateway PID 12152（仅 `127.0.0.1:8080`，`lan_enabled=false`），旧启动器经 WM_CLOSE 正常退出并由自身停止旧 Gateway，未停止 SharpCap。真实 Windows `PrintWindow` 抓取启动器窗口 561×1135 物理像素（客户区 539×1079，150% 缩放即 360×720 逻辑像素），未最大化/最小化；安装代码合成渲染 Settings 三语（zh-CN/zh-TW/en）内容高度均 971 px ≤ 可用 994 px，全部行与“返回启动器”完整显示且标题/副标题无重叠（`artifacts/deploy-192.168.31.70-20261220-tall-rates-final/remote-evidence/launcher-windows-synthetic-settings-*.png`，明确为合成数据渲染而非实机状态截图）。真实 Edge 159（Surface Go 3，1280×854 逻辑屏，DPR 1.5，最大化视口 1272×728）对已安装 `/control` 复核 20/20 通过：临时本机自动登录无 hash 残留、中文已连接、默认单列 760px、无横向溢出、P1 折叠/活跃任务条隐藏/摘要、P2 相机依赖提示、Live Stacking/电调焦折叠、显式宽屏三列演示并恢复关闭、无外部资源、无 <44px 触控目标；页面已加载 `ensureMountRates` 刷新脚本，当前 SharpCap 实机状态为相机未打开/底座不可用（本轮未发送任何设备控制命令），页面正确显示“相机未连接，底座控制不可用”、禁用全部方向键与速度下拉且显示“速度不可用”。底座从不可用变为就绪后的自动速度刷新由模拟行为场景 1R 覆盖；因真机当前相机未连接，未在真机上执行真实重连复验。临时调试 Edge 配置、进程与本地隧道已清理，保留普通 Edge 与 SharpCap。证据：本地 `artifacts/deploy-192.168.31.70-20261220-tall-rates-final/`，远端 `C:\Users\admin\touchui-tall-rates-final-evidence\`；物理触控与实体 iPhone Safari 本轮未复核。


## 2026-12-20 — Codex 评审加固：并发安全、设备身份与 /control 交互（批次 1–6）

- **并发与状态一致性（P1-04）**：拍摄/录制控制器不再在持有锁时调用 SharpCap，改为锁内读取状态、释放后调用、再以 epoch 票据提交读回结果，过期读回不能把已停止的录制重新标记为运行中；`bridge/capture.py` 中外部 SharpCap 录制会立即被建模为活动且可停止，延迟启动进入 `start_unconfirmed` 并保持繁忙直到读回/停止/超时。Native `Capturing`/`CapturingSingleFrame` 检查同时纳入相机选择、参数写入、画面保存、解析/识别、实时叠加与调焦等入口。
- **相机身份与录制停止（P1-01）**：录制/单帧状态绑定相机对象引用、非空 `VideoDeviceId` 与名称；切换相机或同名替换相机都不能确认旧录制已停止，停止与读回只作用于匹配相机。相关模拟并发测试见 `tests/test_capture.py`、`tests/test_control_package.py`。
- **调焦器身份、停止与到达确认（P1-02/P2/S11）**：待确认/未确认目标绑定调焦器对象与名称，到达必须同时满足已连接、位置等于目标且显式 `raw_is_moving is False`；未知运动状态、同名替换、断开或超时均不确认停止，未确认提示持续保留直到确认停止。驱动 `Move` 阻塞 SharpCap UI 调度线程时停止会等待驱动返回（文档化边界），前台在 5 秒后显示慢速警告且不虚报停止。测试见 `tests/test_focuser.py`（含阻塞驱动线程测试）。
- **统一准入与外部录制互斥（P1-03）**：GoTo、Jog 与拍摄开始共用适配器非阻塞准入锁并复查原生采集状态；外部 SharpCap 录制纳入互斥；紧急停止绕过普通准入。S05–S07 覆盖于 `tests/` 与 `tests/test_control_package.py`。
- **前端 GoTo 失效（P1-05）**：Stop、认证丢失、设备变化后立即推进 `state.gotoRequestEpoch`，在动态查询、重试、等待与状态轮询各阶段校验，过期 GoTo 查询或结果不会覆盖停止后的状态；S08/S09 行为场景覆盖。
- **/control 保存语义、夜视与确认（3.2/3.3）**：区分「保存画面/含显示拉伸」（`DisplayStretch.SaveAsViewed`）与「原始拍摄」「保存显示效果」；原生 `confirm()` 全部替换为页面内主题化确认对话框；新增深红夜视主题（`deep-red`）及仅影响浏览器显示的预览红色滤镜（不改变保存文件或 SharpCap 帧）。
- **停止反馈、状态与禁用原因（3.6/3.7）**：活跃任务条加入电动调焦停止；停止按钮触控高度不低于 56px；停止提示分为请求中/等待确认/已确认/未确认四态，已确认提示自动消退、未确认持续保留；状态胶囊增加字符图标；单帧、录制、GoTo 的禁用原因直接显示在按钮旁。
- **交互与预设（3.4/3.5/3.8/3.9）**：顶栏「跳转」快速导航只做本地滚动与展开目标卡片，不发送任何命令；预览卡片内折叠「快速对焦」提供 ±10/±100 绝对步进并复用调焦安全守卫与慢速警告；活跃任务条可折叠次要任务，将实时叠加与预览合并为单行摘要，同时保持录制/单帧/调焦等停止关键任务可见；曝光预设上限扩展至 10 s，超出当前范围或不可用的预设自动隐藏。三语翻译同步更新。
- **文档与打包**：更新 `AGENTS.md`、`README*.md`、`docs/ARCHITECTURE.md`、`docs/COMPATIBILITY.md`、`docs/QUICK_START.md`、`docs/TROUBLESHOOTING.md`、`docs/LIVE_PREVIEW_EVALUATION.md`、`docs/RELEASE_REVIEW.md`；Gateway build 升至 `touchui-control-20261220f`，Control adapter build 升至 `touchui-adapter-20261220b`。
- **验证**：本机 `python3 -m pytest -q` 638 项通过；无头 Chrome `python3 tools/control_behavior_test.py` 58/58 场景通过（含 1S 批次与 1T/1U）；开发用 `tools/launcher_visual_review.py` 在 zh-CN/zh-TW/en 与 1.0–2.0 五档缩放下生成 285 张启动器截图（退出码 0）；干净源码包 97 文件、扫描 98 文件 0 问题，临时副本 `python3 -m unittest discover -s tests -t tests -q` 219 项通过。以上均为自动化或模拟验证；真机复核见下方部署条目，未在本轮验证的边界包括真实相机 FITS/PNG 写入、录制成片与长时运行、真实调焦器 `IsMoving` 时序与阻塞驱动、物理触屏与实体 iPhone Safari 新交互。

- **部署（2026-12-20：Surface Go 3 `.31.70` 真机安装目录）**：将本批复核加固的干净源码包（ZIP SHA-256 `d424c05cdbbc8a5c207fa9081bfcf74217f72787ad179e6680f2566779657500`）覆盖部署到 `192.168.31.70`（HONGMING）的每用户安装目录 `C:\Users\admin\AppData\Local\Programs\PocketHC`，备份为 `C:\PocketHC-installed-backup-20261220-pre-review-batch6`（2156 文件）；安装后 99/99 `SHA256SUMS` 校验通过，运行时文件 1785 个保持不变，Gateway build `touchui-control-20261220f`、Control adapter build `touchui-adapter-20261220b`。安装目录启动器 `--self-test` 9/9 场景通过且 `token_leaked=false`。随包运行时副本 `unittest discover` 首次运行 218/219（`test_local_auto_login_is_loopback_full_token_and_never_leaks_secrets` 一次 Windows `WinError 10053` 连接中止），在全新解压副本重跑 219/219 通过，本地干净副本同为 219/219。临时回环端口 18085 的备用 Gateway 核对：`/health` 为 `touchui-control-20261220f`/control/loopback-only/含 `live-stacking`，线上 `/control` 200 且 SHA-256 与磁盘一致（`b7d97f123f01e41d66bdeb4a7b4a29ff21c1af891024da85c4c2b3ef80822631`），含快速跳转、预览快速对焦、活跃任务折叠、深红夜视、页面内确认对话框、慢速调焦警告与 10 s 曝光预设，无 `livestack.start` 或 `mount.connection.set`，`/observing` 404，未认证 `/api/live/frame` 401；备用 Gateway 停止后端口已释放。安装页在 Windows Edge 159 无头环境运行行为测试 58/58 场景通过。部署时主机上已有用户运行的启动器与 Gateway（PID 14448/12152，旧 Gateway 进程仍为 `touchui-control-20261220e` 内存代码），未停止或替换；生产 8080 已直接提供新 `/control` 页面（哈希与磁盘一致），关闭并重新打开桌面快捷方式后启动器将启动新的 Gateway build f；主机当前没有运行 SharpCap，新 Control adapter build b 将在下次随 SharpCap 加载时生效。物理触控与实体 iPhone Safari 复核仍需用户现场操作。证据：本地 `artifacts/deploy-192.168.31.70-20261220-review-batch6/`，远端 `C:\Users\admin\touchui-review-batch6-evidence\`；临时上传脚本与测试目录已清理。


## 2026-12-20 — 真机重开复核发现的窄屏顶栏与深红禁用按钮修复

- **真机复核发现**：在 Surface Go 3（`.31.70`）重新打开 TouchUI（Gateway build `touchui-control-20261220f`）后，用真实安装页在 Windows Edge 159 下核对 1280×800 与 390×844：390 宽时原三列顶栏中间列仅剩约 48px，三个状态胶囊溢出并覆盖「保存画面」和右侧按钮；深红夜视下未打开相机时禁用的「保存画面」被通用深红 `button:disabled` 颜色覆盖，在彩色按钮底上几乎不可见。
- **修复**：`<760px` 时顶栏改为换行布局：第一行「保存画面」+「跳转 / 夜视 / 停底座」，第二行全宽居中显示 logo 与状态胶囊，快速导航、提示和活跃任务条各自独占整行；`>=760px` 保持原三列桌面布局不变。深红主题为 `.capture-btn:disabled` / `.stop-btn:disabled` 恢复各自前景色（仍保留 `opacity: .42` 禁用态），不再与彩色按钮背景混在一起。新增静态测试与无头浏览器场景 `1V`，覆盖 1280/760/759/600/390/360/320 宽度下的控件重叠/越界/横向溢出检测、手机两行结构与快速导航展开位置、深红禁用按钮颜色对比。
- **验证**：本机 `python3 -m pytest -q` **639 passed**（61.66 s）；`python3 tools/control_behavior_test.py` **59/59 scenarios passed**；干净源码包重建为 **97 files**、`release-scan.json` 98 文件 0 问题，临时副本 `unittest discover` **219 OK**；ZIP SHA-256 `c646927eab393125cf2a560d8bd2ca95832c91cbe0f0c8893a800eebc1300322`，`control_panel.html` SHA-256 `13a61d7513f6c02dab9d0073c3f615fb5adaf90d42a86a4794d1170f7907e321`。Gateway build 升至 `touchui-control-20261220g`，Control adapter 保持 `touchui-adapter-20261220b`。
- **真机部署与重开**：新包覆盖部署到 `.31.70` 每用户安装目录，备份 `C:\PocketHC-installed-backup-20261220-pre-header-fix`（2159 文件），安装后 99/99 SHA 校验通过、运行时文件 1785 保持不变，随包 `unittest discover` 219 OK、启动器 `--self-test` 9/9 且 `token_leaked=false`。在会话 1 优雅关闭旧启动器并确认其自有 Gateway 停止后，通过桌面快捷方式等价方式重新打开 TouchUI：启动器 PID 12488、自有 Gateway PID 7552（`/health` build `touchui-control-20261220g`、loopback-only）、SharpCap PID 11572（Bridge 8765 同 PID）；未停止或修改 SharpCap 的设备状态。真实安装页在 Windows Edge 159 中通过真实本机自动登录核对：1280×800 与 390×844 均无控件重叠、无越界、无横向溢出、无小于 44px 的可见交互控件；手机端状态胶囊独占第二行，快速导航「预览」跳转实际滚动 1541px 并自动收起，深红禁用「保存画面」计算色为 `rgb(255, 231, 226)`、背景 `rgba(126, 42, 34, 0.94)`，15 项检查全部通过；安装页 Windows Edge 无头行为测试 **59/59**。本轮仍为浏览器/模拟验证，物理触控与实体 iPhone Safari 待现场复核。证据：本地 `artifacts/reopen-touchui-20261220-review-batch6/`、`artifacts/deploy-192.168.31.70-20261220-header-fix/`，远端 `C:\Users\admin\touchui-reopen-evidence\`、`C:\Users\admin\touchui-header-fix-evidence\`；远端临时工具已清理。


## 2026-12-20 — Public preview 发布：0.1.0-preview-20261220

- **版本与安装包**：版本号统一升至 `0.1.0-preview-20261220`（`tools/build_package.py`、Inno Setup `AppVersion`、快速开始/开发文档）。在 Windows 构建主机 `FEIXINGCHUAN-M9`（`192.168.31.211`）用 Inno Setup 7 与 CPython 3.13.5 运行时编译 per-user 安装包：`TouchUI-for-SharpCap-Setup-0.1.0-preview-20261220.exe`，大小 13,164,636 字节，SHA-256 `017dead7e7bf02225d19a401a0717e183be86998400f8f92427c0856ed4a0205`。干净源码包 `TouchUI-for-SharpCap.zip`，大小 2,233,612 字节，SHA-256 `60901f04eb9b00bd9cd2ef680f701caa41940562b576b655f14cb203c0613c49`，manifest 97 文件、Gateway build `touchui-control-20261220g`、adapter build `touchui-adapter-20261220b`，扫描 98 文件 0 问题。
- **README**：三语 README 顶部新增精简「本次更新 / What's new in 0.1.0-preview-20261220」四条核心摘要：真实拍摄与录制；电动调焦、温度/制冷、实时叠加与 SharpCap 快捷项；触控控制台改进；可靠性与安全加固。未将逐项修复清单写入 README。
- **发布前验证**：本机 `python3 -m pytest -q` 639 passed，`python3 tools/control_behavior_test.py` 59/59 scenarios passed，最终干净源码包副本 `python3 -m unittest discover -s tests -t tests -q` 219 OK。
- **最终安装包真机升级验证**：将最终安装包（SHA-256 `017dead7…a0205`）上传到 Surface Go 3（`192.168.31.70`）并静默执行 `/VERYSILENT /SUPPRESSMSGBOXES /NORESTART` 覆盖升级现有每用户安装目录（升级前备份 `C:\PocketHC-installed-backup-20261220-pre-release-installer`，2163 文件）。安装器退出码 0；安装后 `release-manifest.json` 版本 `0.1.0-preview-20261220`、Gateway `touchui-control-20261220g`、adapter `touchui-adapter-20261220b`、运行时文件 1785 个、安装目录 2189 文件；`%LOCALAPPDATA%\PocketHC\token` 内容长度与修改时间保持不变（凭证保留，未输出凭证内容）；README 已包含新版本更新摘要。安装后随包运行时测试 354 项通过（4 skipped；安装目录保留了更早部署遗留的额外测试文件，干净源码包为 219 项），启动器 `--self-test` 9/9 且 `token_leaked=false`；临时回环端口 18085 的 Gateway 核对 `/health` 为 `touchui-control-20261220g`/loopback-only，`/control` 200 且 SHA-256 与磁盘一致（`13a61d7513f6c02dab9d0073c3f615fb5adaf90d42a86a4794d1170f7907e321`），含快速跳转/页面内确认/760px 顶栏换行规则，`/observing` 404，未认证 `/api/live/frame` 401，停止备用 Gateway 后端口释放。主机上 SharpCap PID 5284 保持运行未被打断，未发送任何相机/底座/调焦器命令。
- **发布**：Git tag `v0.1.0-preview-20261220` 与 GitHub pre-release `TouchUI for SharpCap 0.1.0-preview-20261220`，附件包含安装包、安装包 `.sha256`、源码包与源码包 `.sha256`。本轮仍为自动化、模拟与 Windows Edge/真机安装验证；新拍摄/调焦/制冷/实时叠加功能的真实设备现场复核与物理触控/实体 iPhone Safari 新交互仍待后续确认。
