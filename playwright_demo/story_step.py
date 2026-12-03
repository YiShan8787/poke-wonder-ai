"""照遊戲的任務指示（畫面右上角的旗子）推進劇情：走到目標、跟 NPC 說話、打訓練家／道館。
遇到的訓練家寶可夢等級跟主力寶可夢太接近（差不到 10 級）時，不硬打，改去練等（train_plan）。

用法：
    python story_step.py            # 只看目前的任務、對手等級、要不要先練等（不動任何東西）
    python story_step.py --go       # 推進劇情（最多 --steps 步），需要練等時自動去練等並停下
    python story_step.py --go --steps 20

遊戲內部（data/tujuan.js）：
- g.cerita.tujuan：目前任務 {teks, peta（目標地圖，沒有＝目前地圖）, x, y（目標格）, npc（要找的 NPC 的 idCerita）}
- teksTujuan(g, tujuan)：任務文字（道館任務會附「Lv N+」）；gymTujuan(tujuan, 徽章)：任務指向的道館／聯盟
- 訓練家 NPC：npc.petarung，隊伍 npc.tim（含 level），g.sudahKalah(npc) 打過了沒；對戰中 g.tanding
- g.interaksi()：等同按空白鍵（推進對話、跟面前的 NPC 說話）
- 對戰時不能用 Auto（訓練家戰），用技能鍵 1–4 出招、5–8 換寶可夢（和 wb_watch 一樣）

結束狀態（印在最後一行 JSON 的 hasil）：
- train：對手太強，已去練等（主力寶可夢比對手最高等級高不到 10 級）
- blocked：走不到（例如要坐船、要特殊道具）
- stuck：同一個任務做了幾次都沒有進展
- kalah：對戰輸了
- selesai：步數用完（還可以再跑）
"""
import argparse
import json
import os
import sys
import time

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import return_spot as rs

LV_GAP = 10              # 主力寶可夢要比對手最高等級高這麼多級才去打
BLOCK_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "story_block.json")


def load_blocks() -> dict:
    """擋路的訓練家（輸過、還沒打贏的）：{npcId: {nama, peta, lawan:[{dex, lv}]}}"""
    try:
        with open(BLOCK_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_blocks(b: dict) -> None:
    with open(BLOCK_FILE, "w", encoding="utf-8") as f:
        json.dump(b, f, ensure_ascii=False, indent=1)
STEP_TRIES = 3           # 同一個任務最多試幾次
BATTLE_TIMEOUT = 600     # 一場對戰最多幾秒
SKILL_INTERVAL = 1.2
HEAL_AT = 0.35           # 出戰寶可夢 HP 低於這個比例就用回復招式（月光等）

# 目前任務＋對手等級
JS_OBJ = """async () => {
    const g = globalThis.__pwGame, T = await import('/src/data/tujuan.js');
    const tj = g.cerita?.tujuan;
    if (!tj) return null;
    let gym = null;
    try {
        const a = T.gymTujuan(tj, g.cerita?.keadaanLencana);
        if (a) {
            const tims = a.anggota ? a.anggota.flatMap(m => m.tim || []) : (a.tim || []);
            gym = {id: a.id, nama: a.nama, ace: a.ace, lvMaks: Math.max(0, ...tims.map(x => x[1] || 0)),
                   lawan: tims.map(x => ({dex: x[0], lv: x[1]}))};
        }
    } catch (e) {}
    let titik = null;
    try { titik = T.titikTujuan(g); } catch (e) {}
    const n = tj.npc ? (g.npc || []).find(x => x.idCerita === tj.npc) : null;
    const lvTim = t => Math.max(0, ...(t || []).map(m => m.level || (Array.isArray(m) ? m[1] : 0) || 0));
    // 目前地圖上還沒打過的訓練家（走路時可能被搭話開打）
    const pelatih = (g.npc || []).filter(x => x.petarung && x.tim?.length && !g.sudahKalah?.(x))
        .map(x => ({id: x.idCerita || null, nama: x.nama, x: x.x, y: x.y, lvMaks: lvTim(x.tim),
                    lawan: x.tim.map(m => ({dex: m.dex, lv: m.level}))}));
    let teks = tj.teks;
    try { teks = T.teksTujuan(g, tj); } catch (e) {}
    return {teks, peta: tj.peta || g.peta.nama, x: tj.x ?? null, y: tj.y ?? null, npc: tj.npc || null,
            npcAda: n ? {nama: n.nama, x: n.x, y: n.y, petarung: !!n.petarung, lvMaks: lvTim(n.tim),
                         kalah: !!g.sudahKalah?.(n), lawan: (n.tim || []).map(m => ({dex: m.dex, lv: m.level}))} : null,
            gym, titik, here: g.peta.nama, judul: g.judulPeta?.(tj.peta || g.peta.nama),
            pelatih, lvUtama: Math.max(0, ...g.tim.map(m => m.level)),
            utama: (g.tim.reduce((a, m) => (!a || m.level > a.level ? m : a), null) || {}).nama};
}"""

# 對話：一般對話往下；選擇題選「是／YA」那個（沒有就選預設）
JS_TALK = """() => {
    const g = globalThis.__pwGame, d = g.dialog;
    if (!d?.terbuka) return false;
    try {
        if (d.memilih) {
            const l = d.pilihan.daftar || [];
            let i = l.findIndex(s => /^(YA|是|好|Yes|OK|確定|要)/i.test(String(s?.teks ?? s?.nama ?? s).trim()));
            if (i < 0) i = d.pilihan.kursor ?? 0;
            d.pilih(i);
        } else g.interaksi();
    } catch (e) { return false; }
    return true;
}"""

JS_INTERACT = "() => { const g = globalThis.__pwGame; g.interaksi(); return !!(g.dialog?.terbuka || g.tanding || g.layarAktif); }"

JS_NPC_POS = """(id) => { const n = (globalThis.__pwGame.npc || []).find(x => x.idCerita === id);
    return n ? [n.x, n.y] : null; }"""

JS_BATTLE = """() => {
    const g = globalThis.__pwGame, T = g.tanding, m = g.tim[g.aktif];
    if (!T) return null;
    return {fase: T.fase || null, npc: T.npc?.nama, aktif: g.aktif, urut: g.urutTim(),
            npcLvMaks: Math.max(0, ...(T.npc?.tim || []).map(x => x.level || 0)),
            lvUtama: Math.max(0, ...g.tim.map(x => x.level)),
            hp: m?.hp ?? 0, maks: m?.stat?.hp || 1,
            tim: g.tim.map((x, i) => ({i, nama: x.nama, lv: x.level, hp: x.hp})),
            lawan: T.mon ? {nama: T.mon.nama, dex: T.mon.dex, lv: T.mon.level, hp: T.mon.hp, tipe: T.mon.tipe} : null,
            npcTim: (T.npc?.tim || []).map(x => ({dex: x.dex, lv: x.level})),
            npcId: T.npc?.idCerita || T.npc?.id || T.npc?.nama, peta: g.peta?.nama,
            sisa: (T.sisa || []).filter(Boolean).length, dialog: !!g.dialog?.terbuka};
}"""

# 出戰寶可夢評分最高的攻擊招式、回復招式在第幾格（和 wb_watch 一樣的評分）
JS_SLOTS = """() => {
    const g = globalThis.__pwGame, m = g.tim[g.aktif];
    if (!m) return null;
    let best = null, heal = null;
    m.jurus.forEach((id, i) => {
        const j = g.data.dataJurus(id);
        if (!j) return;
        if ((j.efek || []).some(e => e.jenis === 'pulih')) { heal = i + 1; return; }
        if (!j.power || j.kat === 'status') return;
        const v = j.power * (j.pengali ?? 1) * (m.tipe.includes(j.tipe) ? 1.5 : 1) * Math.min(1, (j.akurasi || 100) / 100);
        if (!best || v > best.v) best = {slot: i + 1, v, nama: j.nama};
    });
    return {best, heal};
}"""

# 隊伍每一隻對上對手隊伍的屬性評分：(最好的攻擊招式 威力×係數×本系×相剋) ÷ (對手屬性打牠的最大倍率)，對每隻對手平均。
# 例：霸王花對大嘴蝠：草招式 ×0.25、被飛行 ×2 → 很低；白海獅對大嘴蝠：冰 ×2、普通 → 很高
JS_MATCH = """(foes) => {
    const g = globalThis.__pwGame, D = g.data;
    const ft = foes.map(f => ({...f, tipe: f.tipe || D.spesies(f.dex)?.tipe || []}));
    const maxLv = Math.max(0, ...ft.map(f => f.lv || 0));
    return g.tim.map((m, i) => {
        const mv = m.jurus.map(id => D.dataJurus(id)).filter(j => j && j.power && j.kat !== 'status');
        let s = 0;
        for (const f of ft) {
            const atk = Math.max(0, ...mv.map(j => j.power * (j.pengali ?? 1) * (m.tipe.includes(j.tipe) ? 1.5 : 1) * D.efektif(j.tipe, f.tipe)));
            const def = Math.max(0.25, ...f.tipe.map(t => D.efektif(t, m.tipe)));
            s += atk / def;
        }
        return {i, nama: m.nama, lv: m.level, hp: m.hp, skor: Math.round(ft.length ? s / ft.length : 0), gap: m.level - maxLv};
    }).sort((a, b) => b.skor - a.skor);
}"""

KEY_TO = {(1, 0): "ArrowRight", (-1, 0): "ArrowLeft", (0, 1): "ArrowDown", (0, -1): "ArrowUp"}


def plan_fight(page, foes: list) -> dict:
    """依屬性挑出戰寶可夢。回傳 {pick: 出戰的, train: 要練的（沒人夠格時）, rows: 全隊評分}。
    夠格＝比對手最高等級高 LV_GAP 級以上、沒倒下、屬性評分至少是全隊最好的一半；夠格的裡面挑評分最高的。
    沒人夠格就練「屬性評分×等級」最高的那隻（打得動、又不用從太低練起）。"""
    rows = page.evaluate(JS_MATCH, foes) if foes else []
    if not rows:
        return {"pick": None, "train": None, "rows": []}
    best = rows[0]["skor"] or 1
    ok = [r for r in rows if r["gap"] >= LV_GAP and r["hp"] > 0 and r["skor"] >= best * 0.5]
    if ok:
        return {"pick": ok[0], "train": None, "rows": rows}
    return {"pick": None, "train": max(rows, key=lambda r: r["skor"] * r["lv"]), "rows": rows}


def switch_active(page, ti: int) -> bool:
    """把出戰換成隊伍第 ti 隻（技能鍵 5–8）。"""
    st = page.evaluate("() => { const g = globalThis.__pwGame; return {aktif: g.aktif, urut: g.urutTim()}; }")
    if st["aktif"] == ti:
        return True
    if ti not in st["urut"]:
        return False
    page.keyboard.press(f"Digit{5 + st['urut'].index(ti)}")
    time.sleep(0.8)
    return page.evaluate("() => globalThis.__pwGame.aktif") == ti


def talk_through(page, max_steps: int = 40) -> int:
    import shiny_watch as sw
    n = 0
    while n < max_steps:
        # 升級想學新招（已有 4 招）：交給 shiny_watch 的處理（新招比最弱的強就學，否則放棄）
        if page.evaluate("() => !!globalThis.__pwGame.lupaJurus"):
            if not page.evaluate(sw.JS_DISMISS):
                break
        elif not page.evaluate(JS_TALK):
            break
        n += 1
        time.sleep(0.6)
    return n


def fight(page, log) -> str:
    """訓練家／道館對戰：按評分最高的攻擊招式，HP 低用回復招式，倒下換等級最高的。回傳 'menang'／'kalah'。"""
    st = page.evaluate(JS_BATTLE)
    if not st:
        return "menang"
    log(f"  對戰：{st['npc']}（剩 {st['sisa']} 隻）")
    page.evaluate("() => { globalThis.__pwFoe = globalThis.__pwGame.tanding?.npc || null; }")
    t0 = time.time()
    last = 0.0
    while time.time() - t0 < BATTLE_TIMEOUT:
        st = page.evaluate(JS_BATTLE)
        if not st:
            break
        if st["dialog"]:
            page.evaluate(JS_TALK)
            time.sleep(0.5)
            continue
        if st["hp"] <= 0:
            # 換對目前這隻對手屬性最有利的（評分×等級），不是單純等級最高的
            foe = [st["lawan"]] if st.get("lawan") else st.get("npcTim") or []
            rows = page.evaluate(JS_MATCH, foe) if foe else []
            alive = [r for r in rows if r["hp"] > 0 and r["i"] != st["aktif"]] or \
                [{"i": m["i"], "nama": m["nama"], "lv": m["lv"], "skor": 1} for m in st["tim"] if m["hp"] > 0 and m["i"] != st["aktif"]]
            if not alive:
                time.sleep(1)
                continue
            nxt = max(alive, key=lambda r: r["skor"] * r["lv"])
            if switch_active(page, nxt["i"]):
                log(f"  換 {nxt['nama']} Lv{nxt['lv']}")
            time.sleep(0.5)
            continue
        if time.time() - last >= SKILL_INTERVAL:
            sl = page.evaluate(JS_SLOTS) or {}
            key = sl.get("heal") if sl.get("heal") and st["hp"] < st["maks"] * HEAL_AT else (sl.get("best") or {}).get("slot")
            if key:
                page.keyboard.press(f"Digit{key}")
            last = time.time()
        time.sleep(0.3)
    talk_through(page)
    # 輸了會被送回寶可夢中心、隊伍回滿，所以不能看 HP；看這個訓練家有沒有被打敗
    won = page.evaluate("() => { const g = globalThis.__pwGame, n = globalThis.__pwFoe; return !!(n && g.sudahKalah?.(n)); }")
    return "menang" if won else "kalah"


def approach_npc(page, log, npc_id: str | None, dismiss, pos0: tuple | None = None) -> bool:
    """走到 NPC 旁邊、面向牠、跟牠說話。沒有 idCerita 的 NPC 用座標 pos0 找。"""
    pos = page.evaluate(JS_NPC_POS, npc_id) if npc_id else (list(pos0) if pos0 else None)
    if not pos:
        return False
    nx, ny = pos
    sides = [(nx, ny + 1), (nx - 1, ny), (nx + 1, ny), (nx, ny - 1), (nx, ny + 2)]  # 櫃台後的 NPC 隔一格也能說話
    r = rs._walk_map(page, sides, None, dismiss)
    if r != "arrived":
        # 記下原因：NPC 位置、四周每一格是牆／水／有人，以及從目前位置找不找得到路
        diag = page.evaluate("""([sides, nx, ny]) => { const g = globalThis.__pwGame, P = g.peta, p = g.pemain;
            return {pos: [p.x, p.y], npc: [nx, ny], sisi: sides.map(([x, y]) => [x, y,
                P.dinding?.(x, y) ? '牆' : P.air?.(x, y) ? '水' : g.npc.some(n => n.x === x && n.y === y) ? '人' : '空',
                !!g.jalurKe(p, x, y)])}; }""", [sides, nx, ny])
        log(f"  走不到 {npc_id or (nx, ny)} 旁邊（{r}）：{diag}")
        return False
    s = rs._state(page)
    pos = (page.evaluate(JS_NPC_POS, npc_id) if npc_id else None) or pos
    dx, dy = pos[0] - s["x"], pos[1] - s["y"]
    d = (int(dx / abs(dx)) if dx else 0, 0) if abs(dx) >= abs(dy) else (0, int(dy / abs(dy)) if dy else 0)
    if d in KEY_TO:
        page.keyboard.down(KEY_TO[d])
        time.sleep(0.08)
        page.keyboard.up(KEY_TO[d])
        time.sleep(0.3)
    page.evaluate(JS_INTERACT)
    time.sleep(0.8)
    return True


def challenge_blocker(page, log) -> str:
    """目前地圖上還沒打過的訓練家（最近的）：打得贏（有夠格的寶可夢）就派牠、走過去說話開打。
    回傳 'fight'（開打了）、'weak'（打不贏；plan 存在 LAST_WEAK）、'none'（沒有訓練家／走不到）。"""
    import return_spot as _rs
    import shiny_watch as sw
    obj = page.evaluate(JS_OBJ) or {}
    s = _rs._state(page)
    cands = sorted(obj.get("pelatih") or [], key=lambda t: abs(t["x"] - s["x"]) + abs(t["y"] - s["y"]))
    for t in cands:
        plan = plan_fight(page, t["lawan"])
        if not plan["pick"]:
            log(f"  {t['nama']}（最高 Lv{t['lvMaks']}）還打不贏")
            LAST_WEAK.update(plan=plan, lv=t["lvMaks"], nama=t["nama"])
            return "weak"
        switch_active(page, plan["pick"]["i"])
        log(f"  挑戰 {t['nama']}（最高 Lv{t['lvMaks']}），派 {plan['pick']['nama']} Lv{plan['pick']['lv']}")
        if approach_npc(page, log, t.get("id"), sw.dismiss_dialogs, (t["x"], t["y"])):
            time.sleep(1.0)
            talk_through(page)  # 開打前的對話；對戰由下一輪的 on_battle 處理
            return "fight"
    return "none"


LAST_WEAK: dict = {}


def _train_weak(page, log, set_auto, dismiss, screenshot) -> str:
    """challenge_blocker 判定打不贏：練屬性評分×等級最高的那隻。"""
    t = (LAST_WEAK.get("plan") or {}).get("train")
    if t:
        log(f"  先練 {t['nama']} Lv{t['lv']}（要練到 Lv{LAST_WEAK['lv'] + LV_GAP}）")
        go_train(page, log, set_auto, dismiss, screenshot, t["nama"])
    return "train"


def obj_foes(obj: dict) -> tuple[list, str]:
    """任務的對手隊伍：道館／聯盟、或任務 NPC 是還沒打過的訓練家。"""
    if obj.get("gym"):
        return obj["gym"].get("lawan") or [], obj["gym"]["nama"]
    n = obj.get("npcAda")
    if n and n["petarung"] and not n["kalah"]:
        return n.get("lawan") or [], n["nama"]
    return [], ""


def need_training(obj: dict) -> tuple[int, str] | None:
    """對手最高等級（道館／聯盟、或任務 NPC 是訓練家），主力寶可夢比牠高不到 LV_GAP 級就回傳 (對手等級, 說明)。"""
    cands = []
    if obj.get("gym"):
        cands.append((obj["gym"]["lvMaks"], f"{obj['gym']['nama']}"))
    n = obj.get("npcAda")
    if n and n["petarung"] and not n["kalah"] and n["lvMaks"]:
        cands.append((n["lvMaks"], n["nama"]))
    for lv, who in sorted(cands, reverse=True):
        if obj["lvUtama"] - lv < LV_GAP:
            return lv, who
    return None


def go_train(page, log, set_auto, dismiss, screenshot, utama: str) -> None:
    import train_plan
    rows = train_plan.rank(page, utama)
    if rows:
        train_plan.go(page, log, set_auto, dismiss, screenshot, rows[0])


def run(page, log, set_auto, dismiss, screenshot, steps: int) -> str:
    set_auto(page, False)
    flag = {"latih": False, "kalah": False}

    def on_battle(pg) -> bool:
        """走路途中被訓練家搭話：換上屬性最有利的寶可夢打完；沒有夠格的（差不到 LV_GAP 級）就之後去練等。"""
        st = pg.evaluate(JS_BATTLE)
        if not st:
            return False
        plan = plan_fight(pg, st["npcTim"])
        if plan["pick"]:
            if plan["pick"]["i"] != st["aktif"] and switch_active(pg, plan["pick"]["i"]):
                log(f"  出戰換成 {plan['pick']['nama']} Lv{plan['pick']['lv']}（屬性最有利）")
        elif plan["train"]:
            t = plan["train"]
            log(f"  ⚠ {st['npc']} 最高 Lv{st['npcLvMaks']}，沒有夠格的寶可夢（已經開打，先打完），之後練 {t['nama']}")
            flag["latih"] = t["nama"]
            if t["hp"] > 0:
                switch_active(pg, t["i"])
        r = fight(pg, log)
        log(f"  對戰結果：{'贏了' if r == 'menang' else '輸了'}")
        flag["kalah"] = flag["kalah"] or r == "kalah"
        # 記住擋路的訓練家：輸了就記下他的隊伍（下次出發前先檢查），贏了就刪掉
        blocks = load_blocks()
        if r == "kalah" and st.get("npcId"):
            blocks[st["npcId"]] = {"nama": st["npc"], "peta": st.get("peta"), "lawan": st["npcTim"]}
        else:
            blocks.pop(st.get("npcId"), None)
        save_blocks(blocks)
        return True

    rs.BATTLE_HOOK = on_battle
    try:
        return _run(page, log, set_auto, dismiss, screenshot, steps, flag, on_battle)
    finally:
        rs.BATTLE_HOOK = None


def _run(page, log, set_auto, dismiss, screenshot, steps, flag, on_battle) -> str:
    last_key, tries = None, 0
    for _ in range(steps):
        talk_through(page)
        on_battle(page)
        if flag["kalah"]:
            return "kalah"
        if flag["latih"]:
            log(f"  遇到的訓練家沒有夠格的寶可夢能打 → 先去練 {flag['latih']}")
            go_train(page, log, set_auto, dismiss, screenshot, flag["latih"])
            return "train"
        obj = page.evaluate(JS_OBJ)
        if not obj:
            log("劇情：目前沒有任務指示")
            return "selesai"
        key = (obj["teks"], obj["peta"], obj["x"], obj["y"], obj["npc"])
        tries = tries + 1 if key == last_key else 1
        last_key = key
        if tries > STEP_TRIES:
            log(f"  同一個任務試了 {STEP_TRIES} 次都沒有進展，停下：{obj['teks']}")
            return "stuck"
        log(f"劇情：{obj['teks']}（目標 {obj['judul']}{'、NPC ' + obj['npc'] if obj['npc'] else ''}）")
        foes, who = obj_foes(obj)
        # 之前輸過的擋路訓練家（例如紫苑鎮往狩獵地帶出口前的地痞）：沒有能打贏的就先練等
        for bid, blk in load_blocks().items():
            bplan = plan_fight(page, blk["lawan"])
            if bplan["train"]:
                t = bplan["train"]
                blv = max(f["lv"] for f in blk["lawan"])
                log(f"  擋路的 {blk['nama']}（{blk.get('peta')}，最高 Lv{blv}）還打不贏 → 先練 {t['nama']} Lv{t['lv']}"
                    f"（要練到 Lv{blv + LV_GAP}）")
                go_train(page, log, set_auto, dismiss, screenshot, t["nama"])
                return "train"
        if foes:
            plan = plan_fight(page, foes)
            lv = max(f["lv"] for f in foes)
            if plan["train"]:
                t = plan["train"]
                log(f"  {who} 最高 Lv{lv}，沒有屬性合適又高 {LV_GAP} 級以上的寶可夢 → 先練 {t['nama']} Lv{t['lv']}"
                    f"（要練到 Lv{lv + LV_GAP}）")
                go_train(page, log, set_auto, dismiss, screenshot, t["nama"])
                return "train"
            if plan["pick"] and switch_active(page, plan["pick"]["i"]):
                log(f"  對 {who}（最高 Lv{lv}）派 {plan['pick']['nama']} Lv{plan['pick']['lv']}（屬性評分 {plan['pick']['skor']}）")
        if obj["here"] != obj["peta"]:
            if not rs.travel(page, log, dismiss, obj["peta"]):
                # 路上可能站著擋路的訓練家（關卡守衛：要主動跟他說話才會開打，他站的格子擋住出口）
                c = challenge_blocker(page, log)
                if c == "fight":
                    continue
                if c == "weak":
                    return _train_weak(page, log, set_auto, dismiss, screenshot)
                log("  走不到任務地圖（可能要坐船或需要特殊道具）")
                return "blocked"
            continue
        if obj["npc"]:
            if not approach_npc(page, log, obj["npc"], dismiss):
                return "blocked"
        elif obj["x"] is not None:
            r = rs._walk_map(page, [(obj["x"], obj["y"])], None, dismiss)
            if r != "arrived":
                r = rs._walk_map(page, rs._near(obj["x"], obj["y"], 1), None, dismiss)
            if r != "arrived":
                log(f"  走不到任務地點 ({obj['x']},{obj['y']})：{r}")
                return "blocked"
        else:
            # 任務只寫地圖（例：「追著地痞幫到狩獵地帶」）：劇情要打的訓練家是動態出現在這張地圖上的 → 依序挑戰
            c = challenge_blocker(page, log)
            if c == "fight":
                tries = 0  # 打訓練家算有進展
                continue
            if c == "weak":
                return _train_weak(page, log, set_auto, dismiss, screenshot)
            log("  任務沒有地點或 NPC，這張地圖上也沒有還沒打過的訓練家，不知道要做什麼")
            return "stuck"
        time.sleep(1.0)
    return "selesai"


def main() -> None:
    ap = argparse.ArgumentParser(description="照遊戲任務指示推進劇情")
    ap.add_argument("--go", action="store_true", help="推進劇情")
    ap.add_argument("--steps", type=int, default=15)
    args = ap.parse_args()
    from playwright.sync_api import sync_playwright
    import shiny_watch as sw
    p = sync_playwright().start()
    try:
        b = p.chromium.connect_over_cdp(sw.CDP_URL)
        ctx = b.contexts[0]
        page = next(pg for pg in ctx.pages if "pokewonder" in pg.url)
        if not sw.grab_game(ctx, page):
            print(json.dumps({"hasil": "error", "pesan": "拿不到遊戲物件"}, ensure_ascii=False))
            return
        if page.evaluate("() => !!globalThis.__pwGame.layarJudul?.terbuka || !globalThis.__pwGame.tim?.length"):
            print(json.dumps({"hasil": "error", "pesan": "遊戲沒有登入（在標題畫面）"}, ensure_ascii=False))
            return
        obj = page.evaluate(JS_OBJ)
        foes, who = obj_foes(obj) if obj else ([], "")
        plan = plan_fight(page, foes) if foes else None
        blocks = {bid: {**b, "rencana": plan_fight(page, b["lawan"])} for bid, b in load_blocks().items()}
        for b in blocks.values():
            b["rencana"].pop("rows", None)
        if plan:
            plan.pop("rows", None)
        print(json.dumps({"tujuan": obj, "lawanTugas": who or None, "rencana": plan, "penghalang": blocks},
                         ensure_ascii=False, indent=1))
        if args.go:
            with sw.script_lock():  # 監測暫停回中心／買東西／開 Auto，避免兩個程式搶著操作
                r = _go(page, sw, args.steps)
            print(json.dumps({"hasil": r}, ensure_ascii=False))
    finally:
        p.stop()  # 只斷線，不關瀏覽器


def _go(page, sw, steps: int) -> str:
    r = run(page, sw.log, sw.set_auto, sw.dismiss_dialogs, sw.screenshot, steps)
    if r in ("blocked", "stuck"):
        # 主線進行不下去：不要停在原地，用 poke-wonder 的練等（最佳練等地＋出戰寶可夢）先練等
        sw.log(f"  劇情進行不下去（{r}），改去練等")
        o = page.evaluate(JS_OBJ) or {}
        go_train(page, sw.log, sw.set_auto, sw.dismiss_dialogs, sw.screenshot, o.get("utama", ""))
    elif r != "train":
        sw.set_auto(page, True)  # 停下來就開 Auto，監測會照常運作
    return r


if __name__ == "__main__":
    main()
