"""Poke Wonder 狀態查詢 + Auto 模式開啟腳本。

快速模式設計：
  第一次執行 → 完整登入（約 60 秒），session 存入 USER_DATA_DIR
  之後每次   → 直接呼叫 API，跳過登入（約 5-10 秒）

用法：
    python auto_check.py                        # 一般查詢
    python auto_check.py --screenshot shot.png  # 含截圖
    python auto_check.py --close                # 查完關閉瀏覽器（預設保持開啟）
    python auto_check.py --force-login          # 強制重新登入
"""
import argparse
import json
import os
import sys
import time

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from playwright.sync_api import Error as PWError
from playwright.sync_api import TimeoutError as PWTimeout
from playwright.sync_api import sync_playwright

from login import auto_login, wait_for_canvas, _canvas_click, _has_visible_input, title_state

# ── 設定 ─────────────────────────────────────────────────────────────────────
from creds import get_credentials

DEFAULT_USER, DEFAULT_PASS = get_credentials()  # 環境變數 POKE_USER/POKE_PASS 或 .env
URL = "https://pokewonder.online/"
USER_DATA_DIR = os.path.join(os.path.expanduser("~"), ".poke-wonder-session")
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

# Auto toggle 位置（#layar canvas 427x240 像素 x≈229,y≈225 → 比例 0.536,0.937）
# 事件接收器是 #layar；#layar-halus 的白圓在 x=0.13-0.19 是視覺渲染座標不同
AUTO_TOGGLE_CY   = 0.939   # toggle 垂直中心（viewport y=676/720）
AUTO_TOGGLE_CX   = 0.628   # toggle 點擊位置（viewport x≈805/1281，AUTO 按鈕右側橢圓）
DIALOGUE_ADV_CX  = 0.945   # 對話框 ▼ 按鈕 x（viewport≈1210/1281）
DIALOGUE_ADV_CY  = 0.953   # 對話框 ▼ 按鈕 y（viewport≈686/720）
# 在 #layar-halus 中：白圓在左 (x=0.08-0.17) = OFF；在右 (x=0.17-0.26) = ON
AUTO_TOGGLE_Y1   = 0.924   # toggle 垂直範圍上緣（viewport y=665/720）
AUTO_TOGGLE_Y2   = 0.958   # toggle 垂直範圍下緣（viewport y=690/720）

# fetch hook：用 add_init_script 在頁面最早期注入，確保攔截到 game 自己的 API 呼叫
# 同時捕捉 Bearer token 供快速 API 直接呼叫
_JS_FETCH_HOOK = """
(function() {
    if (window.__pw_simpanan) return;
    window.__pw_simpanan = { saves: [], uang: null, bearer: null };
    const orig = window.fetch;
    window.fetch = async function(input, init) {
        const url = typeof input==='string' ? input : (input?.url || '');
        const resp = await orig.apply(this, arguments);
        if (/api[/]simpanan/.test(url)) {
            // 儲存 Bearer token 供後續直接呼叫
            const auth = init?.headers?.Authorization || init?.headers?.authorization || '';
            if (auth) window.__pw_simpanan.bearer = auth;
            try {
                const clone = resp.clone();
                const j = await clone.json();
                if (j && j.data) {
                    const d = typeof j.data==='string' ? JSON.parse(j.data) : j.data;
                    window.__pw_simpanan.saves.push(d);
                }
                if (j && j.uang !== undefined) {
                    window.__pw_simpanan.uang = j.uang;
                }
            } catch {}
        }
        return resp;
    };
})();
"""

_JS_DIRECT_FETCH_WITH_TOKEN = """
async () => {
    const bearer = window.__pw_simpanan?.bearer;
    if (!bearer) return { error: 'no bearer token yet' };
    try {
        const r = await fetch('/api/simpanan', {
            headers: { 'Authorization': bearer }
        });
        const j = await r.json();
        if (!j || !j.data) return j || {};
        const save = typeof j.data==='string' ? JSON.parse(j.data) : j.data;
        if (j.uang !== undefined) save.uang = j.uang;
        return save;
    } catch(e) { return { error: e.toString() }; }
}
"""

# 不重新整理頁面，直接用 localStorage 的登入 token 讀存檔
_JS_FETCH_SAVE_BY_TOKEN = """
async () => {
    const tok = localStorage.getItem('pokemon.token');
    if (!tok) return { error: 'no token' };
    try {
        const r = await fetch('/api/simpanan', { headers: { 'Authorization': 'Bearer ' + tok } });
        if (!r.ok) return { error: 'HTTP ' + r.status };
        const j = await r.json();
        if (!j || !j.data) return { error: 'no data' };
        const save = typeof j.data==='string' ? JSON.parse(j.data) : j.data;
        if (j.uang !== undefined) save.uang = j.uang;
        return save;
    } catch(e) { return { error: e.toString() }; }
}
"""


# ── 資料解析 ─────────────────────────────────────────────────────────────────

def parse_status(save: dict) -> dict:
    result = {
        "uang": save.get("uang", 0),
        "peta": save.get("peta", "?"),
        "tim": [],
    }
    for p in save.get("tim", []):
        dex = p.get("dex", 0)
        nama = p.get("samaran") or p.get("nama") or f"No.{dex}"
        result["tim"].append({
            "nama":  nama,
            "dex":   dex,
            "level": p.get("level", 0),
            "hp":    p.get("hp", 0),
            "maks":  p.get("maks") or p.get("hpmaks") or 0,
        })
    return result


# ── Auto 按鈕偵測 ─────────────────────────────────────────────────────────────

def _sample_region(page, x1r, y1r, x2r, y2r, canvas_id="layar") -> float:
    return page.evaluate(f"""() => {{
        const cv = document.getElementById('{canvas_id}');
        if (!cv || !cv.width) return -1;
        const t = document.createElement('canvas');
        t.width = 16; t.height = 16;
        const c = t.getContext('2d');
        c.drawImage(cv, cv.width*{x1r}, cv.height*{y1r},
                    cv.width*{x2r-x1r}, cv.height*{y2r-y1r}, 0,0,16,16);
        const d = c.getImageData(0,0,16,16).data;
        let s=0;
        for(let i=0;i<d.length;i+=4)
            s+=(d[i]*0.299+d[i+1]*0.587+d[i+2]*0.114)/255;
        return s/(d.length/4);
    }}""") or -1.0


def _wait_for_world(page, timeout: int = 300):
    """等遊戲世界完全載入（#layar-halus 出現才代表 loading 完成）。

    Loading 期間：#layar-halus 不存在（canvas 尚未建立）。
    世界就緒後：#layar-halus 出現（1281x720 UI 疊加層被建立）。
    """
    print("[check] 等待世界載入（監測 #layar-halus）...", file=sys.stderr)
    for tick in range(timeout):
        time.sleep(1.0)
        exists = page.evaluate(
            "() => { const c = document.getElementById('layar-halus'); return !!(c && c.width > 0); }"
        )
        if exists:
            print(f"[check] 世界就緒（#layar-halus 已出現，t={tick+1}s）", file=sys.stderr)
            # 額外等 2 秒讓畫面穩定
            time.sleep(2.0)
            return
        if tick % 10 == 0:
            print(f"[check] 等待中（t={tick+1}s）...", file=sys.stderr)
    print("[check] 等待超時，繼續執行", file=sys.stderr)


def _halus_exists(page) -> bool:
    """#layar-halus 是否存在且可讀。"""
    return page.evaluate(
        "() => { const c = document.getElementById('layar-halus'); return !!(c && c.width > 0); }"
    )


def _dismiss_dialogues(page, max_clicks: int = 7) -> None:
    """點擊對話框右下角 ▼ 按鈕多次，清除任何懸掛的故事/進化對話。"""
    for i in range(max_clicks):
        _canvas_click(page, DIALOGUE_ADV_CX, DIALOGUE_ADV_CY, f"dismiss-{i+1}")
        time.sleep(0.7)


def _read_toggle_state_screenshot(page) -> str:
    """
    截圖後分析 AUTO toggle 白圓位置判斷狀態。
    AUTO toggle 橢圓位於 viewport x≈770-842, y≈664-690。
    白圓在左半 = OFF；白圓在右半 = ON。
    """
    import io
    from PIL import Image

    shot = page.screenshot()
    img = Image.open(io.BytesIO(shot)).convert("RGB")
    W, H = img.size
    px = img.load()

    def white(x, y):
        r, g, b = px[x, y]
        return min(r, g, b) >= 240

    def label_px(x, y):
        # AUTO 標籤：關閉時白色 (255,255,255)，開啟時黃色會閃爍 (255,236,150)~(248,208,48)
        r, g, b = px[x, y]
        return r >= 240 and g >= 200

    # toggle 位置會隨版面變動（曾在 x≈770-842，也曾在 x≈860-912），
    # 所以先找左邊的「AUTO」標籤（下方一段連續白/淡黃，寬約 50~80px），再看它右邊的開關。
    s = W / 1280  # 以 1280 寬為基準，截圖解析度不同時等比換算
    label = None  # (left, right, rows)
    for y in range(int(H * 0.88), H - 4):
        x, run_start = int(W * 0.4), None
        while x < int(W * 0.9):
            if label_px(x, y):
                run_start = x if run_start is None else run_start
            elif run_start is not None:
                if 45 * s <= x - run_start <= 80 * s:
                    if label is None:
                        label = [run_start, x, [y]]
                    elif abs(run_start - label[0]) <= 3 * s:
                        label[2].append(y)
                    break
                run_start = None
            x += 1
    if not label:
        print("[auto] 找不到 AUTO 標籤", file=sys.stderr)
        return "missing"

    lx2, rows = label[1], label[2]
    cy = (rows[0] + rows[-1]) // 2
    # 開關軌道在標籤右側約 12~64px；白色圓鈕在左半 = OFF，在右半 = ON
    x1, x2 = lx2 + int(10 * s), min(lx2 + int(66 * s), W)
    mid = (x1 + x2) // 2
    dy = int(8 * s)

    def count_white(xa, xb):
        return sum(white(x, y) for x in range(xa, xb) for y in range(cy - dy, cy + dy + 1))

    left_w, right_w = count_white(x1, mid), count_white(mid, x2)
    print(f"[auto] toggle x={x1}-{x2} y={cy} white left={left_w} right={right_w}", file=sys.stderr)

    margin = 20 * s * s
    if left_w > right_w + margin:
        return "off"
    if right_w > left_w + margin:
        return "on"
    return "unknown"


def _wait_for_halus(page, timeout: int = 120) -> bool:
    """等 #layar-halus 出現（loading 完成的信號）。回傳是否成功。"""
    for _ in range(timeout):
        time.sleep(1.0)
        if _halus_exists(page):
            return True
    return False


def _login_logo_ratio(img) -> float:
    """登入／標題畫面上方標誌區的黃色像素比例（世界畫面約 0）。"""
    W, H = img.size
    px = list(img.crop((int(W * 0.34), int(H * 0.16), int(W * 0.65), int(H * 0.38))).getdata())
    return sum(1 for r, g, b in px if r > 200 and g > 160 and b < 110) / len(px)


def _queue_visible(page) -> bool:
    """「伺服器人數眾多」排隊視窗：畫面中央一大塊白色對話框。
    登入畫面也是中央白框（畫在 canvas 上），但上方有黃色「POKEMON WONDERFUL」標誌，用這點排除。"""
    if _has_visible_input(page):
        return False
    # 遊戲裡的展示畫面（世界王結算、徽章、公告…）也是中央白框：監測抓到的遊戲物件看得出來，關掉、不算排隊。
    # 2026-12-07 世界王結算畫面開著，被當成排隊等了 10 分鐘
    try:
        shown = page.evaluate("""() => { const g = globalThis.__pwGame, L = g?.layarAktif;
            if (!L || g.dialog?.terbuka) return null;
            const n = L.constructor?.name || '';
            if (!/Lencana|Hasil|Kabar|Hadiah|Podium/.test(n)) return null;
            try { L.tutup(g); } catch (e) {}
            return n; }""")
    except Exception:  # noqa: BLE001
        shown = None
    if shown:
        print(f"[check] 關掉遊戲的展示畫面 {shown}（不是排隊）", file=sys.stderr)
        time.sleep(1)
        return False
    import io
    from PIL import Image
    shot = Image.open(io.BytesIO(page.screenshot())).convert("RGB")
    if _login_logo_ratio(shot) > 0.08:
        return False
    img = shot.convert("L")
    W, H = img.size
    crop = img.crop((int(W * 0.234), int(H * 0.403), int(W * 0.766), int(H * 0.667)))
    px = list(crop.getdata())
    return sum(px) / len(px) / 255 > 0.75


def _wait_for_queue(page, timeout: int = 600) -> bool:
    """排隊期間遊戲暫停，等排隊視窗消失。回傳 False 表示逾時仍在排隊。"""
    t0 = time.time()
    while _queue_visible(page):
        waited = int(time.time() - t0)
        if waited >= timeout:
            print(f"[queue] 排隊超過 {timeout} 秒，放棄等待", file=sys.stderr)
            return False
        print(f"[queue] 伺服器人數眾多，排隊中...（{waited}s）", file=sys.stderr)
        time.sleep(10)
    if time.time() - t0 > 1:
        print(f"[queue] 排隊結束（{int(time.time() - t0)}s）", file=sys.stderr)
        time.sleep(2)
    return True


def _in_world(page) -> bool:
    """畫面是否在遊戲世界（不在標題／登入畫面）。
    只看標題畫面，不看 AUTO 開關：使用者開著選單時開關會被蓋住，但仍在世界中，不能因此重新整理。"""
    st = title_state(page)
    if st is not None:
        return not st["terbuka"]
    import io
    from PIL import Image
    shot = Image.open(io.BytesIO(page.screenshot())).convert("RGB")
    return _login_logo_ratio(shot) <= 0.08


def check_and_enable_auto(page, queue_timeout: int = 600) -> dict:
    """
    自動啟用 Auto 模式。

    流程：
    1. 若在排隊（伺服器人數眾多），先等排隊視窗消失
    2. 讀取 toggle 狀態；找不到 AUTO 標籤（被對話框蓋住）才點 ▼ 清對話框再讀
    3. 若 OFF → 按 V 鍵切換，最多 3 次
    """
    result = {"was_on": None, "now_on": None, "method": "screenshot", "queue_timeout": False}

    # ── Step 1: 等排隊 ─────────────────────────────────────────────
    if not _wait_for_queue(page, queue_timeout):
        result["queue_timeout"] = True
        return result

    # ── Step 2: 讀取 toggle；被對話框蓋住才清對話框 ────────────────
    state = _read_toggle_state_screenshot(page)
    if state == "missing":
        print("[auto] 清除對話框中...", file=sys.stderr)
        _dismiss_dialogues(page, max_clicks=7)
        time.sleep(1.5)
        if not _halus_exists(page):
            print("[auto] #layar-halus 消失（loading），等待...", file=sys.stderr)
            _wait_for_halus(page, timeout=60)
            time.sleep(2.0)
        _wait_for_queue(page, queue_timeout)
        state = _read_toggle_state_screenshot(page)
    result["was_on"] = True if state == "on" else (False if state == "off" else None)
    if state == "on":
        result["now_on"] = True
        return result
    if state != "off":
        # 看不清楚開關時不要按 V：V 是切換鍵，原本開著會被關掉
        print(f"[auto] 無法判斷開關狀態（{state}），不按 V", file=sys.stderr)
        return result

    # ── Step 3: 按 V 鍵切換 Auto toggle（快捷鍵），每次都先確認仍是 OFF ──
    for attempt in range(3):
        print(f"[auto] 按 V 鍵切換 auto（嘗試 {attempt+1}）...", file=sys.stderr)
        page.keyboard.press("v")
        time.sleep(2.0)

        state_now = _read_toggle_state_screenshot(page)
        print(f"[auto] 按 V 後狀態: {state_now}", file=sys.stderr)
        if state_now == "on":
            result["now_on"] = True
            return result
        if state_now != "off":
            break

    final = _read_toggle_state_screenshot(page)
    result["now_on"] = True if final == "on" else (False if final == "off" else None)
    return result


# ── 主程式 ───────────────────────────────────────────────────────────────────

CDP_PORT = 9222


def _cdp_alive() -> bool:
    import urllib.request
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{CDP_PORT}/json/version", timeout=1) as r:
            return r.status == 200
    except OSError:
        return False


def _launch_detached_chrome(exe: str, headless: bool) -> None:
    import subprocess
    cmd = [
        exe,
        f"--remote-debugging-port={CDP_PORT}",
        f"--user-data-dir={USER_DATA_DIR}",
        "--window-size=1296,860",
        f"--user-agent={UA}",
        "--disable-blink-features=AutomationControlled",
        "--no-first-run",
        "--no-default-browser-check",
    ]
    if headless:
        cmd.append("--headless=new")
    flags = 0
    if os.name == "nt":
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    subprocess.Popen(cmd, creationflags=flags, stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
    for _ in range(40):
        if _cdp_alive():
            return
        time.sleep(0.5)
    raise RuntimeError("Chrome 遠端除錯埠 9222 未就緒")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default=URL)
    ap.add_argument("--user", default=DEFAULT_USER)
    ap.add_argument("--pass", dest="password", default=DEFAULT_PASS)
    ap.add_argument("--headless", action="store_true")
    ap.add_argument("--timeout", type=float, default=90)
    ap.add_argument("--screenshot", default="result.png")
    ap.add_argument("--no-auto", action="store_true")
    ap.add_argument("--close", action="store_true", help="查完關閉瀏覽器（預設保持開啟）")
    ap.add_argument("--force-login", action="store_true", help="強制重新登入（忽略 session）")
    ap.add_argument("--queue-timeout", type=int, default=600, help="伺服器排隊最多等幾秒（預設 600）")
    args = ap.parse_args()
    timeout_ms = int(args.timeout * 1000)

    output = {
        "ok": False, "uang": None, "tim": [], "peta": None,
        "auto": {"was_on": None, "now_on": None, "method": None},
        "error": None,
    }

    p = sync_playwright().start()
    browser = None
    try:
        # Playwright 自己 launch 的瀏覽器會在 Python 結束時被 driver 一起關掉，
        # 所以改成獨立啟動 Chrome，再用 CDP 連上去；結束時只斷線。
        if _cdp_alive():
            print("[check] 連接已開啟的 Chrome...", file=sys.stderr)
        else:
            print("[check] 啟動獨立 Chrome（腳本結束後保持開啟）...", file=sys.stderr)
            _launch_detached_chrome(p.chromium.executable_path, args.headless)
        browser = p.chromium.connect_over_cdp(f"http://127.0.0.1:{CDP_PORT}")
        ctx = browser.contexts[0]
        page = next((pg for pg in ctx.pages if "pokewonder" in pg.url), None) \
            or (ctx.pages[0] if ctx.pages else ctx.new_page())
        page.set_viewport_size({"width": 1280, "height": 720})
        page.bring_to_front()
        page.on("pageerror", lambda e: None)

        # add_init_script：頁面載入前注入 hook，確保攔截到 game 自己的 API 呼叫
        page.add_init_script(script=_JS_FETCH_HOOK)

        # ── 已在遊戲世界中：不重新整理（重新整理會把 Auto 重設成關閉、也會失去排隊順位）
        save = {}
        if "pokewonder" in page.url and not args.force_login and _halus_exists(page):
            save = page.evaluate(_JS_FETCH_SAVE_BY_TOKEN) or {}
            if save.get("error") or "tim" not in save or not _in_world(page):
                save = {}
            else:
                print("[check] 遊戲已在世界中，不重新整理，直接讀取存檔", file=sys.stderr)

        if not save:
            _enter_world_by_reload(page, args, timeout_ms)
            save = page.evaluate("""() => {
                if (!window.__pw_simpanan) return {};
                const saves = window.__pw_simpanan.saves;
                if (!saves.length) return {};
                const d = saves[saves.length-1];
                if (window.__pw_simpanan.uang !== null) d.uang = window.__pw_simpanan.uang;
                return d;
            }""") or {}

        if not save:
            # 沒拿到存檔：通常是遊戲伺服器連不上，或登入沒有真的成功
            if args.screenshot:
                page.screenshot(path=args.screenshot)
            body = page.evaluate("() => document.body.innerText || ''")
            if "無法連線" in body or "連線中斷" in body:
                raise RuntimeError("遊戲伺服器無法連線（頁面顯示：無法連線到遊戲伺服器）")
            if _has_visible_input(page):
                raise RuntimeError("仍停在登入表單（可能是伺服器回應逾時：網路連線中斷）")
            raise RuntimeError("未取得存檔資料（api/simpanan 沒有回應）")

        # ── 解析存檔 ─────────────────────────────────────────
        status = parse_status(save)
        output.update(ok=True, uang=status["uang"], tim=status["tim"], peta=status["peta"])

        # ── Auto 按鈕（需已在世界地圖內）────────────────────
        if not args.no_auto:
            output["auto"] = check_and_enable_auto(page, args.queue_timeout)
            time.sleep(0.5)

        # ── 截圖（Auto 偵測後，可見按鈕狀態）────────────────
        if args.screenshot:
            page.screenshot(path=args.screenshot)
            print(f"[check] 截圖: {args.screenshot}", file=sys.stderr)

    except (PWError, PWTimeout, RuntimeError) as e:
        output["error"] = str(e)
    finally:
        if args.close and browser is not None:
            try:
                browser.new_browser_cdp_session().send("Browser.close")
            except PWError:
                pass
        else:
            print("[check] 瀏覽器保持開啟", file=sys.stderr)
        p.stop()  # CDP 連線只會斷線，不會關掉獨立啟動的 Chrome

    print(json.dumps(output, ensure_ascii=False, indent=2))
    return 0 if output["ok"] else 1


def _enter_world_by_reload(page, args, timeout_ms: int) -> None:
    """重新載入頁面並進入遊戲世界（必要時完整登入），等 hook 攔截到存檔。"""
    # 不在遊戲頁面就導覽；已停在標題／登入畫面就直接操作（不重新整理）；其他情況才 reload
    if "pokewonder" not in page.url:
        page.goto(args.url, wait_until="domcontentloaded", timeout=timeout_ms)
    elif args.force_login or not (title_state(page) or {}).get("terbuka"):
        page.reload(wait_until="domcontentloaded", timeout=timeout_ms)

    wait_for_canvas(page, timeout_ms)
    time.sleep(1)

    # 標題畫面：語言 → 登入框（需要時填帳密）→ 選單選「繼續」
    print("[check] 從標題畫面進入世界...", file=sys.stderr)
    if not auto_login(page, args.user, args.password, timeout_ms):
        raise RuntimeError("登入失敗")
    _wait_for_world(page, timeout=20)

    # 等 hook 攔截 api/simpanan（伺服器慢時可能要 15~30 秒）；沒 reload 時 hook 不在，改用 token 讀
    for _ in range(30):
        if page.evaluate("() => window.__pw_simpanan?.saves?.length > 0"):
            break
        time.sleep(1)
    else:
        save = page.evaluate(_JS_FETCH_SAVE_BY_TOKEN) or {}
        if "tim" in save:
            page.evaluate("(d) => { window.__pw_simpanan = {saves: [d], uang: d.uang ?? null}; }", save)


if __name__ == "__main__":
    sys.exit(main())
