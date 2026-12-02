"""讀取 api/simpanan 完整回傳，找 auto 相關欄位。"""
import os, sys, time, json

if hasattr(sys.stdout, "reconfigure"): sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"): sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from playwright.sync_api import sync_playwright
from login import wait_for_canvas, _canvas_click
from auto_check import _wait_for_world, _JS_FETCH_HOOK

USER_DATA_DIR = os.path.join(os.path.expanduser("~"), ".poke-wonder-session")

with sync_playwright() as p:
    ctx = p.chromium.launch_persistent_context(USER_DATA_DIR, headless=False, viewport={"width":1280,"height":720})
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    page.add_init_script(script=_JS_FETCH_HOOK)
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
    time.sleep(3)

    # 等 hook 攔截到 api/simpanan
    for _ in range(10):
        time.sleep(1)
        if page.evaluate("() => window.__pw_simpanan?.saves?.length > 0"):
            break

    save = page.evaluate("""() => {
        const saves = window.__pw_simpanan?.saves || [];
        return saves.length ? saves[saves.length-1] : null;
    }""")

    if save:
        print("=== api/simpanan 存檔欄位 ===")
        for k, v in save.items():
            if isinstance(v, (list, dict)):
                print(f"  {k}: [{type(v).__name__} len={len(v)}]")
            else:
                print(f"  {k}: {v!r}")
        # 找 auto 相關欄位
        auto_fields = {k: v for k, v in save.items() if 'auto' in k.lower() or 'otom' in k.lower() or 'laga' in k.lower() or 'battle' in k.lower()}
        print("\n=== auto 相關欄位 ===")
        if auto_fields:
            for k, v in auto_fields.items():
                print(f"  {k}: {v!r}")
        else:
            print("  (無明顯 auto 欄位，列出全部鍵)")
            print("  keys:", list(save.keys()))
    else:
        print("未攔截到 api/simpanan 資料")

    ctx.close()
