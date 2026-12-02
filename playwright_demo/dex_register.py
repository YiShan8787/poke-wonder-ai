"""圖鑑登記：把 PC 裡還沒登記的寶可夢交給圖鑑換獎勵，再領「每登記 50 種」的階段獎勵。

用法：
    python dex_register.py              # 只列出可登記的寶可夢（不動任何東西）
    python dex_register.py --yes        # 實際登記（被登記的那隻會從 PC 消失，無法復原）
    python dex_register.py --yes --only 54,86   # 只登記指定圖鑑編號

不登記清單（dex_keep.json，可不建立）：
    {"dex": [5],            這些圖鑑編號整種都不登記
     "pribadi": [123456],   指定某一隻（個體 ID）不登記
     "keepLast": true,      同種只剩一隻時不登記
     "minLevel": 30,        這個等級以上的不登記
     "jarang": true,        （預設開）神獸、只在狩獵區、野外抓不到、稀有或出現機率低的不登記
     "ambang": 5}           出現機率低的門檻（%，預設 5）
- 閃光一律不登記，不看設定。
- 出現地點與機率：讀官方 wiki（/wiki/zh/pokemon/<名稱>/），取機率最高的那一筆；查不到 wiki 的先不登記。

規則（遊戲自己的 data/daftar_dex.js）：
- 只能登記 PC 裡的寶可夢；隊伍中的、最愛、閃光、GM 給的都不行。
- 剛抓到的要等幾分鐘，伺服器有紀錄後才能登記（訊息「tenggang」）。
- 每種只登記一次；同種有好幾隻時，登記等級最低的那隻，留下較強的。
- 獎勵：每登記一種 ¥5,000（準傳說 ¥50,000；傳說給閃光券），每滿 50 種另有階段獎勵。

輸出為 JSON，給 skill 讀。
"""
import argparse
import json
import os
import sys
import time

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from playwright.sync_api import sync_playwright

import shiny_watch as sw
from shiny_watch import CDP_URL, grab_game

# 載入遊戲自己的模組，用跟「圖鑑 → DAFTAR」按鈕相同的檢查與登記函式
JS_MODS = """async () => {
    if (!globalThis.__pwDexMods?.shiny) globalThis.__pwDexMods = null;  // 舊版快取少模組時重載
    const m = globalThis.__pwDexMods ||= {
        daftar: await import('/src/jaringan/daftar_dex.js'),
        aturan: await import('/src/data/daftar_dex.js'),
        tukar: await import('/src/data/tukar.js'),
        hadiah: await import('/src/jaringan/hadiah_dex.js'),
        shiny: await import('/src/data/shiny.js'),
    };
    return !!m;
}"""

# 出現地點與機率：讀官方 wiki（https://pokewonder.online/wiki/zh/，由遊戲資料自動產生）。
# wiki 的機率分地圖、時段、陸地／水上算，比自己用出現表加權準確。
# 回傳 {dex: {zh, kategori, pct, peta, waktu, tempat, langka, safari, ada}}；讀不到的種類為 {galat}。
JS_WIKI = """async (dexList) => {
    const parse = async (u) => new DOMParser().parseFromString(await (await fetch(u)).text(), 'text/html');
    const idx = await parse('/wiki/zh/pokemon/'), peta = {};
    for (const a of idx.querySelectorAll('a[href^="/wiki/zh/pokemon/"]')) {
        const m = /^#(\\d+)\\s*(.*)$/.exec(a.innerText.trim());
        if (m) peta[+m[1]] = {url: a.getAttribute('href'), zh: m[2].trim()};
    }
    const out = {};
    for (const dex of dexList) {
        const p = peta[dex];
        if (!p) { out[dex] = {galat: 'wiki 沒有這隻'}; continue; }
        try {
            const d = await parse(p.url);
            const info = d.body.innerText;
            const kategori = (/類別\\s*([^\\s特]+)/.exec(info) || [])[1] || null;
            const h = [...d.querySelectorAll('h2,h3')].find(x => x.innerText.includes('出現地點'));
            const rows = [];
            let safari = null;
            for (let el = h?.nextElementSibling; el && !/^H[23]$/.test(el.tagName); el = el.nextElementSibling) {
                for (const tb of (el.tagName === 'TABLE' ? [el] : el.querySelectorAll('table'))) {
                    for (const r of [...tb.rows].slice(1)) {
                        const c = [...r.cells].map(x => x.innerText.trim());
                        const pct = parseFloat((c[4] || '').replace('%', ''));
                        if (!isNaN(pct)) rows.push({peta: c[0], waktu: c[1], tempat: c[2], lv: c[3], pct, langka: c[4].includes('稀有')});
                    }
                }
                const t = el.innerText || '';
                if (t.includes('狩獵地帶')) safari = t.slice(t.indexOf('狩獵地帶')).split('\\n')[0].trim();
            }
            // 地圖名稱有「狩獵」的（狩獵地帶、狩獵島）算狩獵區，不算一般野外
            const liar = rows.filter(r => !r.peta.includes('狩獵'));
            if (rows.length > liar.length && !safari) safari = rows.filter(r => r.peta.includes('狩獵')).map(r => r.peta).join(', ');
            const best = liar.reduce((a, r) => (!a || r.pct > a.pct ? r : a), null);
            out[dex] = {zh: p.zh, kategori, ada: liar.length > 0, pct: best?.pct ?? 0,
                        peta: best?.peta ?? null, waktu: best?.waktu ?? null, tempat: best?.tempat ?? null,
                        langka: liar.length > 0 && liar.every(r => r.langka), safari};
        } catch (e) { out[dex] = {zh: p.zh, galat: String(e)}; }
    }
    return out;
}"""

# PC 裡每一隻的圖鑑編號（查 wiki 用）
JS_PC_DEX = """() => { const M = globalThis.__pwDexMods;
    return [...new Set(globalThis.__pwGame.pc.semua().map(m => M.aturan.dexDaftar(m)).filter(Boolean))]; }"""

# keep：不登記清單（dex_keep.json）。閃光一律不登記，不看設定。
JS_LIST = """([keep, sumber]) => {
    const g = globalThis.__pwGame, M = globalThis.__pwDexMods;
    const terdaftar = g.pokedex?.daftar || new Set();
    const keepDex = new Set(keep.dex || []), keepId = new Set(keep.pribadi || []);
    // 同種一共有幾隻（隊伍＋PC）
    const punya = {};
    for (const mon of [...g.tim, ...g.pc.semua()]) {
        const d = M.aturan.dexDaftar(mon);
        if (d) punya[d] = (punya[d] || 0) + 1;
    }
    const bisa = {}, tolak = [];
    g.pc.kotak.forEach((box, k) => (box?.isi || []).forEach((mon, s) => {
        if (!mon) return;
        const dex = M.aturan.dexDaftar(mon);
        const info = {dex, nama: mon.nama || g.data.spesies(mon.dex)?.nama, lv: mon.level, k, s, pribadi: mon.pribadi};
        // 自己的保留規則先判斷（閃光最優先，不依賴遊戲規則）
        const src = sumber[dex];
        // 每一隻自己的保留規則（閃光最優先，不依賴遊戲規則）
        let alasan = M.shiny.varianMon(mon) > 0 ? 'shiny'
            : keepId.has(mon.pribadi) ? 'keep_id'
            : keepDex.has(dex) ? 'keep_dex'
            : (keep.minLevel && mon.level >= keep.minLevel) ? 'keep_level'
            : null;
        // 種類的保留規則：難抓的種類「至少留一隻」，所以只在登記後就沒有這種時才擋（見下面 jumlah）
        info.jaga = !keep.jarang ? null
            : (!src || src.galat) ? 'keep_wiki'                                  // 查不到 wiki：保守起見
            : (M.aturan.hadiahDaftar(dex).jenis !== 'biasa' || /傳說|幻/.test(src.kategori || '')) ? 'keep_legend'  // 神獸／準神獸／幻之
            : (!src.ada && src.safari) ? 'keep_safari'                           // 只在狩獵區
            : !src.ada ? 'keep_tidak_liar'                                       // 野外抓不到（初始、進化、活動…）
            : (src.langka || src.pct < keep.ambang) ? 'keep_jarang'              // 稀有／出現機率低
            : null;
        info.sumber = src || null;
        if (src?.zh) info.zh = src.zh;
        if (!alasan) {
            const slot = M.tukar.slotDari('kotak', k, s);
            alasan = M.aturan.alasanDaftar(mon, {slot, dex, terdaftar, tas: g.tas});
        }
        if (alasan) { if (alasan !== 'sudah') tolak.push({...info, alasan}); return; }
        // 同種留下較強的，只登記等級最低那隻
        if (!bisa[dex] || mon.level < bisa[dex].lv) bisa[dex] = info;
    }));
    const hadiah = M.aturan.hadiahDaftar;
    const daftar = [];
    for (const x of Object.values(bisa).sort((a, b) => a.dex - b.dex)) {
        // jumlah 含閃光、隊伍中的：登記一隻後還剩 jumlah - 1 隻
        const jumlah = punya[x.dex] || 1;
        if (jumlah <= 1 && x.jaga) tolak.push({...x, alasan: x.jaga});                 // 難抓的最後一隻
        else if (jumlah <= 1 && keep.keepLast) tolak.push({...x, alasan: 'keep_last'});  // 設定：最後一隻都留
        else daftar.push({...x, jumlah, hadiah: hadiah(x.dex)});
    }
    const timSaja = g.tim.map(m => M.aturan.dexDaftar(m))
        .filter(d => d && !terdaftar.has(d) && !bisa[d]);
    return {terdaftar: terdaftar.size, daftar, tolak, timSaja: [...new Set(timSaja)]};
}"""

# daftarkan 對不認得的伺服器原因只回 galat，所以攔截 dompet.minta 記下伺服器的原始原因
JS_REGISTER = """async ({dex, k, s}) => {
    const g = globalThis.__pwGame, M = globalThis.__pwDexMods, d = g.dompet, orig = d.minta;
    globalThis.__pwDaftarAlasan = null;
    let server = null;
    d.minta = async function (...a) {
        const res = await orig.apply(this, a);
        if (a[0] === 'pokedex/daftar') { server = res; globalThis.__pwDaftarAlasan = res?.alasan || null; }
        return res;
    };
    let r;
    try { r = await M.daftar.daftarkan(g, dex, {k, s}); } finally { d.minta = orig; }
    return {ok: !!r.ok, alasan: server?.alasan || r.alasan || null, pesan: server?.galat || r.pesan || null,
            hadiah: r.hadiah || null, ulang: !!r.ulang};
}"""

JS_TIER = """async (klaim) => {
    const g = globalThis.__pwGame, M = globalThis.__pwDexMods;
    const st = await M.hadiah.statusHadiah(g);
    const out = {tangkap: st.tangkap, siap: st.siap, galat: st.galat || null, klaim: []};
    if (klaim && st.siap.length) out.klaim = await M.hadiah.klaimSemua(g, st.siap);
    return out;
}"""


def wait_no_battle(page, timeout: float = 60) -> bool:
    """叫回出戰寶可夢，等戰鬥結束（tarung 不再 aktif）。"""
    t0 = time.time()
    while time.time() - t0 < timeout:
        sw.dismiss_dialogs(page)
        if not page.evaluate("() => !!globalThis.__pwGame.tarung?.aktif"):
            return True
        sw.recall_companion(page)
        time.sleep(1.0)
    return False


# 最近一次 pokedex/daftar 的伺服器回應是不是「戰鬥中」：daftarkan 只回 galat，原因要看攔截到的回應
def is_battle_refusal(page) -> bool:
    return page.evaluate("() => globalThis.__pwDaftarAlasan === 'battle'")


KEEP_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dex_keep.json")


def load_keep() -> dict:
    """讀不登記清單。沒有檔案時只擋閃光（閃光不管設定都不登記）。"""
    try:
        with open(KEEP_FILE, encoding="utf-8") as f:
            k = json.load(f)
    except FileNotFoundError:
        k = {}
    return {"dex": [int(x) for x in k.get("dex", [])],
            "pribadi": [int(x) for x in k.get("pribadi", [])],
            "keepLast": bool(k.get("keepLast", False)),
            "minLevel": int(k["minLevel"]) if k.get("minLevel") else None,
            # 神獸、只在狩獵區、野外抓不到、稀有或出現機率低於 ambang% 的，先不登記
            "jarang": bool(k.get("jarang", True)),
            "ambang": float(k.get("ambang", 5))}


def main() -> int:
    ap = argparse.ArgumentParser(description="圖鑑登記")
    ap.add_argument("--yes", action="store_true", help="實際登記（預設只列出）")
    ap.add_argument("--only", default="", help="只登記這些圖鑑編號，逗號分隔")
    args = ap.parse_args()
    only = {int(x) for x in args.only.split(",") if x.strip()}

    out = {"ok": False, "dry_run": not args.yes, "terdaftar": None, "candidates": [], "blocked": [],
           "team_only": [], "registered": [], "failed": [], "tier": None, "error": None}
    p = sync_playwright().start()
    try:
        browser = p.chromium.connect_over_cdp(CDP_URL)
        page = next((pg for pg in browser.contexts[0].pages if "pokewonder" in pg.url), None)
        if page is None:
            raise RuntimeError("找不到遊戲分頁")
        if not grab_game(page.context, page):
            raise RuntimeError("抓不到遊戲物件（遊戲可能不在世界中）")
        page.evaluate(JS_MODS)
        keep = load_keep()
        out["keep"] = keep
        sumber = page.evaluate(JS_WIKI, page.evaluate(JS_PC_DEX)) if keep["jarang"] else {}
        lst = page.evaluate(JS_LIST, [keep, sumber])
        out.update(terdaftar=lst["terdaftar"], candidates=lst["daftar"], blocked=lst["tolak"],
                   team_only=lst["timSaja"])
        todo = [c for c in lst["daftar"] if not only or c["dex"] in only]
        if args.yes and todo:
            # 戰鬥中伺服器會拒絕（alasan: battle，「戰鬥中不能更動隊伍、PC 或背包」）：
            # 先關 Auto、叫回寶可夢，等戰鬥結束再登記，最後一定把 Auto 開回來
            was_auto = sw.auto_on(page)
            try:
                if was_auto:
                    sw.set_auto(page, False)
                for c in todo:
                    for _ in range(5):
                        wait_no_battle(page)
                        r = page.evaluate(JS_REGISTER, {"dex": c["dex"], "k": c["k"], "s": c["s"]})
                        if r["ok"] or not is_battle_refusal(page):
                            break
                    (out["registered"] if r["ok"] else out["failed"]).append({**c, **r})
                    time.sleep(1.0)
                out["tier"] = page.evaluate(JS_TIER, True)
            finally:
                sw.release_companion(page)
                if was_auto:
                    out["auto_restored"] = sw.set_auto(page, True)
        else:
            out["tier"] = page.evaluate(JS_TIER, False)
        out["ok"] = True
    except Exception as e:  # noqa: BLE001 — 統一回報給 skill
        out["error"] = str(e).splitlines()[0]
    finally:
        p.stop()  # 只斷線，不關瀏覽器
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
