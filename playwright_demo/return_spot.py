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
MAP_TIMEOUT = 180        # 每張地圖最多走幾秒
STUCK_STEPS = 15         # 連續幾步沒動就算卡住
FAINT_GRACE = 5          # 看到有寶可夢倒下後等幾秒（且不在戰鬥中）才出發去中心
BATTLE_WAIT = 60         # 出發前等目前的戰鬥結束最多幾秒

JS_PLACE = """() => {
    const g = globalThis.__pwGame, p = g?.pemain;
    if (!g || !p || !g.peta) return null;
    return {peta: g.peta.nama, ruang: g.peta.prop?.ruang || null, x: p.x, y: p.y,
            auto: !!g.auto?.aktif, titik: g.auto?.aktif ? g.auto.titik || null : null,
            liar: (g.peta.pokemonLiar || []).length, judul: g.judulPeta?.(g.peta.nama) || g.peta.nama,
            gerak: !!p.bergerak, sibuk: !!g.sibuk, tarung: !!g.tarung?.aktif,
            pingsan: (g.tim || []).filter(m => m && m.hp <= 0).length,
            event: !!(g.lms?.aktif || g.wop?.aktif)};
}"""

# 地圖之間的路線：用每張地圖的出口物件（pintu＝門、keluar＝地圖邊緣）做 BFS
JS_ROUTE = """([from, to, banned]) => {
    const g = globalThis.__pwGame, P = g.dunia?.peta || {};
    const prop = (o, k) => (o.properties || []).find(q => q.name === k)?.value;
    const bad = new Set(banned || []);
    const exits = m => (P[m]?.objek || []).filter(o => (o.type === 'pintu' || o.type === 'keluar') && P[prop(o, 'ke_map')]);
    // to = '@pc'：最近的寶可夢中心
    const goal = m => to === '@pc' ? P[m]?.prop?.ruang === 'pokecenter' : m === to;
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
        return {peta: m, ke: n, tiles, arah};
    });
}"""

JS_NEXT = """([tx, ty]) => { const g = globalThis.__pwGame;
    try { return g.jalurKe(g.pemain, tx, ty) || null; } catch (e) { return null; } }"""

JS_HEAL = """() => {
    const g = globalThis.__pwGame;
    if (g.peta?.prop?.ruang !== 'pokecenter') return 'not-pc';
    const npcs = g.peta?.npc || g.npc || [];
    const nurse = (Array.isArray(npcs) ? npcs : Object.values(npcs)).find(n => n?.layanan === 'rawat');
    if (!nurse) return 'no-nurse';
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


class Watcher:
    """shiny_watch 每輪呼叫 observe()：記住練功地點，判斷要不要動作。
    回傳 'back'（被送回中心，要走回練功地）、'heal'（隊伍有寶可夢倒下，要去中心回復再回來）或 None。"""

    def __init__(self):
        self.prev = None          # 上一輪的位置狀態
        self.pending = False      # 被送回中心、還沒走回去
        self.retry_at = 0.0
        self.faint_since = None   # 第一次看到有寶可夢倒下的時間

    def observe(self, page, wb_active: bool) -> str | None:
        s = page.evaluate(JS_PLACE)
        if not s:
            return None
        in_pc = s["ruang"] == "pokecenter"
        t = s["titik"]
        if s["auto"] and t and not in_pc and not wb_active and not s["event"] and s["liar"] > 0 \
                and t.get("peta") == s["peta"]:
            spot = load_spot()
            if not spot or (spot["peta"], spot["x"], spot["y"]) != (t["peta"], t["x"], t["y"]):
                save_spot({"peta": t["peta"], "x": t["x"], "y": t["y"], "judul": s["judul"],
                           "t": time.strftime("%Y-%m-%d %H:%M:%S")})
        p = self.prev
        self.prev = s
        if wb_active or s["event"]:
            self.faint_since = None
            return None
        cooling = time.time() < self.retry_at
        if not in_pc:
            self.pending = False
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
        if s["auto"] or (p and p["auto"] and p["ruang"] != "pokecenter"):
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
    start = _state(page)
    m0 = start["peta"]
    stuck, last = 0, None
    t0 = time.time()
    while time.time() - t0 < MAP_TIMEOUT:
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
        if s["tarung"] or s["gerak"]:
            time.sleep(0.5)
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
        for t in targets:
            nxt = page.evaluate(JS_NEXT, list(t))
            if isinstance(nxt, list):
                break
        if not isinstance(nxt, list):
            return "blocked"
        key = KEY.get((nxt[0] - s["x"], nxt[1] - s["y"]))
        if not key:
            time.sleep(0.3)
            continue
        _step(page, key, s)
        stuck = stuck + 1 if pos == last else 0
        last = pos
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
    return _back_to_spot(page, log, set_auto, dismiss, screenshot, spot)


def _back_to_spot(page, log, set_auto, dismiss, screenshot, spot) -> bool:
    if not travel(page, log, dismiss, spot["peta"], spot["x"], spot["y"]):
        log("  回練功地失敗，停在原地（Auto 維持關閉）")
        return False
    s = _state(page)
    ok = set_auto(page, True)
    log(f"  回到 {s['judul']} ({s['x']},{s['y']})；Auto {'已開回' if ok else '開不起來'}")
    if screenshot:
        log(f"  截圖：{screenshot(page, 'back_to_spot')}")
    return ok


def go_heal(page, log, set_auto, dismiss, screenshot=None) -> bool:
    """隊伍有寶可夢倒下：關 Auto → 等戰鬥結束 → 走到最近的寶可夢中心回復 → 走回練功地點 → 開 Auto。"""
    s = _state(page)
    spot = load_spot()
    if s["titik"] and s["titik"].get("peta") == s["peta"] and s["ruang"] != "pokecenter":
        spot = {"peta": s["peta"], "x": s["titik"]["x"], "y": s["titik"]["y"], "judul": s["judul"],
                "t": time.strftime("%Y-%m-%d %H:%M:%S")}
        save_spot(spot)
    log(f"去中心回復：{s['pingsan']} 隻寶可夢倒下，目前在 {s['judul']} ({s['x']},{s['y']})")
    set_auto(page, False)
    dismiss(page)
    t0 = time.time()
    while time.time() - t0 < BATTLE_WAIT and (_state(page) or {}).get("tarung"):
        time.sleep(1)
    if s["ruang"] != "pokecenter" and not travel(page, log, dismiss, "@pc"):
        log("  走不到寶可夢中心，就地開回 Auto")
        set_auto(page, True)
        return False
    r = page.evaluate(JS_HEAL)
    time.sleep(1)
    dismiss(page)
    s = _state(page)
    log(f"  在 {s['judul']}（{s['peta']}）回復：{r}，倒下 {s['pingsan']} 隻")
    if not spot:
        log("  沒有記住的練功地點，停在中心")
        return False
    return _back_to_spot(page, log, set_auto, dismiss, screenshot, spot)


def travel(page, log, dismiss, peta: str, x: int | None = None, y: int | None = None) -> bool:
    """跨地圖走到 peta 的 (x, y)（走不到那一格就停在附近；x 為 None 時進到地圖就好）。
    peta = '@pc' 表示最近的寶可夢中心。到了目標地圖回傳 True。"""
    banned = []
    for _ in range(40):  # 每輪處理一張地圖
        s = _state(page)
        if s["peta"] == peta or (peta == "@pc" and s["ruang"] == "pokecenter"):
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
        if args.heal:
            go_heal(page, sw.log, sw.set_auto, sw.dismiss_dialogs, sw.screenshot)
        elif args.go:
            go_back(page, sw.log, sw.set_auto, sw.dismiss_dialogs, sw.screenshot)
    finally:
        p.stop()  # 只斷線，不關瀏覽器


if __name__ == "__main__":
    main()
