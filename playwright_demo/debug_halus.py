"""掃描 #layar-halus（UI 疊加層 canvas）底部找 Auto toggle。"""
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

    # 掃描 #layar-halus 底部 y=0.80~1.0
    rows = page.evaluate("""() => {
        const cv = document.getElementById('layar-halus');
        if (!cv) return {error: 'no layar-halus'};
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
            if (maxB > 0.60) {
                result.push({
                    y: y, yR: parseFloat((y/H).toFixed(3)),
                    maxB: parseFloat(maxB.toFixed(3)),
                    maxX: maxX, xR: parseFloat((maxX/W).toFixed(3)),
                    avgB: parseFloat((sumB/W).toFixed(3))
                });
            }
        }
        return result;
    }""")

    if isinstance(rows, dict) and "error" in rows:
        print("錯誤:", rows)
    else:
        print(f"#layar-halus 底部最亮像素行（maxB > 0.60，共 {len(rows)} 行）：")
        for r in rows:
            bar = "#" * int(r["maxB"] * 20)
            print(f"  y={r['yR']:.3f}(px {r['y']})  maxB={r['maxB']:.3f}  avg={r['avgB']:.3f}  @x={r['xR']:.3f}(px {r['maxX']})  {bar}")

        if rows:
            # 找最亮的一行，做周圍詳細掃描
            best = max(rows, key=lambda r: r["maxB"])
            print(f"\n最亮點: y={best['yR']:.3f} x={best['xR']:.3f} maxB={best['maxB']:.3f}")

            detail = page.evaluate("""([bx, by]) => {
                const cv = document.getElementById('layar-halus');
                const ctx2d = cv.getContext('2d');
                const W = cv.width, H = cv.height;
                const sx = Math.max(0, bx - 60), ex = Math.min(W, bx + 60);
                const sy = Math.max(0, by - 20), ey = Math.min(H, by + 20);
                const d = ctx2d.getImageData(sx, sy, ex-sx, ey-sy).data;
                const pts = [];
                let idx = 0;
                for (let y = sy; y < ey; y++) {
                    for (let x = sx; x < ex; x++) {
                        const b = (d[idx]*0.299 + d[idx+1]*0.587 + d[idx+2]*0.114) / 255;
                        pts.push({x, y, xR: parseFloat((x/W).toFixed(3)), yR: parseFloat((y/H).toFixed(3)),
                                  b: parseFloat(b.toFixed(3)), r: d[idx], g: d[idx+1], bl: d[idx+2], a: d[idx+3]});
                        idx += 4;
                    }
                }
                pts.sort((a,b2) => b2.b - a.b);
                return pts.slice(0, 40);
            }""", [best["maxX"], best["y"]])

            print(f"\n周圍最亮 40 點：")
            for pt in detail:
                rgb_str = "rgb(" + str(pt['r']) + "," + str(pt['g']) + "," + str(pt['bl']) + ") a=" + str(pt['a'])
                print(f"  x={pt['xR']:.3f}(px {pt['x']})  y={pt['yR']:.3f}(px {pt['y']})  b={pt['b']:.3f}  {rgb_str}")

    ctx.close()
