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

## 2026-12-14 — 无图控制页 Phase 1

- **方向**：SharpCap 保持原样、继续用鼠标操作；Bridge 新增无图控制页，只保留大按钮/滑块和状态，不传输图像。
- **功能**：新增 `/control` 页面（相机状态与曝光/增益/Binning、显示拉伸、底座 jog/急停/速率、本地星表查询）；Windows 启动器默认“打开控制页”，并保留“打开观测页”。`/observing` 页面与协议不变。
- **Gateway**：build `control-panel-20261214`，新增 `control-panel` feature；`/control` 与 `/control/` 返回新页面。
- **安全**：沿用 5 s jog 租约、750 ms 心跳、页面失焦/隐藏/断网停止和独立 Stop；不自动改 Tracking；底座仍只对已验证设备放行；控制页不调用预览/静帧/解析/标注/GoTo/Sync。
- **验证**：Mac 204 项测试通过；本地 mock Gateway + Playwright 33 项检查通过（连接、曝光预设、增益/显示滑块、星表、按住移动/心跳/松开停止、失焦停止、头部急停、无图像命令）。
- **现场验收（2026-12-14，Test Camera + OmniSim）**：只读验收通过；控制页读命令集合、无图像请求、无页面错误；Windows 200 项测试、启动器自检 9/9 通过。60 秒采样：SharpCap 无控制页 39.156 CPU 秒，控制页连接轮询 45.172 CPU 秒（增量约 0.10 核）；Gateway 增量 0.281 CPU 秒。
- **修复（2026-12-14）**：曝光/增益滑块获得焦点时数字输入框未同步，点“应用”会读回旧值（例如始终 5.50 ms）；滑块 input/change 现在同步数值框，回读按输入框/滑块焦点分别更新。Mock 回归 37 项、静态回归 205 项通过。
- **调整（2026-12-14）**：按移动端使用反馈，曝光/增益移除独立的“应用”确认按钮；滑块松手即写入，数字框回车或离开即写入，回读直接显示在数值框。Mock 41 项、静态 206 项通过；待现场强制刷新复验。
- **SharpCap 功能按钮（2026-12-14）**：控制页新增“解析”“深空标注”“解析并同步”和“GoTo 选中目标”。解析/解析并同步使用 SharpCap 的 annotation-purpose solve（`annotation.identify.start/status`），同步调用 `mount.sync`；深空标注先刷新解析，再调用 SharpCap 原生 `DeepSkyAnnotation.StartPlateSolveNearby`，标注显示在 SharpCap 画面；GoTo 用本地星表结果调用 `mount.goto`。GoTo/Sync 均有页面二次确认，后端继续要求白名单与 Tracking=true，绝不自动改 Tracking。Mac 217、Windows 213、mock 52 项通过。
- **现场验收（2026-12-14，Tracking=true，Test Camera + OmniSim）**：解析成功后同步到 M42；同步后底座 RA 5.6107h / Dec -5.373°（JNOW），Tracking=true、Slewing=false。重新解析后 SharpCap 深空标注返回 `has_plate_solve_info=true`、`can_map_pixel=true`，描述为“Plate solve result was RA=05:36:42.2,Dec=-05:17:29 with mount at RA=05:36:42.2,Dec=-05:17:29, FOV 1.534x1.150 degrees”。目录 GoTo M43 成功，GoTo Vega 成功；最终回到 M42，Tracking=true、Slewing=false。真实页注解流程 9 项、GoTo 11 项、停止探针 9 项。
- **修复（2026-12-14）**：控制页“深空标注”只触发 `StartPlateSolveNearby`，SharpCap 的 Deep Sky Annotation 工具窗口未打开，因此解算成功但画面没有标注层。`sharpcap.annotation.start` 现在先调用原生 `DeepSkyAnnotation.Activate()` 打开窗口，再触发解算；状态新增 `active`（原生 `IsActive`），控制页显示“标注窗口已打开/未打开”。现场 API 验证 `active=true`、`has_plate_solve_info=true`、`can_map_pixel=true`；Mac 218 项测试通过，标注层目视确认待现场。
- **切换（2026-12-14）**：深空标注改为同一按钮开关：窗口已打开时再按一次调用原生 `DeepSkyAnnotation.Deactivate()` 关闭窗口，不重复解析；窗口关闭后按钮恢复为“深空标注”。新增 `sharpcap.annotation.stop`，状态继续由 `IsActive` 驱动。现场验证 active true → stop 后 false → 再 start 后 true；Mac 220 项测试通过。
- **适配器热重载修复（2026-12-14）**：`sharpcap.annotation.inspect` 在构造期访问已缓存的旧功能模块，导致 `bridge.reload_adapter` 返回 `backend_error`；改为调用期解析，并把 `bridge.sharpcap_features` 加入热重载与启动脚本的 reload 列表。两次热重载成功，adapter build `sharpcap-features-20261214b`。
- **UI 优化（2026-12-14）**：移除顶部品牌名称与说明，只保留居中的连接/相机/底座状态、左侧主题切换和右侧急停；横屏改为三栏（底座+显示 / 相机 / SharpCap+星表+诊断），显示拉伸三个滑块并排，相机预设单行/横向滚动，页面明显缩短。新增 Light/Dark 主题切换，默认跟随系统并记住选择（仅主题写入 localStorage，token 仍只在内存）。实测真实 Gateway：1440×900 与 1280×800 无纵向滚动，1024×768 为 798 px（约 30 px 滚动）；状态中心与视口中心重合；主题切换与持久化通过；无写命令、无页面错误。Mac 221、mock 52 项测试通过；实体 iPhone 验收通过（单栏布局、状态居中、主题切换与吸顶停止），临时 LAN 隧道已关闭。
- **观测页同步（2026-12-14）**：`/observing` 同步本轮 UI 与功能：移除顶部品牌文字，连接/预览/底座状态居中，Light/Dark 主题与控制页共用同一选择；桌面也启用“画面/底座/目标/功能”四标签，侧栏吸顶并在内部滚动，页面高度由画面区决定；显示拉伸三滑块并排；新增“SharpCap 功能”标签，提供解析、深空标注开关、解析并同步、GoTo 选中目标，沿用底座白名单、Tracking=true 与页面二次确认，绝不自动改 Tracking。急停移到顶部右侧，移除会遮挡侧栏的浮动按钮。真实 Gateway 验收：1440×900 页面高度 900 px（无纵向滚动），WebKit iPhone 393 px 无横向溢出、四标签与主题切换通过；mock 功能流解析/深空标注/GoTo 通过；Mac 224 项测试通过。实体 iPhone 本轮未复测观测页。
- **短码登录（2026-12-14）**：完整 token 仍是 token 文件中的唯一根密钥；新增由完整 token 经 SHA-256 派生的稳定 6 位数字短码。Windows 启动器新增“页面短码”行，默认显示 `••••••`，可用“显示”开关查看并“复制短码”，完整 token 不在界面出现。`/control` 与 `/observing` 登录框接受 6 位短码或完整 token；Gateway 只对 loopback 客户端接受短码，并拒绝来自非 loopback 网页 Origin 的短码请求（防止跨站页面暴力尝试），在转发给适配器前替换为完整 token。通过 `--allow-lan` 直连的非环回客户端仍必须使用完整 token，短码不会扩大 LAN 攻击面。Gateway build `control-panel-20261214b`、feature `short-login-code`；Mac 232、Windows 228 项测试通过。生产 Gateway 已重启为 PID 29504；短码 Bearer 预览 200、错误短码 401、命令转发因 SharpCap/8765 未启动返回 502（认证已通过），跨站/`null` Origin 短码请求 401，完整 token 仍为 200。证据见 `artifacts/control-panel-20261214/short-code-auth.json`；SharpCap 启动并加载脚本后，真实 Chromium 通过 `/control` 短码登录成功（`app_visible=true`、`conn_pill=已连接 Bridge`、URL/localStorage/sessionStorage 无短码、无页面错误，见 `short-code-page-login.json`）。
- **一键启动（2026-12-14）**：Windows 启动器新增“一键启动”按钮和 `scripts/windows_one_click.cmd`（`--start-all`）：检测或启动 SharpCap，使用 SharpCap 官方 `/runscript` 参数加载固定脚本 `scripts\sharpcap_start.py`，等待 Bridge ping 正常，再启动/复用 Gateway，最后打开 `/control`。SharpCap 已运行但 Bridge 未加载时，启动器不会注入脚本或启动第二个实例，而是提示手动 Run Script 或关闭后重试；端口被其它程序占用时在启动 SharpCap 前拒绝；启动器不会停止 SharpCap，也不改变相机或底座。Mac 240、Windows 236 项测试通过；实时复用路径验证通过（SharpCap PID 26076、Gateway PID 29504 均未重启，token 未泄漏）。冷启动验证（2026-12-14）：关闭 SharpCap、8765 停听后，真实 `start_all` 在 14.45 s 内用 `/runscript` 启动 SharpCap PID 28632 并 ping 通 Bridge（protocol 0.2），Gateway PID 29504 复用；SharpCap 日志确认 `SharpCap startup complete`、`Startup scripts have been scheduled`、`Running Python script C:\SharpCap-Bridge\scripts\sharpcap_start.py`。随后因 SSH 会话结束，Windows 清理了 SSH 子进程 SharpCap（无崩溃事件）。桌面双击确认（2026-12-14）：launcher pythonw PID 21956（session 1）、SharpCap PID 27876（session 1），日志确认 `/runscript C:\SharpCap-Bridge\scripts\sharpcap_start.py`，8765 监听且 ping 通过，Gateway PID 29504 build b，页面 200。注意 `/runscript` 启动的 SharpCap 不会自动选择相机或连接底座：只读查询为 `camera device_state=missing`、`mount connected=false/tracking=false/slewing=false`，需在 SharpCap 中选择相机/底座。证据 `artifacts/control-panel-20261214/one-click-cold-start.json`、`one-click-desktop-check.json`。
- **Tracking 控制（2026-12-14）**：控制页和观测页底座面板新增显式 Tracking 按钮（“开启 Tracking / 关闭 Tracking”），点击后需页面二次确认。新增后端命令 `mount.tracking.set`：仅对白名单模拟器、要求驱动 `CanSetTracking=true`、底座空闲（无 jog/GoTo/Sync 任务且 `slewing=false`）时允许；写入 SharpCap `mount.Tracking` 并校验回读，失败返回明确错误。GoTo、Sync、Stop、jog 仍不会自动改 Tracking；观测页切换成功后主动失效旧标定标签。Adapter build `sharpcap-features-20261214d`；Mac 243、Windows 239 项测试通过。现场实时验证：`mount.tracking.set` 在 OmniSim 上 true→false→true 均成功并回读；真实 Chromium 在 `/control` 与 `/observing` 分别完成“关闭→恢复开启”按钮流程，两次确认框、无页面错误；最终 Tracking=true、Slewing=false、RA 22.9265h / Dec -19.8636°。证据 `artifacts/control-panel-20261214/tracking-control-check.json`。
- **边界**：仅无图控制；Tracking 仅通过显式按钮修改，其余操作不会自动修改。OmniSim 的 GoTo 在页面 Stop 到达前已完成，因此本轮无法演示 GoTo 取消；`mount.stop` 已实际发出，jog 停止与后端 GoTo 停止仍由既有测试覆盖。真实 ASI585/iOptron、慢速底座上的 GoTo 取消、三状态 CPU 采样仍待现场；SharpCap 菜单动作未加入。
