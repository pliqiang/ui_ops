"""G2 端到端：四个 worker 各连各的容器化浏览器，验证互不串。

前置：先跑 `_setup_docker_browser.py`（起 1 个）——本脚本会再起 3 个，
共 4 个独立浏览器，各自发布一个端口，然后用 `endpoint_for_worker` 算出的
端点逐个连，断言拿到的是**自己那一份**。

**为什么这是 G2 的真正判据**：G2 的缺口是「`-n 4` 下四个 worker 全连同
一个端点」。因此必须验证：**四个独立端点各自对应一个独立的浏览器**。
每个浏览器开一个带唯一标识的页面，连错就会读到别人的标识。
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

_PACKAGE_ROOT = Path(__file__).resolve().parents[1]
if str(_PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(_PACKAGE_ROOT))

from ui_ops import Engine, EngineOptions, Scope, Timeouts  # noqa: E402
from ui_ops.engine.endpoint import endpoint_for_worker  # noqa: E402

CLI = "wslc"
IMAGE = "mcr.microsoft.com/playwright:v1.62.0-noble"
WORKERS = 4
BASE_PORT = 19400          # 宿主机基准端口（容器内代理端口统一 9333）
PROXY_PORT = 9333
CDP_PORT = 9222
NAME_PREFIX = "uiops-g2"

WORK = Path(__file__).resolve().parent / ".docker_probe"


def run(args: list[str], timeout: int = 300) -> subprocess.CompletedProcess:
    return subprocess.run(
        [CLI, *args], capture_output=True, text=True, timeout=timeout,
        encoding="utf-8", errors="replace",
    )


def write_scripts() -> None:
    """每个 worker 一份启动脚本（LF 行尾，见 _setup_docker_browser 的说明）。"""
    for index in range(WORKERS):
        (WORK / f"start{index}.sh").write_text(
            "#!/bin/sh\n"
            "set -e\n"
            "/ms-playwright/chromium-1234/chrome-linux64/chrome \\\n"
            "  --headless=new --no-sandbox --disable-gpu --disable-dev-shm-usage \\\n"
            f"  --remote-debugging-port={CDP_PORT} --remote-debugging-address=127.0.0.1 \\\n"
            f"  --remote-allow-origins=* --user-data-dir=/tmp/cdp-profile-{index} \\\n"
            "  about:blank &\n"
            "sleep 3\n"
            f"exec node /work/proxy{index}.js\n",
            encoding="utf-8", newline="",
        )
        # 每个代理把 ws URL 改写成**自己那个宿主机端口**
        (WORK / f"proxy{index}.js").write_text(
            _proxy_js(host_port=BASE_PORT + index),
            encoding="utf-8", newline="",
        )


def _proxy_js(*, host_port: int) -> str:
    return (
        "const http = require('http');\n"
        "const net = require('net');\n"
        f"const CDP = {CDP_PORT};\n"
        f"const HOST_PORT = {host_port};\n"
        "const INTERNAL = 'ws://127.0.0.1:' + CDP;\n"
        "const EXTERNAL = 'ws://127.0.0.1:' + HOST_PORT;\n"
        "const server = http.createServer((req, res) => {\n"
        "  const opts = { host: '127.0.0.1', port: CDP, path: req.url, method: req.method,\n"
        "    headers: Object.assign({}, req.headers, { host: '127.0.0.1:' + CDP }) };\n"
        "  const up = http.request(opts, (ur) => {\n"
        "    const ct = String(ur.headers['content-type'] || '');\n"
        "    if (!ct.includes('json')) { res.writeHead(ur.statusCode, ur.headers); ur.pipe(res); return; }\n"
        "    let body = '';\n"
        "    ur.setEncoding('utf8');\n"
        "    ur.on('data', (c) => { body += c; });\n"
        "    ur.on('end', () => {\n"
        "      const rewritten = body.split(INTERNAL).join(EXTERNAL);\n"
        "      const headers = Object.assign({}, ur.headers);\n"
        "      delete headers['content-length'];\n"
        "      headers['content-length'] = Buffer.byteLength(rewritten);\n"
        "      res.writeHead(ur.statusCode, headers);\n"
        "      res.end(rewritten);\n"
        "    });\n"
        "  });\n"
        "  up.on('error', (e) => { res.writeHead(502); res.end('proxy error: ' + e.message); });\n"
        "  req.pipe(up);\n"
        "});\n"
        "server.on('upgrade', (req, socket, head) => {\n"
        "  const upstream = net.connect(CDP, '127.0.0.1', () => {\n"
        "    const lines = [req.method + ' ' + req.url + ' HTTP/1.1'];\n"
        "    const h = Object.assign({}, req.headers, { host: '127.0.0.1:' + CDP });\n"
        "    for (const k of Object.keys(h)) lines.push(k + ': ' + h[k]);\n"
        "    upstream.write(lines.join('\\r\\n') + '\\r\\n\\r\\n');\n"
        "    if (head && head.length) upstream.write(head);\n"
        "    upstream.pipe(socket);\n"
        "    socket.pipe(upstream);\n"
        "  });\n"
        "  upstream.on('error', () => socket.destroy());\n"
        "  socket.on('error', () => upstream.destroy());\n"
        "});\n"
        f"server.listen({PROXY_PORT}, '0.0.0.0', () => console.log('proxy {host_port} ready'));\n"
    )


def main() -> int:
    write_scripts()
    names = [f"{NAME_PREFIX}-{i}" for i in range(WORKERS)]

    print(f"=== 起 {WORKERS} 个独立浏览器容器（基准端口 {BASE_PORT}）===")
    for index, name in enumerate(names):
        run(["remove", "-f", name])
        result = run([
            "run", "-d", "--name", name,
            "-v", f"{WORK}:/work:ro",
            "-p", f"{BASE_PORT + index}:{PROXY_PORT}",
            IMAGE, "sh", f"/work/start{index}.sh",
        ])
        print(f"  {name:<16} 端口 {BASE_PORT + index}  rc={result.returncode}")

    print("\n=== 等容器就绪 ===")
    base = f"http://127.0.0.1:{BASE_PORT}"
    ready: list[str] = []
    for index in range(WORKERS):
        endpoint = endpoint_for_worker(base, f"gw{index}")
        for _ in range(40):
            try:
                with urllib.request.urlopen(f"{endpoint}/json/version", timeout=5) as r:
                    json.loads(r.read())
                ready.append(endpoint)
                break
            except Exception:
                time.sleep(0.5)
        else:
            print(f"  ⚠️ {endpoint} 未就绪")

    print(f"  就绪 {len(ready)}/{WORKERS}")

    print("\n=== 每个端点连上去，写自己的标识，再读回来 ===")
    failures: list[str] = []
    try:
        for index in range(WORKERS):
            worker = f"gw{index}"
            endpoint = endpoint_for_worker(base, worker)
            expected_port = BASE_PORT + index
            marker = f"WORKER-{index}"

            if not endpoint.endswith(f":{expected_port}"):
                failures.append(f"{worker} 端口映射错：{endpoint} 应为 *:{expected_port}")
                print(f"  {worker}: 端口映射错 ❌")
                continue

            engine = Engine(
                EngineOptions(strategy="cdp", endpoint=endpoint,
                              timeouts=Timeouts(shutdown_grace=0))
            )
            try:
                engine.start()
                with Scope.open(engine, identity=worker) as scope:
                    page = scope.page
                    page.raw.goto(f"data:text/html,<title>{marker}</title>")
                    got = page.raw.title()
                if got == marker:
                    print(f"  {worker} -> {endpoint}  读到 {got}  ✅")
                else:
                    failures.append(f"{worker} 串了：期望 {marker}，实际 {got}")
                    print(f"  {worker} -> {endpoint}  读到 {got}  ❌ 串了")
            except Exception as exc:  # noqa: BLE001 - 探针：任何失败都要报出来
                failures.append(f"{worker} 连接失败：{type(exc).__name__}: {str(exc)[:120]}")
                print(f"  {worker} -> {endpoint}  连接失败 ❌ {type(exc).__name__}")
            finally:
                engine.shutdown()
    finally:
        print("\n=== 收尾 ===")
        for name in names:
            run(["remove", "-f", name])
            print(f"  已移除 {name}")

    print()
    if failures:
        print(f"结论：❌ 四路**没有**隔离（{len(failures)} 项）")
        for item in failures:
            print(f"  - {item}")
        return 1
    print(f"结论：✅ {WORKERS} 路各连各的容器化浏览器，互不串")
    print("     => engine/endpoint.py 的 per-worker 分配在真实容器环境下成立")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
