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

## 在望遠鏡旁能做什麼？

- **找目標**　離線瀏覽 Messier、NGC、IC 和亮星星表。連接 ASCOM 或 Alpaca 底座後，可用 GoTo 指向目標，按住方向鍵微調，放開即送出停止指令。
- **調畫面**　用大滑桿調整曝光和增益。入夜後，切換至紅色夜視模式，調低螢幕亮度。
- **拍下來**　視需要開啟低影格率預覽，確認構圖後點選「拍攝」，SharpCap 會將照片儲存到電腦。

<p align="center">
  <img src="assets/readme/control-desktop.png" width="68%" alt="桌面控制台">
  <img src="assets/readme/control-mobile.png" width="23%" alt="手機控制台">
</p>

*桌面與手機介面，使用模擬裝置展示。*

## 開始體驗

需要 64 位元 Windows 10/11 和已啟用指令碼功能的 64 位元 SharpCap 4.1。在本機執行，無需雲端帳號或手機 App。

1. [下載 Windows 預覽版](https://github.com/hongming/TouchUI-for-SharpCap/releases)，執行安裝程式並開啟 TouchUI，無需另裝 Python。
2. 若 SharpCap 尚未執行，點選 **一鍵啟動**。已開啟時請依啟動器提示操作。
3. 選擇 **本機控制**，在瀏覽器輸入 6 位連線碼。使用 **手機控制** 時，請僅在可信任的私人區域網路開啟存取，再掃描 QR Code。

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
