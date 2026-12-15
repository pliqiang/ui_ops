r"""探针：屏幕适应（无头部分）—— 视口到底是 context 级还是 page 级？

这是一组**只读事实**的探针，回答 ``doc/architecture/07-launch-profiles.md`` §十五
（决策 **C12**）里四个问题，且**不弹窗口**：

1. 固定 ``viewport`` 时，页面实际拿到什么（inner / outer / screen / dpr）；
2. ``target=_blank`` 新开的页面**是否继承** context 的视口；
3. ``page.set_viewport_size()`` 改的是**这一页**还是**整个 context**；
4. ``viewport`` 与 ``no_viewport=True`` / ``device_scale_factor`` 的组合行为。

有头部分（真实窗口尺寸、``--start-maximized``、两种模式的实际 outerW/H）
在 ``_probe_screen_adaptation_headed.py``：那一份会在屏幕上弹窗口，因此单独放。

跑法：

```powershell
$env:PYTHONIOENCODING="utf-8"
.venv\Scripts\python.exe base\ui_ops\probes\_probe_screen_adaptation.py
```

⚠️ **它不依赖本机有系统 Chrome**（用的是 Playwright 自带的 Chromium），
但需要 ``.venv\Scripts\python.exe -m playwright install chromium``。
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

from playwright.sync_api import sync_playwright

#: 被测页面：一个撑满视口的方块 + 一个 ``target=_blank`` 链接。
#: 写在系统临时目录里（探针不往仓库里落文件）。
PAGE = Path(tempfile.gettempdir()) / "ui_ops_screen_probe.html"
PAGE.write_text(
    """<!doctype html><html><head><meta charset="utf-8"><title>screen probe</title></head>
<body style="margin:0">
<div id="box" style="width:100%;height:100vh;background:#eee">box</div>
<a id="open" href="ui_ops_screen_probe.html" target="_blank">open</a>
</body></html>""",
    encoding="utf-8",
)

#: 一次读全「页面看到的屏幕事实」：这四项就是「缩放比」现象的全部可观测量。
PROBE = """() => ({
  innerW: window.innerWidth, innerH: window.innerHeight,
  outerW: window.outerWidth, outerH: window.outerHeight,
  screenW: window.screen.width, screenH: window.screen.height,
  dpr: window.devicePixelRatio,
})"""


def show(tag: str, page) -> None:
    """打印一页的视口配置 + 页面看到的屏幕事实。"""
    data = page.evaluate(PROBE)
    print(f"  {tag}: viewport_size={page.viewport_size} {json.dumps(data)}", flush=True)


def main() -> None:
    url = PAGE.as_uri()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)

        print("=== ⓪ 默认（new_context() 什么都不给）===", flush=True)
        plain = browser.new_context()
        show("默认", plain.new_page())
        plain.close()

        print("=== ① 固定 viewport 1920x960 ===", flush=True)
        ctx = browser.new_context(viewport={"width": 1920, "height": 960})
        page = ctx.new_page()
        page.goto(url)
        show("主页面", page)

        print("=== ② 点击 target=_blank 新开的页面是否继承 ===", flush=True)
        with ctx.expect_page() as popup_info:
            page.click("#open")
        popup = popup_info.value
        popup.wait_for_load_state()
        show("弹窗  ", popup)

        print("=== ③ page.set_viewport_size() 的作用域 ===", flush=True)
        page.set_viewport_size({"width": 800, "height": 600})
        show("改过的", page)
        show("没改的", popup)
        print("     ⇒ 两行不同 = 视口在运行时是 **page 级**事实（context 只是创建时的初值）", flush=True)
        ctx.close()

        print("=== ④ no_viewport=True（无头：跟随「窗口」，而无头窗口只有 800x600）===", flush=True)
        ctx2 = browser.new_context(no_viewport=True)
        show("no_viewport", ctx2.new_page())
        ctx2.close()

        print("=== ⑤ viewport + no_viewport=True 同时给 ===", flush=True)
        try:
            ctx3 = browser.new_context(viewport={"width": 1920, "height": 960}, no_viewport=True)
            show("两者同时", ctx3.new_page())
            ctx3.close()
            print("     ⇒ 不报错；innerW 按模拟视口、outerW 按真实窗口 —— 自相矛盾但无声", flush=True)
        except Exception as err:  # noqa: BLE001 - 探针要如实打印
            print(f"     抛错: {type(err).__name__}: {str(err).splitlines()[0]}", flush=True)

        print("=== ⑥ device_scale_factor=2 + viewport ===", flush=True)
        ctx4 = browser.new_context(viewport={"width": 1920, "height": 960}, device_scale_factor=2)
        show("dsf=2   ", ctx4.new_page())
        ctx4.close()

        browser.close()
    PAGE.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
