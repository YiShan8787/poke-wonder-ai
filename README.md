# poke-wonder-ai

用 Claude Code ＋ Playwright 協助玩 [pokewonder.online](https://pokewonder.online/)：查狀態、開 Auto、背景監測閃光與世界王、圖鑑登記。

腳本都連到已開啟的 Chrome（遠端除錯埠 9222），**不關瀏覽器**；遊戲已在世界中時**不重新整理**。

## Skills

在 Claude Code 中輸入 `/poke-wonder` 這類指令，或直接用中文描述需求（例如「圖鑑登記」）即可觸發。定義在 `.claude/skills/`。

### `/poke-wonder`：狀態查詢＆Auto 模式

- 查詢金錢、隊伍每隻寶可夢的名稱、等級、HP
- 截圖判斷 Auto 開關，關閉時按 V 開啟（看不清楚時不按，避免把開著的 Auto 關掉）
- 伺服器排隊時等排隊結束再確認
- 未登入時自動登入（帳密讀環境變數或 `.env`）
- 有寶可夢倒下（HP 0）時，先去寶可夢中心回復，再走回練功地點
- **最佳練等地＋出戰寶可夢**：分析關東各地圖的野生寶可夢，替隊伍每一隻估算練等效率（傷害、經驗值、屬性相剋、危險度），自動換上最適合的出戰寶可夢、走到最佳練等地開 Auto；每 30 分鐘重算，有明顯更好的才換
- 一併回報閃光監測、世界王監測的最近紀錄

### `/poke-dex-register`：圖鑑登記

- 把 PC 裡還沒登記的寶可夢交給圖鑑換獎勵（每種 ¥5,000，準傳說 ¥50,000，傳說送閃光券）
- 先列出清單給使用者確認，確認後才登記（登記後寶可夢會消失，無法復原）
- 不登記清單：
  - 閃光一律不登記（同種的普通個體可以）
  - 難抓的種類至少留一隻：神獸／準神獸／幻之、只能在狩獵區抓、野外抓不到、稀有或出現機率低於 5%（查官方 wiki）
  - 可在 `dex_keep.json` 自訂保留的種類、個體、等級
- 同種有好幾隻時登記等級最低的
- 戰鬥中伺服器會拒絕：先關 Auto、等戰鬥結束再登記，結束後把 Auto 開回
- 自動領每滿 50 種的階段獎勵

## 背景監測（由 skill 啟動，也可單獨執行）

| 腳本 | 功能 |
|------|------|
| `shiny_watch.py` | **閃光監測**：附近出現閃光就關 Auto、選最好的球丟到抓到為止，結束後一定把 Auto 開回 |
| | **圖鑑捕捉**：Auto 中自動抓還沒有、也還沒登記的種類（含留著進化用的），只用精靈球並保留 5 顆給閃光；別的玩家在打或走不到就放棄，冷卻 10 分鐘。HP 不夠、隊伍有倒下、目標等級太接近時不抓，兩次之間至少讓 Auto 打 90 秒；丟球前先放毒粉，等級差 10～19 時再用普通攻擊打到一半血 |
| | **自動回復**：有寶可夢倒下時走到最近的寶可夢中心回復，再走回練功地點開 Auto；練等用的出戰寶可夢倒下就立刻撤退，不讓弱的隊友上場 |
| | **自動買球、買藥**：精靈球剩 5 顆以下或解麻藥少於 3 瓶時，走到最近的友好商店每次買 10 個（精靈球送 1 顆紀念球），補充的數量依目前金錢決定（精靈球用 10%、解麻藥用 3% 的錢，錢多就多買、少跑幾趟），再走回練功地 |
| | **限制用藥**：Auto 只准用傷藥、好傷藥和便宜的狀態藥；出戰寶可夢 HP 低於 25% 就撤回寶可夢中心免費回復 |
| | **回練功地**：全倒或世界王結束被送回寶可夢中心時，回復後走回練功地點開 Auto |
| `wb_watch.py` | **世界王**：公告出現時自動傳送參加、用出戰寶可夢評分最高的攻擊招式、倒下就換下一隻；結束後傳回原地、換回練等用的出戰寶可夢、開回 Auto，並記錄名次與獎牌 |
| `train_plan.py` | **最佳練等地＋出戰寶可夢**：排名（出戰寶可夢 × 地圖）、`--go` 換出戰並走過去開 Auto |
| `return_spot.py` | 回練功地／回復的實作（記住 Auto 位置、跨地圖尋路）；`--heal` 立刻去中心回復再回來、`--go` 從中心走回練功地 |

常用指令（在 `playwright_demo` 目錄）：

```bash
python auto_check.py --screenshot result.png   # 查狀態、開 Auto
python shiny_watch.py --start | --status | --stop
python wb_watch.py --start | --status | --stop
python dex_register.py                         # 列出可登記的（不動任何東西）
python dex_register.py --yes [--only 29,54]    # 登記
python return_spot.py --heal                   # 去寶可夢中心回復再走回來
python return_spot.py --shop                   # 去友好商店買精靈球（每次 10 顆）
python train_plan.py [--go]                    # 最佳練等地＋出戰寶可夢（--go 直接過去練）
```

`shiny_watch.py --start` 可加 `--no-dex`（不抓圖鑑）、`--no-return`（不自動回復／回練功地）。

## 安裝與帳號

```bash
pip install playwright
python -m playwright install chromium
```

帳密不寫在程式裡：讀環境變數 `POKE_USER` / `POKE_PASS`，沒有的話讀 `playwright_demo/.env`（已列入 `.gitignore`，範本見 `.env.example`）。

其他技術細節（登入流程、遊戲按鍵、讀碼筆記）見 [`playwright_demo/README.md`](playwright_demo/README.md)。
