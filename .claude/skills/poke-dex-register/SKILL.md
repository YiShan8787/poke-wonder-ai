---
name: poke-dex-register
description: pokewonder.online 圖鑑登記：把 PC 裡還沒登記的寶可夢交給圖鑑換獎勵（每種 ¥5,000），並領每滿 50 種的階段獎勵。使用者說「圖鑑登記」「手動登記」「登記圖鑑」「領圖鑑獎勵」時使用。
---

# 圖鑑登記

遊戲的全圖鑑要手動登記：把一隻寶可夢放在 PC，在圖鑑按「DAFTAR」，**那隻寶可夢會被交出去、永久消失**，換到獎勵。
這個 skill 用遊戲自己的登記函式做同一件事，一次處理 PC 裡所有可登記的種類。

## 獎勵
- 每登記一種：¥5,000（準傳說 ¥50,000；傳說給 1 張閃光券）
- 每滿 50 種：階段獎勵（50 種：超級球 ×10、神奇糖果 ×3；100 種：神奇糖果 ×5、活力塊 ×3、心之鱗片 ×1…）

## 不登記清單（使用者定的）
- **閃光一律不登記**（不看設定），但同種的非閃光可以登記（例：閃光皮丘留著，普通皮丘拿去登記）
- 難抓的種類「至少留一隻」：只有登記後就沒有這種時才擋；同種還有別隻（含閃光、隊伍中的）就登記等級最低的非閃光那隻。
  規則預設開（`jarang`，可在 `playwright_demo\dex_keep.json` 關掉），出現地點與機率讀官方 wiki（https://pokewonder.online/wiki/zh/pokemon/）：
  - 神獸／準神獸／幻之（`keep_legend`）
  - 只能在狩獵區（狩獵地帶、狩獵島）抓（`keep_safari`）
  - 野外抓不到（`keep_tidak_liar`）
  - 野外全部是稀有，或最好抓的地方出現機率低於 5%（`keep_jarang`，門檻 `ambang` 可調）
  - 查不到 wiki 的（`keep_wiki`，保守起見）
- `dex_keep.json` 還可以加：`dex`（整種保留）、`pribadi`（指定某一隻）、`keepLast`（只剩一隻不登記）、`minLevel`（幾等以上不登記）

## 規則（遊戲限制）
- 只能登記 **PC** 裡的；隊伍中、最愛、閃光、GM 給的不行
- 剛抓到的要等幾分鐘才能登記（伺服器還沒有紀錄，錯誤 `tenggang`）
- 同種有好幾隻時，腳本登記**等級最低**的那隻，留下較強的

## 步驟

### 1. 先列出（不動任何東西）

```bash
cd D:\work_git\poke-wonder-ai\playwright_demo
python dex_register.py 2>&1
```

輸出 JSON：
- `candidates`：可登記的，每種一隻（`dex`、`nama`、`lv`、`jumlah` = 同種一共有幾隻、`hadiah.uang`）
- `blocked`：不能或不登記的（`alasan`：shiny 閃光／keep_* 不登記清單／favorit 最愛／samaran GM 給的／tenggang 剛抓到…）
- 每筆的 `sumber`：wiki 查到的最好抓地點（`peta` 地圖、`waktu` 時段、`tempat` 陸地／水上、`pct` 機率）、`safari` 狩獵區說明；`zh` 是中文名
- `team_only`：只在隊伍中、還沒登記的種類（要先放進 PC 才能登記）
- `terdaftar`：目前已登記幾種；`tier.siap`：可以領的階段獎勵

### 2. 給使用者看清單，**確認後才登記**（登記無法復原）

用繁體中文列表：圖鑑編號、中文名、等級、同種隻數、獎勵。
- `jumlah` 為 1 的（登記後就沒有這種了）要**特別標出來**，例如初始寶可夢、練很高的。
- 使用者可以只選部分：用 `--only 編號,編號`。

### 3. 登記

```bash
python dex_register.py --yes                 # 全部
python dex_register.py --yes --only 29,54,127   # 只登記指定的
```

`registered` 是成功的（`hadiah` 為獎勵）；`failed` 看 `alasan`／`pesan`（`tenggang` 就請使用者幾分鐘後再跑）。
登記後會自動領可以領的階段獎勵（`tier.klaim`）。

### 4. 回報

成功幾種、拿到多少錢、目前已登記幾種、離下一個階段（每 50 種）還差幾種。

### 戰鬥中不能登記
伺服器在戰鬥中會拒絕（`alasan: battle`）。腳本會先關 Auto、叫回寶可夢、等戰鬥結束再登記，結束後一定把 Auto 開回來（`auto_restored`）。

## 搭配
閃光監測 `shiny_watch.py` 會在 Auto 中自動抓圖鑑需要的寶可夢（見 poke-wonder skill），抓到的會進 PC，之後用這個 skill 登記：
- 要擁有的數量（不含閃光）＝（自己還沒登記就 1 隻，已登記 0 隻）＋ 每個還沒完成的進化階段多 1 隻（留著進化後登記）
  - 例：尼多力諾已登記、尼多王還沒 → 抓 1 隻尼多力諾留著進化；整條進化線都登記或擁有了才不抓
- 只用精靈球，至少留 5 顆；超級球／高級球／紀念球留給閃光。精靈球不夠時暫停圖鑑捕捉

## 注意
- 瀏覽器不關閉、不重新整理（腳本只連到已開的 Chrome，結束時斷線）。
- 回覆一律繁體中文。
