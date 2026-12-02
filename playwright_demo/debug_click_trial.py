"""試驗多個座標點擊，每次截圖，找 Auto toggle 正確點擊位置。"""
import os, sys, time

if hasattr(sys.stdout, "reconfigure"): sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"): sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from playwright.sync_api import sync_playwright
from login import wait_for_canvas, _canvas_click
from auto_check import _wait_for_world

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
    time.sleep(1)

    page.screenshot(path="trial_0_base.png")
    print("base 截圖: trial_0_base.png")

    # 試驗座標：(x, y, 說明)
    trials = [
        (0.17, 0.947, "左側白圓中心"),
        (0.22, 0.947, "白圓右側 track"),
        (0.14, 0.947, "白圓左側"),
        (0.50, 0.947, "畫面中央"),
        (0.50, 0.90,  "畫面中央偏上"),
    ]

    for i, (fx, fy, label) in enumerate(trials, 1):
        # 用 page.mouse.click 直接點擊 viewport 比例座標
        vx = 1280 * fx
        vy = 720 * fy
        print(f"\n[{i}] 點擊 {label} ({fx:.2f},{fy:.2f}) → viewport ({vx:.0f},{vy:.0f})")
        page.mouse.click(vx, vy)
        time.sleep(1.5)
        path = f"trial_{i}_{label.replace(' ','_')}.png"
        page.screenshot(path=path)
        print(f"    截圖: {path}")

    ctx.close()
