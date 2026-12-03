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

### 2.5.1 防止全倒
- 練等用的出戰寶可夢一倒下，監測就**立刻**關 Auto、叫回場上的寶可夢、去中心回復（不讓 Auto 把等級低的隊友一隻隻換上去送死）。
- Auto 的自動用藥用「智慧」模式（`autoPot.pintar`）、HP 50% 以下用藥，但**只准用便宜的藥**（`autoPot.boleh`）：傷藥、好傷藥、解麻藥、解毒藥、解眠藥、灼傷藥、解凍藥。厲害傷藥、全滿藥、萬靈藥留給重要戰鬥（四大天王等）。閃光監測每 5 分鐘確認一次，被改掉會改回來（紀錄「Auto 用藥限制」）。
- 練等用的出戰寶可夢 **HP 低於 25%** 就撤回寶可夢中心回復（免費），再走回練功地（紀錄「去中心回復：出戰寶可夢 HP 剩 …」）。
- 「Auto Pot：○○ 用完」的提示：多半是狀態藥（`Obat status`）用完；監測會自動去買解麻藥（見 2.5.2）。
- 全倒被送回寶可夢中心時（Auto 會先停、原因「所有寶可夢都倒下了」），監測會回復並走回練功地。
- 隊伍裡等級太低的寶可夢（例如 Lv4、Lv7）在練等地很容易被打倒，建議使用者把牠們放回 PC。

### 2.5.2 精靈球與解麻藥
查詢時一併看精靈球、解麻藥數量。購物清單（`return_spot.py` 的 `SHOP_LIST`）：
| 道具 | 少於幾個就去買 | 補到幾個（依目前金錢） |
|---|---|---|
| 精靈球 | 6（5 顆保留給閃光） | 金錢 × 10% ÷ 單價，取 10 的倍數，35～200 |
| 解麻藥 | 3 | 金錢 × 3% ÷ 單價，取 10 的倍數，10～50 |
- 錢越多一次買越多、少跑幾趟（例：¥15 萬 → 精靈球 70、解麻藥 20；¥50 萬以上 → 200、50）。比例與上限在 `SHOP_BUDGET`。
- 閃光監測會自動處理：任何一項不夠就走到最近的友好商店，**每次買 10 個**（精靈球買 10 顆送 1 顆紀念球），清單上的都補到目標數量，買完至少留 ¥10,000，再走回練功地（`shiny_log.txt` 的「去友好商店」）。
- 監測沒在跑或要立刻買：`python return_spot.py --shop`

### 2.6 最佳練等地＋出戰寶可夢

使用者問「去哪練等」「換練等地」「誰適合練」，或查詢時發現練等地不在排名前幾名、出戰的寶可夢不是最適合的，就執行：

```bash
python train_plan.py            # 只列排名（出戰寶可夢 × 地圖），不動任何東西
python train_plan.py --go       # 回復（有倒下時）→ 先換出戰寶可夢 → 走到第 1 名 → 站到野生寶可夢中間 → 開 Auto
python train_plan.py --lead Vileplume   # 指定出戰寶可夢，只幫牠選地圖
```

- 評分：用遊戲傷害公式估「每隻經驗值 ÷ 打倒要幾招」，再依野生寶可夢能剋出戰寶可夢、等級比牠高的比例扣分；野生平均等級比出戰寶可夢高 3 級以上的地圖不選。
- 排除：豐緣地區、狩獵地帶、只有水上野生寶可夢的地圖（Auto 不能在水上用）、走不到的地圖；第 1 名走不到就換下一名。
- 選好的地點與出戰寶可夢寫進 `train_spot.json`：之後回復、回練功地、世界王結束都回到這裡並換回這隻。
- 閃光監測每 30 分鐘自動重算一次，最佳方案的評分比目前高 25% 以上才換過去（`shiny_log.txt` 的「重算練等地」）。
- 回覆時列出前幾名（出戰寶可夢、地圖中文名、野生平均等級、屬性相剋倍率、會剋牠的比例、評分），說明選了哪個。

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
| Auto 開著但等級、紀錄都沒動 | 遊戲分頁不在前景（同一個視窗開了別的分頁）或 Chrome 視窗縮小時，Chrome 會把遊戲降到每秒 1～2 幀。閃光監測每 30 秒檢查一次，會自動還原視窗、切回遊戲分頁（紀錄「遊戲被 Chrome 降速」）；請使用者別在遊戲視窗裡開新分頁、別縮小視窗（被別的視窗蓋住沒關係） |

## 相關檔案

| 檔案 | 說明 |
|------|------|
| `D:\work_git\poke-wonder-ai\playwright_demo\auto_check.py` | 主查詢腳本 |
| `D:\work_git\poke-wonder-ai\playwright_demo\login.py` | 登入模組（`auto_login`、`_canvas_click`、`wait_for_canvas`） |
| `D:\work_git\poke-wonder-ai\playwright_demo\shiny_watch.py` | 閃光監測（背景執行；`--status`／`--stop`／`--start`，紀錄在 `shiny_log.txt`）；查詢時一併看紀錄。Auto 開著時也會抓「還沒有、也還沒登記」的種類（用普通球、最多 5 顆，抓不到的種類冷卻 10 分鐘；`--start --no-dex` 關閉）。圖鑑捕捉的安全規則：出戰寶可夢 HP 低於 60% 或隊伍有倒下時不抓、兩次之間至少讓 Auto 打 90 秒、目標比出戰寶可夢低不到 10 級不抓、目標屬性剋出戰寶可夢或出戰寶可夢打牠效果不好（×0.5 以下）不抓；等級差 10～19 → 毒粉＋普通攻擊打到一半血再丟，20 以上 → 只放毒粉再丟（毒／鋼屬性跳過毒粉）。閃光不做這些，直接丟。有寶可夢倒下時會去最近的寶可夢中心回復；被送回寶可夢中心時（全倒、世界王傳回中心）會回復並走回練功地點開 Auto（`--start --no-return` 關閉這兩項）。回來開 Auto 前會把出戰寶可夢換回練等時的那隻 |
| `D:\work_git\poke-wonder-ai\playwright_demo\return_spot.py` | 回練功地／回復：記住 Auto 開著時的位置與出戰寶可夢（`train_spot.json` 的 `lead`；隊伍沒有倒下時才更新），由 shiny_watch 自動呼叫；`python return_spot.py` 看記住的地點，`--heal` 立刻去中心回復再走回來，`--go` 從中心走回練功地，`--shop` 立刻去友好商店買精靈球（每次 10 顆） |
| `D:\work_git\poke-wonder-ai\playwright_demo\story_step.py` | 劇情推進（見 poke-story skill）；對手跟主力差不到 10 級時改呼叫 train_plan 練等 |
| `D:\work_git\poke-wonder-ai\playwright_demo\train_plan.py` | 最佳練等地＋出戰寶可夢（見 2.6）；閃光監測每 30 分鐘自動重算 |
| `D:\work_git\poke-wonder-ai\playwright_demo\wb_watch.py` | 世界王自動參加（背景執行，紀錄在 `wb_log.txt`）；按出戰寶可夢評分最高的攻擊招式（不看招式順序），結束後換回練等用的出戰寶可夢 |
| `D:\work_git\poke-wonder-ai\playwright_demo\dex_register.py` | 圖鑑登記（見 poke-dex-register skill） |
| `D:\work_git\poke-wonder-ai\playwright_demo\detect_leveling.py` | 自動練等偵測腳本（長時間監控） |
| `D:\work_git\poke-wonder-ai\playwright_demo\README.md` | 帳號資訊與使用說明 |
