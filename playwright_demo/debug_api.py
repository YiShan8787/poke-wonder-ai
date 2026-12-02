"""偵錯腳本：登入後攔截 API 回應 + 掃描 window 全域變數，找出存檔資料來源。"""
import sys
import time

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from playwright.sync_api import sync_playwright
from login import auto_login, wait_for_canvas
from creds import get_credentials

HOOK = """
(function() {
    if (window.__pw_cap) return;
    window.__pw_cap = { responses: [] };
    const orig = window.fetch;
    window.fetch = async function(input, init) {
        const url = typeof input==='string'?input:input?.url||'';
        const resp = await orig.apply(this, arguments);
        if (/simpan|save|muatan|load|akun|profil|data/i.test(url)) {
            try {
                const clone = resp.clone();
                const text = await clone.text();
                window.__pw_cap.responses.push({ url, status: resp.status, body: text.slice(0,2000) });
            } catch(e) {}
        }
        return resp;
    };
})();
"""

with sync_playwright() as p:
    browser = p.chromium.launch(headless=False)
    ctx = browser.new_context(
        viewport={"width": 1280, "height": 720},
        user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36",
    )
    page = ctx.new_page()
    page.goto("https://pokewonder.online/", wait_until="domcontentloaded", timeout=90000)
    wait_for_canvas(page, 90000)
    time.sleep(2)
    page.evaluate(HOOK)
    auto_login(page, *get_credentials(), 90000)

    print("\n=== 等待 API 回應（20 秒）...")
    for i in range(20):
        time.sleep(1)
        resp = page.evaluate("() => window.__pw_cap ? window.__pw_cap.responses : []")
        if resp:
            print("=== 攔截到的 API 回應 ===")
            for r in resp:
                url = r["url"]
                status = r["status"]
                body = r["body"]
                print(f"  URL: {url} [{status}]")
                print(f"  Body: {body[:400]}")
                print()
            break
    else:
        print("未攔截到 API 回應，改掃描所有 API 呼叫...")
        # 也試試不過濾的版本
        all_resp = page.evaluate("""() => {
            if (!window.__pw_cap2) return [];
            return window.__pw_cap2.responses || [];
        }""")

    # 掃描 window 全域變數
    globals_check = page.evaluate("""() => {
        const keys = Object.keys(window).filter(k =>
            /simpan|save|muatan|game|poke|tim|uang|char|player|hero/i.test(k));
        const out = {};
        for (const k of keys.slice(0, 30)) {
            try { out[k] = JSON.stringify(window[k]).slice(0, 300); }
            catch { out[k] = '<circular>'; }
        }
        return out;
    }""")
    print("\n=== window 全域變數（含關鍵字）===")
    if globals_check:
        for k, v in globals_check.items():
            print(f"  {k}: {v}")
    else:
        print("  (無符合的全域變數)")

    page.screenshot(path="debug_state.png")
    print("\n截圖已存至 debug_state.png")
    browser.close()
