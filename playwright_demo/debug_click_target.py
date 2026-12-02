"""查哪個元素在 toggle 位置接收點擊，並試不同事件類型。"""
import os, sys, time

if hasattr(sys.stdout, "reconfigure"): sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"): sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from playwright.sync_api import sync_playwright
from login import wait_for_canvas, _canvas_click
from auto_check import _wait_for_world, _read_toggle_state_halus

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

    # 查各個候選位置的頂層元素
    test_points = [
        (218, 682, "白圓中心 x=0.17"),
        (640, 682, "畫面正中央 x=0.50"),
        (640, 648, "中央偏上 y=0.90"),
        (170, 682, "白圓左緣 x=0.13"),
        (245, 682, "白圓右緣 x=0.19"),
    ]
    print("各位置頂層元素：")
    for vx, vy, label in test_points:
        info = page.evaluate("""([x, y]) => {
            const els = document.elementsFromPoint(x, y);
            return els.slice(0,3).map(e => {
                const s = window.getComputedStyle(e);
                return e.tagName + '#' + (e.id||'') + ' pe=' + s.pointerEvents + ' z=' + s.zIndex;
            });
        }""", [vx, vy])
        print(f"  ({vx},{vy}) {label}:")
        for el in info:
            print(f"    {el}")

    # 試對 canvas 直接 dispatch mousedown+mouseup
    print("\n試 dispatchEvent mousedown+mouseup 在 (218,682)...")
    state_before = _read_toggle_state_halus(page)
    page.evaluate("""() => {
        const target = document.elementFromPoint(218, 682);
        for (const type of ['mousedown','mouseup','click']) {
            target.dispatchEvent(new MouseEvent(type, {
                bubbles: true, cancelable: true, view: window, clientX: 218, clientY: 682
            }));
        }
    }""")
    time.sleep(1.0)
    state_after = _read_toggle_state_halus(page)
    print(f"  before={state_before}  after={state_after}")

    # 試 pointer events
    print("\n試 dispatchEvent pointerdown+pointerup 在 (218,682)...")
    page.evaluate("""() => {
        const target = document.elementFromPoint(218, 682);
        for (const type of ['pointerdown','pointerup']) {
            target.dispatchEvent(new PointerEvent(type, {
                bubbles: true, cancelable: true, view: window, clientX: 218, clientY: 682,
                pointerId: 1, pointerType: 'touch'
            }));
        }
    }""")
    time.sleep(1.0)
    state_after2 = _read_toggle_state_halus(page)
    print(f"  after pointer events={state_after2}")

    # 試 touch events
    print("\n試 touch events 在 (640,682) [中央]...")
    page.evaluate("""() => {
        const target = document.elementFromPoint(640, 682);
        const touch = new Touch({identifier: 1, target: target, clientX: 640, clientY: 682,
                                  radiusX: 2, radiusY: 2, rotationAngle: 0, force: 1});
        for (const type of ['touchstart','touchend']) {
            target.dispatchEvent(new TouchEvent(type, {
                bubbles: true, cancelable: true, touches: type==='touchstart' ? [touch] : [],
                changedTouches: [touch]
            }));
        }
    }""")
    time.sleep(1.0)
    state_after3 = _read_toggle_state_halus(page)
    print(f"  after touch at center={state_after3}")

    page.screenshot(path="click_target_result.png")
    print("\n截圖: click_target_result.png")
    ctx.close()
