"""探针：Playwright 的 ``Clock`` 会不会破坏 CloakBrowser 的反检测特征？

**为什么必须实测而不是推理**：``Clock`` 覆盖 11 个全局 ——
``Date`` / ``setTimeout`` / ``setInterval`` / ``requestAnimationFrame`` /
``requestIdleCallback`` / ``performance`` / ``Event.timeStamp`` …
而其中**好几个正是反爬指纹会检查的东西**。所以「stealth 档位下能不能用 Clock」
两个方向都可能：

* 它真的削弱了反检测 → 框架应当**硬拒绝**（反检测收益是这个档位存在的全部理由）；
* 它其实不影响 → 那就不该平白加一条限制（**多加的限制也是一种债**）。

推理决定不了，跑一次决定。

**对照设计**：同一个 cloak 二进制、同一套参数，**唯一变量是装不装 Clock**，
并且区分两种模式 —— 它们对指纹的影响可能完全不同：

  A  不装（基线）
  B  ``set_fixed_time``（官方**推荐**用法：只伪造 ``Date``，计时器照常跑）
  C  ``install``（完整接管；暂停 / 快进都要它）

判读三个维度：

1. **原有 stealth 信号**有没有变（``webdriver`` / ``chrome`` / ``plugins`` / GPU …）；
2. **原生性**：``String(setTimeout)`` 之类是否还含 ``native code`` ——
   被 JS 覆盖过的函数在这里会露馅，这是最经典的检测向量之一；
3. **时间自洽性**：``Date.now()`` 与 ``performance.now()`` 的差值有没有漂移 ——
   B 模式冻结 ``Date`` 却让 ``performance`` 继续走，**理论上会造出偏差**。

用法（项目解释器）::

    .venv\\Scripts\\python.exe base\\ui_ops\\probes\\_probe_clock_stealth.py
"""

from __future__ import annotations

import datetime
import json

from playwright.sync_api import sync_playwright

#: 与 ``_probe_stealth_source.py`` 的 C4（路线 A）保持一致，好让两边可比
IGNORE = ["--enable-automation", "--enable-unsafe-swiftshader"]
FP_ARGS = ["--no-sandbox", "--fingerprint=42424", "--fingerprint-platform=windows"]

#: 采集：原有信号 + **原生性** + **时间自洽性**
PROBE = """() => {
  const native = (fn) => {
    try { return /native code/.test(Function.prototype.toString.call(fn)); }
    catch (e) { return 'ERR'; }
  };
  const d = Date.now(), p = performance.now();
  return {
    // ── 原有 stealth 信号（与 _probe_stealth_source 同名，便于比对）──
    webdriver: navigator.webdriver,
    chrome: typeof window.chrome,
    plugins: navigator.plugins.length,
    screen: screen.width + 'x' + screen.height,
    hw: navigator.hardwareConcurrency,
    uaHeadless: /HeadlessChrome/.test(navigator.userAgent),
    // ── 原生性：被 JS 覆盖过的实现不含 "native code" ──
    n_Date: native(Date),
    n_dateNow: native(Date.now),
    n_setTimeout: native(setTimeout),
    n_setInterval: native(setInterval),
    n_raf: native(requestAnimationFrame),
    n_perfNow: native(performance.now),
    // ── 时间自洽性：Date 与 performance 的差值是经典检测向量 ──
    skew: Math.round(d - p),
    dateNow: d,
    perfNow: Math.round(p),
  };
}"""

#: 隔一会儿再采一次，用来观察「差值有没有随时间漂移」
PROBE_DRIFT = """() => {
  const d = Date.now(), p = performance.now();
  return { skew: Math.round(d - p), dateNow: d, perfNow: Math.round(p) };
}"""

FIXED = datetime.datetime(2026, 1, 1, 10, 0, 0)


def run(label: str, mode: str, binary: str) -> dict:
    """跑一组；``mode`` ∈ ``{"none", "fixed", "install"}``。"""
    pw = sync_playwright().start()
    try:
        browser = pw.chromium.launch(
            headless=True,
            executable_path=binary,
            ignore_default_args=IGNORE,
            args=FP_ARGS,
        )
        page = browser.new_page()
        if mode == "fixed":
            # 官方推荐用法；文档示例就是在 goto 之前调
            page.clock.set_fixed_time(FIXED)
        elif mode == "install":
            page.clock.install(time=FIXED)
        page.goto("about:blank")
        first = page.evaluate(PROBE)
        # 真实等待，看 skew 会不会漂（B 模式 Date 冻结、performance 继续走）
        page.wait_for_timeout(1200)
        drift = page.evaluate(PROBE_DRIFT)
        browser.close()
        return {"label": label, "mode": mode, "first": first, "drift": drift}
    finally:
        pw.stop()


def main() -> None:
    import cloakbrowser

    binary = cloakbrowser.binary_info()["binary_path"]
    print(f"cloakbrowser {cloakbrowser.__version__}  二进制 {binary}")
    print(f"固定时间 {FIXED.isoformat()}")
    print()

    arms = [("A 不装 Clock", "none"), ("B set_fixed_time", "fixed"), ("C install", "install")]
    results = []
    for label, mode in arms:
        try:
            data = run(label, mode, binary)
            results.append(data)
            print(f"  [OK] {label}")
        except Exception as exc:  # noqa: BLE001 - 探针把失败当数据
            results.append({"label": label, "mode": mode, "error": f"{type(exc).__name__}: {exc}"})
            print(f"  [FAIL] {label}: {type(exc).__name__}: {str(exc)[:120]}")

    print()
    ok = [r for r in results if "first" in r]
    if len(ok) < 2:
        print("可用组不足两组，无法对照。")
        return

    keys = list(ok[0]["first"].keys())
    width = 22
    print(f"  {'':24}" + "".join(f"{r['label'].split()[0]:>{width}}" for r in ok))
    for key in keys:
        row = f"  {key:22}"
        for r in ok:
            row += f"{str(r['first'].get(key, '-')):>{width}}"
        print(row)

    print()
    print("  ── 漂移（等 1.2s 后再采）──")
    for r in ok:
        f, d = r["first"], r["drift"]
        print(
            f"     {r['label']:18} skew {f['skew']} → {d['skew']}"
            f"（Δ={d['skew'] - f['skew']}）  dateNow Δ={d['dateNow'] - f['dateNow']}"
            f"  perfNow Δ={d['perfNow'] - f['perfNow']}"
        )

    baseline = ok[0]["first"]
    print()
    print("  ── 相对基线**变了**的项（这就是检测面）──")
    for r in ok[1:]:
        changed = {k: (baseline.get(k), r["first"].get(k)) for k in keys if baseline.get(k) != r["first"].get(k)}
        print(f"     {r['label']}: {json.dumps(changed, ensure_ascii=False) if changed else '（无变化）'}")


if __name__ == "__main__":
    main()
