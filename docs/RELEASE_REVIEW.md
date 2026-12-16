# 发布评审记录（许可、来源与现场验收）

日期：2026-12-16。本文件是工程评审记录，不构成法律意见。

## 项目所有者确认的许可与来源处理（已确认）

2026-12-16 项目所有者逐项确认以下推荐方案：

1. **恒星专名表** `bridge/catalog_data/star_names.tsv.gz`（16 条）：保留手工整理的事实性名称/别名映射；逐条来源与依据记录在 `bridge/catalog_data/star_names_sources.md`；不复制 IAU-CSN 数据库内容。
2. **Bright Star Catalog 数据** `bridge/catalog_data/stars.tsv.gz`：以上游 `aduboisforge/Bright-Star-Catalog-JSON` README 的 Public Domain 声明为发布依据，保留上游声明、Yale/Harvard BSC5 来源与修改说明。
3. **OpenNGC / Messier 派生数据**：保留 CC BY-SA 4.0 许可、Mattia Verga 署名、`LICENSE-OpenNGC.txt`、修改说明及上游致谢；采用现有简化许可声明，如权利人或贡献者明确提出异议再调整。
4. **整包许可兼容性**：采用分许可证方案——项目源代码 MIT；OpenNGC/Messier 派生数据 CC BY-SA 4.0；Bright Star Catalog 数据保留上游 Public Domain 声明；不将整包宣称为纯 MIT。完整声明随 ZIP 与安装包附带。
5. **内置 CPython/Tcl/Tk 运行时**：保留裁剪的 CPython 3.13.5 + Tcl/Tk 运行时；PSF/Tcl/Tk 许可文件随安装包附带并在 `THIRD_PARTY_NOTICES.md` 中说明。
6. **元数据链接**：安装器发布者链接后续应指向实际项目仓库/主页；当前不虚构新链接，待确定正式仓库地址后更新。

## 产品包结构（同一次确认）

- 单一产品包、单一代码库、单一 token/数据目录（`%LOCALAPPDATA%\PocketHC\token` / `POCKETHC_TOKEN`）。
- 默认入口只启动 Control（`bridge.gateway_control` + `scripts/sharpcap_start.py`）。
- Observing 随包包含但默认不启用、需手动进入，界面与文档明确标注实验性、不受支持、不保证稳定性。
- 兼容标识继续保留：安装目录 `%LOCALAPPDATA%\Programs\PocketHC`、数据目录 `%LOCALAPPDATA%\PocketHC`、安装器 AppId、`assets/pockethc.ico`、内部模块/构建标记前缀等。

## 现场验收阻塞项（尚未关闭，保持 `internal-acceptance-only`）

1. 真实星空：真实光学系统下的解析、深空标注、Solve + Sync、星表 GoTo 与 Tracking 边界。
2. 真实 iOptron 底座：站点/恒星时读取、30° 高度角门控、显式 Tracking、小范围 GoTo/Sync、按住移动/松开停止/租约/断连保护。
3. 真实相机长时间运行与异常路径：连续多会话/长测、会话到期/耗尽、重连/切换、Binning 切换后重识别、临时预览文件上限与清理、SharpCap 稳定性。
4. 实体 iPhone Safari：Control 页面触控、长按移动/后台切换/锁屏/断网停止与预览恢复；使用已批准的临时隧道，不默认打开防火墙。
5. 最终构建部署与升级验证：同步到 `192.168.31.70`，清理旧快捷方式，验证 token/用户数据保留与真实 ASI585MC 预览。

Observing 为实验性、不受支持模块，不以其功能完整性作为正式发布阻塞项；但默认 Control 隔离、手动入口与实验性提示必须通过包内自动测试。
