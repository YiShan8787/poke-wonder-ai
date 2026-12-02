"""試 drag（滑動）方式觸發 auto toggle，並監測 halus 白圓位置變化。"""
import os, sys, time

if hasattr(sys.stdout, "reconfigure"): sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"): sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from playwright.sync_api import sync_playwright
from login import wait_for_canvas, _canvas_click
from auto_check import _wait_for_world, _read_toggle_state_halus, _sample_region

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

    # 等更久 — 最多 60 秒等 loading 真正消失
    # 策略：等 #layar-halus 白圓可讀且穩定
    print("等 halus toggle 穩定...", file=sys.stderr)
    for tick in range(60):
        time.sleep(1)
        left = _sample_region(page, 0.08, 0.925, 0.17, 0.965, "layar-halus")
        right = _sample_region(page, 0.17, 0.925, 0.26, 0.965, "layar-halus")
        if left > 0:
            print(f"  t={tick+1}s  left={left:.3f}  right={right:.3f}", file=sys.stderr)
            break
        print(f"  t={tick+1}s  halus not ready yet (left={left})", file=sys.stderr)

    page.bring_to_front()
    page.screenshot(path="drag_before.png")
    state_before = _read_toggle_state_halus(page)
    print(f"點擊前 state={state_before}")

    # 嘗試 1: 簡單 click 在 center (0.50, 0.94)
    page.mouse.click(640, 676)
    time.sleep(1.5)
    s1 = _read_toggle_state_halus(page)
    page.screenshot(path="drag_click_center.png")
    print(f"click center (640,676): state={s1}")

    # 嘗試 2: drag 從左側白圓 → 右側
    # 白圓在 #layar-halus x≈169-246, y≈676
    # 如果是 slider，從 (200,676) drag 到 (280,676)
    page.mouse.move(200, 676)
    time.sleep(0.1)
    page.mouse.down()
    time.sleep(0.1)
    page.mouse.move(280, 676, steps=5)
    time.sleep(0.1)
    page.mouse.up()
    time.sleep(1.5)
    s2 = _read_toggle_state_halus(page)
    page.screenshot(path="drag_slider.png")
    print(f"drag (200→280, y=676): state={s2}")

    # 嘗試 3: drag 在 #layar 的 center area
    # center x=640 → 720 (slider 右移)
    page.mouse.move(640, 676)
    time.sleep(0.1)
    page.mouse.down()
    time.sleep(0.1)
    page.mouse.move(720, 676, steps=5)
    time.sleep(0.1)
    page.mouse.up()
    time.sleep(1.5)
    s3 = _read_toggle_state_halus(page)
    page.screenshot(path="drag_center.png")
    print(f"drag (640→720, y=676): state={s3}")

    # 嘗試 4: 等 30 秒後再試（等 loading 真正消失）
    print("\n等待 30 秒後再試...", file=sys.stderr)
    for t in range(30):
        time.sleep(1)
        left = _sample_region(page, 0.08, 0.925, 0.17, 0.965, "layar-halus")
        right = _sample_region(page, 0.17, 0.925, 0.26, 0.965, "layar-halus")
        if t % 10 == 9 or t == 0:
            print(f"  t={t+1}s  halus left={left:.3f}  right={right:.3f}", file=sys.stderr)

    page.screenshot(path="drag_after30s.png")
    page.mouse.click(640, 676)
    time.sleep(2)
    s4 = _read_toggle_state_halus(page)
    page.screenshot(path="drag_after30s_click.png")
    print(f"click after 30s wait: state={s4}")

    ctx.close()
