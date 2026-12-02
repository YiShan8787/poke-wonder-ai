"""偵錯：掃描 bottom 區域的所有可見 HTML 元素，找 Auto 按鈕。"""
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
    _canvas_click(page, 0.5, 0.74, "繼續")
    _wait_for_world(page, timeout=60)
    time.sleep(1)

    # 掃描所有可見元素（排除 canvas 本身）
    elements = page.evaluate("""() => {
        const vp = {w: window.innerWidth, h: window.innerHeight};
        const result = [];
        const all = document.querySelectorAll('*');
        for (const el of all) {
            if (el.tagName === 'CANVAS') continue;
            const r = el.getBoundingClientRect();
            if (r.width < 2 || r.height < 2) continue;
            if (r.bottom < vp.h * 0.6) continue;  // 只看下方 40%
            const style = window.getComputedStyle(el);
            if (style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0') continue;
            result.push({
                tag: el.tagName,
                id: el.id || '',
                cls: el.className || '',
                text: el.innerText?.slice(0,50) || '',
                x: parseFloat((r.left/vp.w).toFixed(2)),
                y: parseFloat((r.top/vp.h).toFixed(2)),
                w: parseFloat((r.width/vp.w).toFixed(2)),
                h: parseFloat((r.height/vp.h).toFixed(2)),
                bg: style.backgroundColor,
                color: style.color,
            });
        }
        return result.slice(0, 50);
    }""")

    print(f"\n底部可見 HTML 元素（共 {len(elements)} 個）：")
    for el in elements:
        txt = el['text'].strip()[:30]
        print(f"  <{el['tag']}#{el['id']}.{el['cls'][:20]}> '{txt}'  "
              f"pos=({el['x']:.2f},{el['y']:.2f}) size={el['w']:.2f}x{el['h']:.2f}  "
              f"bg={el['bg']} color={el['color']}")

    page.screenshot(path="dom_debug.png")
    print("\n截圖: dom_debug.png")
    ctx.close()
