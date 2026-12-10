"""閃光寶可夢監測：附近出現閃光寶可夢時自動丟球捕捉，結束後（不論成功與否）把 Auto 開回來。

用法：
    python shiny_watch.py --start     # 在背景啟動監測（關掉終端機也會繼續跑）
    python shiny_watch.py --status    # 看是否在跑、最近的紀錄
    python shiny_watch.py --stop      # 停止監測
    python shiny_watch.py --run       # 前景執行（除錯用）
    python shiny_watch.py --run --dry-run --any
        # 測試：把任何野生寶可夢當成目標，走完關 Auto、選球、鎖定、開回 Auto，但不丟球

紀錄：shiny_log.txt；發現閃光時的截圖：shiny_shots/

運作方式：
- 遊戲物件不對外公開，用 Chrome 除錯器在主迴圈設一個「條件永遠為 false 的中斷點」，
  只把遊戲物件存到 globalThis.__pwGame，拿到後立刻移除中斷點；遊戲不會停下來。
- 閃光判定用遊戲自己的 data/shiny.js（varianDariPribadi > 0）。
- 操作一律用遊戲的按鍵：V = Auto、N = 換球、B = 丟球；鎖定目標用遊戲的 sasaran.kunci（等同點選那隻寶可夢）。
- 隊伍有寶可夢倒下時走去最近的寶可夢中心回復；被送回寶可夢中心時（全倒、世界王傳回中心）回復；
  兩種都會走回練功地點開 Auto，見 return_spot.py（--no-return 關閉）。
- 需要 Auto 設定「略過閃光（Lewati Shiny）」為開啟，Auto 才不會把閃光打倒；關閉時會在紀錄中警告。
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from playwright.sync_api import Error as PWError
from playwright.sync_api import sync_playwright

import return_spot
import train_plan

HERE = os.path.dirname(os.path.abspath(__file__))
LOG_FILE = os.path.join(HERE, "shiny_log.txt")
PID_FILE = os.path.join(HERE, "shiny_watch.pid")
SHOT_DIR = os.path.join(HERE, "shiny_shots")
CDP_URL = "http://127.0.0.1:9222"

# 在 main.js 主迴圈下條件中斷點抓遊戲物件；遊戲更新後位置、變數名稱都會變，每次自動重新搜尋
MAIN_JS_RE = r"pokewonder\.online/src/main\.js"
# 主迴圈每幀呼叫「遊戲物件.perbarui(dt, 時間)」；變數名稱每次改版都會變（2026-12-05 從 a.perbarui(i,t) 變成 t.perbarui(i,a)），
# 所以用規則比對：兩個參數的 perbarui（D.pad.perbarui(i) 只有一個參數，不會比對到），抓到的變數就是遊戲物件
MAIN_JS_NEEDLE = re.compile(r"(?<![\w.])([A-Za-z_$][\w$]*)\.perbarui\([A-Za-z_$][\w$]*,[A-Za-z_$][\w$]*\)")

BALL_ORDER = ["ultra", "great", "poke", "premier"]  # 不含 master：大師球太珍貴，不自動使用
MAX_THROWS = 20          # 每隻閃光最多丟幾顆
# 圖鑑目標（還沒有、也還沒登記的種類）：普通寶可夢，只用精靈球、少丟幾顆，不截圖。
# 精靈球至少留 DEX_BALL_RESERVE 顆，超級球／高級球／紀念球都留給閃光；不夠時暫停圖鑑捕捉
DEX_BALL_ORDER = ["poke"]
DEX_BALL_RESERVE = 5
DEX_MAX_THROWS = 5
MODES = {
    "shiny": {"label": "閃光", "balls": BALL_ORDER, "throws": MAX_THROWS, "shots": True},
    "dex": {"label": "圖鑑未有", "balls": DEX_BALL_ORDER, "throws": DEX_MAX_THROWS, "shots": False},
    # 劇情要抓的寶可夢（例：蔚藍河道暴走的驚角鹿，野生物件帶 questW2）：被打倒會跑掉、幾秒後重新出現，
    # 一定要抓到劇情才會往下。和圖鑑一樣先放麻痺粉＋削血，球用好的
    "quest": {"label": "劇情", "balls": BALL_ORDER, "throws": MAX_THROWS, "shots": True},
}
# 圖鑑捕捉的安全條件與事前準備（閃光不適用：閃光不冒險，直接丟）
DEX_MIN_HP = 0.6         # 出戰寶可夢 HP 低於這個比例、或隊伍有寶可夢倒下時不抓（讓 Auto 先打、回血）
DEX_GAP = 90             # 兩次圖鑑捕捉之間至少讓 Auto 打幾秒
DEX_MIN_LV_GAP = 10      # 出戰寶可夢比目標高不到這麼多級就不抓（反擊太痛）
DEX_POISON_ONLY_GAP = 20 # 等級差 >= 這個：只讓牠中毒；10～19：中毒後再用普通攻擊打到一半血
DEX_WEAKEN_TO = 0.5      # 打到剩多少 HP 比例
SCAN_RADIUS = 14         # 偵測距離（格，曼哈頓距離）
THROW_START_TIMEOUT = 20 # 按 B 後等多久開始丟球動畫（含走過去的時間）
CATCH_ANIM_TIMEOUT = 30  # 丟球動畫最長等待


def log(msg: str) -> None:
    line = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}"
    print(line, flush=True)
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(line + "\n")


# ── 取得遊戲物件 ───────────────────────────────────────────────────────────────

def _find_needle_column(page):
    """下載目前的 main.js，找主迴圈 `遊戲.perbarui(dt,時間)` 的位置與遊戲物件的變數名稱（遊戲更新後會變）。"""
    src = page.evaluate("async () => (await fetch('/src/main.js', {cache: 'force-cache'})).text()")
    m = MAIN_JS_NEEDLE.search(src)
    if not m:
        raise RuntimeError("main.js 找不到主迴圈呼叫，遊戲可能改版了")
    idx = m.start()
    line_start = src.rfind("\n", 0, idx) + 1
    return src.count("\n", 0, idx), idx - line_start, m.group(1)


def _preload(page) -> None:
    """尋路要用的遊戲模組先載入到頁面全域（return_spot.JS_ROUTE 是同步函式，不能 import）。"""
    try:
        page.evaluate("""async () => { if (!globalThis.__pwGerbang)
            globalThis.__pwGerbang = await import('/src/data/gerbang.js');
            // 渡輪（關都雙子島海峽 ↔ 城都瑠璃市碼頭）：尋路把它當成一條路
            if (!globalThis.__pwKapal) globalThis.__pwKapal = await import('/src/data/kapal.js'); }""")
    except Exception:  # noqa: BLE001  載入失敗就照舊尋路（不排除關卡）
        pass


def grab_game(ctx, page) -> bool:
    ok = _grab_game(ctx, page)
    if ok:
        _preload(page)
    return ok


def _grab_game(ctx, page) -> bool:
    # 斷線退回登入畫面、重新登入時，遊戲會換一個新物件，舊的沒有連線（jaringan 不存在或為 mati），要重抓。
    # 不能用 waktuGame 有沒有在動來判斷：丟球動畫時遊戲時間會暫停，會誤判。
    # 重抓時直接覆蓋、不先刪除：其他監測程式（wb_watch）可能正在用這個物件。
    if page.evaluate("""() => { const g = globalThis.__pwGame;
        return !!g && !!g.jaringan && g.jaringan.status !== 'mati'; }"""):
        return True
    line, col, var = _find_needle_column(page)
    cdp = ctx.new_cdp_session(page)
    try:
        page.evaluate("() => { globalThis.__pwGrabbed = false; }")
        cdp.send("Debugger.enable")
        bp = cdp.send("Debugger.setBreakpointByUrl", {
            "urlRegex": MAIN_JS_RE, "lineNumber": line, "columnNumber": col,
            "condition": f"(globalThis.__pwGame = {var}, globalThis.__pwGrabbed = true, false)",
        })
        ok = False
        for _ in range(40):
            time.sleep(0.25)
            if page.evaluate("() => globalThis.__pwGrabbed === true"):
                ok = True
                break
        cdp.send("Debugger.removeBreakpoint", {"breakpointId": bp["breakpointId"]})
        cdp.send("Debugger.disable")
    finally:
        cdp.detach()
    return ok


# ── 頁面內的 JS ────────────────────────────────────────────────────────────────

JS_SCAN = """async ({radius}) => {
    const g = globalThis.__pwGame;
    if (!g) return {ok: false, why: 'no game'};
    if (!globalThis.__pwShinyMod) globalThis.__pwShinyMod = await import('/src/data/shiny.js');
    const sh = globalThis.__pwShinyMod;
    const p = g.pemain;
    if (!p || !g.spawn) return {ok: false, why: 'not in world'};
    let batas = null;
    try { batas = g.batasTangkap(); } catch (e) {}
    const batasMaks = batas?.aktif ? batas.maks : null;
    // 圖鑑：這個種類要擁有幾隻（隊伍＋PC）。
    //   自己還沒登記 → 1 隻（拿去登記）；已登記就不用這 1 隻；
    //   之後每一個進化階段 → 多 1 隻（留著進化後登記）。該階段的形態都已登記或已擁有就不用。
    //   例：走路草 → 臭臭花 → 霸王花／美麗花：都沒有時要 3 隻；
    //       尼多力諾已登記、尼多王沒有 → 要 1 隻（進化成尼多王）
    //   閃光不能登記，所以不算在擁有數裡（有閃光皮丘還是要一隻普通皮丘去登記）
    const punyaN = {};
    for (const m of [...g.tim, ...(g.pc?.semua?.() || [])])
        if (m && !(sh.varianMon(m) > 0)) punyaN[m.dex] = (punyaN[m.dex] || 0) + 1;
    const terdaftar = g.pokedex?.daftar || new Set();
    const evo = d => (g.data?.spesies?.(d)?.evolusi || []).map(e => e.dex);
    const ada = d => terdaftar.has(d) || (punyaN[d] || 0) > 0;
    const perlu = d => {
        let n = terdaftar.has(d) ? 0 : 1, tahap = evo(d);
        while (tahap.length) {
            if (!tahap.every(ada)) n++;
            tahap = [...new Set(tahap.flatMap(evo))];
        }
        return n;
    };
    // 捕捉類支線任務（例：在河道抓 2 隻安瓢蟲、1 隻蜻蜻蜓）在這張地圖還要抓的種類：不管已經有沒有都要抓
    const sq = g.alur?.sq, misi = new Set();
    try {
        for (const q of sq?.aktif?.() || []) {
            if (q.jenis !== 'tangkap' || (q.target.peta && q.target.peta !== g.peta?.nama)) continue;
            for (const h of sq.hitungan(q)) if (h.ada < h.jumlah)
                for (const d of [h.dex, ...(q.target.mon.find(m => m.dex === h.dex)?.juga || [])]) misi.add(d);
        }
    } catch (e) {}
    // 主線要抓好幾隻再交出去的（例：在蔚藍海灘收服 7 隻呆呆王交給阿筆，遊戲 quest_w2.js 的 dexCeritaAktif）
    try {
        const W = globalThis.__pwQW2 || (globalThis.__pwQW2 = await import('/src/data/quest_w2.js'));
        for (const v of Object.values(W.QUEST_W2 || {})) {
            if (!v?.peta || v.peta !== g.peta?.nama) continue;
            const dex = W.dexCeritaAktif(f => g.cerita.ada(f), v.peta) || [];
            if (dex.reduce((s, d) => s + (punyaN[d] || 0), 0) < (v.jumlah || 1)) dex.forEach(d => misi.add(d));
        }
    } catch (e) {}
    const found = [], baru = [];
    for (const n of g.spawn.daftar || []) {
        if (!n.mon || n.__pwTried) continue;
        const jarak = Math.abs(n.x - p.x) + Math.abs(n.y - p.y);
        if (!n.aktif || n.tersembunyi || n.ditangkap || n.milik || !(n.mon.hp > 0) || jarak > radius) continue;
        // 別的玩家正在打的（共享野生寶可夢）丟球會被拒絕；世界王、別人的寶可夢、劇情用的也抓不到
        if (g.liarBersama?.terkunci?.(n) || n.wb || n.lms || n.wop || n.skrip?.tetap || n.sqLiar || n.pengikut) continue;
        const lv = n.mon.level ?? n.level;
        const info = {nama: n.nama, dex: n.dex, lv, x: n.x, y: n.y, jarak};
        if (sh.varianDariPribadi(n.mon.pribadi) > 0) { found.push({n, info}); continue; }
        const butuh = perlu(n.dex), punya = punyaN[n.dex] || 0;
        // 危險的圖鑑目標不抓：牠的屬性能剋出戰寶可夢（例如大嘴蝠的飛行剋霸王花），
        // 或出戰寶可夢最好的攻擊打牠效果不好（×0.5 以下，打不動、被耗血）
        const L = g.tim?.[g.aktif], tt = n.mon.tipe || g.data.spesies(n.dex)?.tipe || [];
        let bahaya = false;
        if (L) {
            const ancam = Math.max(...tt.map(t => g.data.efektif(t, L.tipe)));
            const serang = Math.max(0, ...L.jurus.map(id => g.data.dataJurus(id)).filter(j => j && j.power && j.kat !== 'status')
                .map(j => g.data.efektif(j.tipe, tt)));
            bahaya = ancam >= 2 || serang <= 0.5;
        }
        // 任務要抓的不看屬性危險（出戰寶可夢是練等選的，任務目標常常剋牠），只看捕捉上限
        if (misi.has(n.dex) && (batasMaks === null || lv <= batasMaks)) { baru.push({n, info: {...info, punya, butuh, misi: true}}); continue; }
        if (punya < butuh && !bahaya && (batasMaks === null || lv <= batasMaks)) baru.push({n, info: {...info, punya, butuh}});
    }
    found.sort((a, b) => a.info.jarak - b.info.jarak);
    // 任務目標排在圖鑑目標前面
    baru.sort((a, b) => (!!b.info.misi - !!a.info.misi) || a.info.jarak - b.info.jarak);
    // 記住物件本身，之後不靠座標找回；閃光在前、圖鑑目標在後
    globalThis.__pwCand = [...found, ...baru].map(f => f.n);
    const shiny = found.map((f, i) => ({...f.info, idx: i}));
    const dexBaru = baru.map((f, i) => ({...f.info, idx: found.length + i}));
    return {
        ok: true, peta: g.peta?.nama, auto: !!g.auto?.aktif,
        lewatShiny: g.autoPot?.lewatShiny !== false,
        batasMaks,
        bola: g.bola, jenisBola: g.jenisBola, sibuk: !!g.tangkap,
        liarCount: (g.spawn.daftar || []).length, shiny, dexBaru,
        // 出戰寶可夢與隊伍狀態（圖鑑捕捉的安全條件用）
        tim: (() => { const m = g.tim?.[g.aktif];
            return {lv: m?.level ?? 0, hp: m?.hp ?? 0, maks: m?.stat?.hp ?? 1,
                    pingsan: (g.tim || []).filter(x => x && x.hp <= 0).length}; })(),
        wb: (() => { try { return !!g.worldBoss?.berjalan?.(); } catch (e) { return false; } })(),
    };
}"""

JS_ANY_TARGET = """({radius}) => {
    const g = globalThis.__pwGame, p = g.pemain;
    const c = (g.spawn.daftar || []).filter(n => n.mon && n.aktif && !n.tersembunyi && !n.ditangkap && !n.milik && !n.__pwTried
            && n.mon.hp > 0 && !g.tarung?.liar?.has?.(n) && g.pendamping?.target !== n)
        .map(n => ({n, jarak: Math.abs(n.x - p.x) + Math.abs(n.y - p.y)}))
        .filter(o => o.jarak <= radius).sort((a, b) => a.jarak - b.jarak)[0];
    globalThis.__pwCand = c ? [c.n] : [];
    return c ? {nama: c.n.nama, dex: c.n.dex, lv: c.n.mon.level ?? c.n.level, x: c.n.x, y: c.n.y, jarak: c.jarak, idx: 0} : null;
}"""

# 發現當下就把那隻寶可夢物件記為目標。候選名單（__pwCand）是頁面上共用的，別的程式掃描後順序可能變了：
# 那一格的種類不對時，改用種類＋座標找回同一隻
JS_PICK = """([idx, dex, x, y]) => {
    const c = globalThis.__pwCand || [];
    let n = c[idx];
    if (dex && (!n || n.dex !== dex))
        n = c.filter(m => m.dex === dex).sort((a, b) => (Math.abs(a.x - x) + Math.abs(a.y - y)) - (Math.abs(b.x - x) + Math.abs(b.y - y)))[0];
    globalThis.__pwTarget = n || null;
    return !!globalThis.__pwTarget;
}"""

# 鎖定目標（等同玩家點選牠）；牠已不在野生名單中就回傳 false
JS_LOCK = """() => {
    const g = globalThis.__pwGame, n = globalThis.__pwTarget;
    if (!n || !(g.spawn.daftar || []).includes(n) || n.milik) return false;
    g.sasaran.kunci(g, n);
    return true;
}"""

# 把我方寶可夢叫回（等同 Q 鍵的「回來」）：Auto 關閉＋鎖定時，出戰寶可夢會優先攻擊被鎖定的野生寶可夢，
# 閃光加入戰鬥就會被自己打倒。叫回後（pendamping.dipanggil）就不會再選攻擊目標。
JS_RECALL = """() => {
    const g = globalThis.__pwGame, t = g.tarung, p = g.pendamping;
    if (!p) return 'none';
    if (p.dipanggil) return 'already';
    if (t?.aktif) { try { return t.panggil() ? 'recalled' : 'fail'; } catch (e) { return 'error'; } }
    return 'idle';
}"""

# 丟球前的狀態：遊戲在 sibuk（有畫面開著／丟球中）或玩家移動中時，按 B 會被直接忽略、不顯示訊息
JS_READY = """() => {
    const g = globalThis.__pwGame;
    return {sibuk: !!g.sibuk, gerak: !!g.pemain?.bergerak, dekati: !!g.sasaran?.dekati,
            recalled: !!g.pendamping?.dipanggil, tarung: !!g.tarung?.aktif};
}"""

# 關掉對話框（例如沒抓到時的「可惡！明明看起來抓到了……」）。對話框開著時遊戲是 sibuk，
# B 和 V 都會被忽略。一般對話用遊戲自己的 interaksi()（等同按 Enter）往下；選擇題對話則取消。
JS_DISMISS = """() => {
    const g = globalThis.__pwGame, d = g?.dialog;
    // 沒有對話框、但開著擋住行動的展示畫面（例：打贏道館後的「取得徽章」畫面 LayarLencana；
    // 全服公告 GvG 冠軍頒獎台 LayarPodiumGvg —— 2026-12-06 在聯盟裡跳出來，角色走不動、劇情卡住）→ 關掉
    const L = g?.layarAktif;
    if (!d?.terbuka && L && /Lencana|Hasil|Kabar|Evolusi|Hadiah|Podium/.test(L.constructor?.name || '')) {
        try { if (typeof L.tutup === 'function') L.tutup(g); else L.kembali?.(g); } catch (e) { return false; }
        return true;
    }
    if (!d?.terbuka) return false;
    // 升級想學新招但已經有 4 招（g.lupaJurus）：新招比最弱的招強就學（忘掉最弱的；回復招式保留），否則放棄。
    // 用遊戲自己的流程：yakinLupaJurus(要忘的格) → 「YA」；放棄：tanyaBerhentiJurus() → 「YA」
    if (g.lupaJurus?.mon) {
        const {mon: m, id} = g.lupaJurus, D = g.data;
        // 最優解：5 種組合（忘掉 4 招其中一招、或不學）各算「整組 4 招」的分數，選最高的。
        //   進化要的招式 5000（絕對保留）、回復招式 1000、捕捉用的狀態招式（毒粉／麻痺粉／催眠粉）1000、其他狀態 5；
        //   攻擊招式＝威力×係數×本系×命中（和 Auto 的評分一樣），吸取類 ×1.3；同屬性只有最強的那招算滿分，其他 ×0.4
        const evoJurus = new Set((D.spesies(m.dex)?.evolusi || []).filter(e => e.jurus).map(e => e.jurus));
        const nilai = jid => {
            const j = D.dataJurus(jid);
            if (!j) return {v: 0};
            if (evoJurus.has(jid)) return {v: 5000};
            const ef = j.efek || [];
            if (ef.some(e => e.jenis === 'pulih' || e.jenis === 'istirahat')) return {v: 1000};
            if (!j.power || j.kat === 'status') {
                // 捕捉用的狀態招式（麻痺粉／毒粉／催眠粉…）跟回復招式一樣絕對保留，不看命中率（使用者定的：
                // 攻擊招式不用 4 招都是，留一招讓目標麻痺／中毒，抓寶可夢比較好抓）
                const tangkap = ef.some(e => e.jenis === 'status' && ['psn', 'tox', 'par', 'slp'].includes(e.status) && (e.peluang ?? 100) >= 100);
                return {v: tangkap ? 1000 : 5};
            }
            let v = j.power * (j.pengali ?? 1) * (m.tipe.includes(j.tipe) ? 1.5 : 1) * Math.min(1, (j.akurasi || 100) / 100);
            if (ef.some(e => e.jenis === 'serap')) v *= 1.3;
            if (ef.some(e => e.jenis === 'amuk')) v *= 0.6;     // 花瓣舞／大鬧一番：用完自己混亂
            if (ef.some(e => e.jenis === 'rekoil')) v *= 0.85;  // 反作用傷害
            if (j.diam > 0) v *= 0.6;                           // 破壞光線：用完要休息
            return {v, tipe: j.tipe};
        };
        const skorSet = ids => {
            const ns = ids.map(nilai), best = {};
            for (const n of ns) if (n.tipe) best[n.tipe] = Math.max(best[n.tipe] || 0, n.v);
            const dipakai = {};
            return ns.reduce((s, n) => {
                if (!n.tipe) return s + n.v;
                const full = !dipakai[n.tipe] && n.v === best[n.tipe];
                if (full) dipakai[n.tipe] = true;
                return s + (full ? n.v : n.v * 0.4);
            }, 0);
        };
        let worst = -1, bestSkor = skorSet(m.jurus);                       // -1 ＝ 不學（維持原本 4 招）
        m.jurus.forEach((_, i) => { const ids = [...m.jurus]; ids[i] = id; const s = skorSet(ids); if (s > bestSkor) { bestSkor = s; worst = i; } });
        const belajar = worst >= 0;
        const lupaNama = belajar ? D.dataJurus(m.jurus[worst])?.nama : null;
        globalThis.__pwLearn = {mon: m.nama, baru: D.dataJurus(id)?.nama, lupa: lupaNama};
        try {
            if (!d.selesaiKetik || !d.memilih) { d.lanjut(); return true; }   // 文字還在打：先打完
            const l = (d.pilihan?.daftar || []).map(s => String(s?.teks ?? s));
            const teks = JSON.stringify(d.halaman || '');
            if (l.length === m.jurus.length + 1) {                         // 「要忘記哪個招式？」選單（最後一個是「不學」）
                globalThis.__pwLearnZh = belajar ? l[worst] : null;         // 選單上是中文招式名，確認畫面用它比對
                d.pilih(belajar ? worst : m.jurus.length);
            } else if (/確定|Yakin/.test(teks)) {                           // 「會忘記 X 並學會 Y。確定嗎？」
                const zh = globalThis.__pwLearnZh;
                d.pilih(belajar && zh && (teks.includes(zh) || teks.includes(lupaNama)) ? 0 : 1);  // 不是要忘的那招就取消重選
            } else if (/放棄|Berhenti/.test(teks)) {                        // 「要放棄學習 Y 嗎？」
                d.pilih(belajar ? 1 : 0);
            } else {
                d.pilih(d.pilihan?.kursor ?? 0);
            }
        } catch (e) { return false; }
        return true;
    }
    try { if (d.memilih) d.batal?.(); else g.interaksi(); } catch (e) { return false; }
    return true;
}"""

JS_TARGET_STATE = """() => {
    const g = globalThis.__pwGame, n = globalThis.__pwTarget;
    if (!n) return {gone: true};
    const inList = (g.spawn.daftar || []).includes(n);
    return {
        // 注意：被打倒的寶可夢 status 也會變 'selesai'，所以「抓到」只看丟球結果 hasil.berhasil
        inList, status: n.status ?? null, aktif: !!n.aktif, ditangkap: !!n.ditangkap,
        tersembunyi: !!n.tersembunyi, hp: n.mon?.hp ?? null,
        throwing: !!g.tangkap && g.tangkap.liar === n,
        dialog: !!g.dialog?.terbuka,
        lain: !!g.liarBersama?.terkunci?.(n),  // 別的玩家開始打牠了，丟球會被拒絕
        hasil: g.tangkap && g.tangkap.liar === n ? {berhasil: !!g.tangkap.hasil?.berhasil, meleset: !!g.tangkap.hasil?.meleset} : null,
        popup: (() => { try { return g.popup?.teks ?? g.popup?.pesan ?? null; } catch (e) { return null; } })(),
    };
}"""


# ── 操作 ──────────────────────────────────────────────────────────────────────

def auto_on(page) -> bool:
    return page.evaluate("() => !!globalThis.__pwGame?.auto?.aktif")


# 開著的展示畫面（JS_DISMISS 會關的那幾種，沒有對話框時）：回傳類別名稱
JS_SHOW_SCREEN = """() => { const g = globalThis.__pwGame, L = g?.layarAktif;
    if (g?.dialog?.terbuka || !L) return null;
    const n = L.constructor?.name || '';
    // 進化畫面不關（動畫還沒播完會中斷進化）
    return /Lencana|Hasil|Kabar|Hadiah|Podium/.test(n) ? n : null; }"""


def dismiss_dialogs(page, max_steps: int = 15) -> int:
    """把開著的對話框一頁一頁關掉，回傳按了幾次。"""
    n = 0
    while n < max_steps and page.evaluate(JS_DISMISS):
        n += 1
        time.sleep(0.5)
    return n


_way_check = [0.0]


def catch_shiny_on_way(page) -> bool:
    """走路途中（劇情、回中心、買東西、回練功地、換練等地）看到閃光就停下來抓，抓完 Auto 維持原狀、繼續走。
    監測自己在走路時主迴圈停著，沒有這個的話路上的閃光會錯過。每秒最多掃一次。有處理回傳 True。"""
    if time.time() - _way_check[0] < 1.0:
        return False
    _way_check[0] = time.time()
    try:
        scan = page.evaluate(JS_SCAN, {"radius": SCAN_RADIUS})
    except PWError:
        return False
    if not scan.get("ok"):
        return False
    for t in scan["shiny"]:
        if scan["batasMaks"] is not None and t["lv"] > scan["batasMaks"]:
            continue
        log(f"走路途中看到閃光 {t['nama']} Lv{t['lv']}，停下來抓")
        return handle_target(page, t, False, auto_after=False) != "別的程式正在抓"
    return False


def handle_learn(page) -> None:
    """處理「學新招／忘記哪個招式」（JS_DISMISS 裡的最優解），並寫紀錄。"""
    was_auto = auto_on(page)
    for _ in range(25):
        if not page.evaluate("() => !!globalThis.__pwGame?.lupaJurus?.mon"):
            break
        page.evaluate(JS_DISMISS)
        time.sleep(0.6)
    dismiss_dialogs(page)  # 「1, 2, 和……噗！」等後續對話
    r = page.evaluate("() => globalThis.__pwLearn || null")
    if r:
        log(f"學新招：{r['mon']} " + (f"忘記 {r['lupa']}，學會 {r['baru']}" if r.get("lupa") else f"不學 {r['baru']}（原本 4 招比較好）"))
        page.evaluate("() => { globalThis.__pwLearn = null; }")
    if was_auto and not auto_on(page):
        set_auto(page, True)


CATCH_LOCK = os.path.join(HERE, "catch.lock")
CATCH_LOCK_MAX = 180  # 鎖最多有效幾秒（程式當掉留下的舊鎖不會永遠擋住）


def catch_lock(on: bool) -> None:
    """監測在抓閃光／圖鑑目標時上鎖：其他程式（劇情、練等規劃、買東西）不開 Auto、不移動角色。"""
    for _ in range(10):  # 別的程式剛好在讀鎖檔時（Windows）寫入／刪除會失敗：重試幾次
        try:
            if on:
                with open(CATCH_LOCK, "w", encoding="utf-8") as f:
                    f.write(f"{os.getpid()} {time.time()}")
            elif os.path.exists(CATCH_LOCK):
                os.remove(CATCH_LOCK)
            return
        except OSError:
            time.sleep(0.2)


def catch_lock_acquire() -> bool:
    """搶捕捉鎖（建立檔案是原子動作）：監測和劇情／走路的程式同時看到同一隻閃光時，只有一個去抓。
    自己已經拿著、或舊鎖失效（超過 CATCH_LOCK_MAX 秒、程式已結束）都算拿到。"""
    for _ in range(3):
        try:
            fd = os.open(CATCH_LOCK, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, f"{os.getpid()} {time.time()}".encode())
            os.close(fd)
            return True
        except FileExistsError:
            try:
                with open(CATCH_LOCK, encoding="utf-8") as f:
                    pid, ts = f.read().split()
                pid, ts = int(pid), float(ts)
            except (OSError, ValueError):
                time.sleep(0.2)  # 對方剛建立、還沒寫完
                continue
            if pid == os.getpid():
                return True
            if time.time() - ts > CATCH_LOCK_MAX or not _pid_alive(pid):
                try:
                    os.remove(CATCH_LOCK)
                except OSError:
                    time.sleep(0.2)
                continue
            return False
        except OSError:
            time.sleep(0.2)
    return False


def wait_catch_lock() -> None:
    """別的程式正在抓寶可夢（catch.lock）就等它抓完，最多 CATCH_LOCK_MAX 秒。"""
    t0 = time.time()
    while time.time() - t0 < CATCH_LOCK_MAX:
        try:
            with open(CATCH_LOCK, encoding="utf-8") as f:
                pid, ts = f.read().split()
            if int(pid) == os.getpid() or time.time() - float(ts) > CATCH_LOCK_MAX:
                return
        except (OSError, ValueError):
            return
        time.sleep(1)


SCRIPT_LOCK = os.path.join(HERE, "script.lock")


class script_lock:
    """劇情（story_step --go）、練等規劃（train_plan --go）、return_spot --go/--heal/--shop 執行期間上鎖：
    監測只抓閃光、處理學新招，不跑回中心／買東西／重算練等地／自動開 Auto，避免兩個程式搶著操作。
    拿鎖前先等別的程式（監測正在回中心、買東西…）放掉鎖，最多 wait 秒：以前直接蓋掉鎖檔，
    2026-12-04 監測回中心走到一半時另一個腳本開始走路，兩邊搶著操作，在交叉市卡了 6 分鐘。"""

    def __init__(self, wait: float = 600):
        self.wait = wait

    def __enter__(self):
        t0 = time.time()
        while script_busy() and time.time() - t0 < self.wait:
            time.sleep(2)
        try:
            with open(SCRIPT_LOCK, "w", encoding="utf-8") as f:
                f.write(str(os.getpid()))
        except OSError:
            pass
        return self

    def __exit__(self, *exc):
        # 先讀完、關檔再刪：Windows 不能刪除還開著的檔案（舊版在 with open 裡面刪，永遠刪不掉，
        # 監測自己走過一趟之後鎖就一直留著它的 PID，劇情腳本等 10 分鐘後放棄）。
        # 別的程式剛好在讀鎖檔時也會刪不掉，所以重試幾次
        for _ in range(10):
            try:
                with open(SCRIPT_LOCK, encoding="utf-8") as f:
                    mine = f.read().strip() == str(os.getpid())
                if mine:
                    os.remove(SCRIPT_LOCK)
                return False
            except FileNotFoundError:
                return False
            except (OSError, ValueError):
                time.sleep(0.2)
        return False


def script_busy() -> bool:
    """別的程式（不是自己）持有腳本鎖、而且還活著。"""
    try:
        with open(SCRIPT_LOCK, encoding="utf-8") as f:
            pid = int(f.read().strip())
    except (OSError, ValueError):
        return False
    return pid != os.getpid() and _pid_alive(pid)


# 直接呼叫遊戲的 Auto 開關（V 鍵也是呼叫這兩個函式）。只靠按 V 的話，鍵盤焦點不在遊戲畫面時按了沒反應：
# 2026-12-04 閃光隆隆石、閃光地鼠都因為「無法關閉 Auto」被出戰寶可夢打倒。
#   關：auto.berhenti() 沒有任何條件，一定關得掉
#   開：auto.mulai() 要在沒有畫面開著、沒在走路、不在訓練家對戰時才會開（和按 V 一樣）
JS_SET_AUTO = """(want) => {
    const a = globalThis.__pwGame?.auto;
    if (!a) return false;
    if (!!a.aktif === want) return true;
    try { want ? a.mulai({diam: true}) : a.berhenti('Dimatikan'); } catch (e) {}
    return !!a.aktif === want;
}"""


def set_auto(page, want: bool, tries: int = 10) -> bool:
    if want:
        wait_catch_lock()  # 別的程式正在抓寶可夢時開 Auto，出戰寶可夢會把目標（閃光！）打倒
    for _ in range(tries):
        if auto_on(page) == want:
            return True
        dismiss_dialogs(page)  # 對話框開著時開不了
        if page.evaluate(JS_SET_AUTO, want):
            return True
        page.keyboard.press("v")  # 備用
        time.sleep(1.5)
    return auto_on(page) == want


def choose_ball(page, bola: dict, order: list[str] = BALL_ORDER) -> str | None:
    want = next((b for b in order if (bola or {}).get(b, 0) > 0), None)
    if not want:
        return None
    for _ in range(15):
        if page.evaluate("() => globalThis.__pwGame.jenisBola") == want:
            return want
        page.keyboard.press("n")
        time.sleep(0.4)
    cur = page.evaluate("() => globalThis.__pwGame.jenisBola")
    return cur if cur != "master" and (bola or {}).get(cur, 0) > 0 else None


def restore_ball(page, ball: str | None) -> None:
    """把選用的球種切回原本的（按 N 輪換）。"""
    if not ball:
        return
    for _ in range(15):
        if page.evaluate("() => globalThis.__pwGame.jenisBola") == ball:
            return
        page.keyboard.press("n")
        time.sleep(0.4)


def recall_companion(page) -> str:
    """戰鬥中就把出戰寶可夢叫回，避免牠把閃光打倒。"""
    r = page.evaluate(JS_RECALL)
    if r == "recalled":
        log("  已叫回出戰寶可夢（避免把目標打倒）")
    return r


def wait_ready(page, timeout: float = 6.0) -> None:
    """等玩家停下來、沒有畫面開著，按 B 才不會被忽略。"""
    t0 = time.time()
    while time.time() - t0 < timeout:
        dismiss_dialogs(page)
        rd = page.evaluate(JS_READY)
        if not (rd["sibuk"] or rd["gerak"]):
            return
        time.sleep(0.2)


def release_companion(page) -> None:
    """解除「叫回」，讓 Auto 開回後寶可夢可以照常戰鬥。"""
    page.evaluate("() => { const p = globalThis.__pwGame?.pendamping; if (p?.dipanggil) p.dipanggil = false; }")


def screenshot(page, tag: str) -> str:
    os.makedirs(SHOT_DIR, exist_ok=True)
    path = os.path.join(SHOT_DIR, f"{datetime.now():%Y%m%d_%H%M%S}_{tag}.png")
    try:
        page.screenshot(path=path)
    except PWError:
        pass
    return path


def try_catch(page, target: dict, dry_run: bool, mode: dict = MODES["shiny"]) -> str:
    """對目標丟球直到抓到、牠離開、球用完或達上限。回傳結果文字。"""
    def gone_reason(st: dict) -> str | None:
        if st.get("gone") or not st.get("inList") or st.get("status") in ("selesai", "hilang"):
            return "牠被打倒了" if st.get("hp") == 0 else "牠已離開或消失"
        if st.get("lain") and not st.get("throwing"):
            return "別的玩家正在打牠，放棄"
        return None

    shot_taken = [not mode["shots"]]
    for attempt in range(1, mode["throws"] + 1):
        if not page.evaluate(JS_LOCK):
            return gone_reason(page.evaluate(JS_TARGET_STATE)) or "找不到目標"
        why = gone_reason(page.evaluate(JS_TARGET_STATE))
        if why:
            return why

        scan = page.evaluate(JS_SCAN, {"radius": 999})
        ball = choose_ball(page, scan.get("bola"), mode["balls"])
        if not ball:
            return "沒有可用的球（不使用大師球）"
        if not page.evaluate(JS_LOCK):
            return gone_reason(page.evaluate(JS_TARGET_STATE)) or "找不到目標"

        if dry_run:
            st = page.evaluate(JS_TARGET_STATE)
            log(f"[dry-run] 已鎖定 {target['nama']}（HP {st.get('hp')}），選用 {ball} ball，不丟球")
            return "dry-run（未丟球）"

        recall_companion(page)
        wait_ready(page)
        log(f"第 {attempt} 次丟球：{ball} ball → {target['nama']} Lv{target['lv']}")
        page.keyboard.press("b")

        # 等丟球動畫開始（目標太遠時遊戲會先走過去）。B 被忽略時（移動中／忙碌）每 3 秒重按一次
        hasil, st, rd = None, {}, {}
        t0 = last_b = time.time()
        while time.time() - t0 < THROW_START_TIMEOUT:
            st = page.evaluate(JS_TARGET_STATE)
            if st.get("throwing"):
                hasil = st.get("hasil") or {}
                break
            if gone_reason(st):
                return gone_reason(st)
            dismiss_dialogs(page)
            rd = page.evaluate(JS_READY)
            if time.time() - last_b >= 3 and not (rd["sibuk"] or rd["gerak"] or rd["dekati"]):
                recall_companion(page)
                page.evaluate(JS_LOCK)
                page.keyboard.press("b")
                last_b = time.time()
            time.sleep(0.2)
        if hasil is None:
            log(f"  {THROW_START_TIMEOUT}s 內沒有開始丟球，訊息：{st.get('popup')}，狀態：{rd}")
            if not mode["shots"]:  # 圖鑑目標（不是閃光）：丟不到就換下一隻，不浪費時間
                return "丟不到（太遠或走不過去）"
            continue
        if not shot_taken[0]:
            shot_taken[0] = True
            log(f"  截圖：{screenshot(page, 'throw')}")

        # 等動畫結束。沒抓到時遊戲會跳對話框，要關掉丟球狀態才會結束，所以一出現就結束等待
        t0 = time.time()
        while time.time() - t0 < CATCH_ANIM_TIMEOUT:
            st = page.evaluate(JS_TARGET_STATE)
            if not st.get("throwing") or st.get("dialog"):
                if st.get("hasil"):
                    hasil = st["hasil"]
                break
            time.sleep(0.3)
        time.sleep(0.5)
        dismiss_dialogs(page)  # 沒抓到時會跳對話框，不關掉的話遊戲會卡住
        st = page.evaluate(JS_TARGET_STATE)
        # 丟球結果為成功；或丟完後牠消失且 HP > 0（被抓走而不是被打倒）
        if hasil.get("berhasil") or (gone_reason(st) and (st.get("hp") or 0) > 0):
            return "捕捉成功"
        log("  沒丟中" if hasil.get("meleset") else "  沒抓到（掙脫）")
        time.sleep(1.0)
    return f"丟了 {mode['throws']} 次仍未抓到"


# 圖鑑目標的事前準備：Auto 關閉＋鎖定時，出戰寶可夢會自己用普通攻擊（威力 18、無屬性）打被鎖定的目標
JS_PREP_STATE = """() => {
    const g = globalThis.__pwGame, n = globalThis.__pwTarget, p = g.pendamping;
    if (!n || !n.mon) return {gone: true};
    let est = 0;
    try { est = g.auto.perkiraanDmg(p, n); } catch (e) {}   // 普通攻擊的預估最大傷害（遊戲 Auto 用的同一個函式）
    return {gone: !(g.spawn.daftar || []).includes(n) || !(n.mon.hp > 0),
            hp: n.mon.hp, maks: n.mon.stat?.hp || 1, status: n.mon.status || null,
            imun: (n.mon.tipe || []).some(t => t === 'poison' || t === 'steel'),
            dalam: !!g.tarung?.liar?.has?.(n) && p?.target === n,
            lain: !!g.liarBersama?.terkunci?.(n), est};
}"""

# 對目標放狀態招式：用遊戲的出招指令（等同按那一格的技能鍵）。指令會讓出戰寶可夢
# 先攻擊玩家鎖定的目標（pilihanSerang → serang），走到射程內再放招。
# 依序用出戰寶可夢會的：麻痺粉（不扣血，不會把目標毒倒）→ 毒粉 → 催眠粉 → 催眠術 → 唱歌；目標免疫的跳過
# （和遊戲 Auto 的判斷一樣：電系不會麻痺、毒／鋼系不會中毒）
STATUS_MOVES = {78: "麻痺粉", 77: "毒粉", 79: "催眠粉", 95: "催眠術", 47: "唱歌"}
JS_POISON = """() => {
    const g = globalThis.__pwGame, n = globalThis.__pwTarget, T = g.tarung;
    if (!n) return 'no-target';
    if (g.sasaran?.liar !== n) g.sasaran.kunci(g, n);
    const p = T.kita || g.pendamping;
    if (!p) return 'no-companion';
    const tipe = n.mon?.tipe || [];
    const urut = [78, 77, 79, 95, 47];
    const imun = {78: ['electric'], 77: ['poison', 'steel'], 79: [], 95: [], 47: []};
    const punya = (T.statusJurus(p) || []).filter(x => urut.includes(x.id));
    if (!punya.length) return 'no-move';
    const s = urut.map(id => punya.find(x => x.id === id))
        .find(x => x && !imun[x.id].some(t => tipe.includes(t)));
    if (!s) return 'imun';
    if (!s.siap) return 'not-ready';
    const r = T.perintah(s.slot);
    return r?.ok ? 'ok:' + s.id : 'fail:' + (r?.pesan || '');
}"""

# 讓出戰寶可夢開始攻擊鎖定的目標（不會中毒的目標用；之後是自動的普通攻擊）
JS_ENGAGE = """() => {
    const g = globalThis.__pwGame, n = globalThis.__pwTarget;
    if (!n) return 'no-target';
    if (g.sasaran?.liar !== n) g.sasaran.kunci(g, n);
    try { g.tarung.serang(n); return 'ok'; } catch (e) { return 'error:' + e; }
}"""

JS_ANTRI = "() => !!(globalThis.__pwGame.tarung?.kita || globalThis.__pwGame.pendamping)?.antri"


def prepare_dex(page, target: dict, lead_lv: int) -> str | None:
    """丟球前先讓目標中毒（捕捉率 ×1.5）；等級差 10～19 時再用普通攻擊打到一半血（×2）。
    回傳放棄的原因（目標跑掉、被別人搶），沒事回傳 None。最後一定把出戰寶可夢叫回再丟球。"""
    gap = lead_lv - target["lv"]
    weaken = gap < DEX_POISON_ONLY_GAP
    release_companion(page)          # 解除叫回，讓出戰寶可夢去打鎖定的目標
    page.evaluate(JS_LOCK)
    time.sleep(0.5)
    st = page.evaluate(JS_PREP_STATE)
    if st.get("gone"):
        return "牠已離開或被打倒"
    if st.get("lain"):
        return "別的玩家正在打牠，放棄"
    # 1. 麻痺／中毒／睡著（捕捉率提高；這些粉命中 75%，最多放 2 次）。指令下了之後出戰寶可夢會走過去放
    r = None
    if not st["status"]:
        for _ in range(2):
            t1 = time.time()
            r = page.evaluate(JS_POISON)
            while time.time() - t1 < 6 and r == "not-ready":
                time.sleep(0.3)
                r = page.evaluate(JS_POISON)
            if r in ("no-move", "imun"):
                break
            # 等招式放出去（排隊中的招式清掉）或中毒
            t1 = time.time()
            while time.time() - t1 < 10:
                st = page.evaluate(JS_PREP_STATE)
                if st.get("gone") or st["status"] or not page.evaluate(JS_ANTRI):
                    break
                time.sleep(0.2)
            time.sleep(0.8)
            st = page.evaluate(JS_PREP_STATE)
            if st.get("gone") or st["status"]:
                break
        jurus = STATUS_MOVES.get(int(r.split(":")[1]), "狀態招式") if str(r).startswith("ok:") else "狀態招式"
        if r == "no-move":
            log("  出戰寶可夢沒有麻痺粉／毒粉／催眠粉／催眠術，跳過")
        elif r == "imun":
            log("  牠對出戰寶可夢的狀態招式免疫，跳過")
        else:
            got = {"par": "麻痺了", "psn": "中毒了", "tox": "中毒了", "slp": "睡著了"}.get(st.get("status"))
            log(f"  {jurus}：{got or '沒中（' + str(r) + '）'}")
    if weaken and not st.get("status") and not st.get("gone"):
        page.evaluate(JS_ENGAGE)     # 沒放成功狀態招式：直接讓出戰寶可夢開始打
    # 2. 等級差 10～19：普通攻擊打到一半血；下一下可能打倒時就停
    if weaken and not st.get("gone"):
        t1 = time.time()
        while time.time() - t1 < 25:
            st = page.evaluate(JS_PREP_STATE)
            if st.get("gone") or st["hp"] <= st["maks"] * DEX_WEAKEN_TO or st["est"] >= st["hp"]:
                break
            time.sleep(0.1)
        if not st.get("gone"):
            log(f"  打到 HP {st['hp']}/{st['maks']}（{st['hp'] * 100 // max(1, st['maks'])}%）")
    recall_companion(page)
    if st.get("gone"):
        return "牠被打倒了" if (st.get("hp") or 0) <= 0 else "牠已離開或消失"
    return None


def handle_target(page, target: dict, dry_run: bool, kind: str = "shiny", lead_lv: int = 0,
                  auto_after: bool = True) -> str:
    """抓一隻目標。auto_after=True：結束後一定把 Auto 開回來（監測練等中）；
    False：Auto 回到原本的狀態（走路途中抓閃光，Auto 本來就關著，不要自己打開）。"""
    mode = MODES[kind]
    # 先搶捕捉鎖：監測和走路的程式可能同時看到同一隻閃光
    if not catch_lock_acquire():
        return "別的程式正在抓"
    page.evaluate(JS_PICK, [target["idx"], target.get("dex"), target.get("x"), target.get("y")])
    need = f"，已有 {target['punya']}／需要 {target['butuh']} 隻" if "butuh" in target else ""
    log(f"★ 發現{mode['label']}目標：{target['nama']} (#{target['dex']}) Lv{target['lv']}，距離 {target['jarak']} 格{need}")
    was_auto = auto_on(page)
    prev_ball = page.evaluate("() => globalThis.__pwGame.jenisBola")
    result = "未知"
    try:
        if was_auto:
            log("  已關閉 Auto" if set_auto(page, False) else "  ⚠ 無法關閉 Auto，仍嘗試丟球")
        why = None
        if kind in ("dex", "quest") and lead_lv and not dry_run:
            # 圖鑑目標：先讓牠中毒、必要時打到一半血（見 prepare_dex），再叫回丟球
            why = prepare_dex(page, target, lead_lv)
        else:
            # 閃光：先叫回再鎖定（Auto 關閉時鎖定會讓出戰寶可夢優先攻擊牠，閃光不冒險）
            recall_companion(page)
            page.evaluate(JS_LOCK)
        # 截圖約要 5 秒，改在開始丟球後才截（見 try_catch）
        result = why or try_catch(page, target, dry_run, mode)
    except PWError as e:
        result = f"錯誤：{e}"
    finally:
        catch_lock(False)
        # 不論結果，都要把 Auto 開回來
        try:
            page.evaluate("""() => {
                const g = globalThis.__pwGame, n = globalThis.__pwTarget;
                if (n) n.__pwTried = true;
                if (g?.sasaran?.liar === n) g.sasaran.lepas('lepas');  // 解除鎖定
                globalThis.__pwTarget = null;
            }""")
            release_companion(page)
            dismiss_dialogs(page)
            restore_ball(page, prev_ball)
            if auto_after or was_auto:
                ok = set_auto(page, True)
                _auto_pending[0] = not ok  # 沒開回的話，主迴圈會每 30 秒再試
                log(f"  結果：{result}；Auto {'已開回' if ok else '⚠ 無法開回（請手動按 V）'}")
            else:
                log(f"  結果：{result}；繼續走")
            if mode["shots"]:
                log(f"  截圖：{screenshot(page, 'after')}")
        except PWError as e:
            _auto_pending[0] = True  # 主迴圈會每 30 秒再試著開回
            log(f"  ⚠ 開回 Auto 時發生錯誤，稍後重試：{str(e).splitlines()[0]}")
    return result


# ── 主迴圈 ────────────────────────────────────────────────────────────────────

_auto_pending = [False]   # 抓完後 Auto 還沒成功開回
_dex_cooldown: dict[int, float] = {}  # 圖鑑目標沒抓到 → 這個種類暫停到某個時間
_dex_last = [0.0]                     # 上次圖鑑捕捉結束的時間（DEX_GAP 用）
SHOP_RETRY = 1800                     # 買球失敗（錢不夠、走不到商店）後隔多久再試
_evo_at = [time.time() + 60]          # 下次檢查後排隊員進化的時間
_busy_was = [False]                   # 上一輪看到的腳本鎖狀態（變化時寫紀錄）
_shop_retry = [0.0]
DEX_COOLDOWN = 600
_auto_retry_at = [0.0]
PLAN_INTERVAL = 1800      # 每隔多久重算一次最佳練等地／出戰寶可夢
PLAN_MARGIN = 1.25        # 最佳方案比目前好這麼多倍才換（避免換來換去）
_plan_at = [time.time() + 120]


AWAKE_EVERY = 30          # 每隔幾秒檢查遊戲有沒有被 Chrome 降速
AWAKE_MIN_RATIO = 0.3     # 遊戲時間前進速度低於現實的這個比例＝被降速（背景分頁、視窗縮小）
_awake = {"t": 0.0, "w": None, "slow": 0}


def keep_awake(ctx, page) -> None:
    """Chrome 在遊戲分頁不是前景（開了別的分頁）或視窗縮小時，會把畫面更新降到每秒 1～2 幀，遊戲幾乎停止。
    連續兩次量到遊戲時間走得太慢，就把視窗還原、把遊戲分頁切回前景。丟球動畫時遊戲時間也會暫停，所以要連續兩次才動作。"""
    now = time.time()
    if now - _awake["t"] < AWAKE_EVERY:
        return
    # 不在遊戲世界裡（標題畫面、登出、斷線）時遊戲時間本來就不走，不算被降速
    w = page.evaluate("""() => { const g = globalThis.__pwGame;
        return !g || g.layarJudul?.terbuka || !g.jaringan || g.jaringan.status === 'mati' || !g.tim?.length
            ? null : g.waktuGame ?? null; }""")
    t_prev, w_prev = _awake["t"], _awake["w"]
    _awake.update(t=now, w=w)
    if w is None or w_prev is None or not t_prev:
        return
    ratio = (w - w_prev) / 1000 / max(1e-6, now - t_prev)
    if ratio >= AWAKE_MIN_RATIO:
        _awake["slow"] = 0
        return
    _awake["slow"] += 1
    if _awake["slow"] < 2:
        return
    _awake["slow"] = 0
    try:
        cdp = ctx.new_cdp_session(page)
        win = cdp.send("Browser.getWindowForTarget")
        state = win.get("bounds", {}).get("windowState")
        if state == "minimized":
            cdp.send("Browser.setWindowBounds", {"windowId": win["windowId"], "bounds": {"windowState": "normal"}})
        page.bring_to_front()
        log(f"⚠ 遊戲被 Chrome 降速（速度 {ratio:.0%}，視窗 {state}）：已還原視窗並把遊戲分頁切回前景")
    except PWError as e:
        log(f"⚠ 遊戲被降速，但切回前景失敗：{str(e).splitlines()[0]}")
    _awake.update(t=time.time(), w=page.evaluate("() => globalThis.__pwGame?.waktuGame ?? null"))


IDLE_TRAIN = 600          # 角色 Auto 關著、站著不動超過這麼久（秒）＝掛機閒置 → 去練等
_idle = {"key": None, "since": 0.0}

JS_IDLE = """() => { const g = globalThis.__pwGame, p = g?.pemain;
    if (!g || !p || g.layarJudul?.terbuka || !g.jaringan || g.jaringan.status === 'mati' || !g.tim?.length) return null;
    return {peta: g.peta?.nama, x: p.x, y: p.y, auto: !!g.auto?.aktif, tarung: !!(g.tarung?.aktif || g.tanding)}; }"""


def maybe_idle_train(page) -> None:
    """主線卡住、角色掛機（Auto 關著、10 分鐘沒移動也沒戰鬥）時，用最佳練等地＋出戰寶可夢去練等。"""
    s = page.evaluate(JS_IDLE)
    if not s or s["auto"] or s["tarung"]:
        _idle.update(key=None, since=0.0)
        return
    key = (s["peta"], s["x"], s["y"])
    if key != _idle["key"]:
        _idle.update(key=key, since=time.time())
        return
    if time.time() - _idle["since"] < IDLE_TRAIN:
        return
    _idle.update(key=None, since=0.0)
    if _farm["aktif"]:  # 支線任務收集中：回任務地圖，不去別的練等地
        log(f"掛機閒置超過 {IDLE_TRAIN // 60} 分鐘，回支線任務地圖")
        f = train_plan.farm(page)
        if f:
            with script_lock():
                train_plan.go_farm(page, log, set_auto, dismiss_dialogs, screenshot, f)
            return
    rows = train_plan.rank(page)
    if not rows:
        log("掛機閒置超過 10 分鐘，但找不到練等地，開 Auto 就地練")
        set_auto(page, True)
        return
    log(f"掛機閒置超過 {IDLE_TRAIN // 60} 分鐘（Auto 關著、沒移動），去練等")
    # 第 1 名走不到就換下一張地圖（最多 3 張）；都走不到、隊伍沒倒下、這裡有野生寶可夢 → 就地開 Auto。
    # 2026-12-05 18:40～20:46 華藍洞窟 1F 往 B1F 的出口一直走不過去，只試第 1 名，每 10 分鐘失敗一次、空等 2 小時。
    # 就地練的話，每 30 分鐘重算（maybe_replan）會再試著換回最佳練等地
    with script_lock():
        tried = []
        for plan in rows:
            if plan["peta"] in tried:
                continue
            tried.append(plan["peta"])
            if train_plan.go(page, log, set_auto, dismiss_dialogs, screenshot, plan):
                return
            if len(tried) >= 3:
                break
        st = return_spot._state(page) or {}
        if st.get("liar") and not st.get("pingsan") and st.get("ruang") != "pokecenter":
            return_spot.restore_lead(page, log, dismiss_dialogs)
            log(f"  前 {len(tried)} 名練等地都走不到，就地在 {st.get('judul')} 開 Auto（30 分鐘重算時再試著換過去）")
            set_auto(page, True)


FARM_CHECK = 60           # 每隔多久檢查一次「收集掉落物」的支線任務（秒）
_farm = {"at": 0.0, "aktif": False, "ada": None, "gagal": 0.0}


def maybe_quest_farm(page) -> bool:
    """支線任務要在某張地圖打野生寶可夢收集掉落物（例：晚上在蔚藍河道打貓頭夜鷹收集 3 個銳利鳥嘴）：
    時段對的時候把練等地固定在任務地圖，回傳 True（這段期間不重算練等地，否則會被換去評分更高的地方，
    2026-12-07 09:12、09:27 兩次把角色從任務地圖帶走）。時段不對（白天）或收集完就照常練等。"""
    if time.time() < _farm["at"]:
        return _farm["aktif"]
    _farm["at"] = time.time() + FARM_CHECK
    f = train_plan.farm(page)
    was = _farm["aktif"]
    _farm["aktif"] = bool(f and f["waktuOk"] and time.time() >= _farm["gagal"])
    if f and _farm["ada"] is not None and f["ada"] != _farm["ada"]:
        log(f"支線任務：{f['nama']} {f['ada']}/{f['jumlah']}")
    if was and not _farm["aktif"]:
        _plan_at[0] = 0  # 馬上重算，回最佳練等地
        if not f:
            log("支線任務：收集夠了（或任務結束），回最佳練等地；用 /poke-story 把道具交給 NPC")
        elif not f["waktuOk"]:
            log(f"支線任務：現在是{'白天' if f['fase'] == 'siang' else '晚上'}，目標不會出現，先回最佳練等地")
    _farm["ada"] = f["ada"] if f else None
    if not _farm["aktif"]:
        return False
    spot = return_spot.load_spot() or {}
    if spot.get("peta") != f["peta"]:
        with script_lock():
            ok = train_plan.go_farm(page, log, set_auto, dismiss_dialogs, screenshot, f)
        if not ok:
            _farm.update(aktif=False, gagal=time.time() + 1800)  # 走不到：30 分鐘內照常練等，之後再試
            _plan_at[0] = 0
    return _farm["aktif"]


def maybe_replan(page) -> None:
    """定期重算：有明顯更好的「出戰寶可夢＋練等地」就換過去（等級變了、學了新招都可能改變結果）。"""
    if time.time() < _plan_at[0]:
        return
    _plan_at[0] = time.time() + PLAN_INTERVAL
    rows = train_plan.rank(page)
    if not rows:
        return
    spot = return_spot.load_spot() or {}
    lead = (spot.get("lead") or {}).get("pribadi")
    party = page.evaluate(return_spot.JS_PARTY)
    cur_ti = next((m["i"] for m in party["tim"] if m["pribadi"] == lead), party["aktif"])
    cur = next((r for r in rows if r["peta"] == spot.get("peta") and r["ti"] == cur_ti), None)
    best = rows[0]
    if cur and (best["peta"], best["ti"]) == (cur["peta"], cur["ti"]):
        return
    if cur and best["skor"] < cur["skor"] * PLAN_MARGIN:
        return
    log(f"重算練等地：目前 {cur['nama'] + '＠' + cur['judul'] + ' 評分 ' + str(cur['skor']) if cur else '（不在排名內）'}，"
        f"最佳 {best['nama']}＠{best['judul']} 評分 {best['skor']}，換過去")
    with script_lock():
        train_plan.go(page, log, set_auto, dismiss_dialogs, screenshot, best)


def retry_auto(page) -> None:
    if not _auto_pending[0] or time.time() < _auto_retry_at[0]:
        return
    _auto_retry_at[0] = time.time() + 30
    if set_auto(page, True):
        _auto_pending[0] = False
        log("  Auto 已補開回")
        log(f"  截圖：{screenshot(page, 'auto_restored')}")

def run(dry_run: bool, any_target: bool, dex: bool = True, back: bool = True) -> None:
    log(f"監測啟動（dry_run={dry_run}, any={any_target}, 圖鑑捕捉={dex}, 回練功地={back}）")
    spot_watch = return_spot.Watcher()
    pot_checked = 0.0
    warned_lewat = False
    warned_balls = False
    warned_level = set()
    p = sync_playwright().start()
    browser = None
    try:
        while True:
            if os.path.exists(PID_FILE + ".stop"):
                os.remove(PID_FILE + ".stop")
                log("收到停止指令")
                return
            try:
                if browser is None or not browser.is_connected():
                    browser = p.chromium.connect_over_cdp(CDP_URL)
                ctx = browser.contexts[0]
                page = next((pg for pg in ctx.pages if "pokewonder" in pg.url), None)
                if page is None:
                    time.sleep(30)
                    continue
                page.set_viewport_size({"width": 1280, "height": 720})
                if not grab_game(ctx, page):
                    time.sleep(10)
                    continue
                scan = page.evaluate(JS_SCAN, {"radius": SCAN_RADIUS})
                if not scan.get("ok"):
                    time.sleep(5)
                    continue

                busy = script_busy()  # 劇情／練等規劃等腳本正在操作：不跑回中心、買東西、開 Auto
                if busy != _busy_was[0]:
                    _busy_was[0] = busy
                    log("偵測到劇情／練等腳本執行中，暫停回中心、買東西、圖鑑捕捉" if busy else "腳本結束，恢復自動處理")
                if not busy:
                    retry_auto(page)
                # 升級學新招（已有 4 招）的畫面一跳出來就處理，不然對話框開著角色不能動、Auto 停住
                if page.evaluate("() => !!globalThis.__pwGame?.lupaJurus?.mon"):
                    handle_learn(page)
                    continue
                # 擋住畫面的展示畫面（結算、徽章、公告…；不是對話框）：關掉。2026-12-07 世界王結算在世界王監測
                # 放棄等待（11:02）之後才跳出來，一直開到 12:04 才發現；查詢腳本還因此誤判成「伺服器排隊」
                name = page.evaluate(JS_SHOW_SCREEN)
                if name:
                    page.evaluate(JS_DISMISS)
                    log(f"關掉擋住畫面的 {name}")
                if time.time() - pot_checked > 300:  # 每 5 分鐘確認一次 Auto 只用便宜的藥
                    pot_checked = time.time()
                    return_spot.ensure_pot_limit(page, log)
                keep_awake(ctx, page)  # 遊戲分頁不在前景／視窗縮小時，Chrome 會把遊戲降速到幾乎停止
                # 被送回寶可夢中心（全倒、世界王傳回中心）→ 回復後走回練功地點開 Auto
                # 隊伍有寶可夢倒下 → 走去最近的寶可夢中心回復，再走回練功地點
                act = spot_watch.observe(page, scan["wb"]) if back and not busy and not dry_run else None
                if act:
                    trip = return_spot.go_back if act == "back" else return_spot.go_heal
                    with script_lock():  # 監測自己走路時也上鎖：劇情腳本會等它走完才開始
                        ok = trip(page, log, set_auto, dismiss_dialogs, screenshot)
                    if not ok:
                        spot_watch.failed()
                    continue
                # 支線任務要收集掉落物：時段對的時候練等地固定在任務地圖（不重算）
                farming = back and not busy and not dry_run and not scan["wb"] and maybe_quest_farm(page)
                # 定期重算最佳練等地（只在 Auto 開著、不在世界王、隊伍沒倒下時）
                if back and not busy and not dry_run and scan["auto"] and not scan["wb"] and not farming:
                    maybe_replan(page)
                # 後排隊員（拿學習裝置的）等級到了：換上場進化，再換回來（每 5 分鐘檢查）
                if back and not busy and not dry_run and scan["auto"] and not scan["wb"] and time.time() >= _evo_at[0]:
                    _evo_at[0] = time.time() + 300
                    if page.evaluate(return_spot.JS_EVO_CAND):
                        log("後排隊員可以進化了：暫時換上場等進化")
                        set_auto(page, False)
                        page.evaluate("() => { const t = globalThis.__pwGame.tarung; try { if (t?.aktif && !globalThis.__pwGame.tanding) t.panggil(); } catch (e) {} }")
                        t0 = time.time()
                        while time.time() - t0 < 60 and page.evaluate("() => !!globalThis.__pwGame.tarung?.aktif"):
                            time.sleep(1)
                        with script_lock():
                            return_spot.evolve_pending(page, log, dismiss_dialogs)
                        release_companion(page)
                        set_auto(page, True)
                        continue
                # 掛機閒置（Auto 關著、10 分鐘沒移動、沒戰鬥）→ 去練等
                if back and not busy and not dry_run and not scan["wb"]:
                    maybe_idle_train(page)
                # 精靈球（只剩保留給閃光的數量）或解麻藥不夠：去友好商店每次買 10 個，買完走回練功地
                if back and not busy and not dry_run and scan["auto"] and not scan["wb"] \
                        and not (scan.get("tim") or {}).get("pingsan") and time.time() >= _shop_retry[0] \
                        and return_spot.need_shop(page):
                    with script_lock():
                        shopped = return_spot.go_shop(page, log, set_auto, dismiss_dialogs, screenshot)
                    if not shopped:
                        _shop_retry[0] = time.time() + SHOP_RETRY
                    continue
                if not scan["lewatShiny"] and not warned_lewat:
                    log("⚠ Auto 設定「略過閃光」是關閉的：Auto 可能會把閃光打倒，建議在 Auto 設定的「其他」頁打開")
                    warned_lewat = True

                if any_target:
                    t = page.evaluate(JS_ANY_TARGET, {"radius": SCAN_RADIUS})
                    if t:
                        handle_target(page, t, dry_run)
                        log("測試完成，結束監測")
                        return
                handled = False
                for t in scan["shiny"]:
                    if scan["batasMaks"] is not None and t["lv"] > scan["batasMaks"]:
                        key = (t["dex"], t["x"], t["y"])
                        if key not in warned_level:
                            warned_level.add(key)
                            log(f"★ 發現閃光 {t['nama']} Lv{t['lv']}，但超過捕捉上限 Lv{scan['batasMaks']}，無法捕捉")
                            screenshot(page, "too_strong")
                        continue
                    handle_target(page, t, dry_run)
                    handled = True
                    break
                # 圖鑑：還沒有、也還沒登記的種類。只在 Auto 開著時抓（使用者手動玩時不插手）
                dex_targets = [t for t in scan["dexBaru"] if _dex_cooldown.get(t["dex"], 0) < time.time()]
                # 精靈球不夠就暫停圖鑑捕捉（留給閃光），只提醒一次
                poke_left = (scan.get("bola") or {}).get("poke", 0)
                if poke_left <= DEX_BALL_RESERVE:
                    if dex and not warned_balls:
                        log(f"⚠ 精靈球剩 {poke_left} 顆（保留 {DEX_BALL_RESERVE} 顆給閃光），暫停圖鑑捕捉；買球後會自動恢復")
                        warned_balls = True
                    dex_targets = []
                else:
                    warned_balls = False
                # 安全條件：出戰寶可夢 HP 夠、隊伍沒有倒下、離上次圖鑑捕捉夠久；目標比出戰寶可夢低至少 10 級
                lead = scan.get("tim") or {}
                safe = lead.get("hp", 0) >= lead.get("maks", 1) * DEX_MIN_HP and not lead.get("pingsan") \
                    and time.time() - _dex_last[0] >= DEX_GAP
                dex_targets = [t for t in dex_targets if lead.get("lv", 0) - t["lv"] >= DEX_MIN_LV_GAP]
                # 捕捉類支線任務的目標：關掉圖鑑捕捉（--no-dex）時也抓、精靈球不夠也抓（任務用高級球／超級球）
                misi = [t for t in scan["dexBaru"] if t.get("misi") and _dex_cooldown.get(t["dex"], 0) < time.time()
                        and lead.get("lv", 0) - t["lv"] >= DEX_MIN_LV_GAP]
                if misi:
                    dex_targets = misi
                # 世界王活動中不抓（wb_watch 會關 Auto 傳送過去，兩邊會互搶 Auto）
                if (dex or misi) and not busy and not handled and scan["auto"] and not scan["wb"] and dex_targets and safe:
                    t = dex_targets[0]
                    _dex_last[0] = time.time()
                    if t.get("misi"):
                        log(f"支線任務要抓的 {t['nama']} Lv{t['lv']}，距離 {t['jarak']} 格")
                    if handle_target(page, t, dry_run, "quest" if t.get("misi") else "dex", lead.get("lv", 0)) != "捕捉成功":
                        # 抓不到的種類（例如在水上走不過去）冷卻一陣子，免得 Auto 一直被關掉
                        _dex_cooldown[t["dex"]] = time.time() + DEX_COOLDOWN
                    _dex_last[0] = time.time()  # 從這次結束起算間隔
                time.sleep(1.0)
            except PWError as e:
                msg = str(e).splitlines()[0]
                if "Execution context was destroyed" not in msg and "Target closed" not in msg:
                    log(f"連線/頁面錯誤，稍後重試：{msg}")
                browser = None
                time.sleep(10)
    finally:
        log("監測結束")
        p.stop()  # 只斷線，不關瀏覽器


# ── 背景啟動 / 停止 ───────────────────────────────────────────────────────────

def _pid_alive(pid: int) -> bool:
    if os.name == "nt":
        # 用 Windows API 檢查，不要開 tasklist：背景程式每開一次子程式就會跳出一個 cmd 視窗
        import ctypes
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong()
        ok = k32.GetExitCodeProcess(h, ctypes.byref(code))
        k32.CloseHandle(h)
        return bool(ok) and code.value == 259  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _read_pid() -> int | None:
    try:
        with open(PID_FILE, encoding="utf-8") as f:
            pid = int(f.read().strip())
        return pid if _pid_alive(pid) else None
    except (OSError, ValueError):
        return None


def start(no_dex: bool = False, no_return: bool = False) -> None:
    pid = _read_pid()
    if pid:
        print(f"監測已在執行（PID {pid}）")
        return
    flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    cmd = [sys.executable, os.path.abspath(__file__), "--run"] + (["--no-dex"] if no_dex else []) \
        + (["--no-return"] if no_return else [])
    proc = subprocess.Popen(cmd, cwd=HERE,
                            creationflags=flags, stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
    with open(PID_FILE, "w", encoding="utf-8") as f:
        f.write(str(proc.pid))
    print(f"監測已在背景啟動（PID {proc.pid}），紀錄：{LOG_FILE}")


def stop() -> None:
    pid = _read_pid()
    if not pid:
        print("監測沒有在執行")
        return
    open(PID_FILE + ".stop", "w").close()  # 讓它自己收尾（斷線、寫紀錄）
    for _ in range(20):
        time.sleep(0.5)
        if not _pid_alive(pid):
            break
    else:
        subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True)
    if os.path.exists(PID_FILE + ".stop"):
        os.remove(PID_FILE + ".stop")
    print("監測已停止")


def status() -> None:
    pid = _read_pid()
    print(f"監測{'執行中（PID ' + str(pid) + '）' if pid else '沒有在執行'}")
    if os.path.exists(LOG_FILE):
        with open(LOG_FILE, encoding="utf-8") as f:
            lines = f.readlines()[-15:]
        print("最近紀錄：")
        print("".join(lines), end="")


def main() -> None:
    ap = argparse.ArgumentParser(description="閃光寶可夢監測＋自動捕捉")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--start", action="store_true", help="背景啟動")
    g.add_argument("--stop", action="store_true", help="停止")
    g.add_argument("--status", action="store_true", help="狀態與最近紀錄")
    g.add_argument("--run", action="store_true", help="前景執行")
    ap.add_argument("--dry-run", action="store_true", help="不丟球（測試用）")
    ap.add_argument("--any", action="store_true", help="把任何野生寶可夢當目標（測試用，處理一隻後結束）")
    ap.add_argument("--no-dex", action="store_true", help="不抓圖鑑未有的寶可夢（只抓閃光）")
    ap.add_argument("--no-return", action="store_true", help="被送回寶可夢中心時不自動走回練功地")
    args = ap.parse_args()
    if args.start:
        start(args.no_dex, args.no_return)
    elif args.stop:
        stop()
    elif args.status:
        status()
    else:
        run(args.dry_run, args.any, not args.no_dex, not args.no_return)


if __name__ == "__main__":
    main()
