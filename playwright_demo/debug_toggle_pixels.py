"""高解析掃描 canvas 底部，找 Auto toggle 實際像素位置。"""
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

    # 列出頁面所有 canvas
    canvases = page.evaluate("""() => {
        return Array.from(document.querySelectorAll('canvas')).map(c => ({
            id: c.id, cls: c.className, w: c.width, h: c.height,
            cssW: c.clientWidth, cssH: c.clientHeight,
            ctx: c.__proto__.constructor.name
        }));
    }""")
    print("頁面所有 canvas:")
    for c in canvases:
        print(f"  #{c['id']} .{c['cls']}  {c['w']}x{c['h']}  css:{c['cssW']}x{c['cssH']}")

    # 截一張當前狀態圖
    page.screenshot(path="toggle_before.png")
    print("截圖: toggle_before.png")

    # 高解析掃描 canvas 底部 y=0.80~1.0，找最亮的像素行
    rows = page.evaluate("""() => {
        const cv = document.getElementById('layar');
        if (!cv) return [];
        const ctx2d = cv.getContext('2d');
        const W = cv.width, H = cv.height;
        const startY = Math.floor(H * 0.80);
        const result = [];
        for (let y = startY; y < H; y++) {
            const d = ctx2d.getImageData(0, y, W, 1).data;
            let maxB = 0, maxX = 0;
            let sumB = 0;
            for (let x = 0; x < W; x++) {
                const i = x * 4;
                const b = (d[i]*0.299 + d[i+1]*0.587 + d[i+2]*0.114) / 255;
                sumB += b;
                if (b > maxB) { maxB = b; maxX = x; }
            }
            if (maxB > 0.30) {
                result.push({
                    y: y,
                    yR: parseFloat((y/H).toFixed(3)),
                    maxB: parseFloat(maxB.toFixed(3)),
                    maxX: maxX,
                    xR: parseFloat((maxX/W).toFixed(3)),
                    avgB: parseFloat((sumB/W).toFixed(3))
                });
            }
        }
        return result;
    }""")

    print(f"\n底部最亮像素行（maxB > 0.30，共 {len(rows)} 行）：")
    for r in rows:
        bar = "#" * int(r["maxB"] * 20)
        print(f"  y={r['yR']:.3f}(px {r['y']})  maxB={r['maxB']:.3f}  avg={r['avgB']:.3f}  @x={r['xR']:.3f}(px {r['maxX']})  {bar}")

    # 如果找到亮點，對該區域做更細緻掃描
    if rows:
        best = max(rows, key=lambda r: r["maxB"])
        print(f"\n最亮點: y={best['yR']:.3f} x={best['xR']:.3f} maxB={best['maxB']:.3f}")
        # 對周圍 30x30 像素做完整掃描
        detail = page.evaluate("""([bx, by]) => {
            const cv = document.getElementById('layar');
            const ctx2d = cv.getContext('2d');
            const W = cv.width, H = cv.height;
            const sx = Math.max(0, bx - 30), ex = Math.min(W, bx + 30);
            const sy = Math.max(0, by - 15), ey = Math.min(H, by + 15);
            const d = ctx2d.getImageData(sx, sy, ex-sx, ey-sy).data;
            const pts = [];
            let idx = 0;
            for (let y = sy; y < ey; y++) {
                for (let x = sx; x < ex; x++) {
                    const b = (d[idx]*0.299 + d[idx+1]*0.587 + d[idx+2]*0.114) / 255;
                    // 收集全部點，不限亮度
                    pts.push({x, y, xR: parseFloat((x/W).toFixed(3)), yR: parseFloat((y/H).toFixed(3)), b: parseFloat(b.toFixed(3)), r: d[idx], g: d[idx+1], bl: d[idx+2]});
                    idx += 4;
                }
            }
            // 按亮度排序，回傳最亮的 30 個
            pts.sort((a,b2) => b2.b - a.b);
            return pts.slice(0, 30);
        }""", [best["maxX"], best["y"]])
        print(f"\n周圍高亮點（b>0.50，共 {len(detail)} 個）：")
        for pt in detail[:30]:
            rgb_str = "rgb(" + str(pt['r']) + "," + str(pt['g']) + "," + str(pt['bl']) + ")"
            print(f"  x={pt['xR']:.3f}(px {pt['x']})  y={pt['yR']:.3f}(px {pt['y']})  b={pt['b']:.3f}  {rgb_str}")

    ctx.close()
