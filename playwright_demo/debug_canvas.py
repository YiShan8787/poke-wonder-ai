"""偵錯：確認 canvas 能否 getImageData，並找全畫面最亮點。"""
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
    _wait_for_world(page, timeout=30)
    time.sleep(1)

    # 確認 canvas 能否讀取
    info = page.evaluate("""() => {
        const cv = document.getElementById('layar');
        if (!cv) return {error: 'no canvas'};
        try {
            const ctx = cv.getContext('2d');
            const d = ctx.getImageData(0, 0, 1, 1).data;
            return {w: cv.width, h: cv.height, cssW: cv.clientWidth, cssH: cv.clientHeight,
                    pixel00: Array.from(d), tainted: false};
        } catch(e) {
            return {w: cv.width, h: cv.height, tainted: true, err: e.toString()};
        }
    }""")
    print("Canvas info:", info)

    # 全畫面 32x18 格掃描最亮點
    top10 = page.evaluate("""() => {
        const cv = document.getElementById('layar');
        if (!cv || !cv.width) return [];
        const W=32, H=18;
        const tmp = document.createElement('canvas');
        tmp.width=W; tmp.height=H;
        const c=tmp.getContext('2d');
        c.drawImage(cv, 0, 0, cv.width, cv.height, 0, 0, W, H);
        const d=c.getImageData(0,0,W,H).data;
        const pts=[];
        for(let y=0;y<H;y++) for(let x=0;x<W;x++){
            const i=(y*W+x)*4;
            const b=(d[i]*0.299+d[i+1]*0.587+d[i+2]*0.114)/255;
            pts.push({x: parseFloat((x/W).toFixed(2)), y: parseFloat((y/H).toFixed(2)), b: parseFloat(b.toFixed(3))});
        }
        pts.sort((a,b2)=>b2.b-a.b);
        return pts.slice(0,10);
    }""")
    print("\n全畫面最亮 10 點：")
    for pt in top10:
        bar = "█" * int(pt["b"] * 20)
        print(f"  x={pt['x']:.2f} y={pt['y']:.2f}  b={pt['b']:.3f}  {bar}")

    page.screenshot(path="canvas_debug.png")
    print("\n截圖: canvas_debug.png")
    ctx.close()
