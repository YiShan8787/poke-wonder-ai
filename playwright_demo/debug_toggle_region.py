"""掃描底部 AUTO toggle 區域像素，確認在哪個 canvas 和確切位置。"""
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
    time.sleep(2)

    page.bring_to_front()
    page.screenshot(path="toggle_region_before.png")

    # 掃描 AUTO toggle 區域（viewport y≈665-695，x≈680-860）
    # 在 #layar-halus 和 #layar 兩個 canvas 分別掃描
    result = page.evaluate("""() => {
        const canvases = ['layar-halus', 'layar', 'layar-umum'];
        const out = {};
        // 掃描 bottom 區域：viewport y=660-700，x=670-870
        const vx1=670, vx2=870, vy1=660, vy2=700;

        for (const cid of canvases) {
            const c = document.getElementById(cid);
            if (!c) { out[cid] = 'not found'; continue; }
            const rect = c.getBoundingClientRect();
            const sx = c.width / rect.width;
            const sy = c.height / rect.height;
            // viewport → canvas coordinates
            const cx1 = Math.round((vx1 - rect.left) * sx);
            const cy1 = Math.round((vy1 - rect.top) * sy);
            const cx2 = Math.round((vx2 - rect.left) * sx);
            const cy2 = Math.round((vy2 - rect.top) * sy);
            const w = cx2 - cx1, h = cy2 - cy1;
            if (w<=0 || h<=0 || cx1<0 || cy1<0 || cx2>c.width || cy2>c.height) {
                out[cid] = `out of bounds: canvas=${c.width}x${c.height} region=(${cx1},${cy1})-(${cx2},${cy2})`;
                continue;
            }
            try {
                const ctx2d = c.getContext('2d', {willReadFrequently:true});
                const img = ctx2d.getImageData(cx1, cy1, w, h);
                const data = img.data;
                // 找最亮的像素列（x scan）
                const colAvg = [];
                for (let dx=0; dx<w; dx++) {
                    let sum=0;
                    for (let dy=0; dy<h; dy++) {
                        const i=(dy*w+dx)*4;
                        sum += (data[i]+data[i+1]+data[i+2])/3;
                    }
                    colAvg.push(sum/h/255);
                }
                // 找最高亮度的 x 位置
                const maxBr = Math.max(...colAvg);
                const maxIdx = colAvg.indexOf(maxBr);
                // 整個區域平均
                let total=0; for(let v of colAvg) total+=v;
                // 左半 (前50%) vs 右半
                let leftSum=0, rightSum=0;
                const half = Math.floor(w/2);
                for(let i=0;i<half;i++) leftSum+=colAvg[i];
                for(let i=half;i<w;i++) rightSum+=colAvg[i];
                out[cid] = {
                    canvas_size: `${c.width}x${c.height}`,
                    region_canvas: `(${cx1},${cy1})-(${cx2},${cy2})`,
                    avg_brightness: (total/w).toFixed(3),
                    left_avg: (leftSum/half).toFixed(3),
                    right_avg: (rightSum/(w-half)).toFixed(3),
                    max_brightness: maxBr.toFixed(3),
                    max_x_canvas: cx1+maxIdx,
                    max_x_viewport: vx1+Math.round(maxIdx/sx),
                    colAvg_sample: colAvg.filter((_,i)=>i%5===0).map(v=>v.toFixed(2))
                };
            } catch(e) { out[cid] = 'error: '+e.message; }
        }
        return out;
    }""")

    print("=== AUTO toggle 區域掃描結果 ===")
    import json
    print(json.dumps(result, indent=2, ensure_ascii=False))

    ctx.close()
