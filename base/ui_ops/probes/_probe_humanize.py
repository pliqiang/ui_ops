"""决定性探针：humanize=True 对我们的 adapter 契约有什么破坏？

我们的 adapter 契约（base/ui_ops/ui_ops/adapter/）：
  1. 100% 走 `locator.*`，从不走 `page.*`
  2. TargetAmbiguous 来自 Playwright 严格模式错误文本（translate.py: _STRICT_MARKERS）
  3. `locator.click(button=..., timeout=...)` 的 kwargs 必须完整透传
  4. 异常必须落在 Playwright 异常体系内，translate() 才翻译得了

本探针逐条实测。
"""
from pathlib import Path

import cloakbrowser
from playwright.sync_api import Error as PWError
from playwright.sync_api import TimeoutError as PWTimeoutError

URL = Path(__file__).with_name("_probe_humanize.html").resolve().as_uri()


def banner(t):
    print()
    print("=" * 74)
    print(t)
    print("=" * 74)


def strict_probe(pg, label):
    print(f"  [{label}] locator('.dup').count() = {pg.locator('.dup').count()}")
    try:
        pg.locator(".dup").click(timeout=6000)
        print(f"  [{label}] 未报错 -> 点了 {pg.evaluate('() => window.hits || 0')} 次，"
              f"目标是 {pg.evaluate('() => window.last || null')}")
        print(f"  [{label}] => TargetAmbiguous 不可达（静默选第一个）")
    except Exception as e:
        print(f"  [{label}] 抛 {type(e).__module__}.{type(e).__name__} "
              f"| 是 PlaywrightError: {isinstance(e, PWError)}")
        print(f"  [{label}] => translate() 可以翻译成 TargetAmbiguous")


banner("A. 基线 humanize=False（我们的契约应当成立）")
b0 = cloakbrowser.launch(headless=True)
pg0 = b0.new_page()
pg0.goto(URL)
strict_probe(pg0, "base")
try:
    pg0.locator("#f").fill("hello", timeout=6000)
    print(f"  [base] fill 正常, value={pg0.locator('#f').input_value()}")
except Exception as e:
    print(f"  [base] fill 抛错: {type(e).__name__}")
b0.close()

banner("B. humanize=True")
b = cloakbrowser.launch(headless=True, humanize=True)
pg = b.new_page()
pg.goto(URL)
print(f"  page._original 存在: {hasattr(pg, '_original')}")
print(f"  page.click.__qualname__ = {pg.click.__qualname__}")

strict_probe(pg, "human")

# --- kwargs 透传：button='right' ---
print()
print("  --- kwargs 透传测试: locator.click(button='right') ---")
pg.evaluate("() => { window.ctx = 0; window.leftclick = 0; }")
try:
    pg.locator("#r").click(button="right", timeout=6000)
    ctx = pg.evaluate("() => window.ctx || 0")
    lc = pg.evaluate("() => window.leftclick || 0")
    print(f"    contextmenu={ctx} leftclick={lc}")
    if lc and not ctx:
        print("    => [!!] button='right' 被丢弃，静默变成了左键点击（错误动作，不是报错）")
    elif ctx:
        print("    => 透传正常")
except Exception as e:
    print(f"    抛 {type(e).__module__}.{type(e).__name__}: {str(e)[:90]}")

# --- kwargs 透传：position ---
print()
print("  --- kwargs 透传测试: locator.click(position={...}) ---")
pg.evaluate("() => { document.getElementById('r').onclick = "
            "(e) => { window.px = Math.round(e.offsetX); window.py = Math.round(e.offsetY); }; "
            "window.leftclick = 0; window.ctx = 0; }")
try:
    pg.locator("#r").click(position={"x": 5, "y": 5}, timeout=6000)
    print(f"    点击落点 offsetX={pg.evaluate('() => window.px')} "
          f"offsetY={pg.evaluate('() => window.py')}  (position 要求 5,5)")
except Exception as e:
    print(f"    抛 {type(e).__module__}.{type(e).__name__}: {str(e)[:90]}")

# --- 异常类型是否在 Playwright 体系内 ---
print()
print("  --- 异常体系测试：找不到元素时抛什么 ---")
try:
    pg.locator("#does-not-exist").click(timeout=1500)
    print("    未报错？")
except Exception as e:
    print(f"    抛 {type(e).__module__}.{type(e).__name__}")
    print(f"    isinstance PlaywrightError = {isinstance(e, PWError)}")
    print(f"    isinstance PlaywrightTimeoutError = {isinstance(e, PWTimeoutError)}")
    print(f"    MRO: {[c.__name__ for c in type(e).__mro__]}")

# --- 我们自己建 context，是否也被 humanize 接管？ ---
print()
print("  --- 我们自己 browser.new_context() 出来的 page ---")
ctx = b.new_context(viewport={"width": 1024, "height": 768})
pg2 = ctx.new_page()
pg2.goto(URL)
print(f"    page._original 存在: {hasattr(pg2, '_original')}")
print(f"    显式 viewport 是否生效: {pg2.viewport_size}")
strict_probe(pg2, "own-ctx")
ctx.close()

# --- 全局类副作用 ---
print()
print("  --- 进程级副作用 ---")
from playwright.sync_api._generated import Locator
print(f"    Locator.click.__qualname__ = {Locator.click.__qualname__}")
print(f"    Locator.click.__module__   = {Locator.click.__module__}")
print(f"    Locator.fill.__qualname__  = {Locator.fill.__qualname__}")
print(f"    => 类级 monkey-patch {'已生效（进程内全局，永久）' if '_humanized' in Locator.click.__qualname__ else '未生效'}")

# --- 人类化的 locator click 是否仍然等 actionability？耗时多少 ---
import time
t0 = time.monotonic()
pg.locator("#f").click(timeout=6000)
print(f"    humanize 下单次 click 耗时: {(time.monotonic()-t0)*1000:.0f} ms（基线通常个位数）")

b.close()
