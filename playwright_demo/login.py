"""Poke Wonder 自動登入模組。

實際 UI 流程（全部經截圖驗證）：
  1. Canvas 語言選擇畫面 → 點選「中文」(canvas 比例 0.5, 0.73)
  2. Canvas 公告畫面      → 點選「出發」(canvas 比例 0.78, 0.81)
  3. HTML overlay 登入框  → 填入名稱 / 密碼 → 點「登入」按鈕

用法（獨立執行）：
    python login.py --user 帳號 --pass 密碼
    python login.py --user 帳號 --pass 密碼 --headless --screenshot after_login.png

整合進 bot.py：
    from login import auto_login
    success = auto_login(page, username, password)
"""
import argparse
import sys
import time

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from playwright.sync_api import Error as PWError
from playwright.sync_api import TimeoutError as PWTimeout
from playwright.sync_api import sync_playwright

URL = "https://pokewonder.online/"
MIN_INTERVAL = 0.5


# ── Canvas 操作輔助 ──────────────────────────────────────────────────────────

def _canvas_click(page, fx: float, fy: float, label: str = ""):
    """以比例座標點擊 canvas#layar。"""
    box = page.locator("canvas#layar").bounding_box()
    if not box:
        raise RuntimeError("找不到 canvas")
    x = box["x"] + box["width"] * fx
    y = box["y"] + box["height"] * fy
    page.mouse.click(x, y)
    if label:
        print(f"[login] 點擊 {label} ({fx:.2f},{fy:.2f})")


def _canvas_brightness(page) -> float:
    """回傳 canvas 中央區域平均亮度 0~1，用來偵測畫面狀態。"""
    result = page.evaluate("""() => {
        const cv = document.getElementById('layar');
        if (!cv || cv.width === 0) return -1;
        const tmp = document.createElement('canvas');
        tmp.width = 32; tmp.height = 32;
        const ctx = tmp.getContext('2d');
        ctx.drawImage(cv, cv.width*0.2, cv.height*0.2,
                          cv.width*0.6, cv.height*0.6, 0, 0, 32, 32);
        const d = ctx.getImageData(0, 0, 32, 32).data;
        let s = 0;
        for (let i = 0; i < d.length; i += 4)
            s += (d[i]*0.299 + d[i+1]*0.587 + d[i+2]*0.114) / 255;
        return s / (d.length / 4);
    }""")
    return float(result) if result is not None else -1.0


def _has_visible_input(page) -> bool:
    """是否有可見的 text / password input 欄位。"""
    return page.evaluate("""() =>
        [...document.querySelectorAll('input[type=text],input[type=password],input:not([type])')].some(
            el => el.offsetWidth > 0 && el.offsetHeight > 0
        )
    """)


# ── 核心登入函式 ─────────────────────────────────────────────────────────────

def auto_login(page, username: str, password: str, timeout_ms: int = 60_000) -> bool:
    """
    在已載入的 page 上自動完成登入。

    Returns True 若登入成功，False 若逾時或失敗。
    """
    print(f"[login] 嘗試登入帳號: {username}")
    # 2026-12 改版後的登入框畫在 canvas 上，改讀遊戲的標題畫面狀態操作
    if enter_from_title(page, username, password, timeout_ms / 1000):
        return True
    return False


def _auto_login_html_form(page, username: str, password: str, timeout_ms: int = 60_000) -> bool:
    """舊版（HTML 登入框）流程，保留備查。"""
    deadline = time.time() + timeout_ms / 1000

    # ── Step 1: 語言選擇畫面 → 點選「中文」─────────────────────────────────
    print("[login] Step 1 — 等待語言選擇畫面...")
    # 語言畫面特徵：canvas 偏暗（深藍底 #14171f）且無 input 元素
    waited = _wait_until(lambda: _canvas_brightness(page) > 0 and not _has_visible_input(page),
                         deadline, "語言/標題畫面")
    if not waited:
        return False

    # 試著點「中文」（底部約 73% 高度）
    _canvas_click(page, 0.5, 0.73, "中文")
    time.sleep(1.5)

    # ── Step 2: 公告畫面 → 點選「出發」──────────────────────────────────────
    # 公告畫面也是 canvas，「出發」按鈕在右下角約 (0.78, 0.81)
    print("[login] Step 2 — 點選「出發」跳過公告...")
    _canvas_click(page, 0.78, 0.81, "出發")
    time.sleep(1.5)

    # 若公告還在（可能沒點中），再試一次偏左位置
    if not _has_visible_input(page):
        _canvas_click(page, 0.5, 0.5, "公告中央/登入觸發")
        time.sleep(1.5)

    # ── Step 3: 等待 HTML 登入表單出現 ──────────────────────────────────────
    print("[login] Step 3 — 等待登入表單出現...")
    waited = _wait_until(lambda: _has_visible_input(page), deadline, "登入表單")
    if not waited:
        print("[login] 登入表單未出現，逾時", file=sys.stderr)
        return False

    # ── Step 4: 填入帳號密碼 ─────────────────────────────────────────────────
    if not _fill_form(page, username, password, deadline):
        return False

    # ── Step 5: 點選「登入」按鈕 ─────────────────────────────────────────────
    if not _submit(page, deadline):
        return False

    # ── Step 6: 等待登入結果 ─────────────────────────────────────────────────
    if not _wait_for_success(page, deadline):
        return False

    # ── Step 7: 點選「繼續」進入世界地圖 ────────────────────────────────────
    # 登入後出現「新遊戲 / 繼續 / 切換帳號」canvas 選單，需點「繼續」
    print("[login] Step 7 — 等待並點選「繼續」...")
    time.sleep(1.5)
    # 「繼續」在畫面中央偏下約 (0.50, 0.74)
    _canvas_click(page, 0.50, 0.74, "繼續")
    time.sleep(2.0)
    print("[login] ✅ 已進入遊戲世界")
    return True


def _fill_form(page, username: str, password: str, deadline: float) -> bool:
    """填入名稱和密碼。

    遊戲只有一個 HTML input（#kolom-chat 的 input），
    重複利用於帳號/密碼輸入，placeholder 依序切換：
      使用者名稱 → 輸入帳號 → Enter → 密碼 → 輸入密碼
    """
    # ── 帳號欄（placeholder='使用者名稱'）────────────────────────────────────
    try:
        inp = page.locator("input[placeholder='使用者名稱']").first
        inp.wait_for(state="visible", timeout=8000)
        inp.click()
        inp.fill("")
        inp.type(username, delay=60)
        time.sleep(0.3)
        inp.press("Enter")
        print(f"[login] 已填入帳號: {username!r}")
    except (PWError, PWTimeout) as e:
        print(f"[login] 填寫帳號失敗: {e}", file=sys.stderr)
        return False

    # ── 密碼欄（同一個 input，placeholder 換成「密碼」）─────────────────────
    try:
        # 等待 placeholder 切換
        page.wait_for_function(
            "() => { const el = document.querySelector('input'); "
            "return el && (el.placeholder === '密碼' || el.type === 'password'); }",
            timeout=8000,
        )
        inp2 = page.locator("input[placeholder='密碼'], input[type=password]").first
        inp2.wait_for(state="visible", timeout=5000)
        inp2.click()
        inp2.fill("")
        inp2.type(password, delay=60)
        time.sleep(0.3)
        print(f"[login] 已填入密碼: {'*' * len(password)}")
        return True
    except (PWError, PWTimeout) as e:
        print(f"[login] 填寫密碼失敗: {e}", file=sys.stderr)
        return False


def _submit(page, deadline: float) -> bool:
    """點選「登入」按鈕，或按 Enter。"""
    try:
        btn = page.get_by_role("button", name="登入").first
        if btn.count() > 0:
            btn.click()
            print("[login] 已點擊「登入」按鈕")
            return True
    except (PWError, PWTimeout):
        pass

    # fallback：對密碼欄按 Enter
    try:
        page.locator("input[placeholder='密碼'], input[type=password]").first.press("Enter")
        print("[login] 以 Enter 提交登入")
        return True
    except (PWError, PWTimeout) as e:
        print(f"[login] 無法提交登入: {e}", file=sys.stderr)
        return False


def _wait_for_success(page, deadline: float) -> bool:
    """等待登入成功（token 寫入 localStorage，或登入表單消失）。"""
    while time.time() < deadline:
        # 1. localStorage 有 token
        token = page.evaluate("""() => {
            try {
                for (let i = 0; i < localStorage.length; i++) {
                    const k = localStorage.key(i);
                    if (k && k.toLowerCase().includes('token'))
                        return localStorage.getItem(k);
                }
            } catch {}
            return null;
        }""")
        if token:
            print("[login] ✅ 登入成功（localStorage token 已取得）")
            return True

        # 2. 登入表單消失 + canvas 有世界地圖
        form_gone = not _has_visible_input(page)
        brightness = _canvas_brightness(page)
        if form_gone and brightness > 0.25:
            print("[login] ✅ 登入成功（表單消失，遊戲世界載入中）")
            return True

        # 3. 偵測錯誤訊息（密碼錯誤等）
        err = page.evaluate("""() => {
            const sel = '[class*=galat],[class*=error],.toast,.popup';
            return [...document.querySelectorAll(sel)]
                .filter(e => e.offsetWidth > 0)
                .map(e => e.textContent.trim())
                .filter(Boolean)
                .join(' / ');
        }""")
        if err:
            print(f"[login] ❌ 登入失敗: {err}", file=sys.stderr)
            return False

        time.sleep(0.5)

    print("[login] 等待登入結果逾時", file=sys.stderr)
    return False


def _wait_until(condition, deadline: float, label: str = "", poll: float = 0.5) -> bool:
    """輪詢 condition() 直到回傳 True 或逾時。"""
    while time.time() < deadline:
        try:
            if condition():
                return True
        except Exception:
            pass
        time.sleep(poll)
    print(f"[login] 等待「{label}」逾時", file=sys.stderr)
    return False


# ── 標題畫面（2026-12 改版：登入框畫在 canvas 上）────────────────────────────
#
# 標題畫面由遊戲物件的 layarJudul 控制：
#   bahasa  語言選擇；login  登入框（點欄位才會冒出 HTML input）；
#   menu    ["baru","lanjut","akun"] = 新遊戲／繼續／切換帳號，有存檔時游標預設在「繼續」。
# 不要用固定座標點選單：舊的 (0.5, 0.74) 現在剛好是「切換帳號」，會被登出。

NAME_FIELD = (0.555, 0.528)   # 登入框「名稱」欄（canvas 比例）
PASS_FIELD = (0.555, 0.6125)  # 登入框「密碼」欄

JS_JUDUL = """() => { const g = globalThis.__pwGame; if (!g) return null;
    const j = g.layarJudul;
    return {terbuka: !!j?.terbuka, bahasa: !!j?.bahasa, login: !!j?.login,
            menu: j?.menu || [], kursor: j?.kursor, net: g.jaringan?.status}; }"""


def title_state(page):
    """讀標題畫面狀態；抓不到遊戲物件時回傳 None。"""
    from shiny_watch import grab_game
    try:
        if not grab_game(page.context, page):
            return None
        return page.evaluate(JS_JUDUL)
    except (PWError, RuntimeError):
        return None


def _fill_canvas_form(page, username: str, password: str) -> bool:
    """canvas 登入框：點欄位 → 出現 HTML input → 填入；密碼填完按 Enter 送出。"""
    _canvas_click(page, *NAME_FIELD, "名稱欄")
    time.sleep(0.6)
    name = page.locator("input[type=text]:visible").first
    if name.count() and name.input_value() != username:
        name.fill(username)
    _canvas_click(page, *PASS_FIELD, "密碼欄")
    time.sleep(0.6)
    pw = page.locator("input[type=password]:visible").first
    if not pw.count():
        print("[login] 點密碼欄後沒有出現輸入框", file=sys.stderr)
        return False
    pw.fill("")
    pw.type(password, delay=50)
    pw.press("Enter")
    print("[login] 已送出帳密")
    return True


def enter_from_title(page, username: str, password: str, timeout: float = 90) -> bool:
    """從標題畫面（語言／登入框／選單）一路進到遊戲世界。已在世界中直接回傳 True。"""
    deadline = time.time() + timeout
    stuck = 0
    while time.time() < deadline:
        st = title_state(page)
        if st is None:
            time.sleep(1)
            continue
        if not st["terbuka"]:
            if st["net"] == "siap":
                print("[login] ✅ 已在遊戲世界")
                return True
            time.sleep(1)
            continue
        if st["bahasa"]:
            _canvas_click(page, 0.5, 0.73, "中文")
        elif st["login"]:
            if not _fill_canvas_form(page, username, password):
                return False
            time.sleep(3)
            if (title_state(page) or {}).get("login"):
                print("[login] ❌ 送出後仍在登入框（帳密錯誤或伺服器沒回應）", file=sys.stderr)
                return False
            continue
        elif "lanjut" in st["menu"]:
            i = st["menu"].index("lanjut")
            page.evaluate(f"() => {{ globalThis.__pwGame.layarJudul.kursor = {i}; }}")
            page.keyboard.press("Enter")
            print("[login] 選「繼續」")
            stuck += 1
            if stuck >= 3:  # 可能被公告擋住：點「出發」
                _canvas_click(page, 0.78, 0.81, "出發")
                stuck = 0
        time.sleep(2)
    print("[login] 進入遊戲世界逾時", file=sys.stderr)
    return False


# ── 輔助：供 bot.py / detect_leveling.py 使用 ───────────────────────────────

def read_hud(page) -> str:
    try:
        return page.locator("#hud").inner_text(timeout=2000).strip()
    except PWError:
        return ""


def wait_for_canvas(page, timeout_ms: int):
    page.wait_for_selector("canvas#layar", state="visible", timeout=timeout_ms)
    page.wait_for_function(
        "() => { const c = document.getElementById('layar'); return c && c.width > 0 && c.height > 0; }",
        timeout=timeout_ms,
    )


# ── 主程式（獨立執行）───────────────────────────────────────────────────────

def main():
    ap = argparse.ArgumentParser(description="Poke Wonder 自動登入測試")
    ap.add_argument("--url", default=URL)
    ap.add_argument("--user", required=True, help="帳號名稱")
    ap.add_argument("--pass", dest="password", required=True, help="密碼")
    ap.add_argument("--headless", action="store_true", help="無頭模式（Turnstile 可能失敗）")
    ap.add_argument("--timeout", type=float, default=60, help="總逾時秒數")
    ap.add_argument("--screenshot", default="", help="登入後截圖路徑")
    args = ap.parse_args()
    timeout_ms = int(args.timeout * 1000)

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=args.headless)
        try:
            context = browser.new_context(
                viewport={"width": 1280, "height": 720},
                user_agent=(
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/131.0.0.0 Safari/537.36"
                ),
            )
            page = context.new_page()
            page.on("pageerror", lambda e: print("[pageerror]", e))

            print(f"[main] 開啟 {args.url}")
            try:
                page.goto(args.url, wait_until="domcontentloaded", timeout=timeout_ms)
                wait_for_canvas(page, timeout_ms)
            except PWTimeout:
                print("載入逾時", file=sys.stderr)
                return 2

            time.sleep(3)

            ok = auto_login(page, args.user, args.password, timeout_ms)
            if ok:
                print("[main] 登入完成，等待遊戲世界載入...")
                time.sleep(3)
                print("[main] HUD:", repr(read_hud(page)))
            else:
                print("[main] 登入未成功", file=sys.stderr)

            if args.screenshot:
                page.screenshot(path=args.screenshot)
                print(f"[main] 截圖已存至 {args.screenshot}")

            return 0 if ok else 1
        except (PWError, RuntimeError) as e:
            print("錯誤:", e, file=sys.stderr)
            return 1
        finally:
            browser.close()


if __name__ == "__main__":
    sys.exit(main())
