"""Poke Wonder Playwright 範例：低頻率、使用真實鍵盤/滑鼠輸入的簡單示範。

用法：
    python bot.py --headless --interval 1.5 --steps 3
    python bot.py --no-actions                              # 只開站、讀 #hud
    python bot.py --user 帳號 --pass 密碼 --steps 1        # 自動登入後操作
"""
import argparse
import sys
import time

from playwright.sync_api import Error as PWError
from playwright.sync_api import TimeoutError as PWTimeout
from playwright.sync_api import sync_playwright

from login import auto_login

URL = "https://pokewonder.online/"
MIN_INTERVAL = 0.5  # 避免高頻輸入


def read_hud(page):
    """回傳 #hud 目前文字（正常模式下多半是空的，僅 toast/debug 時有內容）。"""
    try:
        return page.locator("#hud").inner_text(timeout=2000).strip()
    except PWError:
        return ""


def wait_for_canvas(page, timeout_ms):
    page.wait_for_selector("canvas#layar", state="visible", timeout=timeout_ms)
    # 等遊戲 loop 啟動：canvas 有實際尺寸
    page.wait_for_function(
        "() => { const c = document.getElementById('layar'); return c && c.width > 0 && c.height > 0; }",
        timeout=timeout_ms,
    )


def press(page, key, gap, hold=0.0):
    """真實按鍵；hold>0 時按住（移動用，遊戲以 keydown/keyup 判定持續方向）。"""
    if hold > 0:
        page.keyboard.down(key)
        time.sleep(hold)
        page.keyboard.up(key)
    else:
        page.keyboard.press(key)
    time.sleep(gap)


def click_canvas(page, fx, fy, gap):
    """以 canvas 相對比例 (0~1) 點擊，會觸發 pointerdown/up。"""
    box = page.locator("canvas#layar").bounding_box()
    if not box:
        raise RuntimeError("找不到 canvas 範圍")
    page.mouse.click(box["x"] + box["width"] * fx, box["y"] + box["height"] * fy)
    time.sleep(gap)


def demo_actions(page, interval, steps):
    page.locator("canvas#layar").click(position={"x": 5, "y": 5})  # 取得焦點
    time.sleep(interval)
    for i in range(steps):
        print(f"[step {i + 1}/{steps}]")
        for key in ("ArrowRight", "ArrowDown", "ArrowLeft", "ArrowUp"):  # 或 WASD
            press(page, key, interval, hold=0.25)
        press(page, "h", interval)  # 見 README：H 在遊戲中是 GM 助理，非補血
        press(page, "e", interval)  # E = 開啟道具/藥品選單（補血入口）
        press(page, "Escape", interval)
        click_canvas(page, 0.5, 0.4, interval)  # 戰鬥中點目標；非戰鬥時僅為互動點擊
        for n in "1234":  # 戰鬥中 1-4 = 使用招式
            press(page, n, interval)
        print("  HUD:", repr(read_hud(page)))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default=URL)
    ap.add_argument("--headless", action="store_true")
    ap.add_argument("--interval", type=float, default=1.5, help="每個動作間隔秒數 (>=%s)" % MIN_INTERVAL)
    ap.add_argument("--steps", type=int, default=1, help="示範迴圈次數")
    ap.add_argument("--timeout", type=float, default=60, help="載入逾時秒數")
    ap.add_argument("--no-actions", action="store_true", help="只讀取 HUD，不送出輸入")
    ap.add_argument("--screenshot", default="", help="結束時存圖路徑")
    ap.add_argument("--user", default="", help="帳號名稱（啟用自動登入）")
    ap.add_argument("--pass", dest="password", default="", help="密碼")
    args = ap.parse_args()
    interval = max(args.interval, MIN_INTERVAL)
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
            try:
                page.goto(args.url, wait_until="domcontentloaded", timeout=timeout_ms)
                wait_for_canvas(page, timeout_ms)
            except PWTimeout:
                print("載入逾時", file=sys.stderr)
                return 2
            time.sleep(3)  # 等資源/標題畫面
            print("canvas 已載入；HUD:", repr(read_hud(page)))

            # 自動登入（若有提供帳密）
            if args.user and args.password:
                ok = auto_login(page, args.user, args.password, timeout_ms)
                if not ok:
                    print("登入失敗", file=sys.stderr)
                    if args.screenshot:
                        page.screenshot(path=args.screenshot)
                    return 1
                time.sleep(3)  # 等遊戲世界載入

            print("window.__game 存在:", page.evaluate("typeof window.__game !== 'undefined'"))
            if not args.no_actions:
                demo_actions(page, interval, args.steps)
            if args.screenshot:
                page.screenshot(path=args.screenshot)
            return 0
        except (PWError, RuntimeError) as e:
            print("錯誤:", e, file=sys.stderr)
            return 1
        finally:
            browser.close()


if __name__ == "__main__":
    sys.exit(main())
