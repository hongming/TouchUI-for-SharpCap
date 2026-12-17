# TouchUI for SharpCap 第三方数据与许可说明（预览版）

> **当前采用的许可声明**：本项目代码采用 MIT 许可证。本项目使用的 OpenNGC 数据采用 CC BY-SA 4.0 许可证，版权归 Mattia Verga 所有。如权利人或贡献者明确提出异议，再行调整。

> **状态：公开预览版（`public-preview`，GitHub Pre-release）。** 许可与来源评审已由项目所有者于 2026-12-16 确认（见 `docs/RELEASE_REVIEW.md`）；2026-12-17 真机现场测试已在 iOptron HAE 29C EC（AA 模式）+ ZWO ASI585MC + Surface Go 3 上通过，实体 iPhone Safari 的局域网配对与方向控制也已确认。预览版仍记录部分验证范围限制（其他底座型号/模式/固件、长时间运行、显式 Solve + Sync 与更多光学配置、iPhone Safari 后台/锁屏/预览恢复边界、安装包代码签名与升级验证等）。项目代码采用 MIT License；第三方数据与内置运行时继续适用各自的独立许可条件。

本文件记录 TouchUI for SharpCap 统一预览包（安装目录与数据目录等兼容标识仍保留 PocketHC）的第三方数据来源、许可与审查状态；它是工程记录，不构成法律意见。

## 项目源代码

- TouchUI for SharpCap 项目源代码采用 **MIT License**，全文见根目录 `LICENSE`；版权声明为 `Copyright (c) 2026 Chu Hongming (褚红明) <hongming@gmail.com>`。
- **MIT 仅适用于项目源代码**；`bridge/catalog_data/` 下的第三方数据文件不适用 MIT，继续适用各自的许可条件。
- 未发现随包分发的第三方项目源代码。运行时代码主要依赖 Python 标准库和 tkinter；`psutil`、`Pillow` 仅作为可选外部依赖在说明中出现，未随包分发其代码。`SharpCap`、`System` 是 SharpCap/.NET 宿主在运行时提供的 API，未随包分发其实现。

## 安装包内置的 Python 运行时

- Windows 安装包（`TouchUI-for-SharpCap-Setup-*.exe`）附带一份裁剪的 CPython 3.13.5 运行时（PSF License，含标准库与 Tcl/Tk/tkinter 的 Tcl/Tk 许可），安装于 `runtime\python\`，不随源码 ZIP 分发；运行时不从 PATH 加载，也不包含构建机 `site-packages` 中的第三方包。
- 许可全文随运行时保存在 `runtime\python\LICENSE.txt`，Tcl/Tk 许可文件保存在 `runtime\python\tcl\` 下；安装包保留这些文件。项目所有者已确认随安装包附带裁剪运行时并保留许可文件（见 `docs/RELEASE_REVIEW.md`）。

## OpenNGC / Messier 派生数据

- **文件**：`bridge/catalog_data/openngc.tsv.gz`、`bridge/catalog_data/messier.tsv.gz`。
- **来源与署名**：OpenNGC，作者 Mattia Verga，
  https://github.com/mattiaverga/OpenNGC ；
  DOI `10.21938/y.1ejWUD_MQ6b_eDFoVbbw`。
- **许可**：**CC BY-SA 4.0**。上游许可全文见
  `bridge/catalog_data/LICENSE-OpenNGC.txt`。
- **修改记录**：见 `bridge/catalog_data/README.md`（筛选重复/不存在及无坐标条目；
  将 Messier 拆分为 110 个对象的独立目录，M102 采用 NGC 5866 作为已记录的常见
  标识；规范化显示标识、类型名和别名；只保留查询所需列）。派生数据文件按
  CC BY-SA 4.0 分发。
- **上游致谢**：OpenNGC 的 README 还致谢 NASA/IPAC Extragalactic Database
  (NED)、HyperLEDA、SIMBAD（CDS, Strasbourg）、HEASARC 的 `messier`、`mwsc`、
  `lbn`、`plnebulae`、`lmcextobj`、`smcclustrs` 表、Harold Corwin's NGC/IC
  Positions and Notes，并说明部分常用名称来自 Wikipedia 等网络来源。再分发
  派生数据时应保留这些来源致谢。
- **再分发义务**：保留作者署名、许可链接/全文和修改说明，并遵守相同方式共享
  要求。项目当前采用简化许可声明：“本项目代码采用 MIT 许可证。本项目使用的
  OpenNGC 数据采用 CC BY-SA 4.0 许可证，版权归 Mattia Verga 所有。”如权利人
  明确反对再调整。

## Bright Star Catalog 恒星数据

- **文件**：`bridge/catalog_data/stars.tsv.gz`（9,096 颗恒星）。
- **来源**：`https://github.com/aduboisforge/Bright-Star-Catalog-JSON` 的
  `BSC.json`，是 Yale Bright Star Catalog v5 的 JSON 转换；上游 README 指向
  Harvard TDC 的 BSC5 页面（`http://tdc-www.harvard.edu/catalogs/bsc5.html`）。
  JSON 已剔除 14 条非单星/异常星团条目，保留约 6.5 等以上的 9,096 颗恒星，
  J2000 坐标以时分秒/度分秒字符串给出。
- **许可说明**：上游 README 写明 “This is released into the Public Domain, use
  this JSON file however you wish free of charge.”；仓库没有单独的 `LICENSE`
  文件。再分发时应保留该声明和 Yale/Harvard 来源说明；这是工程记录，不构成法律
  意见。
- **修改记录**：`tools/build_static_catalog.py` 只保留 HR 编号、J2000 赤经/赤纬
  和星等，并将赤经/赤纬转为十进制度；校验 9,096 个唯一 HR 编号。上游
  `Title HD` 字段实际是光谱类型（且部分被改写），不作为 HD 编号使用；JSON
  没有 HIP 交叉编号。
- **已移除**：原 `hipparcos.tsv.gz` 不再包含在仓库或产品包中。

## 恒星专名表

- **文件**：`bridge/catalog_data/star_names.tsv.gz`（16 条）。
- **来源**：由 `tools/build_static_catalog.py` 的 `NAMED_STARS` 手工维护，按 HR
  编号映射，包含 ScopeSidecar 使用的恒星专名、常用名称和 Bayer 别名（例如
  Polaris、Sirius、Vega、Trapezium 等）；不是对完整 IAU Catalog of Star Names
  (IAU-CSN) 的复制。
- **许可与来源状态**：逐条来源/依据已记录在
  `bridge/catalog_data/star_names_sources.md`；该表为项目手工整理的事实性名称/别名
  映射，不复制 IAU-CSN 数据库内容。项目所有者已于 2026-12-16 确认保留并完成评审
  （见 `docs/RELEASE_REVIEW.md`）。

## 运行时动态数据

- 太阳系目标位置由运行中的 SharpCap 通过其公开脚本接口实时提供，不随本包分发；
  本包不包含 SharpCap 的星表数据或实现。

## 评审结论与公开预览限制

已于 2026-12-16 由项目所有者确认关闭许可与来源评审项：
1. 恒星专名表逐项来源/依据已记录（`star_names_sources.md`）。
2. 整包分许可证归属、OpenNGC 修改说明与上游致谢、Bright Star Catalog 上游 Public Domain 声明保留、内置运行时许可文件保留均按 `docs/RELEASE_REVIEW.md` 执行。

公开预览版按 `public-preview`（GitHub Pre-release）发布；仍保留以下已知验证范围限制：其他真实底座型号/连接模式/固件与断连边界、真实相机长时间/异常路径、显式 Solve + Sync 与更多光学配置、iPhone Safari 后台/锁屏/断网停止与预览恢复等边界、安装包代码签名及首版公开版本的升级验证；不得宣称已完成全部现场验收。
Observing 随包但为实验性/不受支持模块，默认不启用，不提供稳定性保证。

注意：MIT 只覆盖项目源代码，不覆盖第三方数据；不能将整个包含 OpenNGC 或
Bright Star Catalog 派生数据的压缩包简单宣称为纯 MIT 或允许任意用途的开源包。
