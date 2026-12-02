# Poke Wonder Playwright 範例

```bash
pip install playwright
python -m playwright install chromium

# 只載入遊戲、讀 #hud（不登入、不操作）
python bot.py --no-actions

# 自動登入後執行示範動作（建議有頭模式，Turnstile 才能自動通過）
python bot.py --user 你的帳號 --pass 你的密碼 --steps 1 --screenshot shot.png

# 只測試登入流程
python login.py --user 你的帳號 --pass 你的密碼 --screenshot after_login.png
```

參數（bot.py）：`--user` / `--pass` 自動登入帳密、`--interval` 動作間隔（下限 0.5 秒）、`--steps` 迴圈次數、`--timeout` 載入逾時（預設 60 秒）、`--url`、`--headless`。

## 自動登入說明（login.py）

`auto_login(page, username, password)` 執行以下流程：
1. 等待標題/登入 UI 出現（HTML overlay 覆蓋 canvas）
2. 點擊「Masuk / Login」按鈕展開表單
3. 填入帳號與密碼
4. 提交（找提交按鈕或按 Enter）
5. 等待 Turnstile 自動通過（有頭模式下通常自動成功）
6. 偵測登入成功：localStorage 有 token 或登入表單消失

**注意**：Turnstile（Cloudflare 人機驗證）在 `--headless` 模式下可能失敗；建議去掉 `--headless` 旗標在有頭模式執行。

## 帳號資訊

帳密不寫在程式裡。`auto_check.py` 依序讀：

1. 環境變數 `POKE_USER`、`POKE_PASS`
2. 本資料夾的 `.env`（已列入 `.gitignore`，不會上傳）

第一次使用時複製 `.env.example` 成 `.env`，填入帳號密碼。遊戲語言設為中文。

## 重點（由 main.js / input.js / game.js 讀碼得出）
- 鍵盤：方向鍵/WASD 移動（按住）、Shift 跑、Space/Enter 互動、Digit1–4 招式（5–8 換寶可夢）、E 藥品/道具、B 丟球、Esc 設定。**H 是開啟「GM 助理」，不是補血。**
- 滑鼠：canvas 的 pointerdown/up → `sentuhMulai`（點擊目標/按鈕）。
- `#hud`：只在 debug（`?debug`）顯示 HTML 狀態列（地圖名 · tile (x, y) · 時段 · 天氣）與短暫 toast；平常為空字串。
- `window.__game` 只在 localhost/內網/file 才暴露，正式站不存在。
- 網路：HTTP `api/`（帳號、存檔）+ WebSocket（multipemain.js，多人同步，需登入）。
- 首次開啟會出現標題/公告畫面，需自行登入或按「Mulai」；本範例不自動登入、不聊天、低頻率操作。
