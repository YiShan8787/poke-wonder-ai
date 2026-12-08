"""最佳練等地＋出戰寶可夢：分析關東各地圖的野生寶可夢，替隊伍每一隻算「練等效率」，選出最好的「出戰寶可夢＋地圖」，
（--go）換出戰、走過去、開 Auto。

用法：
    python train_plan.py              # 只列出排名（不動任何東西）
    python train_plan.py --go         # 換出戰寶可夢、走到最佳練等地、開 Auto
    python train_plan.py --lead 霸王花  # 指定出戰寶可夢（中文名或英文名），只幫牠選地圖
    python train_plan.py --top 10     # 列出前 10 名

評分（每隻出戰寶可夢 × 每張地圖，依野生出現機率加權）：
- 傷害：用遊戲的傷害公式估算出戰寶可夢最好的攻擊招式（威力×係數×本系×命中×屬性相剋，攻擊／特攻對上野生的防禦／特防）
- 經驗：野生的基礎經驗值 × 等級 × 等級差倍率（遊戲的 kaliSelisih：高 ≤5 級 ×1、≤10 ×0.75、≤20 ×0.4、>20 ×0.1）；
  效率＝每隻經驗值 ÷ 打倒需要的招式數
- 安全：野生寶可夢的屬性能剋出戰寶可夢、或等級比牠高，扣分；野生平均等級比出戰寶可夢高 3 級以上的地圖不選
- 排除：豐緣地區（等級 150 以上）、狩獵地帶、沒有陸上野生寶可夢的（海峽等水上地圖）、走不到的地圖
地圖裡的站位：到了之後走到附近野生寶可夢的中心（Auto 只打錨點附近的）。
選好的地點與出戰寶可夢寫進 train_spot.json，之後回復／回練功地都回到這裡、換回這隻。
"""
import argparse
import json
import sys
import time

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import return_spot as rs

JS_RANK = """async ([onlyLead]) => {
    const g = globalThis.__pwGame, P = g.dunia.peta, D = g.data;
    // 遊戲的等級差經驗倍率（data/aturan_exp.js 的 kaliSelisih）：比野生高 ≤5 級 ×1、≤10 ×0.75、≤20 ×0.4、超過 20 ×0.1；
    // 比野生低 5 級以上 ×1.2。學習裝置的後排隊員用牠自己的等級算
    const X = await import('/src/data/aturan_exp.js');
    const est = (base, lv, hp) => hp ? Math.floor(2 * base * lv / 100) + lv + 10 : Math.floor(2 * base * lv / 100) + 5;
    const wild = [];
    for (const [m, v] of Object.entries(P)) {
        if (m.startsWith('r3_') || /safari/.test(m)) continue;
        // habitat：darat／未標＝陸上、air＝水上、dua＝都有。整張地圖都在水上（例如海峽）就不選：Auto 不能在水上用
        const liar = (v.pokemonLiar || []).filter(s => s.habitat !== 'air');
        if (liar.some(s => !s.habitat || s.habitat === 'darat')) wild.push([m, liar]);
    }
    const out = [];
    g.tim.forEach((mon, ti) => {
        if (!mon || (onlyLead && ![mon.nama, D.spesies(mon.dex)?.nama].includes(onlyLead) && g.judulPokemon?.(mon) !== onlyLead)) return;
        const all = mon.jurus.map(id => D.dataJurus(id)).filter(Boolean);
        const moves = all.filter(j => j.power && j.kat !== 'status');
        if (!moves.length) return;
        // 有吸取（終極吸取等）或回復招式（月光等）的：Auto 打一打會自己補血，很少撤回中心。
        // 睡覺（istirahat）不算：睡著的兩回合被野生寶可夢白打，白海獅帶睡覺一樣常撤回中心
        const sustain = all.some(j => (j.efek || []).some(e => ['serap', 'pulih'].includes(e.jenis)));
        // 後排拿學習裝置的隊員也算進去（每隻 50%，倍率用牠自己的等級）：
        // 只看出戰那隻的話，會選「出戰的拿滿經驗、後排全部 ×0.1」的地方（2026-12-04 胡地＠雙子島，蚊香君幾乎沒經驗）
        const share = g.tim.filter(o => o && o !== mon && o.pegang === 'exp_share');
        for (const [m, liar] of wild) {
            let W = 0, rate = 0, lvSum = 0, threat = 0, over = 0, effSum = 0, kaliSum = 0, timSum = 0;
            const best = {};
            for (const s of liar) {
                const sp = D.spesies(s.dex); if (!sp) continue;
                const p = s.peluang || 1, lv = (s.level[0] + s.level[1]) / 2;
                // 出戰寶可夢對這隻的最佳傷害（簡化版遊戲公式）
                let dmg = 0, eff = 1, mv = null;
                for (const j of moves) {
                    const ef = D.efektif(j.tipe, sp.tipe);
                    const A = j.kat === 'fisik' ? mon.stat.atk : mon.stat.spatk;
                    const Df = j.kat === 'fisik' ? est(sp.stat.def, lv) : est(sp.stat.spdef, lv);
                    const d = ((2 * mon.level / 5 + 2) * j.power * A / Math.max(1, Df) / 50 + 2)
                        * (j.pengali ?? 1) * (mon.tipe.includes(j.tipe) ? 1.5 : 1) * ef * Math.min(1, (j.akurasi || 100) / 100);
                    if (d > dmg) { dmg = d; eff = ef; mv = j.nama; }
                }
                const hp = est(sp.stat.hp, lv, true);
                const hits = Math.max(1, Math.ceil(hp / Math.max(1, dmg)));
                const kali = X.kaliSelisih(mon.level, lv);
                const kaliTim = share.reduce((a, o) => a + 0.5 * X.kaliSelisih(o.level, lv), 0);
                const exp = (sp.exp || 50) * lv / 7 * (kali + kaliTim);
                kaliSum += p * kali; timSum += p * kaliTim;
                // 野生寶可夢本系屬性對出戰寶可夢的相剋
                const th = Math.max(...sp.tipe.map(t => D.efektif(t, mon.tipe)));
                W += p; rate += p * exp / hits; lvSum += p * lv; effSum += p * eff;
                if (th >= 2) threat += p;
                if (lv > mon.level) over += p;
                best[mv] = (best[mv] || 0) + p;
            }
            if (!W) continue;
            const avgLv = lvSum / W;
            if (avgLv > mon.level + 3) continue;
            // 被剋的比例超過 40% 的地方（例：雙子島的冰屬性對草系）打對折：一直被剋、跑中心，實際效率很差
            const safe = (1 - 0.6 * threat / W - 0.4 * over / W) * (threat / W > 0.4 ? 0.5 : 1);
            out.push({ti, nama: mon.nama, lv: mon.level, peta: m, judul: g.judulPeta(m), avgLv: +avgLv.toFixed(1), sustain,
                      eff: +(effSum / W).toFixed(2), threat: Math.round(100 * threat / W), kaliExp: +(kaliSum / W).toFixed(2), kaliTim: +(timSum / W).toFixed(2),
                      skor: +(rate / W * Math.max(0.1, safe)).toFixed(1), jurus: Object.keys(best)});
        }
    });
    return out.sort((a, b) => b.skor - a.skor);
}"""

# 到了地圖之後：附近野生寶可夢（陸上）的中心點
JS_WILD_CENTER = """() => {
    const g = globalThis.__pwGame;
    const l = (g.spawn?.daftar || []).filter(n => n && n.status !== 'selesai' && !n.milik && !(g.peta.air?.(n.x, n.y)));
    if (!l.length) return null;
    const x = Math.round(l.reduce((s, n) => s + n.x, 0) / l.length), y = Math.round(l.reduce((s, n) => s + n.y, 0) / l.length);
    return {x, y, n: l.length};
}"""

JS_ROUTE_OK = """([from, to]) => { const f = """ + rs.JS_ROUTE + """; return !!(from === to || f([from, to, []])); }"""
# 到最近寶可夢中心要換幾次地圖（走不到回傳 null）
JS_PC_HOPS = """([from]) => { const f = """ + rs.JS_ROUTE + """; const r = f([from, '@pc', []]); return r ? r.length : null; }"""

# 撤回中心的時間成本：出戰寶可夢 HP 低於 25% 就回中心回復再走回來，這段時間沒有經驗。
#   實測（蚊香君＠紅蓮火山口，離中心 6 張地圖）：每打約 3.5 分鐘就撤一次，來回 2.5 分鐘 → 只有 58% 的時間在練。
#   有效率＝練的時間 ÷（練的時間＋來回時間）；沒有吸取／回復招式的撐得短，有的撐得久。
#   2026-12-07 實測（野生 Lv84～87、出戰 Lv104～108）：巨蔓藤（終極吸取）＠蔚藍海灘中位數 217 秒就撤、
#   來回中心 256 秒（4 張地圖）；胡地（自我再生）＠寒風道路 47 秒就撤。有吸取招式也撐不了 1200 秒，基準改成 240 秒。
#   有實測（return_spot.observed）就用實測，這裡只是還沒去過的地方的估計
TRAIN_SEC = {True: 240, False: 210}  # 撤一次之前能打多久（秒）：有／沒有吸取或回復招式
HOP_SEC = 60                         # 每換一張地圖，來回多花的秒數（實測 4 張地圖 230～260 秒）


def rank(page, only_lead: str | None = None) -> list:
    rows = page.evaluate(JS_RANK, [only_lead])
    here = rs._state(page)["peta"]
    rows = [r for r in rows if page.evaluate(JS_ROUTE_OK, [here, r["peta"]])]
    hops = {}
    for r in rows:
        if r["peta"] not in hops:
            hops[r["peta"]] = page.evaluate(JS_PC_HOPS, [r["peta"]])
        h = hops[r["peta"]] if hops[r["peta"]] is not None else 10
        # 野生的等級越接近、越多隻剋牠，掉血越快、撐得越短（實測那次等級差 19、沒有被剋）
        gap = max(0.3, min(2.0, (r["lv"] - r["avgLv"]) / 19))
        t = TRAIN_SEC[bool(r.get("sustain"))] * gap * (1 - 0.5 * r["threat"] / 100)
        trip = HOP_SEC * h
        # 有實測（撤回中心時記的，return_spot.observed）就用實測：估計常常差很多
        t_obs, trip_obs = rs.observed(r["nama"], r["peta"])
        if t_obs is not None:
            t = t_obs
        if trip_obs is not None:
            trip = trip_obs
        r["pcHop"] = h
        r["hidup"] = round(t)
        r["jalan"] = round(trip)
        r["ukur"] = t_obs is not None
        r["skorMentah"] = r["skor"]
        r["skor"] = round(r["skor"] * t / (t + trip), 1)
    rows = sorted(rows, key=lambda r: -r["skor"])
    # 沒有指定出戰寶可夢時：隊伍裡有會吸取／回復的，就只讓牠們出戰（使用者定的）。沒有回血手段的
    # （例：蚊香君只有水槍、水炮）一直撤回中心；要練牠就放後排拿學習裝置的 50% 經驗
    if not only_lead and any(r.get("sustain") for r in rows):
        rows = [r for r in rows if r.get("sustain")]
    return rows


def switch_lead(page, log, ti: int, dismiss) -> bool:
    """把出戰換成隊伍第 ti 隻，並記成練等用的出戰寶可夢。"""
    party = page.evaluate(rs.JS_PARTY)
    m = party["tim"][ti]
    spot = rs.load_spot() or {}
    spot["lead"] = {"pribadi": m["pribadi"], "nama": m["nama"]}
    rs.save_spot(spot)
    return rs.restore_lead(page, log, dismiss) is True


def go(page, log, set_auto, dismiss, screenshot, plan: dict) -> bool:
    log(f"練等規劃：{plan['nama']} Lv{plan['lv']} → {plan['judul']}（{plan['peta']}），野生平均 Lv{plan['avgLv']}，"
        f"屬性相剋 ×{plan['eff']}，會剋牠的 {plan['threat']}%，"
        f"{'有' if plan.get('sustain') else '沒有'}吸取／回復招式，離中心 {plan.get('pcHop', '?')} 張地圖，評分 {plan['skor']}")
    set_auto(page, False)
    dismiss(page)
    s = rs._state(page)
    if s["pingsan"]:
        log("  隊伍有寶可夢倒下，先去寶可夢中心回復")
        if s["ruang"] != "pokecenter" and not rs.travel(page, log, dismiss, "@pc"):
            log("  走不到寶可夢中心")
        page.evaluate(rs.JS_HEAL)
        time.sleep(1)
        dismiss(page)
    # 出發前就換好出戰寶可夢：路上遇到的野生寶可夢也由牠打，走得快又安全
    switch_lead(page, log, plan["ti"], dismiss)
    if not rs.travel(page, log, dismiss, plan["peta"]):
        log("  走不到這張地圖")
        return False
    time.sleep(3)  # 等野生寶可夢出現
    c = page.evaluate(JS_WILD_CENTER)
    if c:
        r = rs._walk_map(page, [(c["x"], c["y"])], None, dismiss)
        if r != "arrived":
            r = rs._walk_map(page, rs._near(c["x"], c["y"]), None, dismiss)
        log(f"  走到附近野生寶可夢的中心 ({c['x']},{c['y']})（{c['n']} 隻）：{r}")
    s = rs._state(page)
    spot = rs.load_spot() or {}
    rs.save_spot({**spot, "peta": s["peta"], "x": s["x"], "y": s["y"], "judul": s["judul"],
                  "t": time.strftime("%Y-%m-%d %H:%M:%S")})
    switch_lead(page, log, plan["ti"], dismiss)
    ok = set_auto(page, True)
    if ok:
        rs.mark_arrived(s["peta"], plan["nama"])
    log(f"  在 {s['judul']} ({s['x']},{s['y']}) 開 Auto：{'成功' if ok else '失敗'}")
    if screenshot:
        log(f"  截圖：{screenshot(page, 'train_plan')}")
    return ok


# 支線任務「收集 0/3 銳利鳥嘴 從貓頭夜鷹身上，夜晚」（遊戲 data/sub_quest.js 的 jenis:"item"）：
# 在任務地圖打倒指定的野生寶可夢，每隻 35% 掉任務道具（連續 3 次沒掉保證掉），Auto 打倒的也算
# （battle/tarung.js 打倒野生就呼叫 alur.sq.dropLokal）；任務進行中目標的出現率 ×3。進度＝背包裡那個道具的數量。
# 任務文字寫「夜晚」的，目標只在晚上出現（遊戲時間：晚上、白天各 60 分鐘輪流）。
JS_FARM = """async () => { const g = globalThis.__pwGame, sq = g?.alur?.sq;
    if (!sq?.aktif || !g.waktu) return null;
    // 主線要抓好幾隻再交出去的（例：「在蔚藍海灘收服7隻呆呆王」交給阿筆，遊戲 quest_w2.js 的 QUEST_W2.bugsy、
    // dexCeritaAktif）：在任務地圖開 Auto，監測看到就抓；進度＝擁有幾隻（不含閃光、最愛）
    try {
        const W = globalThis.__pwQW2 || (globalThis.__pwQW2 = await import('/src/data/quest_w2.js'));
        const k = g.waktu.keadaan();
        for (const v of Object.values(W.QUEST_W2 || {})) {
            if (!v?.peta || !v.dex) continue;
            const dex = W.dexCeritaAktif(f => g.cerita.ada(f), v.peta) || [];
            if (!dex.length) continue;
            const ada = [...g.tim, ...g.pc.semua()].filter(m => m && dex.includes(m.dex) && !m.favorit
                && !(globalThis.__pwShinyMod?.varianMon?.(m) > 0)).length;
            if (ada >= v.jumlah) continue;
            return {id: v.id, jenis: 'cerita', peta: v.peta, item: null, dex,
                    nama: dex.map(d => String(g.data?.spesies?.(d)?.nama || d)).join('、'),
                    judul: g.dunia?.peta?.[v.peta]?.prop?.judul || v.peta, ada, jumlah: v.jumlah,
                    teks: g.cerita?.tujuan?.teks || '', perlu: null,
                    fase: k.fase, sisaMenit: Math.round(k.sisa / 60000), waktuOk: true};
        }
    } catch (e) {}
    for (const q of sq.aktif()) {
        if (!['item', 'tangkap'].includes(q.jenis) || sq.siap(q) || !q.target?.peta) continue;
        const teks = (sq.tujuanAktif?.(q)?.teks) || '';
        const perlu = /malam|夜晚|night/i.test(teks) ? 'malam' : /siang|白天|day/i.test(teks) ? 'siang' : null;
        const k = g.waktu.keadaan();
        if (q.jenis === 'tangkap') {
            // 捕捉類（例：「捕捉 0/2 安瓢蟲, 0/1 蜻蜻蜓 白天」）：在任務地圖開 Auto，監測看到目標種類就抓
            // （進度是接任務之後抓到的隻數，遊戲 sub_quest_alur 的 hitungan）
            const h = sq.hitungan(q).filter(x => x.ada < x.jumlah);
            const dex = h.flatMap(x => [x.dex, ...(q.target.mon.find(m => m.dex === x.dex)?.juga || [])]);
            return {id: q.id, jenis: 'tangkap', peta: q.target.peta, item: null, dex,
                    nama: h.map(x => String(g.data?.spesies?.(x.dex)?.nama || x.dex)).join('、'),
                    judul: g.dunia?.peta?.[q.target.peta]?.prop?.judul || q.target.peta,
                    ada: sq.hitungan(q).reduce((s, x) => s + Math.min(x.ada, x.jumlah), 0),
                    jumlah: sq.hitungan(q).reduce((s, x) => s + x.jumlah, 0), teks, perlu,
                    fase: k.fase, sisaMenit: Math.round(k.sisa / 60000), waktuOk: !perlu || perlu === k.fase};
        }
        return {id: q.id, jenis: 'item', peta: q.target.peta, item: q.target.item, dex: q.target.dex || [],
                nama: String(g.tas.info?.(q.target.item)?.nama || q.target.item),
                judul: g.dunia?.peta?.[q.target.peta]?.prop?.judul || q.target.peta,
                ada: g.tas.jumlah(q.target.item), jumlah: q.target.jumlah, teks, perlu,
                fase: k.fase, sisaMenit: Math.round(k.sisa / 60000), waktuOk: !perlu || perlu === k.fase};
    }
    return null; }"""


def farm(page) -> dict | None:
    """進行中的「收集掉落物」支線任務（還沒收集夠）；沒有就 None。"""
    try:
        return page.evaluate(JS_FARM)
    except Exception:  # noqa: BLE001  遊戲還沒載入完 sub_quest 之類
        return None


def go_farm(page, log, set_auto, dismiss, screenshot, f: dict) -> bool:
    """去任務地圖開 Auto 打掉落物（練等地改成任務地圖）。"""
    rows = [r for r in rank(page) if r["peta"] == f["peta"]]
    log(f"支線任務：{f['teks']}（{f['nama']} {f['ada']}/{f['jumlah']}）→ 練等地改到任務地圖 "
        f"{rows[0]['judul'] if rows else f['judul']}")
    if rows:
        return go(page, log, set_auto, dismiss, screenshot, rows[0])
    # 排名裡沒有這張地圖（例如野生等級太高被排除）：照樣走過去，用目前的出戰寶可夢開 Auto
    set_auto(page, False)
    if not rs.travel(page, log, dismiss, f["peta"]):
        log("  走不到任務地圖")
        return False
    s = rs._state(page)
    rs.save_spot({**(rs.load_spot() or {}), "peta": s["peta"], "x": s["x"], "y": s["y"], "judul": s["judul"],
                  "t": time.strftime("%Y-%m-%d %H:%M:%S")})
    ok = set_auto(page, True)
    log(f"  在 {s['judul']} ({s['x']},{s['y']}) 開 Auto：{'成功' if ok else '失敗'}")
    return ok


def main() -> None:
    ap = argparse.ArgumentParser(description="最佳練等地＋出戰寶可夢")
    ap.add_argument("--go", action="store_true", help="換出戰、走過去、開 Auto")
    ap.add_argument("--lead", help="指定出戰寶可夢（英文名，例如 Vileplume）")
    ap.add_argument("--peta", help="指定地圖代號（例如 gua_diglett＝地鼠洞窟），只在這張地圖練")
    ap.add_argument("--top", type=int, default=8)
    args = ap.parse_args()
    from playwright.sync_api import sync_playwright
    import shiny_watch as sw
    p = sync_playwright().start()
    try:
        b = p.chromium.connect_over_cdp(sw.CDP_URL)
        ctx = b.contexts[0]
        page = next(pg for pg in ctx.pages if "pokewonder" in pg.url)
        if not sw.grab_game(ctx, page):
            print("拿不到遊戲物件")
            return
        rows = rank(page, args.lead)
        if args.peta:
            rows = [r for r in rows if r["peta"] == args.peta]
        print(json.dumps(rows[:args.top], ensure_ascii=False, indent=1))
        if args.go and rows:
            with sw.script_lock():  # 監測暫停自己的回中心／買東西，避免兩個程式搶著操作
                for plan in rows[:3]:  # 走不到就換下一個
                    if go(page, sw.log, sw.set_auto, sw.dismiss_dialogs, sw.screenshot, plan):
                        break
    finally:
        p.stop()  # 只斷線，不關瀏覽器


if __name__ == "__main__":
    main()
