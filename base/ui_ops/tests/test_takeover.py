"""N10 · 人工接管（`Engine.bind_for_takeover`）的回归网。

**为什么需要它**：用例卡住时，最有效的排查不是读日志，而是**把浏览器挂出去**
让人（`playwright-cli` / MCP / Inspector）直接连上去看现场——
元素到底在不在、有没有遮罩、控制台报了什么。

Playwright 1.59 起提供 `browser.bind()`（命名管道或 WebSocket），
本框架把它接成 `Engine.bind_for_takeover()`（`REMAINING_WORK.md` §八 的 **N10**）。

**与测试通道的边界**：它是**调试通道**。不改变所有权语义——
浏览器仍由本引擎持有与释放（`owns_browser` 不变），外部工具只是接上去看。
因此这些用例验证的是「端点能给出、能连上」，不是「用它做业务断言」。

.. important::
   **每条用例都在独立子进程里跑**（`_run_isolated`）。这不是为了好看，
   而是被两条真实的引擎约束逼出来的：

   1. **`browser.bind()` 一个浏览器只能调一次**（第二次抛 `Server is already
      started.`）。会话级 fixture 只有一个浏览器，于是「谁先 bind」决定后面
      所有用例拿到什么形态 —— **用例结果依赖执行顺序**。
      实测：最初用会话级 fixture 时，`pytest-randomly` 下失败率约 **1/3**。
   2. **同进程只能起一个 sync Playwright 驱动**（项目记录过的进程级陷阱，
      见 `doc/tasks/README.md` 第六节）。所以「每条用例各起一个引擎」在
      同一进程里**行不通** —— 第 2 条起就全部 skip（实测到 8 条被跳过）。
      这个失败模式很隐蔽：**全量依然显示绿色**。

   两条约束合起来只有一个可行解：**每条用例一个进程 + 一个引擎**。
   代价是每条约 1–2 秒；换来的是**顺序无关**与**每条用例真的在测**。
"""

from __future__ import annotations

import subprocess
import sys
import textwrap

import pytest

#: 子进程里用的启动样板：建引擎 → 交给用例体 → 收尾。
#: `browser_channel` 由外层解析后以环境变量传进来（子进程里拿不到 pytest fixture）。
#:
#: ⚠️ **用例体用「标记替换」插入，不用缩进工具**：实测 ``textwrap.indent`` 与
#: ``dedent`` 组合在多行字符串上很容易得到混合缩进（``IndentationError``），
#: 而这类失败**看起来像用例逻辑错**，浪费排查时间。标记替换没有这个问题：
#: 占位符独占一行、顶格写，替换进去的文本原样保留自己的缩进。
_DRIVER = '''
import os, sys
sys.path.insert(0, {package!r})
sys.path.insert(0, {tests!r})
from ui_ops import Engine, EngineOptions, Timeouts

channel = os.environ.get("UI_OPS_TEST_CHANNEL") or None
engine = Engine(EngineOptions(headless=True, channel=channel,
                              timeouts=Timeouts(shutdown_grace=0)))
engine.start()
try:
#<<<BODY>>>
finally:
    engine.shutdown()
'''

#: 子进程子目录（让 `sys.path` 引导与 conftest 一致）
from _plugin_support import PACKAGE_DIR, TESTS_DIR  # noqa: E402


def _render(body: str) -> str:
    """把用例体嵌进启动样板。

    用例体按**顶格**书写（4 格缩进由本函数统一加），经标记替换插入——
    刻意不用 ``textwrap.indent``/``dedent`` 组合（见 :data:`_DRIVER` 的说明）。
    """
    lines = textwrap.dedent(body).strip("\n").splitlines()
    # 用例体统一缩进 4 格，放在 `try:` 之下
    indented = "\n".join(("    " + line) if line.strip() else line for line in lines)
    return _DRIVER.format(package=str(PACKAGE_DIR), tests=str(TESTS_DIR)).replace(
        "#<<<BODY>>>", indented
    )


@pytest.fixture(scope="session")
def child_env(browser_channel) -> dict:
    """子进程需要知道用哪个浏览器通道（它是 session 级探测的结果）。"""
    import os

    env = dict(os.environ)
    if browser_channel:
        env["UI_OPS_TEST_CHANNEL"] = str(browser_channel)
    env.setdefault("PYTHONIOENCODING", "utf-8")
    return env


def _run(body: str, env: dict, *, timeout: int = 180) -> subprocess.CompletedProcess:
    """在**独立子进程**里跑一段用例体（`engine` 已就绪）。"""
    return subprocess.run(
        [sys.executable, "-c", _render(body)],
        capture_output=True, text=True, timeout=timeout, env=env,
        encoding="utf-8", errors="replace",
    )


# ══════════════════════════════════════════════════════════════════════════
# 一、未启动时明确报错（不需要真浏览器，纯静态）
# ══════════════════════════════════════════════════════════════════════════
def test_bind_requires_started_engine():
    """引擎未启动时 `bind_for_takeover` 必须报错。

    **为什么不返回空串**：调用方拿到空串会以为「挂出去了但地址是空的」，
    而真实情况是「根本没启动」——两者排查方向完全不同。
    """
    from ui_ops import Engine, EngineOptions, Timeouts
    from ui_ops.errors import EngineError

    engine = Engine(EngineOptions(headless=True, timeouts=Timeouts(shutdown_grace=0)))
    with pytest.raises(EngineError) as info:
        engine.bind_for_takeover("未启动的引擎")
    assert "未启动" in str(info.value)


# ══════════════════════════════════════════════════════════════════════════
# 二、WebSocket 形态（给了 host/port）
# ══════════════════════════════════════════════════════════════════════════
def test_bind_returns_websocket_endpoint_when_host_and_port_given(child_env):
    """给了 `host`/`port` 就建 **WebSocket** 服务（跨进程可达）。"""
    result = _run(
        """
        endpoint = engine.bind_for_takeover("uiops-测试接管", host="127.0.0.1", port=0)
        assert endpoint, "应当返回一个可连接的端点"
        assert endpoint.startswith("ws://"), f"给了 host/port 时应是 WebSocket 端点，实际 {endpoint!r}"
        print("OK", endpoint)
        """,
        child_env,
    )
    assert result.returncode == 0, f"{result.stdout}\n{result.stderr}"
    assert "OK ws://" in result.stdout


def test_same_params_reuse_the_same_endpoint(child_env):
    """同参数重复调用**复用同一端点**（引擎只允许 bind 一次）。"""
    result = _run(
        """
        first = engine.bind_for_takeover("第一次", host="127.0.0.1", port=0)
        again = engine.bind_for_takeover("换标题不应开第二个服务", host="127.0.0.1", port=0)
        assert again == first, f"同参数应复用，实际 {again!r} != {first!r}"
        print("OK reused")
        """,
        child_env,
    )
    assert result.returncode == 0, f"{result.stdout}\n{result.stderr}"
    assert "OK reused" in result.stdout


# ══════════════════════════════════════════════════════════════════════════
# 三、命名管道形态（不给 host/port）
# ══════════════════════════════════════════════════════════════════════════
def test_named_pipe_when_no_host_or_port(child_env):
    """不给 `host`/`port` 时建**命名管道**（仅本机，Windows 上是 ``\\\\.\\pipe\\...``）。

    这是最省事的用法：`bind_for_takeover("标题")`。
    """
    result = _run(
        """
        endpoint = engine.bind_for_takeover("uiops-命名管道")
        assert endpoint, "命名管道形态也应返回端点"
        assert "pipe" in endpoint.lower(), f"不给 host/port 时应是命名管道，实际 {endpoint!r}"
        print("OK pipe")
        """,
        child_env,
    )
    assert result.returncode == 0, f"{result.stdout}\n{result.stderr}"
    assert "OK pipe" in result.stdout


# ══════════════════════════════════════════════════════════════════════════
# 四、参数冲突必须报错（不能静默返回旧端点）
# ══════════════════════════════════════════════════════════════════════════
def test_different_params_report_conflict_instead_of_silently_reusing(child_env):
    """**参数不同时必须报错，绝不能静默返回旧端点**（实测踩到的真缺陷）。

    引擎只允许 bind 一次。若实现只是「有缓存就返回缓存」，
    那么「先用命名管道 bind、再传 host/port」会拿回**管道端点**——
    调用方以为自己要的是 WebSocket，却得到一个管道，**而且看起来成功了**。

    这正是本框架要消除的失效模式，因此缓存必须**比对参数**。
    """
    result = _run(
        """
        from ui_ops.errors import EngineError
        pipe_endpoint = engine.bind_for_takeover("uiops-冲突验证")
        assert "pipe" in pipe_endpoint.lower()
        try:
            engine.bind_for_takeover("uiops-冲突验证", host="127.0.0.1", port=0)
        except EngineError as err:
            message = str(err)
            assert "参数不同" in message, f"应报参数冲突，实际：{message[:200]}"
            assert "原参数" in message and "本次请求" in message, f"应列出两边参数：{message[:300]}"
            print("OK conflict")
        else:
            raise AssertionError("参数不同时必须报错，实际静默返回了旧端点")
        """,
        child_env,
    )
    assert result.returncode == 0, f"{result.stdout}\n{result.stderr}"
    assert "OK conflict" in result.stdout


# ══════════════════════════════════════════════════════════════════════════
# 五、端点真的在监听
# ══════════════════════════════════════════════════════════════════════════
def test_websocket_endpoint_is_actually_listening(child_env):
    """WebSocket 端点**真的在监听**——能完成一次升级握手（HTTP 101）。

    .. important::
       **这个端点是 Playwright 的「浏览器服务」协议，不是 CDP 端点。**
       实测：`connect_over_cdp(endpoint)` 会在握手成功后失败于
       ``Protocol error (Browser.getVersion): undefined`` ——
       两者不是同一个协议。它的消费者是 ``playwright-cli`` / Inspector
       这类 **Playwright 客户端**，不是任意 CDP 客户端。
       因此本用例**只验证到「端点确实在监听且能完成 WS 握手」**，
       不假装验证「客户端能正常接管」——那需要外部工具，不在回归网里做。

    握手在**子进程的子进程**里做：既避免抢句柄，也证明端点**跨进程可达**
    （那正是「外部工具能接上去」的实质）。
    """
    result = _run(
        """
        import socket, base64, os, subprocess, sys
        from urllib.parse import urlparse

        endpoint = engine.bind_for_takeover("uiops-监听验证", host="127.0.0.1", port=0)
        assert endpoint.startswith("ws://"), endpoint
        u = urlparse(endpoint)
        s = socket.create_connection((u.hostname, u.port), timeout=10)
        key = base64.b64encode(os.urandom(16)).decode()
        req = (f"GET {u.path} HTTP/1.1\\r\\nHost: {u.hostname}:{u.port}\\r\\n"
               f"Upgrade: websocket\\r\\nConnection: Upgrade\\r\\n"
               f"Sec-WebSocket-Key: {key}\\r\\nSec-WebSocket-Version: 13\\r\\n\\r\\n")
        s.sendall(req.encode())
        resp = s.recv(1024).decode("utf-8", "replace")
        s.close()
        first_line = resp.splitlines()[0] if resp else "EMPTY"
        assert "101" in first_line, f"WebSocket 应升级成功（HTTP 101），实际：{first_line!r}"
        print("OK handshake", first_line)
        """,
        child_env,
    )
    assert result.returncode == 0, f"{result.stdout}\n{result.stderr}"
    assert "OK handshake" in result.stdout


# ══════════════════════════════════════════════════════════════════════════
# 六、接管是旁路：不改变所有权，也不干扰正常流程
# ══════════════════════════════════════════════════════════════════════════
def test_bind_does_not_change_ownership(child_env):
    """**接管不改变所有权**：bind 之后 `owns_browser` 不变，浏览器仍归引擎释放。"""
    result = _run(
        """
        before = engine.owns_browser
        engine.bind_for_takeover("uiops-所有权验证", host="127.0.0.1", port=0)
        assert engine.owns_browser is before, "bind 不应改变所有权语义"
        print("OK ownership", before)
        """,
        child_env,
    )
    assert result.returncode == 0, f"{result.stdout}\n{result.stderr}"
    assert "OK ownership" in result.stdout


def test_engine_still_usable_after_bind(child_env):
    """挂出去之后引擎**照常可用**（外部接管是旁路，不干扰正常流程）。"""
    result = _run(
        """
        from ui_ops import Scope
        engine.bind_for_takeover("uiops-旁路验证", host="127.0.0.1", port=0)
        with Scope.open(engine, identity="after-bind") as scope:
            page = scope.page
            page.raw.goto("data:text/html,<title>BIND-OK</title>")
            assert page.raw.title() == "BIND-OK", "bind 之后页面操作应照常"
        print("OK usable")
        """,
        child_env,
    )
    assert result.returncode == 0, f"{result.stdout}\n{result.stderr}"
    assert "OK usable" in result.stdout


def test_shutdown_clears_the_recorded_endpoint(child_env):
    """`shutdown` 后端点记录必须清空——否则重启后会复用**已失效**的端点。"""
    result = _run(
        """
        engine.bind_for_takeover("uiops-清空验证", host="127.0.0.1", port=0)
        assert engine._takeover_endpoint, "bind 之后应有记录"
        engine.shutdown()
        assert not engine._takeover_endpoint, "shutdown 之后不该留着旧端点"
        assert engine._takeover_params == (None, None, None), "参数记录也应清空"
        print("OK cleared")
        """,
        child_env,
    )
    assert result.returncode == 0, f"{result.stdout}\n{result.stderr}"
    assert "OK cleared" in result.stdout
