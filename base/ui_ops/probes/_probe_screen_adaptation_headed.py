r"""探针：屏幕适应（有头部分）—— 两种模式的真实窗口尺寸。

⚠️ **这个探针会真的弹出浏览器窗口**（每组约 1 秒），因此与无头那一份分开：
它回答的是「窗口那两半到底有没有生效」，而这件事**只有有头才观测得到**。

五个对照组，对应 ``doc/architecture/07-launch-profiles.md`` §十五的表格：

=======  ==============================================  ==========================
组       配置                                             预期
=======  ==============================================  ==========================
A        ``no_viewport`` + ``--start-maximized``          跟随真实窗口（全屏）
B        ``viewport=1920×960``                            窗口被调成视口大小、screen 被顶掉、dpr 变 1
C        ``viewport`` + ``--start-maximized``             **谁都不生效**（畸形窗口，不报错）
D        ``no_viewport`` + ``--window-size=1600,900``     窗口尺寸被尊重
E        ``viewport`` + ``--window-size=1600,900``        ``--window-size`` 被静默覆盖
=======  ==============================================  ==========================

跑法（**注意先说明自己在哪台机器上跑** —— 这组数据与显示器的分辨率 / 缩放比强相关）：

```powershell
$env:PYTHONIOENCODING="utf-8"
.venv\Scripts\python.exe base\ui_ops\probes\_probe_screen_adaptation_headed.py
```

参考基线（2026-09-13，windows-x64，真实 2048×1280 / DPR 1.25）：

| 组 | innerW×H | outerW×H | screen | dpr |
|---|---|---|---|---|
| A | 2048×1146 | 2048×1232 | 2048×1280 | 1.25 |
| B | 1920×960 | 1938×1050 | 1920×960 | 1.0 |
| C | 1920×960 | **1011×1214** | 1920×960 | 1.0 |
| D | 1587×807 | 1602×902 | 2048×1280 | 1.25 |
| E | 1920×960 | 1938×1050 | 1920×960 | 1.0 |
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from playwright.sync_api import sync_playwright

PAGE = Path(tempfile.gettempdir()) / "ui_ops_screen_probe_headed.html"
PAGE.write_text('<!doctype html><html><body>screen probe</body></html>', encoding="utf-8")

PROBE = """() => ({
  innerW: window.innerWidth, innerH: window.innerHeight,
  outerW: window.outerWidth, outerH: window.outerHeight,
  screenW: window.screen.width, screenH: window.screen.height,
  dpr: window.devicePixelRatio,
})"""


def show(tag: str, page: Any) -> None:
    print(f"  {tag}: viewport_size={page.viewport_size}\n        {json.dumps(page.evaluate(PROBE))}", flush=True)


def run(tag: str, *, args: Optional[Sequence[str]] = None, **context: Any) -> None:
    """起一个独立的有头浏览器，跑一组配置，读完事实立刻关掉（不留窗口）。"""
    pw = sync_playwright().start()
    browser = pw.chromium.launch(headless=False, args=list(args or ()))
    try:
        ctx = browser.new_context(**context)
        page = ctx.new_page()
        page.goto(PAGE.as_uri())
        page.wait_for_timeout(800)  # 等窗口尺寸稳定（最大化 / 被 Playwright 调整都发生在这段时间里）
        show(tag, page)
        ctx.close()
    finally:
        browser.close()
        pw.stop()


def main() -> None:
    print("=== A. no_viewport + --start-maximized（跟随真实窗口）===", flush=True)
    run("A", args=["--start-maximized"], no_viewport=True)

    print("=== B. viewport=1920x960（固定大小）===", flush=True)
    run("B", viewport={"width": 1920, "height": 960})

    print("=== C. viewport + --start-maximized（两个开关同时给）===", flush=True)
    run("C", args=["--start-maximized"], viewport={"width": 1920, "height": 960})

    print("=== D. no_viewport + --window-size=1600,900 ===", flush=True)
    run("D", args=["--window-size=1600,900"], no_viewport=True)

    print("=== E. viewport + --window-size=1600,900 ===", flush=True)
    run("E", args=["--window-size=1600,900"], viewport={"width": 1920, "height": 960})

    PAGE.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
