"""進入世界後固定等待 20 秒，截圖確認遊戲實際狀態。"""
import os, sys, time

if hasattr(sys.stdout, "reconfigure"): sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"): sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from playwright.sync_api import sync_playwright
from login import wait_for_canvas, _canvas_click
from auto_check import _sample_region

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

    # 固定等 20 秒
    for i in range(20):
        time.sleep(1)
        bl = _sample_region(page, 0.30, 0.25, 0.70, 0.65, "layar-halus")
        bw = _sample_region(page, 0.25, 0.30, 0.75, 0.65, "layar")
        print(f"  t={i+1:2d}s  layar-halus_center={bl:.3f}  layar_center={bw:.3f}")

    page.screenshot(path="state_20s.png")
    print("\n截圖: state_20s.png")

    # 等更久 — 再等 60 秒，每 10 秒截一張
    for j in range(6):
        time.sleep(10)
        bl = _sample_region(page, 0.30, 0.25, 0.70, 0.65, "layar-halus")
        path = f"state_{20+(j+1)*10}s.png"
        page.screenshot(path=path)
        print(f"  t={20+(j+1)*10}s  layar-halus_center={bl:.3f}  截圖:{path}")

    ctx.close()
