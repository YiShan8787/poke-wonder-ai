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
- 需要 Auto 設定「略過閃光（Lewati Shiny）」為開啟，Auto 才不會把閃光打倒；關閉時會在紀錄中警告。
"""
import argparse
import json
import os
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

HERE = os.path.dirname(os.path.abspath(__file__))
LOG_FILE = os.path.join(HERE, "shiny_log.txt")
PID_FILE = os.path.join(HERE, "shiny_watch.pid")
SHOT_DIR = os.path.join(HERE, "shiny_shots")
CDP_URL = "http://127.0.0.1:9222"

# 主迴圈 main.js 中 `a.perbarui(i,t)` 的位置（a = 遊戲物件）；遊戲更新後位置可能改變，會自動重新搜尋
MAIN_JS_RE = r"pokewonder\.online/src/main\.js"
MAIN_JS_NEEDLE = "a.perbarui(i,t)"

BALL_ORDER = ["ultra", "great", "poke", "premier"]  # 不含 master：大師球太珍貴，不自動使用
MAX_THROWS = 20          # 每隻閃光最多丟幾顆
SCAN_RADIUS = 14         # 偵測距離（格，曼哈頓距離）
THROW_START_TIMEOUT = 20 # 按 B 後等多久開始丟球動畫（含走過去的時間）
CATCH_ANIM_TIMEOUT = 30  # 丟球動畫最長等待


def log(msg: str) -> None:
    line = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}"
    print(line, flush=True)
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(line + "\n")


# ── 取得遊戲物件 ───────────────────────────────────────────────────────────────

def _find_needle_column(page) -> int:
    """下載目前的 main.js，找 `a.perbarui(i,t)` 的欄位（遊戲更新後會變）。"""
    src = page.evaluate("async () => (await fetch('/src/main.js', {cache: 'force-cache'})).text()")
    idx = src.find(MAIN_JS_NEEDLE)
    if idx < 0:
        raise RuntimeError("main.js 找不到主迴圈呼叫，遊戲可能改版了")
    line_start = src.rfind("\n", 0, idx) + 1
    return src.count("\n", 0, idx), idx - line_start


def grab_game(ctx, page) -> bool:
    if page.evaluate("() => !!globalThis.__pwGame"):
        return True
    line, col = _find_needle_column(page)
    cdp = ctx.new_cdp_session(page)
    try:
        cdp.send("Debugger.enable")
        bp = cdp.send("Debugger.setBreakpointByUrl", {
            "urlRegex": MAIN_JS_RE, "lineNumber": line, "columnNumber": col,
            "condition": "(globalThis.__pwGame = a, false)",
        })
        ok = False
        for _ in range(40):
            time.sleep(0.25)
            if page.evaluate("() => !!globalThis.__pwGame"):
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
    const found = [];
    for (const n of g.spawn.daftar || []) {
        if (!n.mon || n.__pwTried) continue;
        if (!(sh.varianDariPribadi(n.mon.pribadi) > 0)) continue;
        const jarak = Math.abs(n.x - p.x) + Math.abs(n.y - p.y);
        if (!n.aktif || n.tersembunyi || n.ditangkap || n.milik || !(n.mon.hp > 0) || jarak > radius) continue;
        found.push({n, info: {nama: n.nama, dex: n.dex, lv: n.mon.level ?? n.level, x: n.x, y: n.y, jarak}});
    }
    found.sort((a, b) => a.info.jarak - b.info.jarak);
    globalThis.__pwCand = found.map(f => f.n);  // 記住物件本身，之後不靠座標找回
    const shiny = found.map((f, i) => ({...f.info, idx: i}));
    return {
        ok: true, peta: g.peta?.nama, auto: !!g.auto?.aktif,
        lewatShiny: g.autoPot?.lewatShiny !== false,
        batasMaks: batas?.aktif ? batas.maks : null,
        bola: g.bola, jenisBola: g.jenisBola, sibuk: !!g.tangkap,
        liarCount: (g.spawn.daftar || []).length, shiny,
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

# 發現當下就把那隻寶可夢物件記為目標
JS_PICK = """(idx) => { globalThis.__pwTarget = (globalThis.__pwCand || [])[idx] || null; return !!globalThis.__pwTarget; }"""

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
    if (!d?.terbuka) return false;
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
        hasil: g.tangkap && g.tangkap.liar === n ? {berhasil: !!g.tangkap.hasil?.berhasil, meleset: !!g.tangkap.hasil?.meleset} : null,
        popup: (() => { try { return g.popup?.teks ?? g.popup?.pesan ?? null; } catch (e) { return null; } })(),
    };
}"""


# ── 操作 ──────────────────────────────────────────────────────────────────────

def auto_on(page) -> bool:
    return page.evaluate("() => !!globalThis.__pwGame?.auto?.aktif")


def dismiss_dialogs(page, max_steps: int = 15) -> int:
    """把開著的對話框一頁一頁關掉，回傳按了幾次。"""
    n = 0
    while n < max_steps and page.evaluate(JS_DISMISS):
        n += 1
        time.sleep(0.5)
    return n


def set_auto(page, want: bool, tries: int = 5) -> bool:
    for _ in range(tries):
        if auto_on(page) == want:
            return True
        dismiss_dialogs(page)  # 對話框開著時 V 鍵無效
        page.keyboard.press("v")
        time.sleep(1.5)
    return auto_on(page) == want


def choose_ball(page, bola: dict) -> str | None:
    want = next((b for b in BALL_ORDER if (bola or {}).get(b, 0) > 0), None)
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
        log("  已叫回出戰寶可夢（避免打倒閃光）")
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


def try_catch(page, target: dict, dry_run: bool) -> str:
    """對目標丟球直到抓到、牠離開、球用完或達上限。回傳結果文字。"""
    def gone_reason(st: dict) -> str | None:
        if st.get("gone") or not st.get("inList") or st.get("status") in ("selesai", "hilang"):
            return "牠被打倒了" if st.get("hp") == 0 else "牠已離開或消失"
        return None

    shot_taken = [False]
    for attempt in range(1, MAX_THROWS + 1):
        if not page.evaluate(JS_LOCK):
            return gone_reason(page.evaluate(JS_TARGET_STATE)) or "找不到目標"
        why = gone_reason(page.evaluate(JS_TARGET_STATE))
        if why:
            return why

        scan = page.evaluate(JS_SCAN, {"radius": 999})
        ball = choose_ball(page, scan.get("bola"))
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
            continue
        if attempt == 1 or not shot_taken[0]:
            shot_taken[0] = True
            log(f"  截圖：{screenshot(page, 'throw')}")

        # 等動畫結束
        t0 = time.time()
        while time.time() - t0 < CATCH_ANIM_TIMEOUT:
            st = page.evaluate(JS_TARGET_STATE)
            if not st.get("throwing"):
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
    return f"丟了 {MAX_THROWS} 次仍未抓到"


def handle_target(page, target: dict, dry_run: bool) -> None:
    page.evaluate(JS_PICK, target["idx"])
    log(f"★ 發現目標：{target['nama']} (#{target['dex']}) Lv{target['lv']}，距離 {target['jarak']} 格")
    was_auto = auto_on(page)
    prev_ball = page.evaluate("() => globalThis.__pwGame.jenisBola")
    result = "未知"
    try:
        if was_auto:
            log("  已關閉 Auto" if set_auto(page, False) else "  ⚠ 無法關閉 Auto，仍嘗試丟球")
        # 先叫回再鎖定：Auto 關閉時鎖定會讓出戰寶可夢優先攻擊牠
        recall_companion(page)
        page.evaluate(JS_LOCK)
        # 截圖約要 5 秒，改在開始丟球後才截（見 try_catch）
        result = try_catch(page, target, dry_run)
    except PWError as e:
        result = f"錯誤：{e}"
    finally:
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
            ok = set_auto(page, True)
            _auto_pending[0] = not ok  # 沒開回的話，主迴圈會每 30 秒再試
            log(f"  結果：{result}；Auto {'已開回' if ok else '⚠ 無法開回（請手動按 V）'}")
            log(f"  截圖：{screenshot(page, 'after')}")
        except PWError as e:
            log(f"  ⚠ 開回 Auto 時發生錯誤：{e}")


# ── 主迴圈 ────────────────────────────────────────────────────────────────────

_auto_pending = [False]   # 抓完後 Auto 還沒成功開回
_auto_retry_at = [0.0]


def retry_auto(page) -> None:
    if not _auto_pending[0] or time.time() < _auto_retry_at[0]:
        return
    _auto_retry_at[0] = time.time() + 30
    if set_auto(page, True):
        _auto_pending[0] = False
        log("  Auto 已補開回")
        log(f"  截圖：{screenshot(page, 'auto_restored')}")

def run(dry_run: bool, any_target: bool) -> None:
    log(f"監測啟動（dry_run={dry_run}, any={any_target}）")
    warned_lewat = False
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

                retry_auto(page)
                if not scan["lewatShiny"] and not warned_lewat:
                    log("⚠ Auto 設定「略過閃光」是關閉的：Auto 可能會把閃光打倒，建議在 Auto 設定的「其他」頁打開")
                    warned_lewat = True

                if any_target:
                    t = page.evaluate(JS_ANY_TARGET, {"radius": SCAN_RADIUS})
                    if t:
                        handle_target(page, t, dry_run)
                        log("測試完成，結束監測")
                        return
                for t in scan["shiny"]:
                    if scan["batasMaks"] is not None and t["lv"] > scan["batasMaks"]:
                        key = (t["dex"], t["x"], t["y"])
                        if key not in warned_level:
                            warned_level.add(key)
                            log(f"★ 發現閃光 {t['nama']} Lv{t['lv']}，但超過捕捉上限 Lv{scan['batasMaks']}，無法捕捉")
                            screenshot(page, "too_strong")
                        continue
                    handle_target(page, t, dry_run)
                    break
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
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True).stdout
        return str(pid) in out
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


def start() -> None:
    pid = _read_pid()
    if pid:
        print(f"監測已在執行（PID {pid}）")
        return
    flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    proc = subprocess.Popen([sys.executable, os.path.abspath(__file__), "--run"], cwd=HERE,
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
    args = ap.parse_args()
    if args.start:
        start()
    elif args.stop:
        stop()
    elif args.status:
        status()
    else:
        run(args.dry_run, args.any)


if __name__ == "__main__":
    main()
