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

## 本次更新（0.1.0-preview-20261220）

- **真實拍攝與錄製**：支援原始 PNG/FITS 單幀與有最長時長的 AVI/SER 錄製，明確區分「儲存畫面」與「原始拍攝」，自動切換儲存格式，停止確認綁定目前相機身分。
- **更多可控裝置**：新增電動調焦器與即時預覽內「快捷對焦」（±10/±100）、相機溫度與製冷、對 SharpCap 已開啟的即時疊加執行暫停/繼續/重設/儲存，以及 SharpCap 目標名稱、原生夜視、保持喚醒與恢復即時畫面快捷項。
- **觸控控制台改進**：預設單欄佈局（可選寬螢幕多欄示範）、摺疊卡片與狀態摘要、優先活躍任務列、頂欄「跳轉」導覽、深紅夜視與僅影響顯示的預覽紅色濾鏡、頁面內確認對話框、可見的停用原因，並修正窄螢幕頂欄重疊。
- **可靠性與安全加固**：拍攝、GoTo、Jog 與調焦統一准入並檢查原生狀態，停止後失效未完成的 GoTo，相機/調焦器的停止與到達需符合身分並讀回確認；SharpCap 仍擁有裝置控制權，TouchUI 絕不自動變更 Tracking。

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
