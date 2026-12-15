"""验证：我们的 Engine 能否连上容器化浏览器（`docker` 档位语义）。

前置：先跑 `_setup_docker_browser.py` 把容器与代理起好。
"""

from __future__ import annotations

import json
import sys
import urllib.request
from pathlib import Path

_PACKAGE_ROOT = Path(__file__).resolve().parents[1]
if str(_PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(_PACKAGE_ROOT))

from ui_ops import Engine, EngineOptions, Scope, Timeouts  # noqa: E402

ENDPOINT = "http://127.0.0.1:19333"


def main() -> int:
    print("=== 1. 端点信息（确认 ws URL 已改写成宿主机端口）===")
    with urllib.request.urlopen(f"{ENDPOINT}/json/version", timeout=10) as response:
        info = json.loads(response.read())
    ws = info["webSocketDebuggerUrl"]
    print(f"  Browser              = {info['Browser']}")
    print(f"  webSocketDebuggerUrl = {ws}")
    if ":19333" not in ws:
        print(f"  ⚠️ ws URL 仍指向容器内端口，Engine 会连不上")
        return 1
    print("  ✅ 已改写为宿主机端口")

    print("\n=== 2. 用 Engine(strategy='cdp') 连接 ===")
    engine = Engine(
        EngineOptions(strategy="cdp", endpoint=ENDPOINT, timeouts=Timeouts(shutdown_grace=0))
    )
    engine.start()
    try:
        print(f"  owns_browser = {engine.owns_browser}  (应为 False：浏览器不是我们起的)")
        assert engine.owns_browser is False

        with Scope.open(engine, identity="docker") as scope:
            page = scope.page
            assert page is not None
            page.raw.goto("data:text/html,<title>DOCKER-OK</title><h1 id=t>hello</h1>")
            title = page.raw.title()
            text = page.raw.locator("#t").inner_text()
            print(f"  title = {title!r}")
            print(f"  h1    = {text!r}")
            assert title == "DOCKER-OK", title
            assert text == "hello", text
        print("  ✅ Engine + Scope 在容器化浏览器上完整可用")
    finally:
        engine.shutdown()
        print(f"  shutdown 后 started = {engine.started}  (应为 False)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
