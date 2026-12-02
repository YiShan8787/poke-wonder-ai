"""確認 #layar 是否有接收到 click 事件，並試 bring_to_front + 多種等待。"""
import os, sys, time

if hasattr(sys.stdout, "reconfigure"): sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"): sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from playwright.sync_api import sync_playwright
from login import wait_for_canvas, _canvas_click
from auto_check import _wait_for_world, _read_toggle_state_halus

USER_DATA_DIR = os.path.join(os.path.expanduser("~"), ".poke-wonder-session")

with sync_playwright() as p:
    ctx = p.chromium.launch_persistent_context(USER_DATA_DIR, headless=False, viewport={"width":1280,"height":720})
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    if "pokewonder" not in page.url:
        page.goto("https://pokewonder.online/", wait_until="domcontentloaded")
    else:
        page.reload(wait_until="domcontentloaded")
    wait_for_canvas(page, 30000)
    time.sleep(2)
    _canvas_click(page, 0.5, 0.73, "lang")
    time.sleep(0.8)
    _canvas_click(page, 0.78, 0.81, "skip")
    time.sleep(0.8)
    _canvas_click(page, 0.5, 0.74, "cont")
    _wait_for_world(page, timeout=60)

    # 加多 5 秒等畫面穩定
    print("額外等待 5 秒讓畫面穩定...", file=sys.stderr)
    time.sleep(5)

    # 注入 click 監聽器
    page.evaluate("""() => {
        window.__pw_clicks = [];
        document.getElementById('layar').addEventListener('click', e => {
            window.__pw_clicks.push({x: e.clientX, y: e.clientY, t: Date.now()});
        }, true);
        document.getElementById('layar').addEventListener('mousedown', e => {
            window.__pw_clicks.push({type:'down', x: e.clientX, y: e.clientY, t: Date.now()});
        }, true);
    }""")

    page.bring_to_front()

    # 截圖：點擊前
    page.screenshot(path="el_before.png")
    state_before = _read_toggle_state_halus(page)
    print(f"點擊前 toggle = {state_before}")
    print(f"點擊前 halus left/right = ", end="", file=sys.stderr)

    # 試各個位置
    for label, fx, fy in [
        ("center-bottom", 0.50, 0.94),
        ("layar-536", 0.536, 0.937),
        ("layar-54", 0.54, 0.937),
    ]:
        page.evaluate("() => { window.__pw_clicks = []; }")
        _canvas_click(page, fx, fy, f"{label}")
        time.sleep(0.5)
        clicks = page.evaluate("() => window.__pw_clicks")
        state = _read_toggle_state_halus(page)
        print(f"  {label} ({fx:.3f},{fy:.3f}): clicks={len(clicks)} state={state}")
        for c in clicks:
            print(f"    {c}")
        time.sleep(0.5)

    page.screenshot(path="el_after.png")
    print("截圖: el_before.png / el_after.png")
    ctx.close()
