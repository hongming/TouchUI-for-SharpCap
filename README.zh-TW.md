<p align="center">
  <img src="assets/pockethc.svg" width="132" height="132" alt="TouchUI for SharpCap 標誌">
</p>

# TouchUI for SharpCap

**Same SharpCap. A more touch-friendly experience.**

**同樣的 SharpCap，更順手的觸控體驗。**

在觸控螢幕、平板或手機上，用大按鈕和滑桿調整相機、選擇觀測目標並拍攝目前畫面。讓 SharpCap 繼續在你的 Windows 電腦上執行，把 TouchUI 當作順手可靠的觸控夥伴。

**開源 · 程式碼 MIT · 本機優先 · 無需雲端帳號**

[English](README.md) · [简体中文](README.zh-CN.md) · 繁體中文

[這是什麼？](#這是什麼) · [我能做什麼？](#我能做什麼) · [裝置相容性](#我的裝置能用嗎) · [下載與開始](#在哪裡下載) · [文件](#文件)

## 這是什麼？

TouchUI for SharpCap 是一個獨立、非官方的 SharpCap 觸控夥伴介面。SharpCap 仍在你的 Windows 電腦上負責相機、即時畫面與影像擷取；TouchUI 提供大按鈕的瀏覽器控制台和 Windows 啟動器，讓你在觸控螢幕、平板或手機上都能順手操作，並支援適合暗夜觀測的紅色夜視模式。

> **公開預覽版。** TouchUI for SharpCap 目前是早期公開預覽版（GitHub Pre-release）。自動測試與 Windows 驗證已通過，並已在 **2026-12-17 實機現場測試** 中通過：**iOptron HAE 29C EC 底座（AA 模式）**、**ZWO ASI585MC 相機** 與 **Surface Go 3**，完成底座與相機連線、GoTo、Tracking、解析、標註、離線星表與拍攝；實體 **iPhone Safari** 的區域網路配對與頁面方向控制也已驗證。更多底座型號與模式、相機長時間執行、真實星空下的顯式 Solve + Sync 與更多光學配置、部分 iPhone Safari 邊界情境以及程式碼簽章仍不在已驗證範圍內。詳細狀態見[發布評審記錄](docs/RELEASE_REVIEW.md)。

## 我能做什麼？

| | |
|---|---|
| 📷 **相機** | 調整曝光、增益和受支援的相機設定 |
| 🔭 **底座** | 按住移動 / 放開停止的方向鍵、停止按鈕、Tracking 以及已連線 ASCOM / ASCOM Alpaca 底座的 GoTo / Sync 控制 |
| 🎯 **十字準線** | 於底座卡片角落一鍵開關 SharpCap 原生 `Alternative Crosshair` 準線，不傳送相機、底座移動或 Tracking 指令 |
| 🌌 **目標** | 離線瀏覽 Messier、OpenNGC 深空、Bright Star Catalog 亮星和 SharpCap 太陽系目標；有站點資料時依 30° 高度角門檻篩選 |
| 🖼️ **預覽** | 可選的低頻唯讀預覽，預設關閉；分頁隱藏、頁面關閉或斷網時自動停止 |
| 💾 **拍攝** | 透過 SharpCap 自身的儲存路徑，把目前畫面儲存到電腦 |
| 🌙 **夜視與觸控** | 預設觸控優先大控件、紅色夜視主題、可調亮度、高對比度按鈕和可選緊湊模式 |
| 📱 **手機** | 可選的同一 Wi-Fi / 區域網路一次性 QR 碼配對，QR 碼中不含長期連線憑證 |
| 🌐 **多語言** | English、简体中文和繁體中文 |

## 介面預覽

桌面 / 大螢幕的 `/control` 控制台（使用模擬相機與模擬底座示意）：

![TouchUI for SharpCap 桌面控制台](assets/readme/control-desktop.png)

<p align="center">
  <img src="assets/readme/control-mobile.png" width="280" alt="TouchUI for SharpCap 手機直向控制台">
  &nbsp;&nbsp;&nbsp;
  <img src="assets/readme/control-login.png" width="430" alt="TouchUI for SharpCap 連線碼登入介面">
</p>
<p align="center"><sub>左：觸控優先的手機直向版面　右：本機連線碼登入頁</sub></p>

## 我的裝置能用嗎？

- Windows 10 或 11（64 位元）
- SharpCap 4.1（64 位元），並已啟用指令碼功能
- 現代瀏覽器：Edge、Chrome 或 Safari

**目前已驗證：** 自動測試與初步 Windows 檢查、SharpCap Test Camera、**ZWO ASI585MC**、ASCOM OmniSim 模擬底座、**iOptron HAE 29C EC 底座（AA 模式）**（相機使用 **Sky Simulator** 模擬）、**2026-12-17 實機現場測試**（**iOptron HAE 29C EC 底座（AA 模式）** + **ZWO ASI585MC 相機** + **Surface Go 3**，底座連線、相機功能、GoTo、Tracking、解析、標註、星表與拍攝），以及實體 **iPhone Safari** 區域網路配對與方向按鈕控制。**仍在現場驗收：** 其他 iOptron 型號/連線模式/韌體及長時間執行或斷線等邊界、相機長時間執行、真實星空下的顯式 Solve + Sync 與更多光學配置、部分 iPhone Safari 邊界情境（切換背景/鎖屏/斷網停止、預覽恢復）以及 Windows 安裝包程式碼簽章。TouchUI 不會自動修改底座的 Tracking、GoTo、Sync 或移動狀態。

完整列表與已知限制見[相容性](docs/COMPATIBILITY.md)。

## 在哪裡下載？

從 [GitHub Releases](https://github.com/hongming/TouchUI-for-SharpCap/releases) 下載最新預覽版：執行 `TouchUI-for-SharpCap-Setup-0.1.0-preview-20261217.exe` 安裝每使用者 Windows 版本，或下載原始碼 ZIP。每個發布頁會列出 SHA-256 校驗值。預覽安裝包尚未進行程式碼簽章，Windows 可能顯示未知發行者或 SmartScreen 提示。完整安裝、升級、解除安裝與原始碼執行步驟見[快速開始](docs/QUICK_START.md)。

## 如何開始？

1. 在 Windows 電腦上安裝 TouchUI for SharpCap（或依[快速開始](docs/QUICK_START.md)中的原始碼預覽步驟執行）。
2. 啟動 **TouchUI for SharpCap**。
3. 如果 SharpCap 尚未執行，在啟動器點選 **一鍵啟動**。SharpCap 與本機服務就緒後，啟動器提供 **本機控制** 與 **手機控制** 兩個大入口：選擇本機控制會在瀏覽器中開啟控制台，選擇手機控制開始掃碼配對。
4. 在啟動器的本機登入頁查看或複製 **6 位連線碼**，輸入瀏覽器控制台後點選 **連接 SharpCap**。
5. 開始觀測：調整曝光或增益、選擇目標、視需要開啟預覽，或點選 **拍攝**。

- **手機連線**需要手機與電腦處於同一 Wi-Fi / 區域網路，在啟動器中主動開啟區域網路存取，並掃描一次性 QR 碼。詳細步驟、防火牆說明以及如何關閉見[手機連線](docs/MOBILE_CONNECTION.md)。
- **介面語言**：啟動器與控制台預設英文。啟動器頂部列始終顯示地球圖示語言按鈕，點選可從 **简体中文 / 繁體中文 / English** 中直接選擇；切換立即生效，不重啟服務也不重新簽發 QR Code。
- **啟動器設定**透過齒輪按鈕集中提供區域網路存取、本機連線碼、連線診斷、日誌、疑難排解與進階操作；主介面隨執行狀態變化，平時只顯示目前需要的操作。
- **夜視與觸控模式**可透過控制台右上角的 **夜視** 按鈕開啟；說明見[快速開始 — 夜視與觸控模式](docs/QUICK_START.md#night-and-touch-modes)。
- 遇到問題請查看[疑難排解](docs/TROUBLESHOOTING.md)。

## 進階探索：Observing（實驗性）

> **實驗性功能 · 未完成 · 不受支援 · 不保證穩定性 · 僅供手動探索。**

Observing 是隨同一產品包附帶、預設不啟用、僅供手動進入的進階觀測工作區，適合希望繼續探索即時畫面、深空標註和進階觀測流程的使用者。它預設不啟用、不由啟動器啟動，也不屬於正式支援範圍。嘗試前請閱讀 [Observing 實驗性說明](docs/OBSERVING_EXPERIMENTAL.md)。

<p align="center">
  <img src="assets/readme/observing-experimental.png" width="460" alt="Observing 實驗性模組登入頁與警告提示">
</p>

## 文件

**使用者指南**

- [快速開始](docs/QUICK_START.md) — 安裝、首次連線和控制台使用
- [手機連線](docs/MOBILE_CONNECTION.md) — 同一區域網路手機掃碼配對
- [相容性](docs/COMPATIBILITY.md) — 支援的系統、已測試裝置和限制
- [疑難排解](docs/TROUBLESHOOTING.md) — 常見問題與安全復原步驟
- [安全說明](docs/SECURITY.md) — 本機優先的安全模型和憑證處理

**專案文件**

- [架構](docs/ARCHITECTURE.md) — 元件、資料流以及 Control / Observing 邊界
- [開發指南](docs/DEVELOPMENT.md) — 測試、打包與開發流程
- [參與貢獻](CONTRIBUTING.md) — 如何回報問題、提交修改並報告驗證結果
- [安全策略](SECURITY.md) — 私下回報安全問題與版本支援範圍
- [Observing（實驗性）](docs/OBSERVING_EXPERIMENTAL.md)
- [發布評審記錄](docs/RELEASE_REVIEW.md) — 授權、來源與現場驗收狀態

## 授權與致謝

- 專案原始碼採用 **MIT License**，詳見 [LICENSE](LICENSE)。
- OpenNGC/Messier 衍生資料採用 **CC BY-SA 4.0**（Mattia Verga）；Bright Star Catalog 衍生資料保留上游 Public Domain 聲明。完整來源與隨包執行環境授權見 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
- 特別感謝 Robin Glover 創造 SharpCap，並向社群提供指令碼能力。
- TouchUI for SharpCap 是獨立社群專案，**與 SharpCap 及其開發者無關聯，也未獲其背書**（not affiliated with or endorsed by SharpCap or its developer）。

## 關於這個專案

TouchUI 由一位業餘天文愛好者建立，目的是讓使用 SharpCap 觀測更方便。

本軟體在開發過程中大量使用了 AI 程式設計工具。它的設計與功能源於實際觀測需求，並持續在真實天文設備上進行測試。

歡迎貢獻、硬體回報和獨立程式碼審查。
