"""一次性脚本：在 wslc 容器里起「Chromium + CDP 代理」，供宿主机 Engine 连接。

用挂载文件方式（避免 shell 引号问题），起好后打印可用的 CDP 端点。
"""
from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

CLI = "wslc"
IMAGE = "mcr.microsoft.com/playwright:v1.62.0-noble"
NAME = "uiops-docker-browser"
HOST_PORT = 19333          # 宿主机侧端口（代理监听）
PROXY_PORT = 9333          # 容器内代理端口
CDP_PORT = 9222            # 容器内 Chromium 的 DevTools 端口

WORK = Path(__file__).resolve().parent / ".docker_probe"
WORK.mkdir(exist_ok=True)


def run(args: list[str], **kw) -> subprocess.CompletedProcess:
    return subprocess.run(
        [CLI, *args], capture_output=True, text=True, timeout=kw.pop("timeout", 300),
        encoding="utf-8", errors="replace", **kw,
    )


def write_files() -> None:
    """写容器要用的两个文件。

    ⚠️ **必须以 ``\\n`` 结尾、不能是 CRLF**：Windows 上 ``write_text`` 默认会写成 CRLF，
    而容器里的 ``sh`` 会把 ``\\r`` 当成参数的一部分，报
    ``/work/start.sh: 2: set: Illegal option -``，容器启动即退出。
    （与 `probes/README.md` 记的「子进程编码」是同一类跨平台坑。）
    """
    start_sh = (
        "#!/bin/sh\n"
        "set -e\n"
        f"/ms-playwright/chromium-1234/chrome-linux64/chrome \\\n"
        f"  --headless=new --no-sandbox --disable-gpu --disable-dev-shm-usage \\\n"
        f"  --remote-debugging-port={CDP_PORT} --remote-debugging-address=127.0.0.1 \\\n"
        f"  --remote-allow-origins=* --user-data-dir=/tmp/cdp-profile \\\n"
        "  about:blank &\n"
        "CHROME_PID=$!\n"
        'echo "chrome started pid=$CHROME_PID"\n'
        "sleep 3\n"
        "exec node /work/proxy.js\n"
    )
    proxy_js = (
        "// CDP 反向代理：HTTP + WebSocket 双通道。\n"
        "// 两件事必须都做，少一件都连不上：\n"
        "//   1) HTTP：把 /json/version 等响应里的 webSocketDebuggerUrl 从容器内地址\n"
        "//      （ws://127.0.0.1:9222/...）改写成宿主机可达的地址（ws://127.0.0.1:<HOST_PORT>/...）；\n"
        "//      否则 Playwright 会拿着容器内地址从宿主机去连，必然失败。\n"
        "//   2) WebSocket：把 upgrade 请求原样隧道到 127.0.0.1:9222。\n"
        "const http = require('http');\n"
        "const net = require('net');\n"
        f"const CDP = {CDP_PORT};\n"
        f"const HOST_PORT = {HOST_PORT};\n"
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
        "// WebSocket 升级：裸 socket 隧道\n"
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
        f"server.listen({PROXY_PORT}, '0.0.0.0', () => console.log('proxy listening on {PROXY_PORT}'));\n"
    )
    # newline="" 关掉换行转换：写出去的就是字面的 \n
    (WORK / "start.sh").write_text(start_sh, encoding="utf-8", newline="")
    (WORK / "proxy.js").write_text(proxy_js, encoding="utf-8", newline="")


def main() -> int:
    write_files()
    print(f"工作目录: {WORK}")

    print(f"\n移除旧容器 {NAME} …")
    run(["remove", "-f", NAME])

    print(f"启动容器（宿主机 {HOST_PORT} -> 容器 {PROXY_PORT}）…")
    result = run([
        "run", "-d", "--name", NAME,
        "-v", f"{WORK}:/work:ro",
        "-p", f"{HOST_PORT}:{PROXY_PORT}",
        IMAGE, "sh", "/work/start.sh",
    ])
    print(f"  rc={result.returncode} {result.stdout.strip()[:80]}")
    if result.returncode != 0:
        print(f"  stderr: {result.stderr.strip()[:300]}")
        return 1

    # 等容器真的在跑 + 代理就绪
    for _ in range(30):
        listing = run(["list"])
        if NAME in listing.stdout and "running" in listing.stdout.lower():
            break
        time.sleep(1)
    time.sleep(5)

    print("\n容器状态:")
    for line in run(["list"]).stdout.splitlines():
        if NAME in line or "NAME" in line:
            print("  " + line.strip())

    print("\n容器日志:")
    for line in run(["logs", NAME]).stdout.splitlines()[-6:]:
        print("  " + line.strip())

    endpoint = f"http://127.0.0.1:{HOST_PORT}"
    print(f"\nCDP 端点: {endpoint}")

    # 宿主机侧验证
    import urllib.request
    try:
        with urllib.request.urlopen(f"{endpoint}/json/version", timeout=15) as r:
            print(f"  /json/version -> HTTP {r.status}")
            print("  " + r.read().decode()[:200].replace("\n", "\n  "))
    except Exception as exc:
        print(f"  探测失败: {type(exc).__name__}: {exc}")
        return 1

    print("\n✅ 端点可用，可以用 Engine(strategy='cdp', endpoint=...) 连接")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
