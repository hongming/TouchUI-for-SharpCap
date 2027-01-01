> [!NOTE]
> **實驗分支 — ESP32 Finder**
>
> 本分支包含實驗性的 ESP32 觸控螢幕支援。
> 現有 TouchUI for SharpCap 正式發布版本請使用 main 分支。

<p align="center">
  <img src="assets/pockethc.svg" width="76" height="76" alt="TouchUI for SharpCap 標誌">
</p>

# TouchUI for SharpCap

**Same SharpCap. A more touch-friendly experience.**

**同樣的 SharpCap，更順手的觸控體驗。**

站在望遠鏡旁，用手機或平板調整曝光、尋找目標、拍下眼前的星空。相機和影像擷取仍由電腦上的 SharpCap 負責。

TouchUI 透過 SharpCap 內建的 [IronPython 指令碼介面](docs/ARCHITECTURE.md)，將瀏覽器中的觸控操作轉為 SharpCap 指令。

**⬇ [下載 Windows 預覽版](https://github.com/hongming/TouchUI-for-SharpCap/releases)** · [快速入門](docs/QUICK_START.md) · [裝置相容性](docs/COMPATIBILITY.md)

預覽版安裝程式尚未簽署，Windows 可能顯示 SmartScreen 警告。

[English](README.md) · [简体中文](README.zh-CN.md) · 繁體中文

**[▶ 觀看 YouTube 示範 · 用手機或平板控制 SharpCap](https://www.youtube.com/watch?v=455gsVhDP5k)**

<p align="center">
  <a href="https://www.youtube.com/watch?v=455gsVhDP5k"><img src="assets/readme/field-pc-plate-solve.png" width="560" alt="真機現場測試：SharpCap 星點解析與標註和 TouchUI 相機面板"></a>
  &nbsp;&nbsp;&nbsp;
  <a href="https://www.youtube.com/watch?v=455gsVhDP5k"><img src="assets/readme/field-mobile-liveview.png" width="220" alt="真機現場測試：實體 iPhone Safari 夜視即時預覽與底座控制"></a>
</p>

*2026-12-17 · 實機觀測，Surface Go 3 上的 SharpCap 星空解析與 iPhone Safari 夜視控制 · ZWO ASI585MC · iOptron HAE 29C EC (AA)*

## 本次更新（0.1.0-preview-20261223）

- **原生控制台精簡最佳化**：Windows 原生控制台改用更短的標題與說明、單行 ✓/× 狀態列、曝光與增益快捷預設、更大的調焦按鈕和分段星表分類，卡片順序調整為 相機 → 底座 → 解析與標註 → 星表 → 拍攝 → 調焦器；啟動器設定頁在 150% Windows 縮放下也無需捲動即可完整顯示。

## 目前功能進展

**目前可用（Control 體驗：桌面/手機 `/control` 與 Windows 原生控制台）：**

- **控制控制台**：相機曝光/增益/Binning/色彩空間/輸出格式；可選低影格率唯讀即時預覽；顯示拉伸、縮放與夜視模式；`儲存畫面` 所見畫面儲存；原始 PNG/FITS 單幀與有界 AVI/SER 錄製；相機公開溫度/製冷時的溫度與製冷控制；SharpCap 目標名稱、夜視模式、保持喚醒與原生即時畫面快捷項；已運行 Live Stacking 會話（暫停/繼續/重設/自動拉伸/自動白平衡/儲存，絕不啟動或停止疊加）；SharpCap 中已連線 ASCOM/ASCOM Alpaca 底座的 Tracking、GoTo、Sync、Stop 與按住移動；SharpCap 已選取的 ASCOM 電動調焦器絕對移動/步進/停止；離線 Messier/OpenNGC/亮星星表與 SharpCap 解析/深空標註。
- **Windows 啟動器與原生控制台**：觸控優先啟動器（本機/手機配對、可選無螢幕主機啟動旗標，全部預設關閉且僅 Level 1 登入後啟動）以及深色原生 Tk 控制台（相機、底座、解析/標註、星表、拍攝、調焦器）。
- **可選 ESP32-P4 USB 觸控尋星器**：倉庫包含韌體與主機 USB 中繼，已實作離線星表、4" 觸控優先介面、夜視主題、相機選擇、解析/Solve Assist、目標鎖定、預覽效能最佳化與模擬可靠性/長穩工具；仍屬**開發中、非預設開箱工作流程**。預設產品仍是 Windows 啟動器 + 瀏覽器 `/control` + 可選原生控制台。

*以下為仍在驗證中的工程進展，尚未成為公開發布功能。*

- **Phase 15 Stop & Sync（尋星器）**：模擬層級實作了窄命令 `finder.stop` STOP 路徑與明確主鏡中心 Solve & Sync（`finder.sync.prepare/confirm/cancel/status`），包含受保護的一次性 `SyncTo` 寫入、WCS/校準/新鮮度綁定、STOP/Sync 競態與韌體 `SIM ONLY` UI。預設韌體、中繼、適配器與 Gateway 寫入口維持**關閉**；生產實機啟用**未開啟**，仍需獨立設計與批准（生產開關、生產優先通道、真實配對/會話綁定、回滾方案）。
- **驗證狀態**：Phase 15 通過 L1 模擬/離線驗收；在隔離 Windows 10 測試主機（SharpCap 4.1.14211 + Test Camera 1 + ASCOM OmniSim，合成綁定）完成主機側 L2：預設關閉、經模擬通道 STOP、解析中 STOP、真實 Test Camera 盲解、Tracking=false 的 Sync 拒絕路徑，以及在隔離夾具中成功主鏡 Solve & Sync（一次原生模擬驅動 `SyncTo`，重放被消耗，解析失效）。另有一塊 ESP32-P4 實板已燒錄 **SIM-only** 韌體，真實 USB 產品鏈路完成配對/認證與一般請求（真實 Windows 序列埠）；板子實體觸控點擊 SIM STOP / Solve & Sync 按鈕、真實相機/赤道儀/真星空主鏡精度以及生產實機啟用仍**未驗證**。詳見 [目前驗證狀態](docs/DEVELOPMENT.md)；內部 L2 證據與工程記錄不隨包發布。

## ESP32 Finder（實驗分支）

本分支新增 **ESP32 Finder**：面向目視天文觀測輔助的小型觸控螢幕——一塊 4 吋 USB 觸控螢幕放在望遠鏡旁，顯示執行 SharpCap 的電腦提供的即時畫面。ESP32 **不會直接連接相機**：影像擷取、解析與底座仍由 Windows 電腦上的 SharpCap、TouchUI Bridge（即 `main` 分支的現有產品）和 USB 中繼完成。目前沒有發布用韌體映像，請依原始碼建置。

**已實作並通過離線驗證（僅主機模擬、瀏覽器與韌體編譯檢查；未做實板或真實天空驗證）：**

- **Live Preview**：顯示 SharpCap 的有界唯讀即時預覽影格，支援觸控縮放/平移、雙擊縮放與沉浸檢視
- **Exposure / Gain**：曝光/增益預設並回讀；**Camera Selection**：僅依 SharpCap 本身相機清單選擇，且需螢幕明確確認
- **Plate Solving**（`Solve`）與離線星表的**物件識別** / 天區標註疊加；Solve Assist（有界暫時曝光）
- **Electronic Finder Alignment**（電子同軸校準）：在設定頁記錄尋星相機視野中的哪個點對應主望遠鏡光軸
- **Target Lock**：鎖定目標並顯示偏移；**Angular Reticles**：十字、Telrad 式 0.5° / 2° / 4° 與精密 0.25° / 0.5° / 1° 角距環，比例來自可信解析結果
- **Night / Deep Night**：夜視/深夜晚間主題與紅色單色預覽、亮度與自動關螢幕選項
- **USB connection**：經本機迴路中繼連接，使用一次性配對碼與每裝置獨立密鑰

**歷史實板驗證（早期版本，非目前原始碼）：**

- 核心觸控螢幕與預覽功能曾在較早的 ESP32-P4 韌體版本上做過實板驗證；早期 SIM-only 映像曾在真實 Windows USB 序列埠鏈路上完成配對與認證。

**目前版本實板未驗證：**

- 目前原始碼只完成離線回歸測試與韌體編譯驗證；最終實板燒錄、實體觸控、真實 SharpCap/相機/底座聯調、真實星空與長時間執行仍待驗證。
- STOP 與主鏡 Solve & Sync 只是僅存在於模擬建置中的程式碼，**預設設定關閉**，**不可用於真實赤道儀/底座**。

**未來規劃（尚未實作）：** 正式環境底座控制啟用、最終實板驗證及更多硬體的相容性測試。

詳見 [docs/ESP32_FINDER.md](docs/ESP32_FINDER.md)（硬體、韌體建置步驟、配對、限制與意見回饋建議）。韌體原始碼（含工程說明與第三方聲明）位於本分支的 `firmware/` 目錄，不屬於 Windows 產品包。

## 在望遠鏡旁能做什麼？

- **找目標**　離線瀏覽 Messier、NGC、IC 和亮星星表。可展開目標卡片中預設摺疊的「SharpCap 目標名稱」將所選名稱寫入 SharpCap；底座在 SharpCap 選擇並連線（隨相機設定載入；TouchUI 不提供底座清單、切換、連線或斷開）；連線後可用 GoTo 指向目標，按住方向鍵微調，放開即送出停止指令。
- **調畫面**　用大滑桿調整曝光和增益，在 SharpCap 偵測到的相機之間切換，選擇相機支援的位深與 PNG/FITS/AVI/SER 輸出格式，並縮放 SharpCap 顯示畫面。若相機公開溫度/製冷控制項，可查看感測器溫度並明確設定目標溫度或製冷開關；不支援製冷的相機維持唯讀，不會收到製冷指令。還可展開預設摺疊的「SharpCap 原生快捷項」卡片切換 SharpCap 自身的夜視模式、保持喚醒或恢復原生即時畫面。在 SharpCap 中開始即時疊加後，可展開預設摺疊的「即時疊加」卡片查看已疊加/總幀數與對齊漂移、暫停/繼續、確認後重設、請求自動拉伸或自動白平衡，並儲存 16 位元疊加或所見畫面；TouchUI 僅控制 SharpCap 已開啟的疊加，不會啟動或停止疊加。目視對焦需要時，即時預覽卡片內提供預設摺疊的「快捷對焦」，頁面底部保留「電動調焦」頁尾，均只對 SharpCap 已選取的 ASCOM 調焦器執行明確絕對位置移動、步進與停止讀回；未證明支援絕對移動的調焦器維持唯讀。入夜後，切換至深紅夜視或紅色夜視模式並調低螢幕亮度；可在顯示設定中為即時預覽開啟僅影響瀏覽器顯示的紅色濾鏡，也可明確開啟預設關閉的寬螢幕多列示範。長頁面可用頂欄「跳轉」選單快速定位（只捲動頁面，不傳送裝置命令）。
- **拍下來**　視需要開啟低影格率預覽，確認構圖後點選頂欄「儲存畫面」儲存目前顯示拉伸畫面（目前為影片格式時會自動切換到 PNG/FITS）；需要真實原始影格（PNG/FITS）或設有最長時長的 AVI/SER 影片錄製時，展開預設摺疊的「真實拍攝與錄製」卡片，使用「原始拍攝」或「開始錄製」（會自動切換到所需儲存格式），檔案由 SharpCap 儲存到電腦。單幀、錄製、預覽或即時疊加進行中時，頂欄顯示優先任務列：錄製、拍攝與調焦移動保持展開，疊加與預覽合併為可展開的單行摘要。

<p align="center">
  <img src="assets/readme/control-desktop.png" width="68%" alt="桌面控制台">
  <img src="assets/readme/control-mobile.png" width="23%" alt="手機控制台">
</p>

*桌面與手機介面，使用模擬裝置展示。*

## 開始體驗

需要 64 位元 Windows 10/11 和已啟用指令碼功能的 64 位元 SharpCap 4.1。**需要 SharpCap Pro**——SharpCap 官方將 Python Scripting 列為 Pro 功能，而 TouchUI 以 SharpCap Python 指令碼執行；部分 SharpCap 功能同樣僅在 Pro 版本中提供。在本機執行，無需雲端帳號或手機 App。

1. [下載 Windows 預覽版](https://github.com/hongming/TouchUI-for-SharpCap/releases)，執行安裝程式並開啟 TouchUI，無需另裝 Python。
2. 若 SharpCap 尚未執行，點選 **一鍵啟動**。已開啟時請依啟動器提示操作。
3. 選擇 **本機控制**，瀏覽器會自動開啟並登入控制台，無需輸入連線碼。使用 **手機控制** 時，請僅在可信任的私人區域網路開啟存取，再掃描 QR Code。

想先試試手感？在 SharpCap 中選擇 Test Camera，拖曳曝光滑桿，看看畫面如何變化。

[快速入門](docs/QUICK_START.md) · [手機連線](docs/MOBILE_CONNECTION.md) · [疑難排解](docs/TROUBLESHOOTING.md) · [所有文件](docs/README.md)

## 關於這個專案

一位業餘天文愛好者做了 TouchUI，希望少花點時間找滑鼠，多花點時間看星空。開發過程中大量使用了 AI 程式設計工具。歡迎分享裝置使用經驗，也歡迎獨立程式碼審查。

[回報問題](https://github.com/hongming/TouchUI-for-SharpCap/issues) · [開發者入門](docs/developer/first-change.md) · [參與貢獻](CONTRIBUTING.md) · [回報安全問題](SECURITY.md)

<details>
<summary>Observing · 預設關閉</summary>

> **實驗性功能 · 未完成 · 不受支援 · 不保證穩定性 · 僅供手動探索。**

[Observing](docs/OBSERVING_EXPERIMENTAL.md)

</details>

## 授權與致謝

- 專案原始碼採用 **MIT License**，詳見 [LICENSE](LICENSE)。
- OpenNGC/Messier 衍生資料採用 **CC BY-SA 4.0**（Mattia Verga）；Bright Star Catalog 衍生資料保留上游 Public Domain 聲明。完整來源與隨包執行環境授權見 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
- 特別感謝 Robin Glover 創造 SharpCap，並向社群提供指令碼能力。
- TouchUI for SharpCap 是獨立社群專案，**與 SharpCap 及其開發者無關聯，也未獲其背書**（not affiliated with or endorsed by SharpCap or its developer）。
