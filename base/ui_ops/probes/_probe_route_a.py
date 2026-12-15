"""路线 A 探针：用「我们自己的驱动」启动 CloakBrowser 的二进制。

这是与 engine/engine.py 所有权模型兼容的唯一 launch 形态：
    Driver(sync_playwright().start())          ← 我们拥有
    playwright.chromium.launch(executable_path=..., args=..., ignore_default_args=...)
不让 cloakbrowser.launch() 去抢第二个驱动槽位。

同时实测：这条路线到底有没有拿到 stealth 收益（不然 Profile 就是装饰）。
"""
import json
import sys

from playwright.sync_api import sync_playwright

CLOAK_ARGS = ["--no-sandbox", "--fingerprint=42424", "--fingerprint-platform=windows"]
IGNORE_DEFAULT_ARGS = ["--enable-automation", "--enable-unsafe-swiftshader"]

PROBE = """() => ({
  webdriver: navigator.webdriver,
  ua: navigator.userAgent,
  outerW: window.outerWidth, innerW: window.innerWidth,
  outerH: window.outerHeight, innerH: window.innerHeight,
  screenW: screen.width, screenH: screen.height,
  plugins: navigator.plugins.length,
  languages: navigator.languages,
  platform: navigator.platform,
  hw: navigator.hardwareConcurrency,
  mem: navigator.deviceMemory === undefined ? null : navigator.deviceMemory,
  chrome: typeof window.chrome,
  webglVendor: (() => {
    try {
      const c = document.createElement('canvas');
      const gl = c.getContext('webgl');
      const d = gl.getExtension('WEBGL_debug_renderer_info');
      return gl.getParameter(d.UNMASKED_VENDOR_WEBGL);
    } catch (e) { return 'ERR ' + e.message; }
  })(),
  webglRenderer: (() => {
    try {
      const c = document.createElement('canvas');
      const gl = c.getContext('webgl');
      const d = gl.getExtension('WEBGL_debug_renderer_info');
      return gl.getParameter(d.UNMASKED_RENDERER_WEBGL);
    } catch (e) { return 'ERR ' + e.message; }
  })(),
})"""


def cloak_binary_path():
    import cloakbrowser
    info = cloakbrowser.binary_info()
    print(f"  binary_info() = {json.dumps(info, ensure_ascii=False)[:300]}")
    return info.get("path") or info.get("binary_path") or info.get("executable_path")


def main():
    import cloakbrowser

    print(f"cloakbrowser {cloakbrowser.__version__}")
    print(f"get_default_stealth_args() = {cloakbrowser.get_default_stealth_args()}")
    path = cloak_binary_path()
    print(f"解析出二进制路径: {path}")

    # 关键：只起一个驱动 —— 就是我们 engine 的那个
    pw = sync_playwright().start()
    print("  我们自己的驱动已启动（单一驱动槽位）")

    results = {}

    # --- 1) 原生 playwright chromium 作为对照 ---
    b = pw.chromium.launch(headless=True)
    pg = b.new_page()
    pg.goto("about:blank")
    results["native"] = pg.evaluate(PROBE)
    b.close()
    print("  [OK] 原生 chromium 对照完成（同一个驱动）")

    # --- 2) 同一个驱动 + cloakbrowser 二进制 + stealth args ---
    b = pw.chromium.launch(
        executable_path=path,
        headless=True,
        args=CLOAK_ARGS,
        ignore_default_args=IGNORE_DEFAULT_ARGS,
    )
    pg = b.new_page()
    pg.goto("about:blank")
    results["cloak"] = pg.evaluate(PROBE)
    b.close()
    print("  [OK] cloakbrowser 二进制启动完成（同一个驱动，没有抢槽位）")

    # --- 3) 同一个驱动再起一个，验证并发可用（engine 多 context 需要） ---
    b1 = pw.chromium.launch(executable_path=path, headless=True, args=CLOAK_ARGS,
                            ignore_default_args=IGNORE_DEFAULT_ARGS)
    b2 = pw.chromium.launch(executable_path=path, headless=True, args=CLOAK_ARGS,
                            ignore_default_args=IGNORE_DEFAULT_ARGS)
    print(f"  [OK] 同一驱动下并发 2 个 cloakbrowser 实例: {b1.is_connected()}, {b2.is_connected()}")
    b1.close()
    b2.close()

    pw.stop()
    print("  驱动 pw.stop() 正常")

    print()
    print("差异对照（native -> cloak）:")
    n, c = results["native"], results["cloak"]
    for k in n:
        flag = "  " if n[k] == c[k] else "->"
        print(f"  {flag} {k:14} {str(n[k])[:58]:<58} | {str(c[k])[:58]}")


if __name__ == "__main__":
    sys.exit(main())
