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
