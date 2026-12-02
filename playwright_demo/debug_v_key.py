"""測試 V 鍵是否為 AUTO 切換的快捷鍵。瀏覽器保持開啟不關閉。"""
import os, sys, time, io, json
if hasattr(sys.stdout, "reconfigure"): sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"): sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from PIL import Image
from playwright.sync_api import sync_playwright
from login import wait_for_canvas, _canvas_click
from auto_check import _wait_for_world

USER_DATA_DIR = os.path.join(os.path.expanduser("~"), ".poke-wonder-session")

def toggle_brightness(page):
    """回傳 (left_br, right_br) 在 toggle 橢圓區域（viewport x=770-842, y=664-690）。"""
    shot = page.screenshot()
    img = Image.open(io.BytesIO(shot)).convert("RGB")
    crop = img.crop((770, 664, 842, 690))
    w, h = crop.size
    half = w // 2
    def avg(r): return sum((x+y+z)/3 for x,y,z in r.getdata()) / len(list(r.getdata())) / 255
    return avg(crop.crop((0,0,half,h))), avg(crop.crop((half,0,w,h)))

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
    time.sleep(2)
    page.bring_to_front()

    # 先清對話框
    for i in range(5):
        _canvas_click(page, 0.945, 0.953, f"d{i+1}")
        time.sleep(0.6)
    time.sleep(1.5)

    # 讀取初始狀態
    l0, r0 = toggle_brightness(page)
    state0 = "on" if r0 > l0 + 0.08 else ("off" if l0 > r0 + 0.08 else "unknown")
    print(f"初始狀態: {state0}  (left={l0:.3f} right={r0:.3f})")
    page.screenshot(path="v_key_before.png")

    # 嘗試 V 鍵
    print("按下 V 鍵...")
    page.keyboard.press("v")
    time.sleep(1.5)
    l1, r1 = toggle_brightness(page)
    state1 = "on" if r1 > l1 + 0.08 else ("off" if l1 > r1 + 0.08 else "unknown")
    print(f"V 鍵後狀態: {state1}  (left={l1:.3f} right={r1:.3f})")
    page.screenshot(path="v_key_after.png")

    if state1 != state0:
        print("✅ V 鍵有效！狀態改變")
    else:
        # 再試大寫 V
        print("V 鍵無效，試大寫 V...")
        page.keyboard.press("V")
        time.sleep(1.5)
        l2, r2 = toggle_brightness(page)
        state2 = "on" if r2 > l2 + 0.08 else ("off" if l2 > r2 + 0.08 else "unknown")
        print(f"大寫 V 後: {state2}  (left={l2:.3f} right={r2:.3f})")
        page.screenshot(path="v_key_upper_after.png")
        if state2 != state0:
            print("✅ 大寫 V 有效！")
        else:
            print("❌ V 鍵和 Shift+V 都無效")

    # ⚠️ 不關閉瀏覽器
    print("\n瀏覽器保持開啟（不呼叫 ctx.close()）")
    # ctx.close()  # 刻意不關閉
