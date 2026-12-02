"""Poke Wonder 自動練等偵測腳本。

透過以下三個訊號判斷是否正在自動練等：
  1. canvas 亮度驟降（戰鬥轉場黑幕，gelap ≈ 0.45~0.82）
  2. fetch 攔截到 api/simpan 存檔請求（每場戰鬥結束後觸發）
  3. canvas 畫面持續變化（走路動畫 / 戰鬥動畫）

用法：
    python detect_leveling.py --user 帳號 --pass 密碼
    python detect_leveling.py --user 帳號 --pass 密碼 --duration 120 --interval 1.0
    python detect_leveling.py --no-login   # 假設頁面已手動登入，直接偵測
"""
import argparse
import statistics
import sys
import time
from collections import deque
from dataclasses import dataclass, field
from typing import List

from playwright.sync_api import Error as PWError
from playwright.sync_api import TimeoutError as PWTimeout
from playwright.sync_api import sync_playwright

from login import auto_login, wait_for_canvas

URL = "https://pokewonder.online/"

# ── 偵測閾值 ────────────────────────────────────────────────────────────────
BRIGHTNESS_BATTLE_THRESHOLD = 0.40   # 低於此值視為戰鬥黑幕中
BRIGHTNESS_NORMAL_MIN       = 0.55   # 高於此值視為正常世界畫面
DIFF_ACTIVE_THRESHOLD       = 0.015  # 像素差分高於此值視為畫面有活動
SAMPLE_REGION = (0.1, 0.1, 0.9, 0.9)  # 取樣範圍 (x1,y1,x2,y2) 比例


# ── 注入遊覽器端的監控腳本 ──────────────────────────────────────────────────
_JS_INJECT = """
(function() {
    if (window.__pw_monitor) return;   // 避免重複注入

    window.__pw_monitor = {
        saves: [],          // 存檔時間戳（ms）
        apiCalls: [],       // 所有 api/ 呼叫紀錄
    };

    // 攔截 fetch → 記錄 api/ 請求
    const _origFetch = window.fetch;
    window.fetch = function(input, init) {
        const url = typeof input === 'string' ? input : input?.url || '';
        if (/[/]api[/]/.test(url)) {
            const entry = { url, method: (init?.method || 'GET').toUpperCase(), ts: Date.now() };
            window.__pw_monitor.apiCalls.push(entry);
            if (/simpan|save/i.test(url)) {
                window.__pw_monitor.saves.push(Date.now());
            }
        }
        return _origFetch.apply(this, arguments);
    };
})();
"""

_JS_SAMPLE_CANVAS = """
(function(x1r, y1r, x2r, y2r) {
    const cv = document.getElementById('layar');
    if (!cv || cv.width === 0) return null;
    const ctx = cv.getContext('2d');
    if (!ctx) return null;

    const x1 = Math.floor(cv.width  * x1r);
    const y1 = Math.floor(cv.height * y1r);
    const w  = Math.floor(cv.width  * (x2r - x1r));
    const h  = Math.floor(cv.height * (y2r - y1r));
    if (w <= 0 || h <= 0) return null;

    // 取 32x32 縮圖加速
    const THUMB = 32;
    const tmp = document.createElement('canvas');
    tmp.width = THUMB; tmp.height = THUMB;
    const tctx = tmp.getContext('2d');
    tctx.drawImage(cv, x1, y1, w, h, 0, 0, THUMB, THUMB);
    const data = tctx.getImageData(0, 0, THUMB, THUMB).data;

    let sum = 0;
    const pixels = [];
    for (let i = 0; i < data.length; i += 4) {
        const lum = (data[i] * 0.299 + data[i+1] * 0.587 + data[i+2] * 0.114) / 255;
        sum += lum;
        pixels.push(lum);
    }
    const mean = sum / pixels.length;
    const variance = pixels.reduce((a, v) => a + (v - mean) ** 2, 0) / pixels.length;
    return { mean, variance, pixels };
})(""" + ", ".join(str(v) for v in SAMPLE_REGION) + """)
"""

_JS_PULL_MONITOR = """
(function() {
    if (!window.__pw_monitor) return { saves: [], apiCalls: [] };
    const data = {
        saves:    window.__pw_monitor.saves.slice(),
        apiCalls: window.__pw_monitor.apiCalls.slice(),
    };
    window.__pw_monitor.saves    = [];
    window.__pw_monitor.apiCalls = [];
    return data;
})()
"""


# ── 資料結構 ────────────────────────────────────────────────────────────────
@dataclass
class Sample:
    ts: float
    brightness: float
    variance: float
    pixels: List[float] = field(default_factory=list)


@dataclass
class Stats:
    total_saves: int = 0
    battles_detected: int = 0
    active_frames: int = 0
    total_frames: int = 0
    brightness_history: deque = field(default_factory=lambda: deque(maxlen=10))
    in_battle: bool = False
    last_battle_start: float = 0.0
    battle_durations: List[float] = field(default_factory=list)
    start_time: float = field(default_factory=time.time)


# ── 核心偵測邏輯 ─────────────────────────────────────────────────────────────
def _classify_state(sample: Sample, prev: Sample | None, stats: Stats) -> str:
    """根據 canvas 亮度與差分判斷當前遊戲狀態。"""
    b = sample.brightness

    # 計算與前一幀的差分
    diff = 0.0
    if prev and len(prev.pixels) == len(sample.pixels):
        diff = statistics.mean(abs(a - b2) for a, b2 in zip(prev.pixels, sample.pixels))

    if b < BRIGHTNESS_BATTLE_THRESHOLD:
        return "battle_dark"       # 戰鬥黑幕
    elif b < BRIGHTNESS_NORMAL_MIN:
        return "battle_ui"         # 戰鬥 UI（稍亮但非世界畫面）
    elif diff > DIFF_ACTIVE_THRESHOLD:
        return "moving"            # 世界地圖移動中
    else:
        return "idle"              # 靜止（選單 / 對話 / 無操作）


MIN_BATTLE_DURATION = 3.0   # 低於此秒數視為過場黑幕誤判，不計入戰鬥

def _update_battle_state(state: str, stats: Stats, now: float):
    """更新戰鬥偵測狀態機（含最短持續時間過濾）。"""
    in_dark = state in ("battle_dark", "battle_ui")

    if in_dark and not stats.in_battle:
        stats.in_battle = True
        stats.last_battle_start = now

    elif not in_dark and stats.in_battle:
        stats.in_battle = False
        dur = now - stats.last_battle_start
        if dur >= MIN_BATTLE_DURATION:
            stats.battles_detected += 1
            stats.battle_durations.append(dur)
        else:
            pass  # 過短，視為過場閃爍忽略


def _print_report(stats: Stats, monitor_data: dict, elapsed: float):
    """印出目前偵測摘要。"""
    saves = stats.total_saves
    battles = stats.battles_detected
    active_pct = (stats.active_frames / max(stats.total_frames, 1)) * 100
    avg_dur = (
        statistics.mean(stats.battle_durations)
        if stats.battle_durations else 0.0
    )
    battles_per_hr = battles / (elapsed / 3600) if elapsed > 0 else 0

    # 最近 API 呼叫
    recent_apis = [c["url"].split("/api/")[-1] for c in monitor_data.get("apiCalls", [])]

    verdict = _verdict(battles, saves, active_pct)

    print(
        f"\r[{elapsed:6.0f}s] "
        f"戰鬥:{battles:3d}  存檔:{saves:3d}  "
        f"活動:{active_pct:5.1f}%  "
        f"平均戰鬥時長:{avg_dur:4.1f}s  "
        f"預估/小時:{battles_per_hr:5.1f}  "
        f"→ {verdict}  "
        f"{'  '.join(recent_apis[-3:]) if recent_apis else ''}",
        end="",
        flush=True,
    )


def _verdict(battles: int, saves: int, active_pct: float) -> str:
    """根據統計數據給出偵測結論。"""
    if battles >= 2 and saves >= 1 and active_pct > 20:
        return "✅ 自動練等中"
    elif battles >= 1 or saves >= 1:
        return "⚠️  偵測到活動（待確認）"
    elif active_pct > 30:
        return "🔄 畫面活躍（可能在移動）"
    else:
        return "⏸  無明顯練等行為"


# ── 主偵測迴圈 ───────────────────────────────────────────────────────────────
def run_detection(page, duration: float, interval: float):
    """
    在已登入的 page 上執行偵測迴圈。

    Args:
        duration: 總偵測秒數（0 = 無限）
        interval: 取樣間隔秒數
    """
    # 注入監控腳本
    page.evaluate(_JS_INJECT)

    stats = Stats()
    prev_sample: Sample | None = None
    deadline = time.time() + duration if duration > 0 else float("inf")

    print(f"\n{'─'*80}")
    print("開始偵測（Ctrl+C 停止）…")
    print(f"{'─'*80}")

    try:
        while time.time() < deadline:
            now = time.time()
            elapsed = now - stats.start_time

            # --- canvas 取樣 ---
            raw = page.evaluate(_JS_SAMPLE_CANVAS)
            monitor_data = page.evaluate(_JS_PULL_MONITOR)

            # 累積 save 計數
            stats.total_saves += len(monitor_data.get("saves", []))
            stats.total_frames += 1

            if raw:
                sample = Sample(
                    ts=now,
                    brightness=raw["mean"],
                    variance=raw["variance"],
                    pixels=raw["pixels"],
                )
                state = _classify_state(sample, prev_sample, stats)
                stats.brightness_history.append(sample.brightness)
                _update_battle_state(state, stats, now)
                if state == "moving":
                    stats.active_frames += 1
                prev_sample = sample
            else:
                state = "canvas_missing"

            _print_report(stats, monitor_data, elapsed)
            time.sleep(interval)

    except KeyboardInterrupt:
        pass

    # 最終報告
    elapsed = time.time() - stats.start_time
    print(f"\n\n{'═'*80}")
    print("偵測結果摘要")
    print(f"{'═'*80}")
    print(f"偵測時長        : {elapsed:.0f} 秒")
    print(f"偵測到的戰鬥次數 : {stats.battles_detected}")
    print(f"存檔請求次數     : {stats.total_saves}")
    print(f"畫面活動率       : {stats.active_frames / max(stats.total_frames,1)*100:.1f}%")
    if stats.battle_durations:
        print(f"平均戰鬥時長     : {statistics.mean(stats.battle_durations):.1f} 秒")
        print(f"最長 / 最短戰鬥  : {max(stats.battle_durations):.1f}s / {min(stats.battle_durations):.1f}s")
    battles_per_hr = stats.battles_detected / (elapsed / 3600) if elapsed > 0 else 0
    print(f"預估戰鬥次數/小時 : {battles_per_hr:.0f}")
    print(f"{'─'*80}")
    print(f"結論: {_verdict(stats.battles_detected, stats.total_saves, stats.active_frames / max(stats.total_frames,1)*100)}")
    print(f"{'═'*80}")

    return stats


# ── 主程式 ───────────────────────────────────────────────────────────────────
def main():
    ap = argparse.ArgumentParser(description="Poke Wonder 自動練等偵測")
    ap.add_argument("--url", default=URL)
    ap.add_argument("--user", default="", help="帳號（空白則跳過登入）")
    ap.add_argument("--pass", dest="password", default="", help="密碼")
    ap.add_argument("--no-login", action="store_true", help="跳過登入，直接偵測")
    ap.add_argument("--headless", action="store_true", help="無頭模式（Turnstile 可能失敗）")
    ap.add_argument("--duration", type=float, default=0, help="偵測秒數（0=無限）")
    ap.add_argument("--interval", type=float, default=1.0, help="取樣間隔秒數")
    ap.add_argument("--timeout", type=float, default=60, help="載入逾時秒數")
    args = ap.parse_args()
    timeout_ms = int(args.timeout * 1000)

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=args.headless)
        try:
            context = browser.new_context(
                viewport={"width": 1280, "height": 720},
                user_agent=(
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/131.0.0.0 Safari/537.36"
                ),
            )
            page = context.new_page()
            page.on("pageerror", lambda e: print("[pageerror]", e))

            print(f"[main] 開啟 {args.url}")
            try:
                page.goto(args.url, wait_until="domcontentloaded", timeout=timeout_ms)
                wait_for_canvas(page, timeout_ms)
            except PWTimeout:
                print("載入逾時", file=sys.stderr)
                return 2

            time.sleep(3)

            if not args.no_login and args.user and args.password:
                ok = auto_login(page, args.user, args.password, timeout_ms)
                if not ok:
                    print("登入失敗，中止", file=sys.stderr)
                    return 1
                print("[main] 登入成功，等待世界載入...")
                time.sleep(4)
            elif not args.no_login and not args.user:
                print("[main] 未提供帳號，跳過登入（偵測未登入狀態）")

            run_detection(page, args.duration, args.interval)
            return 0

        except (PWError, RuntimeError) as e:
            print("錯誤:", e, file=sys.stderr)
            return 1
        finally:
            browser.close()


if __name__ == "__main__":
    sys.exit(main())
