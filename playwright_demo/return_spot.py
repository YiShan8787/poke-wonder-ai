"""回到練功地／回復：
- 隊伍有寶可夢倒下（還沒全倒）時，走到最近的寶可夢中心回復，再走回練功地點開 Auto（go_heal）。
- 被送回寶可夢中心時（全倒、世界王結束傳回中心），回復後走回上一個練功地點開 Auto（go_back）。

由 shiny_watch.py 的主迴圈呼叫（observe → 需要時 go_heal／go_back）；也可以單獨執行：
    python return_spot.py            # 顯示記住的練功地點與目前位置
    python return_spot.py --heal     # 現在就去最近的寶可夢中心回復，再走回練功地點
    python return_spot.py --go       # 現在就回復（在中心時）並走回練功地點

運作方式：
- 練功地點＝Auto 開著時的錨點（遊戲的 auto.titik：Auto 只在這一格附近打，玩家一移動 Auto 就停）。
  只記在有野生寶可夢的地圖，存在 train_spot.json。
- 「被送回中心」的判斷：在寶可夢中心裡且 Auto 開著（世界王傳回原地後被開回），或上一刻還在野外開 Auto、
  下一刻就在中心（全倒被送回）。使用者自己走進中心時 Auto 會先因為移動而停，不會觸發。
- 走路用方向鍵，每一步由遊戲的尋路 jalurKe 算；跨地圖的路線用地圖的出口（pintu/keluar 的 ke_map）做 BFS。
"""
import argparse
import json
import os
import sys
import time

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = os.path.dirname(os.path.abspath(__file__))
SPOT_FILE = os.path.join(HERE, "train_spot.json")
FAIL_COOLDOWN = 600      # 走不回去時，隔多久再試
HEAL_TRIES = 4           # 去中心回復時，走不過去（出口被擋）最多試幾次
HEAL_RETRY_SEC = 10
MAP_TIMEOUT = 180        # 每張地圖最多走幾秒
STUCK_STEPS = 15         # 連續幾步沒動就算卡住
FAINT_GRACE = 5          # 看到有寶可夢倒下後等幾秒（且不在戰鬥中）才出發去中心
BATTLE_WAIT = 60         # 出發前等目前的戰鬥結束最多幾秒
IDLE_GRACE = 15          # Auto 開在沒有野生寶可夢的地圖（城市）多久後走回練功地
RETREAT_HP = 0.25        # 練等用的出戰寶可夢 HP 低於這個比例就撤回寶可夢中心
BATTLE_HOOK = None       # 走路時遇到訓練家對戰的處理函式（story_step 設定；回傳 True＝處理了）
NO_PATH_WAIT = 8         # 尋路找不到路時持續重試幾秒才算走不到
# Auto 只准用這些藥（便宜的傷藥＋狀態藥）；厲害傷藥、全滿藥、萬靈藥留給重要戰鬥
POT_ALLOWED = ["potion", "super_potion", "paralyze_heal", "antidote", "awakening", "burn_heal", "ice_heal"]

JS_PLACE = """() => {
    const g = globalThis.__pwGame, p = g?.pemain;
    if (!g || !p || !g.peta) return null;
    // 有護士（layanan=rawat）的地圖也當成寶可夢中心：聯盟大廳 lobi_liga 的護士。四天王途中走出大廳
    // （例如去交叉市的中心）挑戰會從第一位重來（sistem_liga.js 的 hangus），所以一定要在大廳回復
    const nurse = (g.dunia?.peta?.[g.peta.nama]?.objek || []).some(o => o.type === 'npc'
        && (o.properties || []).some(q => q.name === 'layanan' && q.value === 'rawat'));
    return {peta: g.peta.nama, ruang: nurse ? 'pokecenter' : g.peta.prop?.ruang || null, x: p.x, y: p.y,
            auto: !!g.auto?.aktif, titik: g.auto?.aktif ? g.auto.titik || null : null,
            liar: (g.peta.pokemonLiar || []).length, judul: g.judulPeta?.(g.peta.nama) || g.peta.nama,
            gerak: !!p.bergerak, selancar: !!p.selancar, sibuk: !!g.sibuk || !!g.dialog?.terbuka || !!g.jeda,  // 對話框開著角色不能動
            tarung: !!g.tarung?.aktif, tanding: !!g.tanding,
            pingsan: (g.tim || []).filter(m => m && m.hp <= 0).length,
            lead: (m => m && {pribadi: m.pribadi, nama: m.nama, dex: m.dex})(g.tim?.[g.aktif]),
            tim: (g.tim || []).map(m => ({pribadi: m.pribadi, hp: m.hp, maks: m.stat?.hp || 1})),
            ring: g.auto?.ringkasan?.alasan || null,   // Auto 停下的原因（已翻譯的文字）
            event: !!(g.lms?.aktif || g.wop?.aktif)};
}"""

# 地圖之間的路線：用每張地圖的出口物件（pintu＝門、keluar＝地圖邊緣）做 BFS
JS_ROUTE = """([from, to, banned]) => {
    const g = globalThis.__pwGame, P = g.dunia?.peta || {};
    const prop = (o, k) => (o.properties || []).find(q => q.name === k)?.value;
    const bad = new Set(banned || []);
    // 劇情關卡（遊戲 data/gerbang.js，例：蔚藍市往西要先拿「jalan_barat」、河道往岔路要劇情「r2.lorong」）：
    // 關著的出口不走。2026-12-07 練等地選到這些出口後面的地圖，每次都走到出口被擋回來
    const G = globalThis.__pwGerbang;
    // 關卡有 area（擋住的格子範圍 [x1,y1,x2,y2]）時，只擋範圍裡的出口：河道往岔路有兩個出口，
    // 阿筆擋的是北邊那個（lorong_bugsy），2026-12-07 整條路被當成關著，從中心回不了岔路
    const tile = v => Math.floor(v / 16);
    const kena = (o, a) => { const x1 = tile(o.x), y1 = tile(o.y),
            x2 = x1 + Math.max(1, Math.round((o.width || 16) / 16)) - 1, y2 = y1 + Math.max(1, Math.round((o.height || 16) / 16)) - 1;
        return x1 <= a[2] && x2 >= a[0] && y1 <= a[3] && y2 >= a[1]; };
    const tutupO = (m, o) => { try { const n = prop(o, 'ke_map');
            return !!G && G.GERBANG.some(x => x.peta === m && x.ke === n && (!x.area || kena(o, x.area)) && G.gerbangTutup(g, x)); }
        catch (e) { return false; } };
    const exits = m => (P[m]?.objek || []).filter(o => (o.type === 'pintu' || o.type === 'keluar') && P[prop(o, 'ke_map')]
        && !tutupO(m, o));
    // 渡輪（遊戲 data/kapal.js）：關都雙子島海峽 ↔ 城都瑠璃市碼頭，跟船長說話付 ¥5,000（2 小時內來回免費）。
    // 2026-12-10 打世界王全倒被送回關都玉虹市的中心，沒有這條路就回不了城都（劇情、練等地都判定走不到）
    const K = globalThis.__pwKapal;
    const feri = m => { try { const d = K?.DERMAGA?.[m];
            if (!d || d.r3 || !P[d.ke] || !K.boleh(g) || (m === K.ASAL && !K.kapalBersandar(g))) return null;
            return d.ke; } catch (e) { return null; } };
    // to = '@pc'：最近的寶可夢中心（或有護士的地圖，例：聯盟大廳）；'@mart'：最近的友好商店
    const nurse = m => (P[m]?.objek || []).some(o => o.type === 'npc' && prop(o, 'layanan') === 'rawat');
    const goal = m => to === '@pc' ? (P[m]?.prop?.ruang === 'pokecenter' || nurse(m))
        : to === '@mart' ? P[m]?.prop?.ruang === 'pokemart' : m === to;
    const prev = new Map([[from, null]]), q = [from];
    let end = null;
    while (q.length) {
        const m = q.shift();
        if (goal(m)) { end = m; break; }
        for (const o of exits(m)) {
            const n = prop(o, 'ke_map');
            if (prev.has(n) || bad.has(m + '>' + n)) continue;
            prev.set(n, m); q.push(n);
        }
        const f = feri(m);
        if (f && !prev.has(f) && !bad.has(m + '>' + f)) { prev.set(f, m); q.push(f); }
    }
    if (!end) return null;
    const maps = [];
    for (let m = end; m !== null; m = prev.get(m)) maps.unshift(m);
    return maps.slice(0, -1).map((m, i) => {
        const n = maps[i + 1], tiles = [];
        let arah = null;
        for (const o of exits(m).filter(o => prop(o, 'ke_map') === n)) {
            arah = arah || prop(o, 'arah');
            const x0 = Math.floor(o.x / 16), y0 = Math.floor(o.y / 16);
            for (let dx = 0; dx < Math.max(1, Math.round(o.width / 16)); dx++)
                for (let dy = 0; dy < Math.max(1, Math.round(o.height / 16)); dy++) tiles.push([x0 + dx, y0 + dy]);
        }
        return {peta: m, ke: n, tiles, arah, feri: !tiles.length && feri(m) === n};
    });
}"""

# 遊戲的尋路 jalurKe 預設最多搜尋 900 格；大片空地的地圖（狩獵地帶 48×40）走到遠處會超過上限被判定「沒路」，所以放大到 5000
JS_NEXT = """([tx, ty]) => { const g = globalThis.__pwGame;
    try { return g.jalurKe(g.pemain, tx, ty, 5000) || null; } catch (e) { return null; } }"""

# 衝浪尋路：遊戲的 jalurKe 只走陸地。目標在水的另一邊（沙洲、洞窟湖對岸、島上的洞口）時，
# 把水面也當成能走的格子做 BFS，回傳下一格；第一次下水前由 _walk_map 呼叫遊戲的 mulaiSelancar（等同面向水按衝浪）。
# 要有衝浪的坐騎（peluit.izin() 是 ok／darurat）。野生寶可夢會站在水上擋路（liarDi），每一步都重算。
# 2026-12-09 珊瑚洞窟一帶被留在沙洲、湖對岸好幾次，之前都要另外跑衝浪腳本帶出來
# door=True（要走進出口／門）：目標格本身走不上去也可以當終點（踏上去就換地圖）
JS_SURF = """([targets, door]) => { const g = globalThis.__pwGame, P = g.peta, me = g.pemain;
    const izin = g.peluit?.izin?.();
    if (!me.selancar && izin !== 'ok' && izin !== 'darurat') return null;
    const W = P.lebar, H = P.tinggi, key = (x, y) => y * W + x;
    const gk = new Set(targets.map(([x, y]) => key(x, y)));
    const occ = (x, y) => (g.npc || []).some(n => n.x === x && n.y === y)
        || (g.pokemonNpc || []).some(n => n.x === x && n.y === y) || !!g.liarDi?.(x, y, me);
    const pass = (x, y) => x >= 0 && y >= 0 && x < W && y < H && !occ(x, y)
        && (P.air(x, y) || g.bisaDilewati(x, y, null));
    const k0 = key(me.x, me.y), prev = new Map([[k0, null]]), q = [k0];
    while (q.length) {
        const k = q.shift(), x = k % W, y = Math.floor(k / W);
        if (gk.has(k) && k !== k0) {
            let n = k, langkah = 1;
            while (prev.get(n) !== k0) { n = prev.get(n); langkah++; }
            const nx = n % W, ny = Math.floor(n / W);
            return {x: nx, y: ny, air: !!P.air(nx, ny), langkah};
        }
        for (const [dx, dy] of [[0, 1], [1, 0], [0, -1], [-1, 0]]) {
            const nx = x + dx, ny = y + dy, n = key(nx, ny);
            if (nx < 0 || ny < 0 || nx >= W || ny >= H || prev.has(n)) continue;
            if (!pass(nx, ny) && !(door && gk.has(n) && !occ(nx, ny))) continue;
            prev.set(n, k); q.push(n);
        }
    }
    return null; }"""

JS_SURF_START = """(arah) => { const g = globalThis.__pwGame; g.pemain.arah = arah;
    try { return !!g.mulaiSelancar(); } catch (e) { return false; } }"""
ARAH = {(1, 0): "kanan", (-1, 0): "kiri", (0, 1): "bawah", (0, -1): "atas"}

JS_HEAL = """() => {
    const g = globalThis.__pwGame;
    const npcs = g.peta?.npc || g.npc || [];
    const nurse = (Array.isArray(npcs) ? npcs : Object.values(npcs)).find(n => n?.layanan === 'rawat');
    if (!nurse) return g.peta?.prop?.ruang !== 'pokecenter' ? 'not-pc' : 'no-nurse';
    g.kunjungiPokecenter(nurse);   // 等同跟護士講話
    return 'ok';
}"""

KEY = {(1, 0): "ArrowRight", (-1, 0): "ArrowLeft", (0, 1): "ArrowDown", (0, -1): "ArrowUp"}
PUSH = {"utara": "ArrowUp", "atas": "ArrowUp", "selatan": "ArrowDown", "bawah": "ArrowDown",
        "timur": "ArrowRight", "kanan": "ArrowRight", "barat": "ArrowLeft", "kiri": "ArrowLeft"}


# ── 練功地點 ──────────────────────────────────────────────────────────────────

def load_spot() -> dict | None:
    try:
        with open(SPOT_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def save_spot(spot: dict) -> None:
    with open(SPOT_FILE, "w", encoding="utf-8") as f:
        json.dump(spot, f, ensure_ascii=False)


# ── 練等地實測：撐多久撤一次、來回中心多久 ────────────────────────────────────
# train_plan 的估計（有吸取／回復招式撐 1200 秒）常常差很多：2026-12-07 胡地（自我再生）＠寒風道路
# 估計撐 1000 秒、評分 969 排第 1，實際 35～100 秒就撤回中心（防禦低，被象牙豬的物理招式打），
# 來回中心又要 3 分多鐘。所以每次撤回都記下實際撐了幾秒、來回花了幾秒，排名時有實測就用實測。
STATS_FILE = os.path.join(HERE, "train_stats.json")
STATS_KEEP = 6          # 每個（出戰寶可夢, 地圖）留最近幾筆
STATS_MAX_SEC = 7200    # 超過這麼久沒撤回的不算（監測停過、跑去打世界王）


def _load_stats() -> dict:
    try:
        with open(STATS_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _save_stats(d: dict) -> None:
    with open(STATS_FILE, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False)


def _push_stat(d: dict, k: str, v: float) -> None:
    d[k] = (d.get(k) or [])[-(STATS_KEEP - 1):] + [round(v)]


def mark_arrived(peta: str, lead: str | None) -> None:
    """在練等地開了 Auto：記下時間，撤回中心時算撐了多久。"""
    d = _load_stats()
    d["_tiba"] = {"peta": peta, "lead": lead, "t": time.time()}
    _save_stats(d)


def record_retreat(peta: str, lead: str | None) -> None:
    d = _load_stats()
    a = d.pop("_tiba", None)
    if lead and a and a.get("peta") == peta and a.get("lead") == lead and 0 < time.time() - a["t"] < STATS_MAX_SEC:
        _push_stat(d, f"{lead}|{peta}", time.time() - a["t"])
    _save_stats(d)


def record_trip(peta: str, sec: float) -> None:
    if 0 < sec < 1800:
        d = _load_stats()
        _push_stat(d, f"@{peta}", sec)
        _save_stats(d)


def observed(lead: str, peta: str) -> tuple[float | None, float | None]:
    """（撐多久的中位數，至少 2 筆；來回中心的中位數，至少 1 筆），沒有就 None。"""
    d = _load_stats()

    def med(v, n):
        v = sorted(v or [])
        return v[len(v) // 2] if len(v) >= n else None
    return med(d.get(f"{lead}|{peta}"), 2), med(d.get(f"@{peta}"), 1)


class Watcher:
    """shiny_watch 每輪呼叫 observe()：記住練功地點，判斷要不要動作。
    回傳 'back'（被送回中心，要走回練功地）、'heal'（隊伍有寶可夢倒下，要去中心回復再回來）或 None。"""

    def __init__(self):
        self.prev = None          # 上一輪的位置狀態
        self.pending = False      # 被送回中心、還沒走回去
        self.retry_at = 0.0
        self.faint_since = None   # 第一次看到有寶可夢倒下的時間
        self.idle_since = None    # 第一次看到 Auto 開在沒有野生寶可夢的地圖的時間
        self.last_auto_out = 0.0  # 最後一次看到在野外開著 Auto 的時間

    def observe(self, page, wb_active: bool) -> str | None:
        s = page.evaluate(JS_PLACE)
        if not s:
            return None
        in_pc = s["ruang"] == "pokecenter"
        t = s["titik"]
        if s["auto"] and t and not in_pc and not wb_active and not s["event"] and s["liar"] > 0 \
                and t.get("peta") == s["peta"]:
            spot = load_spot() or {}
            new = {"peta": t["peta"], "x": t["x"], "y": t["y"], "judul": s["judul"]}
            # 出戰的寶可夢：隊伍沒有倒下的才記（倒下時 Auto／世界王會自動換別隻，那不是使用者選的）
            if s["lead"] and not s["pingsan"] and not s["tarung"]:
                new["lead"] = s["lead"]
            elif spot.get("lead"):
                new["lead"] = spot["lead"]
            if any(spot.get(k) != v for k, v in new.items()):
                save_spot({**new, "t": time.strftime("%Y-%m-%d %H:%M:%S")})
        p = self.prev
        self.prev = s
        if wb_active or s["event"]:
            self.faint_since = None
            return None
        cooling = time.time() < self.retry_at
        spot0 = load_spot() or {}
        lead_id = (spot0.get("lead") or {}).get("pribadi")
        lead_m = next((m for m in s["tim"] if m["pribadi"] == lead_id), None)
        lead_hp = lead_m["hp"] if lead_m else None
        if not in_pc and s["auto"] and s["liar"] > 0:
            self.last_auto_out = time.time()
        if not in_pc:
            self.pending = False
            # 練等用的出戰寶可夢倒下：馬上出發回復，不要讓 Auto 把弱的隊友一隻隻換上去送死。
            # HP 低於 RETREAT_HP 也撤退（Auto 只用便宜的藥，補不上來時回寶可夢中心免費回復）
            if s["auto"] and lead_m and lead_hp <= lead_m["maks"] * RETREAT_HP and not cooling:
                self.faint_since = None
                return "heal"
            # Auto 開著卻在沒有野生寶可夢的地圖（世界王結束傳回城市）：持續一陣子就走回練功地
            spot = load_spot()
            if s["auto"] and not s["liar"] and not s["pingsan"] and spot and spot["peta"] != s["peta"] \
                    and not s["tarung"]:
                self.idle_since = self.idle_since or time.time()
                if time.time() - self.idle_since >= IDLE_GRACE and not cooling:
                    self.idle_since = None
                    return "back"
            else:
                self.idle_since = None
            # 有寶可夢倒下（還沒全倒）：Auto 開著時才處理（使用者手動玩時不插手），等戰鬥空檔、持續幾秒才出發
            if s["pingsan"] and s["auto"]:
                self.faint_since = self.faint_since or time.time()
                if not s["tarung"] and time.time() - self.faint_since >= FAINT_GRACE and not cooling:
                    self.faint_since = None
                    return "heal"
            else:
                self.faint_since = None
            return None
        self.faint_since = None
        # 被送回中心：Auto 開著（世界王傳回）、上一刻還在野外開 Auto、Auto 停下原因是全倒，
        # 或 90 秒內還在野外開 Auto 且不是因為使用者移動而停（全倒時 Auto 會先停，再被送回中心）
        faint_txt = s["ring"] and ("倒下" in s["ring"] or "pingsan" in s["ring"])
        moved_txt = s["ring"] and ("移動" in s["ring"] or "bergerak" in s["ring"])
        if s["auto"] or (p and p["auto"] and p["ruang"] != "pokecenter") or faint_txt \
                or (time.time() - self.last_auto_out < 90 and not moved_txt):
            self.pending = True
        spot = load_spot()
        return "back" if self.pending and spot and spot["peta"] != s["peta"] and not cooling else None

    def failed(self) -> None:
        self.retry_at = time.time() + FAIL_COOLDOWN


# ── 走路 ──────────────────────────────────────────────────────────────────────

def _state(page):
    return page.evaluate(JS_PLACE)


def _step(page, key: str, s0: dict) -> None:
    """按住方向鍵直到位置或地圖改變（最多 1.2 秒），再等走完這一格。"""
    page.keyboard.down(key)
    t0 = time.time()
    try:
        while time.time() - t0 < 1.2:
            s = _state(page)
            if not s or (s["x"], s["y"], s["peta"]) != (s0["x"], s0["y"], s0["peta"]):
                break
            time.sleep(0.03)
    finally:
        page.keyboard.up(key)
    t1 = time.time()
    while time.time() - t1 < 1.0:
        s = _state(page)
        if not s or not s["gerak"]:
            break
        time.sleep(0.03)


def _near(x: int, y: int, r: int = 3) -> list:
    pts = [(x + dx, y + dy) for dx in range(-r, r + 1) for dy in range(-r, r + 1)]
    return sorted(pts, key=lambda p: abs(p[0] - x) + abs(p[1] - y))


def _walk_map(page, targets: list, push: str | None, dismiss) -> str:
    """在目前地圖走到 targets 其中一格；push 有值時到了再往那個方向踏一步（換地圖）。
    回傳 'arrived'（到了，沒換地圖）、'changed'（換地圖了）、'blocked'（走不到）、'timeout'。"""
    import shiny_watch as _sw
    start = _state(page)
    m0 = start["peta"]
    stuck, last = 0, None
    no_path = None
    surfed = False
    _sw.wait_catch_lock()  # 監測正在抓寶可夢（可能是閃光）時不要移動：一移動丟球就中斷
    t0 = time.time()
    while time.time() - t0 < MAP_TIMEOUT:
        _sw.wait_catch_lock()
        try:
            _sw.keep_awake(page.context, page)  # 走路途中也檢查 Chrome 降速（降速時走路會逾時）
        except Exception:
            pass
        s = _state(page)
        if not s:
            time.sleep(0.5)
            continue
        if s["peta"] != m0:
            return "changed"
        if s["sibuk"]:
            dismiss(page)
            time.sleep(0.5)
            continue
        if s["tanding"]:
            if BATTLE_HOOK and BATTLE_HOOK(page):
                continue  # 訓練家對戰（story_step 掛上的對戰處理）
            time.sleep(0.5)
            continue
        # 路上看到閃光：停下來抓，抓完繼續走（每秒最多掃一次）
        try:
            if _sw.catch_shiny_on_way(page):
                continue
        except Exception:
            pass
        if s["tarung"]:
            # 野生寶可夢纏住：叫回出戰寶可夢、照樣走開（等它結束可能永遠等不到）
            page.evaluate("() => { const t = globalThis.__pwGame.tarung; try { if (t?.aktif && !globalThis.__pwGame.pendamping?.dipanggil) t.panggil(); } catch (e) {} }")
        if s["gerak"]:
            time.sleep(0.2)
            continue
        pos = (s["x"], s["y"])
        if pos in targets:
            if not push:
                return "arrived"
            _step(page, push, s)
            time.sleep(1.5)
            s2 = _state(page)
            if s2 and s2["peta"] != m0:
                return "changed"
            stuck += 1
            if stuck > 3:
                return "blocked"
            continue
        nxt = None
        if not s.get("selancar"):  # 衝浪中遊戲的 jalurKe 不會走水面，直接用衝浪尋路
            for t in targets:
                nxt = page.evaluate(JS_NEXT, list(t))
                if isinstance(nxt, list):
                    break
        if not isinstance(nxt, list):
            sf = page.evaluate(JS_SURF, [[list(t) for t in targets], bool(push)])
            if sf:
                d = (sf["x"] - s["x"], sf["y"] - s["y"])
                if sf["air"] and not s.get("selancar") and d in ARAH:
                    ok = page.evaluate(JS_SURF_START, ARAH[d])
                    if not surfed:
                        _sw.log(f"  陸路走不到，改用衝浪（{sf['langkah']} 步）：{'開始衝浪' if ok else '衝浪失敗'}")
                    surfed = True
                    time.sleep(1.5)
                    if ok:
                        continue
                nxt = [sf["x"], sf["y"]]
        if not isinstance(nxt, list):
            # 找不到路可能只是暫時被擋（野生寶可夢、別的玩家站在窄路上）：持續 NO_PATH_WAIT 秒才算走不到
            no_path = no_path or time.time()
            if time.time() - no_path >= NO_PATH_WAIT:
                return "blocked"
            time.sleep(0.5)
            continue
        no_path = None
        key = KEY.get((nxt[0] - s["x"], nxt[1] - s["y"]))
        if not key:
            time.sleep(0.3)
            continue
        _step(page, key, s)
        stuck = stuck + 1 if pos == last else 0
        last = pos
        if stuck and stuck % 2 == 1:
            # 遊戲小毛病：角色撞牆後，第一次按某些方向會被吃掉（顯示移動中但沒動）。先輕點反方向轉身再走
            opp = {"ArrowUp": "ArrowDown", "ArrowDown": "ArrowUp", "ArrowLeft": "ArrowRight", "ArrowRight": "ArrowLeft"}[key]
            page.keyboard.down(opp)
            time.sleep(0.06)
            page.keyboard.up(opp)
            time.sleep(0.3)
        if stuck and stuck % 2 == 0:
            # 尋路說能走、實際卻走不動的格子（例：寶可夢中心門口下方）：往旁邊閃一步，換個位置重新尋路
            side = {"ArrowUp": "ArrowLeft", "ArrowDown": "ArrowLeft", "ArrowLeft": "ArrowUp",
                    "ArrowRight": "ArrowUp"}[key] if stuck % 4 == 2 else \
                {"ArrowUp": "ArrowRight", "ArrowDown": "ArrowRight", "ArrowLeft": "ArrowDown",
                 "ArrowRight": "ArrowDown"}[key]
            s2 = _state(page)
            if s2:
                _step(page, side, s2)
        if stuck > STUCK_STEPS:
            return "blocked"
    return "timeout"


def go_back(page, log, set_auto, dismiss, screenshot=None) -> bool:
    """回復（在中心時）→ 走回 train_spot.json 的地點 → 開 Auto。成功回傳 True。"""
    spot = load_spot()
    if not spot:
        log("回練功地：還沒有記住練功地點")
        return False
    s = _state(page)
    log(f"回練功地：目前在 {s['judul']}（{s['peta']}），要回 {spot.get('judul', spot['peta'])} ({spot['x']},{spot['y']})")
    set_auto(page, False)  # 走路時 Auto 本來就會停；先關掉，免得跳「你移動了」
    dismiss(page)
    if s["ruang"] == "pokecenter":
        r = page.evaluate(JS_HEAL)
        time.sleep(1)
        dismiss(page)
        log(f"  在寶可夢中心回復：{r}")
    restore_lead(page, log, dismiss)  # 出發前就換回出戰寶可夢，路上的野生寶可夢由牠打
    return _back_to_spot(page, log, set_auto, dismiss, screenshot, spot)


JS_PARTY = """() => { const g = globalThis.__pwGame;
    return {aktif: g.aktif, urut: g.urutTim(),
            tim: g.tim.map((m, i) => ({i, pribadi: m.pribadi, nama: m.nama, lv: m.level, hp: m.hp}))}; }"""


def restore_lead(page, log, dismiss=None) -> bool | None:
    """把出戰寶可夢換回練等時的那隻（train_spot.json 的 lead）。用遊戲的 5–8 鍵（依 urutTim 順序）。
    回傳 True 換好／本來就是、False 換不了、None 沒有記錄。"""
    lead = (load_spot() or {}).get("lead")
    if not lead:
        return None
    for _ in range(3):
        if dismiss:
            dismiss(page)
        p = page.evaluate(JS_PARTY)
        m = next((m for m in p["tim"] if m["pribadi"] == lead["pribadi"]), None)
        if not m:
            log(f"  出戰寶可夢 {lead['nama']} 不在隊伍中，不換")
            return False
        if p["aktif"] == m["i"]:
            return True
        if m["hp"] <= 0 or m["i"] not in p["urut"]:
            log(f"  {lead['nama']} 倒下中，暫時換不回出戰")
            return False
        cur = p["tim"][p["aktif"]]["nama"] if 0 <= p["aktif"] < len(p["tim"]) else "?"
        page.keyboard.press(f"Digit{5 + p['urut'].index(m['i'])}")
        time.sleep(0.8)
        if page.evaluate(JS_PARTY)["aktif"] == m["i"]:
            log(f"  出戰寶可夢換回 {m['nama']} Lv{m['lv']}（原本是 {cur}）")
            return True
    log(f"  ⚠ 出戰寶可夢換不回 {lead['nama']}")
    return False


def _back_to_spot(page, log, set_auto, dismiss, screenshot, spot) -> bool:
    if not travel(page, log, dismiss, spot["peta"], spot["x"], spot["y"]):
        log("  回練功地失敗，停在原地（Auto 維持關閉）")
        return False
    s = _state(page)
    restore_lead(page, log, dismiss)
    ok = set_auto(page, True)
    if ok:
        mark_arrived(spot["peta"], (spot.get("lead") or {}).get("nama"))
    log(f"  回到 {s['judul']} ({s['x']},{s['y']})；Auto {'已開回' if ok else '開不起來'}")
    if screenshot:
        log(f"  截圖：{screenshot(page, 'back_to_spot')}")
    return ok


def go_heal(page, log, set_auto, dismiss, screenshot=None) -> bool:
    """隊伍有寶可夢倒下：關 Auto → 等戰鬥結束 → 走到最近的寶可夢中心回復 → 走回練功地點 → 開 Auto。"""
    s = _state(page)
    spot = load_spot()
    # 目前的 Auto 位置是練功地（有野生寶可夢的地圖）才更新；世界王傳回城市時不要把城市記成練功地
    # 已經有記住的練功地就不改（使用者換練功地時監測的 observe 會記）：半路被迫開過 Auto 的地方不是練功地
    if not spot and s["titik"] and s["titik"].get("peta") == s["peta"] and s["ruang"] != "pokecenter" and s["liar"] > 0:
        spot = {**(spot or {}), "peta": s["peta"], "x": s["titik"]["x"], "y": s["titik"]["y"],
                "judul": s["judul"], "t": time.strftime("%Y-%m-%d %H:%M:%S")}
        save_spot(spot)
    lead_id = ((spot or {}).get("lead") or {}).get("pribadi")
    lead_m = next((m for m in s["tim"] if m["pribadi"] == lead_id), None)
    why = f"{s['pingsan']} 隻寶可夢倒下" if s["pingsan"] else \
        f"出戰寶可夢 HP 剩 {lead_m['hp']}/{lead_m['maks']}" if lead_m else "需要回復"
    log(f"去中心回復：{why}，目前在 {s['judul']} ({s['x']},{s['y']})")
    t_heal = time.time()
    from_spot = bool(spot) and s["peta"] == spot.get("peta")
    if from_spot:
        record_retreat(spot["peta"], (spot.get("lead") or {}).get("nama"))
    set_auto(page, False)
    # 叫回場上的寶可夢（練等用的倒下後 Auto 換上的弱隊友），不再戰鬥
    page.evaluate("() => { const t = globalThis.__pwGame.tarung; try { if (t?.aktif) t.panggil(); } catch (e) {} }")
    dismiss(page)
    t0 = time.time()
    while time.time() - t0 < BATTLE_WAIT and (_state(page) or {}).get("tarung"):
        time.sleep(1)
    # 出口被擋住（別的玩家、野生寶可夢站在路口）多半是暫時的：隔幾秒重試。
    # 真的走不到也不要就地開 Auto —— 2026-12-04 在華藍洞窟 1F 半路開 Auto，巨蔓藤只剩 HP 205
    # 就被打倒、Auto 再把噴火龍換上去也倒了，練功地紀錄還被改成半路那張地圖。
    # Auto 關著停在原地；監測的「掛機閒置 10 分鐘」會用 train_plan 回復後再去練等地
    if s["ruang"] != "pokecenter":
        ok = False
        for i in range(HEAL_TRIES):
            if i:
                log(f"  {HEAL_RETRY_SEC} 秒後再試一次（第 {i + 1}/{HEAL_TRIES} 次）")
                time.sleep(HEAL_RETRY_SEC)
                dismiss(page)
            if travel(page, log, dismiss, "@pc"):
                ok = True
                break
        if not ok:
            log("  走不到寶可夢中心：Auto 先關著，不在半路練等（掛機閒置 10 分鐘後會自動再處理）")
            return False
    r = page.evaluate(JS_HEAL)
    time.sleep(1)
    dismiss(page)
    s = _state(page)
    log(f"  在 {s['judul']}（{s['peta']}）回復：{r}，倒下 {s['pingsan']} 隻")
    restore_lead(page, log, dismiss)  # 出發前就換回出戰寶可夢
    if not spot:
        log("  沒有記住的練功地點，停在中心")
        return False
    ok = _back_to_spot(page, log, set_auto, dismiss, screenshot, spot)
    if ok and from_spot:
        record_trip(spot["peta"], time.time() - t_heal)
    return ok


# ── 買精靈球 ──────────────────────────────────────────────────────────────────

BALL_BUY_N = 10          # 每次買 10 個（精靈球買 10 顆送 1 顆紀念球）
BALL_TARGET = 35         # 買到精靈球至少這麼多顆
MONEY_KEEP = 10000       # 買完至少留這麼多錢
# 購物清單：(道具, 少於幾個要買, 最少買到幾個)。都是每次 BALL_BUY_N 個
# 超級球／高級球是抓閃光用的（BALL_ORDER 先丟高級球、再丟超級球）：
#   超級球每家友好商店都有賣，少於 3 顆就專程去買
#   高級球只有部分商店賣（交叉市、玉虹市、聯盟大廳…），門檻 0 = 不專程跑，去商店時那家有賣就順便補
#   厲害傷藥：劇情對訓練家／道館每場最多用 5 瓶（story_step 的 BATTLE_POTIONS），少於 5 瓶就去買
#   （2026-12-09 燈塔連打火箭隊時用完）；Auto 不准用（POT_ALLOWED 沒有）。需要徽章，大部分友好商店都有
#   全滿藥：門檻 0，去商店時順便補
SHOP_LIST = [("poke_ball", 6, BALL_TARGET), ("paralyze_heal", 3, 10), ("antidote", 3, 10),
             ("great_ball", 3, 20), ("ultra_ball", 0, 0), ("hyper_potion", 5, 10), ("max_potion", 0, 0)]
# 依現有金錢決定要買到幾個（錢多就多買，少跑幾趟）：(預算佔目前金錢的比例, 最多買到幾個)
# 解毒藥：中毒在走路時也會扣血，沒藥解的話常常還沒走到寶可夢中心就倒下
SHOP_BUDGET = {"poke_ball": (0.10, 200), "paralyze_heal": (0.03, 50), "antidote": (0.02, 50),
               "great_ball": (0.04, 30), "ultra_ball": (0.10, 50), "hyper_potion": (0.05, 30),
               "max_potion": (0.04, 10)}


def shop_target(item: str, min_target: int, uang: int, harga: int) -> int:
    """要補到幾個：目前金錢 × 比例 ÷ 單價，取 10 的倍數，介於最少數量和上限之間。"""
    ratio, cap = SHOP_BUDGET.get(item, (0, min_target))
    n = int(uang * ratio / max(1, harga)) // BALL_BUY_N * BALL_BUY_N
    return max(min_target, min(cap, n))

JS_STOK = """(ids) => { const g = globalThis.__pwGame;
    return {uang: g.uang ?? 0, n: Object.fromEntries(ids.map(i => [i, g.tas.jumlah(i)]))}; }"""


JS_POT_LIMIT = """async (allowed) => {
    const g = globalThis.__pwGame, a = g?.autoPot;
    if (!a) return 'no-autopot';
    // 只在登入、在遊戲世界裡時才改：標題畫面／斷線時是空白狀態，存檔可能蓋掉真正的存檔
    if (g.layarJudul?.terbuka || !g.jaringan || g.jaringan.status === 'mati' || !g.tim?.length) return 'not-in-world';
    const same = Array.isArray(a.boleh) && a.boleh.length === allowed.length && allowed.every(i => a.boleh.includes(i));
    if (same) return 'same';
    a.boleh = [...allowed];          // 等同在 Auto 設定畫面勾選允許的道具，關閉畫面時遊戲會存檔
    await g.simpan();
    return 'set';
}"""


def ensure_pot_limit(page, log) -> None:
    """Auto 只准用便宜的藥（POT_ALLOWED）。設定不同時改回來並存檔。"""
    if page.evaluate(JS_POT_LIMIT, POT_ALLOWED) == "set":
        log("Auto 用藥限制：只用傷藥、好傷藥和便宜的狀態藥（厲害傷藥、全滿藥、萬靈藥不用）")


def need_shop(page) -> list:
    """回傳要買的道具（少於門檻的）。"""
    st = page.evaluate(JS_STOK, [i for i, _, _ in SHOP_LIST])
    return [i for i, lo, _ in SHOP_LIST if st["n"].get(i, 0) < lo]

# 目前所在商店的店員與商品（等同跟店員講話打開的商店：stokToko 是遊戲開商店時用的同一個函式）
JS_MART = """async () => {
    const g = globalThis.__pwGame, T = await import('/src/data/toko.js');
    const lenc = Number.isFinite(g.lencana) ? g.lencana : T.jumlahLencana(g.cerita);
    const npcs = g.peta?.npc || g.npc || [];
    for (const n of (Array.isArray(npcs) ? npcs : Object.values(npcs))) {
        if (n?.layanan !== 'toko') continue;
        const id = n.toko || g.peta.nama;
        const stok = T.stokToko(g.aset, g.infoItem.bind(g), id, lenc, g.cerita);
        const pb = stok.find(s => s.id === 'poke_ball');
        if (pb) return {id, x: n.x, y: n.y, harga: pb.harga};
    }
    return null;
}"""

# 買 n 個道具：遊戲的 beliServer（在購買畫面按「YA」時呼叫的同一個函式）
JS_BUY = """async ([item, n]) => {
    const g = globalThis.__pwGame, T = await import('/src/data/toko.js');
    const lenc = Number.isFinite(g.lencana) ? g.lencana : T.jumlahLencana(g.cerita);
    const npcs = g.peta?.npc || g.npc || [];
    for (const npc of (Array.isArray(npcs) ? npcs : Object.values(npcs))) {
        if (npc?.layanan !== 'toko') continue;
        const id = npc.toko || g.peta.nama;
        const stok = T.stokToko(g.aset, g.infoItem.bind(g), id, lenc, g.cerita);
        const it = stok.find(s => s.id === item);
        if (!it) continue;
        const r = await T.beliServer(g, item, n, stok, id);
        return {...r, harga: it.harga, punya: g.tas.jumlah(item), uang: g.uang};
    }
    return {ok: false, pesan: 'not-sold'};
}"""

# 目前所在商店某個道具的單價（沒賣回傳 null）
JS_HARGA = """async (item) => {
    const g = globalThis.__pwGame, T = await import('/src/data/toko.js');
    const lenc = Number.isFinite(g.lencana) ? g.lencana : T.jumlahLencana(g.cerita);
    const npcs = g.peta?.npc || g.npc || [];
    for (const npc of (Array.isArray(npcs) ? npcs : Object.values(npcs))) {
        if (npc?.layanan !== 'toko') continue;
        const it = T.stokToko(g.aset, g.infoItem.bind(g), npc.toko || g.peta.nama, lenc, g.cerita).find(s => s.id === item);
        if (it) return it.harga;
    }
    return null;
}"""

JS_BUY_BALLS = """async (n) => {
    const g = globalThis.__pwGame, T = await import('/src/data/toko.js');
    const lenc = Number.isFinite(g.lencana) ? g.lencana : T.jumlahLencana(g.cerita);
    const npcs = g.peta?.npc || g.npc || [];
    const npc = (Array.isArray(npcs) ? npcs : Object.values(npcs)).find(x => x?.layanan === 'toko');
    if (!npc) return {ok: false, pesan: 'no-clerk'};
    const id = npc.toko || g.peta.nama;
    const stok = T.stokToko(g.aset, g.infoItem.bind(g), id, lenc, g.cerita);
    const r = await T.beliServer(g, 'poke_ball', n, stok, id);
    return {...r, poke: g.bola?.poke, uang: g.uang};
}"""

JS_BALLS = "() => ({poke: globalThis.__pwGame.bola?.poke ?? 0, uang: globalThis.__pwGame.uang ?? 0})"


def go_shop(page, log, set_auto, dismiss, screenshot=None) -> bool:
    """精靈球不夠：走到最近的友好商店，每次買 10 顆（送 1 顆紀念球）買到 BALL_TARGET 顆，再走回練功地點開 Auto。"""
    b = page.evaluate(JS_BALLS)
    st = page.evaluate(JS_STOK, [i for i, _, _ in SHOP_LIST])
    log(f"去友好商店：精靈球 {b['poke']} 顆、" + "、".join(f"{i} {n}" for i, n in st["n"].items() if i != "poke_ball")
        + f"，錢 ¥{b['uang']:,}")
    if b["uang"] - 2000 < MONEY_KEEP:
        log(f"  錢不夠（買完要留 ¥{MONEY_KEEP:,}），不買")
        return False
    set_auto(page, False)
    dismiss(page)
    restore_lead(page, log, dismiss)  # 路上的野生寶可夢由練等用的出戰寶可夢打
    if not travel(page, log, dismiss, "@mart"):
        log("  走不到友好商店")
        spot = load_spot()
        if spot and _state(page)["peta"] == spot["peta"]:
            set_auto(page, True)
        return False
    mart = page.evaluate(JS_MART)
    if mart:
        _walk_map(page, _near(mart["x"], mart["y"] + 2, 1), None, dismiss)  # 走到櫃台前
    bought = 0
    uang0 = page.evaluate(JS_BALLS)["uang"]  # 用出發時的金錢算預算，買了一項不影響下一項
    for item, lo, min_target in SHOP_LIST:
        nama = page.evaluate("(i) => globalThis.__pwGame.infoItem(i)?.nama || i", item)
        harga = page.evaluate(JS_HARGA, item) or 0
        target = shop_target(item, min_target, uang0, harga)
        log(f"  {nama}：單價 ¥{harga}，依金錢 ¥{uang0:,} 補到 {target} 個")
        for _ in range(target // BALL_BUY_N + 1):
            st = page.evaluate(JS_STOK, [item])
            if st["n"][item] >= target:
                break
            r = page.evaluate(JS_BUY, [item, BALL_BUY_N])
            dismiss(page)
            if r.get("pesan") == "not-sold":
                log(f"  這家店沒有賣{nama}")
                break
            if not r.get("ok"):
                log(f"  {nama}購買失敗：{r.get('pesan')}")
                break
            if r["uang"] < MONEY_KEEP:
                log(f"  錢剩 ¥{r['uang']:,}，停止購買")
                break
            bought += 1
            log(f"  買了{nama} ×{BALL_BUY_N}（¥{r.get('total'):,}）{'，送 ' + str(r.get('bonus')) if r.get('bonus') else ''}"
                f"；現在 {r.get('punya')} 個，剩 ¥{r.get('uang'):,}")
            if r["uang"] - r["harga"] * BALL_BUY_N < MONEY_KEEP:
                break
            time.sleep(0.8)
    if not bought:
        log("  沒有買（錢不夠或已經夠了）")
    spot = load_spot()
    if not spot:
        return False
    return _back_to_spot(page, log, set_auto, dismiss, screenshot, spot)


# ── 幫後排隊員進化 ────────────────────────────────────────────────────────────
# 遊戲只在「出戰中的寶可夢、不在戰鬥、站著不動」時檢查進化（cekEvolusi，要有 baruNaik 剛升級記號）。
# 拿學習裝置在後排拿經驗的隊員等級到了也不會進化，所以暫時換牠上場等進化，再換回練等用的出戰寶可夢。
JS_EVO_CAND = """() => {
    const g = globalThis.__pwGame, D = g.data;
    return g.tim.map((m, i) => ({m, i})).filter(({m}) => m.hp > 0 && m.baruNaik && m.pegang !== 'everstone'
        && (D.spesies(m.dex)?.evolusi || []).some(e => (e.cara === 'level' && m.level >= e.level)
            || (e.cara === 'syarat' && e.jurus && m.jurus.includes(e.jurus))
            // 交換進化：這個遊戲改成升級時進化（沒指定道具 → Lv40，例：勇基拉→胡地；有指定道具 → 拿著那個道具）
            || (e.cara === 'tukar' && (e.item ? m.pegang === e.item : m.level >= 40))))
        .map(({m, i}) => ({i, nama: m.nama, lv: m.level}));
}"""


def evolve_pending(page, log, dismiss) -> list:
    """等級（或學會指定招式）已達進化條件、在後排的隊員：換上場等進化，最後換回練等用的出戰寶可夢。"""
    cands = page.evaluate(JS_EVO_CAND)
    done = []
    for c in cands:
        st = page.evaluate("() => { const g = globalThis.__pwGame; return {aktif: g.aktif, urut: g.urutTim()}; }")
        if c["i"] != st["aktif"]:
            if c["i"] not in st["urut"]:
                continue
            page.keyboard.press(f"Digit{5 + st['urut'].index(c['i'])}")
            time.sleep(1.0)
        before = page.evaluate("(i) => globalThis.__pwGame.tim[i].dex", c["i"])
        t0 = time.time()
        started = False
        while time.time() - t0 < 40:
            ev = page.evaluate("() => !!globalThis.__pwGame.evolusi")
            started = started or ev
            if started and not ev:
                break
            if not ev and page.evaluate("() => !!globalThis.__pwGame.dialog?.terbuka"):
                dismiss(page)
            time.sleep(0.5)
        time.sleep(1.0)
        dismiss(page)
        after = page.evaluate("(i) => ({dex: globalThis.__pwGame.tim[i].dex, nama: globalThis.__pwGame.tim[i].nama})", c["i"])
        if after["dex"] != before:
            log(f"  {c['nama']} Lv{c['lv']} 進化成 {after['nama']}！")
            done.append(after["nama"])
        else:
            log(f"  {c['nama']} Lv{c['lv']} 換上場 40 秒內沒有開始進化")
    if cands:
        restore_lead(page, log, dismiss)
    return done


JS_KAPTEN = """() => { const g = globalThis.__pwGame, K = globalThis.__pwKapal;
    const n = (g.npc || []).find(n => n.idCerita === 'kapten_kapal');
    if (n) return [n.x, n.y];
    const r = K?.letakDermaga?.(g.dunia, g.peta.nama);
    return r ? r.kapten.slice(0, 2) : null; }"""

# 等同跟船長說話選「是」：遊戲 data/kapal.js 的 berangkatFeri（存檔 → 伺服器扣船票或用還有效的票 → 開船）
JS_FERI = """async () => { const g = globalThis.__pwGame, K = globalThis.__pwKapal, m = g.peta.nama;
    const d = K?.DERMAGA?.[m];
    if (!d) return 'no-dock';
    if (g.bayarKapal) return 'busy';
    const tarif = K.tarifFeri(g, m);
    if (!tarif) return K.berlayar(g, d.ke) ? 'ok' : 'fail';
    g.bayarKapal = true;
    try { return (await K.berangkatFeri(g, d, 'Kapten Kapal', tarif)) ? 'ok' : 'fail'; }
    finally { g.bayarKapal = null; } }"""


def _take_ferry(page, log, dismiss, hop) -> bool:
    """走到船長旁邊搭渡輪。到了對岸回傳 True。"""
    kap = page.evaluate(JS_KAPTEN)
    if not kap:
        log(f"  {hop['peta']} 找不到渡輪船長")
        return False
    kx, ky = kap
    r = _walk_map(page, [(kx, ky + 1), (kx - 1, ky), (kx + 1, ky), (kx, ky - 1)], None, dismiss)
    if r != "arrived":
        log(f"  走不到渡輪船長旁邊 ({kx},{ky})（{r}）")
        return False
    money0 = page.evaluate("() => globalThis.__pwGame.uang")
    res = page.evaluate(JS_FERI)
    t0 = time.time()
    while time.time() - t0 < 20:
        s = _state(page)
        if s and s["peta"] != hop["peta"]:
            paid = money0 - page.evaluate("() => globalThis.__pwGame.uang")
            log(f"  搭渡輪：{hop['peta']} → {s['peta']}（船票 ¥{paid:,}）")
            time.sleep(2)
            return True
        time.sleep(0.5)
    dismiss(page)
    log(f"  搭渡輪失敗（{res}）")
    return False


def travel(page, log, dismiss, peta: str, x: int | None = None, y: int | None = None) -> bool:
    """跨地圖走到 peta 的 (x, y)（走不到那一格就停在附近；x 為 None 時進到地圖就好）。
    peta = '@pc' 表示最近的寶可夢中心。到了目標地圖回傳 True。"""
    # 出發前：野生寶可夢的戰鬥先結束（叫回出戰寶可夢，最多等 BATTLE_WAIT 秒）；訓練家戰交給 BATTLE_HOOK
    t0 = time.time()
    while time.time() - t0 < BATTLE_WAIT:
        s = _state(page)
        if not s or not s["tarung"]:
            break
        if s["tanding"]:
            if BATTLE_HOOK and BATTLE_HOOK(page):
                continue
            time.sleep(1)
            continue
        # 野生寶可夢的戰鬥：叫回出戰寶可夢就出發（不必等戰鬥結束）
        page.evaluate("() => { const t = globalThis.__pwGame.tarung; try { if (t?.aktif) t.panggil(); } catch (e) {} }")
        time.sleep(1)
        break
    banned = []
    for _ in range(40):  # 每輪處理一張地圖
        s = _state(page)
        if s["peta"] == peta or (peta == "@pc" and s["ruang"] == "pokecenter") \
                or (peta == "@mart" and s["ruang"] == "pokemart"):
            if x is None:
                return True
            r = _walk_map(page, [(x, y)], None, dismiss)  # 先走原本那一格
            if r != "arrived":
                r = _walk_map(page, _near(x, y), None, dismiss)  # 被佔住或走不到 → 附近
            if r != "arrived":
                s = _state(page)
                log(f"  走不到 ({x},{y})（{r}），停在 ({s['x']},{s['y']})")
            return True
        route = page.evaluate(JS_ROUTE, [s["peta"], peta, banned])
        if not route:
            log(f"  找不到從 {s['peta']} 到 {peta} 的路")
            return False
        hop = route[0]
        if hop.get("feri"):
            if _take_ferry(page, log, dismiss, hop):
                continue
            banned.append(f"{hop['peta']}>{hop['ke']}")
            continue
        r = _walk_map(page, [tuple(t) for t in hop["tiles"]], PUSH.get(hop["arah"] or "", None), dismiss)
        if r == "changed":
            log(f"  {hop['peta']} → {_state(page)['peta']}")
            continue
        log(f"  {hop['peta']} 往 {hop['ke']} 的出口走不過去（{r}），換路")
        banned.append(f"{hop['peta']}>{hop['ke']}")
    return False


# ── 單獨執行 ──────────────────────────────────────────────────────────────────

def main() -> None:
    ap = argparse.ArgumentParser(description="回到練功地點")
    ap.add_argument("--go", action="store_true", help="現在就回復並走回練功地點")
    ap.add_argument("--heal", action="store_true", help="現在就去最近的寶可夢中心回復，再走回練功地點")
    ap.add_argument("--shop", action="store_true", help="現在就去友好商店買精靈球（每次 10 顆），再走回練功地點")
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
        print("記住的練功地點：", load_spot())
        print("目前位置：", _state(page))
        trip = go_shop if args.shop else go_heal if args.heal else go_back if args.go else None
        if trip:
            with sw.script_lock():  # 監測暫停自己的回中心／買東西，避免兩個程式搶著操作
                trip(page, sw.log, sw.set_auto, sw.dismiss_dialogs, sw.screenshot)
    finally:
        p.stop()  # 只斷線，不關瀏覽器


if __name__ == "__main__":
    main()
