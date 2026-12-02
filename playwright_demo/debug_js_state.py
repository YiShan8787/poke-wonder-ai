"""查找遊戲的 JS 全域變數中是否有 auto 狀態，並用 MutationObserver 監測 DOM 變化。"""
import os, sys, time, json
if hasattr(sys.stdout, "reconfigure"): sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"): sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from playwright.sync_api import sync_playwright
from login import wait_for_canvas, _canvas_click
from auto_check import _wait_for_world

USER_DATA_DIR = os.path.join(os.path.expanduser("~"), ".poke-wonder-session")

JS_SPY = """
window.__pw_auto_events = [];
// 監測所有 XHR/fetch 請求，找 auto 相關
const origFetch = window.fetch;
window.fetch = function(...args) {
    const url = args[0]?.toString?.() || '';
    return origFetch.apply(this, args).then(r => {
        if (url.includes('auto') || url.includes('laga') || url.includes('battle')) {
            r.clone().json().then(j => {
                window.__pw_auto_events.push({type:'fetch', url, data: JSON.stringify(j).substring(0,200)});
            }).catch(()=>{});
        }
        return r;
    });
};

// 監測 console.log
const origLog = console.log;
console.log = function(...args) {
    const msg = args.map(a=>typeof a==='string'?a:JSON.stringify(a)).join(' ');
    if (msg.toLowerCase().includes('auto')) {
        window.__pw_auto_events.push({type:'log', msg: msg.substring(0,200)});
    }
    origLog.apply(this, args);
};
"""

with sync_playwright() as p:
    ctx = p.chromium.launch_persistent_context(USER_DATA_DIR, headless=False, viewport={"width":1280,"height":720})
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    page.add_init_script(script=JS_SPY)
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

    # 截圖看目前狀態
    page.screenshot(path="js_state_before.png")

    # 掃描 window 全域變數找 auto 相關
    print("=== window 全域 auto 相關變數 ===")
    auto_vars = page.evaluate("""() => {
        const result = {};
        for (const key of Object.keys(window)) {
            if (key.toLowerCase().includes('auto') || key.toLowerCase().includes('laga') || key.toLowerCase().includes('battle')) {
                try {
                    const v = window[key];
                    result[key] = typeof v === 'object' ? JSON.stringify(v).substring(0,100) : String(v).substring(0,100);
                } catch(e) { result[key] = 'err'; }
            }
        }
        return result;
    }""")
    for k, v in auto_vars.items():
        print(f"  {k}: {v}")

    # 在 #layar 底部掃描更細緻的 y 範圍，找 toggle 像素
    print("\n=== #layar 底部詳細掃描（y=218-240 全行）===")
    scan = page.evaluate("""() => {
        const c = document.getElementById('layar');
        const ctx2d = c.getContext('2d', {willReadFrequently:true});
        const rows = [];
        for (let y = 218; y <= 239; y++) {
            const img = ctx2d.getImageData(0, y, 427, 1);
            const data = img.data;
            let maxBr = 0, maxX = 0;
            const brightest = [];
            for (let x = 0; x < 427; x++) {
                const i = x * 4;
                const br = (data[i]+data[i+1]+data[i+2]) / 3 / 255;
                if (br > maxBr) { maxBr = br; maxX = x; }
                if (br > 0.5) brightest.push({x, br: br.toFixed(2), rgb: [data[i],data[i+1],data[i+2]]});
            }
            if (maxBr > 0.3 || brightest.length > 0) {
                rows.push({y, maxBr: maxBr.toFixed(3), maxX, brightest: brightest.slice(0,10)});
            }
        }
        return rows;
    }""")
    if scan:
        for row in scan:
            print(json.dumps(row))
    else:
        print("  (無亮度>0.3的像素)")

    # 點擊 auto toggle 一次
    print("\n點擊 auto toggle (0.628, 0.939)...")
    page.mouse.click(805, 676)
    time.sleep(2.0)

    # 看 auto 事件
    events = page.evaluate("() => window.__pw_auto_events")
    print(f"\nauto 事件 ({len(events)} 個):")
    for ev in events:
        print(json.dumps(ev, ensure_ascii=False))

    # 再掃描一次看是否有變化
    print("\n=== 點擊後 #layar 底部掃描 ===")
    scan2 = page.evaluate("""() => {
        const c = document.getElementById('layar');
        const ctx2d = c.getContext('2d', {willReadFrequently:true});
        const rows = [];
        for (let y = 218; y <= 239; y++) {
            const img = ctx2d.getImageData(0, y, 427, 1);
            const data = img.data;
            let maxBr = 0, maxX = 0;
            const brightest = [];
            for (let x = 0; x < 427; x++) {
                const i = x * 4;
                const br = (data[i]+data[i+1]+data[i+2]) / 3 / 255;
                if (br > maxBr) { maxBr = br; maxX = x; }
                if (br > 0.5) brightest.push({x, br: br.toFixed(2), rgb: [data[i],data[i+1],data[i+2]]});
            }
            if (maxBr > 0.3 || brightest.length > 0) {
                rows.push({y, maxBr: maxBr.toFixed(3), maxX, brightest: brightest.slice(0,10)});
            }
        }
        return rows;
    }""")
    if scan2:
        for row in scan2:
            print(json.dumps(row))
    else:
        print("  (無亮度>0.3的像素)")

    page.screenshot(path="js_state_after.png")
    print("\n截圖: js_state_before.png / js_state_after.png")
    ctx.close()
