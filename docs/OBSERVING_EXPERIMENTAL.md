# Observing（实验性高级模块）

> **警告：实验性功能 · 未完成 · 不受支持 · 不保证稳定性 · 仅供手动探索。**
> Observing 与默认 Control 入口在同一个产品包和同一个代码库中，但默认不启用、
> 不由启动器启动、不在默认 Gateway 上暴露 `/observing`。请勿将其视为正式支持功能。

## 默认边界

- 安装器/一键启动/启动器默认只加载 `scripts\sharpcap_start.py`（Control 适配器）。
- 默认启动器只启动 `bridge.gateway_control`（Control-only Gateway，默认端口 8080）。
- 默认 Gateway 不注册 `/observing`、`/annotation`、`/api/preview*` 等 Observing 路由或内部 Observing 命令。
- Observing 页面和内部标注页面顶部显示实验性警告；界面与文档均不承诺稳定性或后续兼容性。
- 同一个 token、同一个数据目录：`%LOCALAPPDATA%\PocketHC\token`（或环境变量 `POCKETHC_TOKEN`）。

## 手动进入步骤（Windows 安装包）

1. 先停止/关闭默认启动器启动的 Control Gateway（默认 8080），或在下方使用端口 8081 避免冲突。
2. 在 SharpCap 中执行 **Scripting → Run Script**，选择安装目录下的
   `scripts\sharpcap_observing_start.py`（**不是**默认的 `scripts\sharpcap_start.py`）。
   该脚本会替换 SharpCap 内的适配器为实验性 Observing 适配器。
3. 在安装目录打开命令行运行实验性 Observing Gateway（默认只监听 `127.0.0.1:8081`）：

   ```bat
   powershell -NoProfile -ExecutionPolicy Bypass -File scripts\start_observing_gateway.ps1 -Port 8081
   ```

   手动解压包没有内置运行时，可使用 `python -m bridge.gateway --host 127.0.0.1 --port 8081 --bridge-port 8765`。
4. 浏览器打开 `http://127.0.0.1:8081/observing`，使用与 Control 相同的 6 位短码或完整 token 登录。

## 说明

- 实验性 Observing Gateway 的 `/health` 仍报告 edition `internal` / capabilities `observing: true`；默认启动器会将其视为能力不匹配，不会自动复用或停止它。
- Observing 适配器包含 Control 适配器不具备的预览、标注、静帧、模式切换等命令；需要回到默认 Control 时，请关闭并重新打开 SharpCap，让默认启动器重新加载 `scripts\sharpcap_start.py`。
- 任何局域网暴露仍需操作者明确批准（`-AllowLan`）并自行处理防火墙；默认仅回环。
- 不提供稳定性、性能、兼容性或长期维护承诺；真实星空、真实 iOptron、长时间运行与实体手机 Safari 等现场验收通过前，整体包仍保持候选验收状态。
