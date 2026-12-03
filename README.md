# 期海戰情室 v3.0｜GitHub Actions 雲端全自動版

本專案透過 **GitHub Actions（雲端免費排程）** 定時執行 `sync_qihai_data.py` 抓取台指日／夜盤、週振幅、週選未平倉大量區、三大法人與美股 10 大權值股，並自動發布至 **GitHub Pages** 專屬網址。

## 排程時間（台灣時間 UTC+8，週一至週五）
- **07:35**：美股收盤 ＋ 台指夜盤收盤後（早盤開盤前作戰計畫）
- **14:05**：台指日盤收盤後（更新日／週／月振幅與價差）
- **15:45**：期交所公布三大法人未平倉、P/C Ratio 與週選大量區後
- **隨時手動更新**：至專案頁籤 **Actions → 期海戰情室每日自動同步 → Run workflow**，約 1 分鐘後重整網頁即可。

## 快速部署步驟
1. 在 GitHub 建立新 Repository（例如 `qihai-war-room`，建議設為 **Public** 以免費啟用 GitHub Pages）。
2. 將本資料夾所有檔案（`index.html`、`sync_qihai_data.py`、`.github/workflows/daily_sync.yml`）上傳至該 Repository。
3. 進入 **Settings → Pages**，在 Build and deployment 下方的 Source 選擇 **Deploy from a branch**，Branch 選 **main**、資料夾選 **/ (root)** 後按 **Save**。
4. 進入 **Actions** 頁籤，點選左側 **「期海戰情室每日自動同步」** → 右側按 **「Run workflow」** 執行首次同步。
5. 靜待 1～2 分鐘後，打開 `https://<你的GitHub帳號>.github.io/qihai-war-room/` 即可使用！

## 選用：設定 FinMind Token（避免免費每小時次數上限）
至 **Settings → Secrets and variables → Actions → New repository secret**：
- Name 填入：`FINMIND_TOKEN`
- Secret 填入你免費申請的 FinMind Token
