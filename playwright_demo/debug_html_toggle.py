"""找 AUTO toggle 的 HTML 元素。"""
import os, sys, time, json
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
    time.sleep(2)
    page.bring_to_front()

    # 1. 找所有靠近 AUTO toggle 位置的 HTML 元素（y=640-710，x=640-900）
    print("=== 底部 AUTO 區域的 HTML 元素 ===")
    elements = page.evaluate("""() => {
        const result = [];
        for (const el of document.querySelectorAll('*')) {
            const rect = el.getBoundingClientRect();
            if (rect.top > 640 && rect.bottom < 710 && rect.left > 640 && rect.right < 900) {
                const st = window.getComputedStyle(el);
                if (st.display === 'none' || st.visibility === 'hidden' || st.opacity === '0') continue;
                result.push({
                    tag: el.tagName, id: el.id,
                    cls: el.className?.toString()?.substring(0,80),
                    text: el.textContent?.trim()?.substring(0,40),
                    rect: {t: Math.round(rect.top), l: Math.round(rect.left),
                           b: Math.round(rect.bottom), r: Math.round(rect.right)},
                    pe: st.pointerEvents, zIndex: st.zIndex,
                    attrs: Array.from(el.attributes).map(a=>a.name+'='+a.value.substring(0,30)).join(' ')
                });
            }
        }
        return result;
    }""")
    for el in elements:
        print(json.dumps(el, ensure_ascii=False))

    # 2. elementsFromPoint 在 toggle 位置
    print("\n=== elementsFromPoint at (805, 676) ===")
    top_els = page.evaluate("""() =>
        document.elementsFromPoint(805, 676).slice(0,8).map(e => {
            const r = e.getBoundingClientRect();
            const s = window.getComputedStyle(e);
            return {
                tag: e.tagName, id: e.id, cls: e.className?.toString()?.substring(0,60),
                pe: s.pointerEvents, zIndex: s.zIndex,
                rect: {t:Math.round(r.top),l:Math.round(r.left),b:Math.round(r.bottom),r:Math.round(r.right)}
            };
        })
    """)
    for el in top_els:
        print(json.dumps(el, ensure_ascii=False))

    # 3. 試 Playwright locator 找 "AUTO" 文字
    print("\n=== Playwright locator: text=AUTO ===")
    auto_els = page.locator("text=AUTO")
    print(f"count={auto_els.count()}")
    for i in range(auto_els.count()):
        el = auto_els.nth(i)
        try:
            bb = el.bounding_box()
            txt = el.inner_text()
            print(f"  [{i}] text={txt!r} box={bb}")
        except Exception as e:
            print(f"  [{i}] err={e}")

    page.screenshot(path="html_toggle_debug.png")
    print("\n截圖: html_toggle_debug.png")
    ctx.close()
