"""四组对照：CloakBrowser 的 stealth 收益到底来自哪里？

不做这个对照就会把「一行 ignore_default_args」的功劳记到 CloakBrowser 头上。
四组全部走我们自己的驱动（与 engine 兼容的形态）。

  C1  stock chromium，默认参数                    —— 现状基线
  C2  stock chromium + ignore_default_args         —— 一行参数能拿到多少？
  C3  stock chromium + ignore + --fingerprint=*    —— flag 在原始二进制上有没有用？
  C4  cloakbrowser 二进制 + ignore + --fingerprint=*（= 路线 A）
"""
import json
import platform

from playwright.sync_api import sync_playwright

IGNORE = ["--enable-automation", "--enable-unsafe-swiftshader"]
FP_ARGS = ["--no-sandbox", "--fingerprint=42424", "--fingerprint-platform=windows"]

PROBE = """() => ({
  webdriver: navigator.webdriver,
  chrome: typeof window.chrome,
  plugins: navigator.plugins.length,
  screen: screen.width + 'x' + screen.height,
  outerInner: window.outerWidth + '/' + window.innerWidth,
  hw: navigator.hardwareConcurrency,
  webgl: (() => {
    try {
      const gl = document.createElement('canvas').getContext('webgl');
      const d = gl.getExtension('WEBGL_debug_renderer_info');
      return gl.getParameter(d.UNMASKED_RENDERER_WEBGL).slice(0, 46);
    } catch (e) { return 'ERR'; }
  })(),
  uaHeadless: /HeadlessChrome/.test(navigator.userAgent),
  perms: typeof Notification !== 'undefined' ? Notification.permission : 'n/a',
})"""


def main():
    import cloakbrowser
    path = cloakbrowser.binary_info()["binary_path"]
    print(f"平台 {platform.system()} | cloakbrowser {cloakbrowser.__version__}")
    print(f"cloak 二进制 {path}")
    print()

    groups = [
        ("C1 stock + 默认", dict(headless=True)),
        ("C2 stock + ignore", dict(headless=True, ignore_default_args=IGNORE)),
        ("C3 stock + ignore + fp-flag", dict(headless=True, ignore_default_args=IGNORE, args=FP_ARGS)),
        ("C4 cloak 二进制 + ignore + fp-flag", dict(headless=True, executable_path=path,
                                                    ignore_default_args=IGNORE, args=FP_ARGS)),
    ]

    pw = sync_playwright().start()
    out = []
    for label, kwargs in groups:
        try:
            b = pw.chromium.launch(**kwargs)
            pg = b.new_page()
            pg.goto("about:blank")
            data = pg.evaluate(PROBE)
            b.close()
            out.append((label, data))
            print(f"  [OK] {label}")
        except Exception as e:
            out.append((label, {"error": f"{type(e).__name__}: {str(e)[:90]}"}))
            print(f"  [FAIL] {label}: {type(e).__name__}: {str(e)[:90]}")
    pw.stop()

    print()
    keys = list(out[0][1].keys())
    width = 30
    print(f"{'':34}" + "".join(f"{l.split()[0]:>{width}}" for l, _ in out))
    for k in keys:
        row = f"  {k:32}"
        for _, d in out:
            row += f"{str(d.get(k, '-')):>{width}}"
        print(row)
    print()
    print("逐项判读：")
    c1, c2 = out[0][1], out[1][1]
    for k in keys:
        if c1.get(k) != c2.get(k):
            print(f"  C2 相对 C1 变了: {k}  {c1.get(k)} -> {c2.get(k)}   "
                  f"（一行 ignore_default_args 就能改）")
    c4 = out[3][1]
    print(f"  C4 独有（stock+ignore+flag 拿不到）: "
          f"{ {k: c4.get(k) for k in keys if c4.get(k) != out[2][1].get(k)} }")


if __name__ == "__main__":
    main()
