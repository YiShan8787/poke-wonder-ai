"""偵錯：用 persistent context 連線，看 game 送出的 api/simpanan request headers。"""
import json
import os
import sys
import time

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from playwright.sync_api import sync_playwright
from login import wait_for_canvas

USER_DATA_DIR = os.path.join(os.path.expanduser("~"), ".poke-wonder-session")

HOOK_HEADERS = """
(function() {
    if (window.__pw_req) return;
    window.__pw_req = { headers: null, url: null, body: null };
    const orig = window.fetch;
    window.fetch = async function(input, init) {
        const url = typeof input==='string' ? input : (input?.url || '');
        if (/api[/]simpanan/.test(url)) {
            window.__pw_req.url = url;
            window.__pw_req.headers = JSON.parse(JSON.stringify(init?.headers || {}));
            window.__pw_req.body = init?.body ? String(init.body).slice(0, 500) : null;
        }
        return orig.apply(this, arguments);
    };
})();
"""

DIRECT_FETCH = """
async () => {
    const r = await fetch('/api/simpanan');
    return { status: r.status, body: await r.text() };
}
"""

with sync_playwright() as p:
    ctx = p.chromium.launch_persistent_context(
        USER_DATA_DIR, headless=False,
        viewport={"width": 1280, "height": 720},
    )
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    if "pokewonder" not in page.url:
        page.goto("https://pokewonder.online/", wait_until="domcontentloaded")
    wait_for_canvas(page, 30000)
    time.sleep(2)
    page.evaluate(HOOK_HEADERS)

    print("等待 game 自己呼叫 api/simpanan（最多 15 秒）...")
    for i in range(15):
        time.sleep(1)
        req = page.evaluate("() => window.__pw_req?.url ? window.__pw_req : null")
        if req:
            print("=== 偵測到 request ===")
            print(f"  URL:     {req['url']}")
            print(f"  Headers: {json.dumps(req['headers'], ensure_ascii=False)}")
            print(f"  Body:    {req['body']}")
            break
    else:
        print("Game 未主動呼叫，改做手動 fetch...")
        raw = page.evaluate(DIRECT_FETCH)
        print(f"Status: {raw['status']}")
        print(f"Body: {raw['body'][:600]}")

    ctx.close()
