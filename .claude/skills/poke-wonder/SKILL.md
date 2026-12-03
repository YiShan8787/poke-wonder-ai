---
name: poke-wonder
description: 查詢 pokewonder.online 帳號狀態（金錢、寶可夢等級），並在未開啟自動戰鬥時自動啟動 Auto 模式
---

# Poke Wonder 狀態查詢 & Auto 模式 Skill

## 用途
連上 https://pokewonder.online/ 遊戲視窗，回報：
- 目前金錢（`uang`）
- 隊伍中每隻寶可夢的名稱、等級、HP
- Auto 戰鬥模式是否已開啟；若未開啟則按 V 鍵（Auto 快捷鍵）開啟

## 帳號
帳密不寫在程式裡：`auto_check.py` 先讀環境變數 `POKE_USER` / `POKE_PASS`，沒有的話讀 `playwright_demo\.env`（不上傳 Git；範本見 `.env.example`）。
找不到帳密又需要完整登入時會登入失敗，請使用者建立 `.env`。

## 腳本行為（重要）
- **瀏覽器不關閉**：腳本以獨立程序開 Chrome（遠端除錯埠 9222），結束時只斷線。不要加 `--close`，除非使用者要求。
- **不重新整理**：遊戲已在世界中時，直接用登入 token 讀存檔、截圖看 Auto 開關，不重新整理（重新整理會把 Auto 重設成關閉、也會失去排隊順位）。只有未開啟或未登入時才載入頁面／完整登入。
- **伺服器排隊**：畫面出現「伺服器人數眾多…你在排隊第 N 位」時，排隊期間遊戲暫停，腳本會等排隊結束（預設最多 600 秒，`--queue-timeout` 可調）再讀 Auto。
- **Auto 判斷**：截圖找「AUTO」標籤（關閉時白色、開啟時黃色），看右邊開關的白色圓鈕：在左 = 關、在右 = 開（開啟時軌道為綠色）。只有確認是「關」才按 V；看不清楚時不按，避免把開著的 Auto 關掉。

## 執行步驟

### 1. 執行查詢腳本

排隊可能要好幾分鐘，請把工具逾時設到最大（600000 ms）；若仍逾時會轉到背景，等完成通知再讀輸出。

```bash
cd D:\work_git\poke-wonder-ai\playwright_demo
python auto_check.py --screenshot result.png 2>&1
```

> 腳本預設有頭模式（非 headless），這樣 Cloudflare Turnstile 才能自動通過。

### 2. 解讀 JSON 輸出

```json
{
  "ok": true,
  "uang": 12345,
  "peta": "pallet",
  "tim": [
    {"nama": "No.25", "dex": 25, "level": 42, "hp": 95, "maks": 0}
  ],
  "auto": {
    "was_on": false,
    "now_on": true,
    "method": "screenshot",
    "queue_timeout": false
  },
  "error": null
}
```

- `nama` 常是 `No.{dex}`：回覆時依圖鑑編號換成中文名稱（例如 61 蚊香君、5 火恐龍、87 白海獅、44 臭臭花）。
- `maks` 目前讀不到（為 0），HP 只顯示目前值。
- 一律看 `result.png` 確認畫面（排隊、對話框、Auto 開關顏色）。

### 2.5 有寶可夢倒下（`hp` 為 0）→ 先去寶可夢中心回復

閃光監測開著時會自動處理（Auto 開著、有寶可夢倒下約 5 秒且不在戰鬥中 → 走到最近的寶可夢中心回復 → 走回練功地點開 Auto；紀錄在 `shiny_log.txt` 的「去中心回復」）。
查詢時若仍看到 `hp: 0`，或監測沒在跑，就手動執行：

```bash
python return_spot.py --heal 2>&1
```

完成後再跑一次 `auto_check.py` 確認隊伍 HP 與 Auto。若角色停在寶可夢中心裡（全倒、世界王傳回），用 `python return_spot.py --go` 走回練功地點。

### 3. 回覆使用者（繁體中文）

---

**💰 金錢：** {uang} 元

**🐾 隊伍寶可夢：**
| 名稱 | 等級 | HP |
|------|------|----|
| {中文名} (#{dex}) | Lv.{level} | {hp} |

**⚔️ Auto 戰鬥：**
- was_on = true → "✅ 已在 Auto 模式中"
- was_on = false & now_on = true → "⚡ 已自動開啟 Auto 模式（原本為關閉）"
- queue_timeout = true → "⏳ 伺服器排隊超過時間限制，Auto 尚未確認，請稍後再查"
- 其他（null）→ "⚠️ 無法確認 Auto 開關狀態，請看截圖或手動確認畫面下方 AUTO 開關"

---

### 4. 錯誤處理

| 情況 | 處理方式 |
|------|---------|
| `error` 含「無法連線」「網路連線中斷」「未取得存檔資料」 | 遊戲伺服器回應過慢或連不上；看截圖確認，請使用者稍後再試 |
| `error: "登入失敗"` | 告知登入失敗，建議稍後重新執行，或加 `--force-login` |
| `auto.queue_timeout: true` | 伺服器人滿、排隊太久；可加 `--queue-timeout 1200` 再試 |

## 相關檔案

| 檔案 | 說明 |
|------|------|
| `D:\work_git\poke-wonder-ai\playwright_demo\auto_check.py` | 主查詢腳本 |
| `D:\work_git\poke-wonder-ai\playwright_demo\login.py` | 登入模組（`auto_login`、`_canvas_click`、`wait_for_canvas`） |
| `D:\work_git\poke-wonder-ai\playwright_demo\shiny_watch.py` | 閃光監測（背景執行；`--status`／`--stop`／`--start`，紀錄在 `shiny_log.txt`）；查詢時一併看紀錄。Auto 開著時也會抓「還沒有、也還沒登記」的種類（用普通球、最多 5 顆，抓不到的種類冷卻 10 分鐘；`--start --no-dex` 關閉）。有寶可夢倒下時會去最近的寶可夢中心回復；被送回寶可夢中心時（全倒、世界王傳回中心）會回復並走回練功地點開 Auto（`--start --no-return` 關閉這兩項） |
| `D:\work_git\poke-wonder-ai\playwright_demo\return_spot.py` | 回練功地／回復：記住 Auto 開著時的位置（`train_spot.json`），由 shiny_watch 自動呼叫；`python return_spot.py` 看記住的地點，`--heal` 立刻去中心回復再走回來，`--go` 從中心走回練功地 |
| `D:\work_git\poke-wonder-ai\playwright_demo\wb_watch.py` | 世界王自動參加（背景執行，紀錄在 `wb_log.txt`） |
| `D:\work_git\poke-wonder-ai\playwright_demo\dex_register.py` | 圖鑑登記（見 poke-dex-register skill） |
| `D:\work_git\poke-wonder-ai\playwright_demo\detect_leveling.py` | 自動練等偵測腳本（長時間監控） |
| `D:\work_git\poke-wonder-ai\playwright_demo\README.md` | 帳號資訊與使用說明 |
