"""偵錯：進入世界後截圖並分析底部橫條亮度，找 Auto 按鈕位置。"""
import os, sys, time, json

if hasattr(sys.stdout, "reconfigure"): sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"): sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from playwright.sync_api import sync_playwright
from login import wait_for_canvas, _canvas_click

USER_DATA_DIR = os.path.join(os.path.expanduser("~"), ".poke-wonder-session")

with sync_playwright() as p:
    ctx = p.chromium.launch_persistent_context(USER_DATA_DIR, headless=False,
        viewport={"width":1280,"height":720})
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

    # 等中央亮度穩定（同 auto_check 的 _wait_for_world）
    from auto_check import _wait_for_world, _sample_region
    _wait_for_world(page, timeout=20)
    time.sleep(1)

    # 截圖：進入世界後原始狀態
    page.screenshot(path="world_state.png")
    print("截圖: world_state.png")

    # 分析底部整個寬度各 y 位置的亮度分布
    analysis = page.evaluate("""() => {
        const cv = document.getElementById('layar');
        if (!cv || !cv.width) return null;
        const W = 128, H_bands = 10;
        const result = {};
        // 掃描 y = 0.75 ~ 1.0，每 0.025 一行
        for (let yi = 0; yi < H_bands; yi++) {
            const yRatio = 0.75 + yi * 0.025;
            const tmp = document.createElement('canvas');
            tmp.width = W; tmp.height = 1;
            const ctx = tmp.getContext('2d');
            ctx.drawImage(cv, 0, cv.height*yRatio, cv.width, cv.height*0.02, 0,0,W,1);
            const d = ctx.getImageData(0,0,W,1).data;
            const cols = [];
            for (let x=0;x<W;x++) {
                const i=x*4;
                cols.push(parseFloat(((d[i]*0.299+d[i+1]*0.587+d[i+2]*0.114)/255).toFixed(3)));
            }
            const avg = cols.reduce((a,b)=>a+b,0)/W;
            const maxB = Math.max(...cols);
            const maxX = cols.indexOf(maxB);
            result[yRatio.toFixed(3)] = { avg: avg.toFixed(3), maxB: maxB.toFixed(3), maxX, xRatio: (maxX/(W-1)).toFixed(2) };
        }
        return result;
    }""")

    print("\n底部亮度分析（y比例 → 平均亮度 / 最亮x位置）：")
    for y, info in (analysis or {}).items():
        bar = "█" * int(float(info["maxB"]) * 20)
        print(f"  y={y}: avg={info['avg']} maxB={info['maxB']} @x={info['xRatio']} {bar}")

    ctx.close()
