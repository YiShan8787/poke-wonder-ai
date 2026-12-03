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
import sys
import time

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import return_spot as rs

LV_GAP = 10              # 主力寶可夢要比對手最高等級高這麼多級才去打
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
            gym = {id: a.id, nama: a.nama, ace: a.ace, lvMaks: Math.max(0, ...tims.map(x => x[1] || 0))};
        }
    } catch (e) {}
    let titik = null;
    try { titik = T.titikTujuan(g); } catch (e) {}
    const n = tj.npc ? (g.npc || []).find(x => x.idCerita === tj.npc) : null;
    const lvTim = t => Math.max(0, ...(t || []).map(m => m.level || (Array.isArray(m) ? m[1] : 0) || 0));
    // 目前地圖上還沒打過的訓練家（走路時可能被搭話開打）
    const pelatih = (g.npc || []).filter(x => x.petarung && x.tim?.length && !g.sudahKalah?.(x))
        .map(x => ({nama: x.nama, x: x.x, y: x.y, lvMaks: lvTim(x.tim)}));
    let teks = tj.teks;
    try { teks = T.teksTujuan(g, tj); } catch (e) {}
    return {teks, peta: tj.peta || g.peta.nama, x: tj.x ?? null, y: tj.y ?? null, npc: tj.npc || null,
            npcAda: n ? {nama: n.nama, x: n.x, y: n.y, petarung: !!n.petarung, lvMaks: lvTim(n.tim),
                         kalah: !!g.sudahKalah?.(n)} : null,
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
            lawan: T.mon ? {nama: T.mon.nama, lv: T.mon.level, hp: T.mon.hp} : null,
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

KEY_TO = {(1, 0): "ArrowRight", (-1, 0): "ArrowLeft", (0, 1): "ArrowDown", (0, -1): "ArrowUp"}


def talk_through(page, max_steps: int = 40) -> int:
    n = 0
    while n < max_steps and page.evaluate(JS_TALK):
        n += 1
        time.sleep(0.6)
    return n


def fight(page, log) -> str:
    """訓練家／道館對戰：按評分最高的攻擊招式，HP 低用回復招式，倒下換等級最高的。回傳 'menang'／'kalah'。"""
    st = page.evaluate(JS_BATTLE)
    if not st:
        return "menang"
    log(f"  對戰：{st['npc']}（剩 {st['sisa']} 隻）")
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
            alive = sorted((m for m in st["tim"] if m["hp"] > 0 and m["i"] != st["aktif"]), key=lambda m: -m["lv"])
            if not alive:
                time.sleep(1)
                continue
            nxt = alive[0]
            if nxt["i"] in st["urut"]:
                page.keyboard.press(f"Digit{5 + st['urut'].index(nxt['i'])}")
                log(f"  換 {nxt['nama']} Lv{nxt['lv']}")
            time.sleep(1)
            continue
        if time.time() - last >= SKILL_INTERVAL:
            sl = page.evaluate(JS_SLOTS) or {}
            key = sl.get("heal") if sl.get("heal") and st["hp"] < st["maks"] * HEAL_AT else (sl.get("best") or {}).get("slot")
            if key:
                page.keyboard.press(f"Digit{key}")
            last = time.time()
        time.sleep(0.3)
    talk_through(page)
    alive = page.evaluate("() => globalThis.__pwGame.tim.some(m => m.hp > 0)")
    return "menang" if alive else "kalah"


def approach_npc(page, log, npc_id: str, dismiss) -> bool:
    """走到 NPC 旁邊、面向牠、跟牠說話。"""
    pos = page.evaluate(JS_NPC_POS, npc_id)
    if not pos:
        return False
    nx, ny = pos
    sides = [(nx, ny + 1), (nx - 1, ny), (nx + 1, ny), (nx, ny - 1), (nx, ny + 2)]  # 櫃台後的 NPC 隔一格也能說話
    r = rs._walk_map(page, sides, None, dismiss)
    if r != "arrived":
        log(f"  走不到 {npc_id} 旁邊（{r}）")
        return False
    s = rs._state(page)
    pos = page.evaluate(JS_NPC_POS, npc_id) or pos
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
        """走路途中被訓練家搭話：打完；對手跟主力差不到 LV_GAP 級的話，之後去練等。"""
        st = pg.evaluate(JS_BATTLE)
        if not st:
            return False
        if st["lvUtama"] - st["npcLvMaks"] < LV_GAP:
            log(f"  ⚠ {st['npc']} 最高 Lv{st['npcLvMaks']}，主力 Lv{st['lvUtama']}，差不到 {LV_GAP} 級（已經開打，先打完）")
            flag["latih"] = True
        r = fight(pg, log)
        log(f"  對戰結果：{'贏了' if r == 'menang' else '輸了'}")
        flag["kalah"] = flag["kalah"] or r == "kalah"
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
            obj = page.evaluate(JS_OBJ) or {}
            log("  遇到的訓練家跟主力等級太接近 → 先去練等")
            go_train(page, log, set_auto, dismiss, screenshot, obj.get("utama", ""))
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
        nt = need_training(obj)
        if nt:
            lv, who = nt
            log(f"  {who} 最高 Lv{lv}，主力 {obj['utama']} Lv{obj['lvUtama']}，差不到 {LV_GAP} 級 → 先去練等")
            go_train(page, log, set_auto, dismiss, screenshot, obj["utama"])
            return "train"
        if obj["here"] != obj["peta"]:
            if not rs.travel(page, log, dismiss, obj["peta"]):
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
            log("  任務沒有地點或 NPC，不知道要做什麼")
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
        nt = need_training(obj) if obj else None
        print(json.dumps({"tujuan": obj, "perluLatihan": nt}, ensure_ascii=False, indent=1))
        if args.go:
            r = run(page, sw.log, sw.set_auto, sw.dismiss_dialogs, sw.screenshot, args.steps)
            if r not in ("train",):
                sw.set_auto(page, True)  # 停下來就開 Auto 練等，監測會照常運作
            print(json.dumps({"hasil": r}, ensure_ascii=False))
    finally:
        p.stop()  # 只斷線，不關瀏覽器


if __name__ == "__main__":
    main()
