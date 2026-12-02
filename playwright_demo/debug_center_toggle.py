"""掃描各個 canvas 底部中央區域，找 Auto toggle（使用者說在畫面中間下方）。"""
import os, sys, time

if hasattr(sys.stdout, "reconfigure"): sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"): sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from playwright.sync_api import sync_playwright
from login import wait_for_canvas, _canvas_click
from auto_check import _wait_for_world

USER_DATA_DIR = os.path.join(os.path.expanduser("~"), ".poke-wonder-session")

def scan_canvas_bottom(page, canvas_id, threshold=0.40):
    """掃描 canvas 底部 y=0.80~1.0，回傳最亮行。"""
    rows = page.evaluate("""([cid, thr]) => {
        const cv = document.getElementById(cid);
        if (!cv || !cv.width || !cv.clientWidth) return {error: 'not visible'};
        const ctx2d = cv.getContext('2d');
        const W = cv.width, H = cv.height;
        const startY = Math.floor(H * 0.80);
        const result = [];
        for (let y = startY; y < H; y++) {
            let d;
            try { d = ctx2d.getImageData(0, y, W, 1).data; } catch(e) { return {error: e.toString()}; }
            let maxB = 0, maxX = 0, sumB = 0;
            for (let x = 0; x < W; x++) {
                const i = x * 4;
                const b = (d[i]*0.299 + d[i+1]*0.587 + d[i+2]*0.114) / 255;
                sumB += b;
                if (b > maxB) { maxB = b; maxX = x; }
            }
            if (maxB > thr) result.push({
                y, yR: parseFloat((y/H).toFixed(3)),
                maxB: parseFloat(maxB.toFixed(3)),
                maxX, xR: parseFloat((maxX/W).toFixed(3)),
                avgB: parseFloat((sumB/W).toFixed(3))
            });
        }
        return {rows: result, W, H, cssW: cv.clientWidth, cssH: cv.clientHeight};
    }""", [canvas_id, threshold])
    return rows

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

    # 截圖 before
    page.screenshot(path="center_before.png")
    print("截圖: center_before.png")

    # 掃描各 canvas
    for cid in ["layar-halus", "layar-umum", "layar"]:
        print(f"\n=== #{cid} ===")
        res = scan_canvas_bottom(page, cid, threshold=0.35)
        if isinstance(res, dict) and "error" in res:
            print(f"  錯誤: {res['error']}")
            continue
        rows = res.get("rows", [])
        print(f"  canvas={res['W']}x{res['H']}  css={res['cssW']}x{res['cssH']}")
        print(f"  最亮行（maxB>0.35，共 {len(rows)} 行）：")
        # 只顯示 x=0.35~0.65（中央）範圍的行
        center_rows = [r for r in rows if 0.35 <= r["xR"] <= 0.65]
        for r in center_rows[:20]:
            bar = "#" * int(r["maxB"] * 20)
            print(f"    y={r['yR']:.3f}  maxB={r['maxB']:.3f}  avg={r['avgB']:.3f}  @x={r['xR']:.3f}  {bar}")
        if not center_rows:
            # 顯示所有行（按亮度排序）
            all_sorted = sorted(rows, key=lambda r: r["maxB"], reverse=True)
            print("  （中央無亮點，改顯示全部最亮前 10 行）：")
            for r in all_sorted[:10]:
                bar = "#" * int(r["maxB"] * 20)
                print(f"    y={r['yR']:.3f}  maxB={r['maxB']:.3f}  avg={r['avgB']:.3f}  @x={r['xR']:.3f}  {bar}")

    # 嘗試在中央底部點擊 (0.50, 0.93)
    print("\n點擊 (0.50, 0.93)...")
    _canvas_click(page, 0.50, 0.93, "center-auto")
    time.sleep(1.5)

    page.screenshot(path="center_after.png")
    print("截圖: center_after.png")

    ctx.close()
