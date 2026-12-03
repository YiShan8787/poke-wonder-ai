"""世界王（World Boss）自動參加：公告出現時關 Auto、等目前戰鬥結束、傳送到世界王場地並攻擊；
結束後傳送回原地並把 Auto 開回來。世界王約在每天 11:00 與 21:00 出現。

用法：
    python wb_watch.py --start     # 背景啟動
    python wb_watch.py --status    # 狀態與最近紀錄
    python wb_watch.py --stop      # 停止
    python wb_watch.py --run       # 前景執行（除錯用）

紀錄：wb_log.txt；截圖：shiny_shots/（檔名含 wb_）

遊戲內部（jaringan/world_boss.js）：
- g.worldBoss.ev：目前的世界王活動 {status: 'umum'(公告倒數) / 'aktif'(戰鬥中) ...}；berjalan() = 進行中
- 傳送：worldBoss.minta('wt')（=「KE WORLD BOSS」按鈕）；返回：minta('wk')（=「KEMBALI」）
- 傳送條件：Auto 關閉、沒有在戰鬥、沒有對話框或視窗、不在水上
- 場地中：出戰寶可夢以世界王為目標時，遊戲會自動送出攻擊（aturAuto → 'wa'）
"""
import argparse
import os
import subprocess
import sys
import time
from datetime import datetime

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from playwright.sync_api import Error as PWError
from playwright.sync_api import sync_playwright

import return_spot
import shiny_watch as sw

HERE = os.path.dirname(os.path.abspath(__file__))
LOG_FILE = os.path.join(HERE, "wb_log.txt")
PID_FILE = os.path.join(HERE, "wb_watch.pid")

BATTLE_END_TIMEOUT = 90   # 關 Auto 後等目前戰鬥結束的上限（秒）
TELEPORT_RETRY = 5        # 傳送失敗時每幾秒重試


def log(msg: str) -> None:
    line = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}"
    print(line, flush=True)
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(line + "\n")


JS_WB = """() => {
    const g = globalThis.__pwGame, w = g?.worldBoss;
    if (!w) return {ok: false};
    const ev = w.ev, boss = w.a?.boss || null, p = g.pendamping;
    let berjalan = false; try { berjalan = !!w.berjalan(); } catch (e) {}
    return {
        ok: true, berjalan, diArena: !!w.diArena, peta: g.peta?.nama || null,
        ev: ev ? {status: ev.status, peta: ev.peta, nama: ev.def?.nama || null, ms: ev.ms} : null,
        boss: boss ? {hp: boss.mon?.hp ?? null, inBattle: !!g.tarung?.liar?.has?.(boss),
                      target: p?.target === boss} : null,
        auto: !!g.auto?.aktif, tarung: !!g.tarung?.aktif, sibuk: !!g.sibuk,
        dialog: !!g.dialog?.terbuka, hasil: !!g.layarHasilWb?.terbuka,
        kembali: !!w.kembali,
        popup: (() => { try { return g.popup?.teks ?? g.popup?.pesan ?? null; } catch (e) { return null; } })(),
    };
}"""

JS_TELEPORT = """(kode) => {
    const w = globalThis.__pwGame.worldBoss;
    const why = w.bisaPindah();
    if (why) return 'blocked: ' + why;
    return w.minta(kode) ? 'sent' : 'not sent';
}"""

# 讓出戰寶可夢以世界王為目標（等同手動點牠攻擊）
JS_ENGAGE = """() => {
    const g = globalThis.__pwGame, boss = g.worldBoss?.a?.boss, p = g.pendamping;
    if (!boss || !p) return 'no boss';
    if (p.dipanggil) p.dipanggil = false;
    if (p.target === boss && g.tarung?.liar?.has?.(boss)) return 'already';
    try { g.tarung.serang(boss); } catch (e) { return 'error: ' + e.message; }
    return p.target === boss ? 'engaged' : 'tried';
}"""

SKILL_KEY = 1           # 找不到攻擊招式時按的技能鍵
SKILL_INTERVAL = 1.2    # 按技能的間隔（秒）；冷卻中遊戲會自己忽略

# 出戰寶可夢評分最高的攻擊招式是第幾格（1–4）。評分＝威力×係數×本系 1.5×命中，和遊戲 Auto 的算法一樣；
# 不看招式順序，所以換招、換出戰寶可夢都會自動跟著變（霸王花：終極吸取）
JS_BEST_SLOT = """() => {
    const g = globalThis.__pwGame, m = g.tim[g.aktif];
    if (!m) return null;
    let best = null;
    m.jurus.forEach((id, i) => {
        const j = g.data.dataJurus(id);
        if (!j || !j.power || j.kat === 'status') return;
        const v = j.power * (j.pengali ?? 1) * (m.tipe.includes(j.tipe) ? 1.5 : 1) * Math.min(1, (j.akurasi || 100) / 100);
        if (!best || v > best.v) best = {slot: i + 1, v, nama: j.nama};
    });
    return best;
}"""

# 出戰寶可夢與隊伍狀態
JS_PARTY = """() => {
    const g = globalThis.__pwGame, m = g.tim[g.aktif];
    return {aktif: g.aktif, nama: m?.nama, hp: m?.hp ?? 0,
            urut: g.urutTim(),
            tim: g.tim.map((x, i) => ({i, nama: x.nama, lv: x.level, hp: x.hp}))};
}"""

# 讀結算（排名、傷害、貢獻度、獎牌）
JS_RESULT = """() => {
    const h = globalThis.__pwGame.worldBoss?.hasilData;
    if (!h) return null;
    const top = (h.baris || [])[0] || null;
    return {id: h.id, hasil: h.hasil, n: h.n, durasi: h.durasi, saya: h.saya, top,
            last: (h.baris || []).at(-1) || null};
}"""

JS_CLOSE_RESULT = """() => {
    const g = globalThis.__pwGame;
    if (g.layarHasilWb?.terbuka) { try { g.layarHasilWb.tutup(g); } catch (e) {} return true; }
    return false;
}"""


def wb_state(page) -> dict:
    return page.evaluate(JS_WB)


def wait_battle_end(page) -> bool:
    t0 = time.time()
    while time.time() - t0 < BATTLE_END_TIMEOUT:
        sw.dismiss_dialogs(page)
        st = wb_state(page)
        if not st["tarung"] and not st["sibuk"]:
            return True
        if st["auto"]:
            sw.set_auto(page, False)
        time.sleep(1)
    return False


def join(page) -> bool:
    """關 Auto → 等戰鬥結束 → 傳送。成功進場回傳 True。"""
    if wb_state(page)["auto"]:
        log("  已關閉 Auto" if sw.set_auto(page, False) else "  ⚠ 無法關閉 Auto")
    if not wait_battle_end(page):
        log(f"  ⚠ {BATTLE_END_TIMEOUT}s 內戰鬥沒有結束，仍嘗試傳送")
    for _ in range(12):
        st = wb_state(page)
        if st["diArena"]:
            return True
        if not st["berjalan"]:
            log("  世界王已結束，放棄傳送")
            return False
        sw.dismiss_dialogs(page)
        if st["auto"]:
            sw.set_auto(page, False)
        r = page.evaluate(JS_TELEPORT, "wt")
        log(f"  傳送到世界王：{r}")
        time.sleep(TELEPORT_RETRY)
    return wb_state(page)["diArena"]


def switch_if_fainted(page, party: dict) -> bool:
    """出戰的倒下就換下一隻還活著的（等級高的優先），用遊戲的 5–8 鍵。"""
    if party["hp"] > 0:
        return False
    alive = sorted((m for m in party["tim"] if m["hp"] > 0 and m["i"] != party["aktif"]),
                   key=lambda m: -(m["lv"] or 0))
    if not alive:
        return False
    nxt = alive[0]
    if nxt["i"] not in party["urut"]:
        return False
    key = 5 + party["urut"].index(nxt["i"])
    page.keyboard.press(f"Digit{key}")
    time.sleep(0.6)
    now = page.evaluate(JS_PARTY)
    ok = now["aktif"] == nxt["i"]
    log(f"  {party['nama']} 倒下，換 {nxt['nama']} Lv{nxt['lv']}：{'成功' if ok else '失敗（稍後重試）'}")
    return ok


def fight(page) -> None:
    """在場地中，直到世界王結束：攻擊世界王、持續按 1 號技能、倒下就換寶可夢。"""
    last_engage = last_skill = last_switch = 0.0
    presses = 0
    used = {}  # 每隻出戰寶可夢用哪一招（只記一次 log）
    while True:
        st = wb_state(page)
        if not st["diArena"]:
            log("  已不在世界王場地")
            break
        if not st["berjalan"]:
            log("  世界王活動結束")
            break
        party = page.evaluate(JS_PARTY)
        if party["hp"] <= 0 and time.time() - last_switch > 2:
            last_switch = time.time()
            if not switch_if_fainted(page, party) and not any(
                    m["hp"] > 0 for m in party["tim"]):
                pass  # 全倒：只能等活動結束
            continue
        boss_alive = st["boss"] and (st["boss"]["hp"] or 0) > 0
        if boss_alive and not st["boss"]["target"] and time.time() - last_engage > 3:
            r = page.evaluate(JS_ENGAGE)
            if r not in ("already",):
                log(f"  攻擊世界王：{r}")
            last_engage = time.time()
        if boss_alive and time.time() - last_skill > SKILL_INTERVAL:
            best = page.evaluate(JS_BEST_SLOT)
            key = best["slot"] if best else SKILL_KEY
            if best and used.get(party["nama"]) != best["nama"]:
                used[party["nama"]] = best["nama"]
                log(f"  {party['nama']} 用 {key} 號技能 {best['nama']}")
            page.keyboard.press(f"Digit{key}")
            last_skill = time.time()
            presses += 1
        time.sleep(0.4)
    log(f"  本場按了技能 {presses} 次")


def log_result(page) -> None:
    """等結算送到（最多 30 秒），把自己的排名寫進紀錄，再關結算畫面。"""
    t0 = time.time()
    while time.time() - t0 < 30:
        r = page.evaluate(JS_RESULT)
        if r and r.get("saya") is not None:
            break
        time.sleep(1)
    else:
        r = page.evaluate(JS_RESULT)
    if not r:
        log("  ⚠ 沒有收到結算")
        return
    s = r.get("saya") or []
    # 每列：[排名, 名稱, 圖鑑號, 傷害, 貢獻度(千分比), 獎牌, 支援, 顏色]
    medal = {"emas": "金", "perak": "銀", "perunggu": "銅"}.get(s[5] if len(s) > 5 else "", "無")
    log(f"  結算：{r['hasil']}，{r['n']} 人參加，{(r['durasi'] or 0) / 1000:.0f} 秒")
    if s:
        log(f"  你：第 {s[0]} 名，傷害 {s[3]}，貢獻度 {(s[4] or 0) / 10:.1f}%，獎牌 {medal}")
    if r.get("top"):
        t = r["top"]
        log(f"  第 1 名：{t[1]}，傷害 {t[3]}；榜上最後（第 {r['last'][0]} 名）傷害 {r['last'][3]}")


def go_back(page) -> None:
    time.sleep(3)
    try:
        log_result(page)
    except PWError as e:
        log(f"  ⚠ 讀結算失敗：{str(e).splitlines()[0]}")
    for _ in range(10):
        page.evaluate(JS_CLOSE_RESULT)
        sw.dismiss_dialogs(page)
        st = wb_state(page)
        if not st["diArena"] and not st["kembali"]:
            break
        if st["kembali"] or st["diArena"]:
            r = page.evaluate(JS_TELEPORT, "wk")
            log(f"  傳送回原地：{r}")
        time.sleep(4)
    page.evaluate(JS_CLOSE_RESULT)
    sw.dismiss_dialogs(page)


def handle_event(page) -> None:
    st = wb_state(page)
    ev = st["ev"] or {}
    log(f"★ 世界王 {ev.get('nama')}（狀態 {ev.get('status')}，地點 {ev.get('peta')}）")
    try:
        if join(page):
            log("  已進入世界王場地")
            log(f"  截圖：{sw.screenshot(page, 'wb_arena')}")
            fight(page)
            log(f"  截圖：{sw.screenshot(page, 'wb_end')}")
        else:
            log("  ⚠ 沒能進入世界王場地")
    except PWError as e:
        log(f"  錯誤：{str(e).splitlines()[0]}")
    finally:
        try:
            go_back(page)
            # 世界王中倒下會換別隻出戰；回來後換回練等時的出戰寶可夢（倒下中就等回復時再換）
            return_spot.restore_lead(page, log, sw.dismiss_dialogs)
            ok = sw.set_auto(page, True)
            log(f"  回到 {wb_state(page)['peta']}；Auto {'已開回' if ok else '⚠ 無法開回（請手動按 V）'}")
            log(f"  截圖：{sw.screenshot(page, 'wb_back')}")
        except PWError as e:
            log(f"  ⚠ 返回／開回 Auto 時發生錯誤：{e}")


def run() -> None:
    log("世界王監測啟動")
    p = sync_playwright().start()
    browser = None
    handled_until = 0.0
    try:
        while True:
            if os.path.exists(PID_FILE + ".stop"):
                os.remove(PID_FILE + ".stop")
                log("收到停止指令")
                return
            try:
                if browser is None or not browser.is_connected():
                    browser = p.chromium.connect_over_cdp(sw.CDP_URL)
                ctx = browser.contexts[0]
                page = next((pg for pg in ctx.pages if "pokewonder" in pg.url), None)
                if page is None:
                    time.sleep(30)
                    continue
                if not sw.grab_game(ctx, page):
                    time.sleep(10)
                    continue
                st = wb_state(page)
                if st.get("ok") and st["berjalan"] and time.time() > handled_until:
                    handle_event(page)
                    handled_until = time.time() + 120  # 同一場不重複處理
                time.sleep(2)
            except PWError as e:
                msg = str(e).splitlines()[0]
                if "Execution context was destroyed" not in msg and "Target closed" not in msg:
                    log(f"連線/頁面錯誤，稍後重試：{msg}")
                browser = None
                time.sleep(10)
    finally:
        log("世界王監測結束")
        p.stop()


# ── 背景執行管理（與 shiny_watch 相同） ────────────────────────────────────────

def _read_pid() -> int | None:
    try:
        with open(PID_FILE, encoding="utf-8") as f:
            pid = int(f.read().strip())
        return pid if sw._pid_alive(pid) else None
    except (OSError, ValueError):
        return None


def start() -> None:
    pid = _read_pid()
    if pid:
        print(f"世界王監測已在執行（PID {pid}）")
        return
    flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    proc = subprocess.Popen([sys.executable, os.path.abspath(__file__), "--run"], cwd=HERE,
                            creationflags=flags, stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
    with open(PID_FILE, "w", encoding="utf-8") as f:
        f.write(str(proc.pid))
    print(f"世界王監測已在背景啟動（PID {proc.pid}），紀錄：{LOG_FILE}")


def stop() -> None:
    pid = _read_pid()
    if not pid:
        print("世界王監測沒有在執行")
        return
    open(PID_FILE + ".stop", "w").close()
    for _ in range(20):
        time.sleep(0.5)
        if not sw._pid_alive(pid):
            break
    else:
        subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True)
    if os.path.exists(PID_FILE + ".stop"):
        os.remove(PID_FILE + ".stop")
    print("世界王監測已停止")


def status() -> None:
    pid = _read_pid()
    print(f"世界王監測{'執行中（PID ' + str(pid) + '）' if pid else '沒有在執行'}")
    if os.path.exists(LOG_FILE):
        with open(LOG_FILE, encoding="utf-8") as f:
            lines = f.readlines()[-15:]
        print("最近紀錄：")
        print("".join(lines), end="")


def main() -> None:
    ap = argparse.ArgumentParser(description="世界王自動參加")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--start", action="store_true")
    g.add_argument("--stop", action="store_true")
    g.add_argument("--status", action="store_true")
    g.add_argument("--run", action="store_true")
    args = ap.parse_args()
    if args.start:
        start()
    elif args.stop:
        stop()
    elif args.status:
        status()
    else:
        run()


if __name__ == "__main__":
    main()
