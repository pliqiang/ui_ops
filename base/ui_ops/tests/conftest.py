"""测试引导与公共夹具。

三件事：

1. **显式 sys.path 引导**——``ui_ops`` 没有安装进 ``.venv``（与旧框架包一样），
   因此测试文件必须自己把 ``base/ui_ops`` 放进 ``sys.path``，路径由 ``Path(__file__)`` 推算，
   不依赖当前工作目录。
2. **共享夹具**——本地静态站点（stdlib HTTP 服务，无第三方依赖）、真实浏览器引擎、
   每个用例一个 ``scope``，以及页面对象 ``view``。
3. **注册 Phase 5 的 pytest 插件**——这一行就是 ``doc/tasks/phase-5-pytest-plugin.md``
   第一节里「项目 conftest 只需追加一行」的那一行。

关于第 3 点的**共存证据**：pytest 的夹具解析**就近优先**，所以本文件下面的
``scope`` / ``engine`` 会盖住插件里同名的夹具——既有 248 条测试继续用它们自己的引擎，
一条行为都不会变；而插件提供的 ``po_scope`` / ``po_options`` / ``po_current``
仍然可用（并行迁移期的两套夹具因此可以并存不打架，见清单第 14 条）。

> ⚠️ pytest 9 只允许在**顶层 conftest** 里写 ``pytest_plugins``，判定方式是
> 「这个 conftest 是否作为初始 conftest 被加载」。当参数路径经过本目录时
> （``pytest base/ui_ops/tests``，即本项目的全部验收命令）它就满足；
> 这一限制已记入 ``PHASE5_FINDINGS.md``。
"""

from __future__ import annotations

import itertools
import subprocess
import sys
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, NamedTuple, Optional

import pytest

#: Phase 5：注册框架插件（**追加，不替换任何现有夹具**）。
#: ``pytester`` 是 pytest 自带的插件，用来在隔离目录里跑「另一场 pytest 会话」，
#: 从而真实地驱动插件自身的 fixture 阶梯与报告钩子。
pytest_plugins = ["pytester", "ui_ops.pytest_plugin"]

# ── sys.path 引导（必须早于任何 ui_ops 导入） ────────────────────────────────
TESTS_DIR = Path(__file__).resolve().parent
PACKAGE_DIR = TESTS_DIR.parent  # base/ui_ops
REPO_ROOT = PACKAGE_DIR.parent.parent  # 仓库根
FIXTURES_DIR = TESTS_DIR / "fixtures"

if str(PACKAGE_DIR) not in sys.path:
    sys.path.insert(0, str(PACKAGE_DIR))

from ui_ops import Engine, EngineOptions, Scope  # noqa: E402

#: 工厂夹具造的替身作用域的 owner 序号（测试文件里的模块级计数器，不属于被收口的包）
_SCOPE_SEQ = itertools.count(1)


# ── 本地站点 ────────────────────────────────────────────────────────────────
class _SiteHandler(SimpleHTTPRequestHandler):
    """提供 fixtures 静态页，并模拟一个业务接口 ``POST /api/ping``。

    用真实 HTTP 而不是 ``file://`` 的原因：``scope.track`` 需要一个真实的同源请求才验证得了。
    """

    def do_POST(self) -> None:  # noqa: N802 - 基类约定的命名
        """业务接口：固定返回 ``{"code": 0}``。"""
        if self.path.startswith("/api/ping"):
            body = b'{"code":0,"msg":"pong"}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_error(404)

    def log_message(self, *args, **kwargs) -> None:
        """静默：测试输出里不需要 HTTP 访问日志。"""


@pytest.fixture(scope="session")
def site_url() -> str:
    """本地静态站点地址（fixtures 目录 + ``/api/ping``）。"""
    server = ThreadingHTTPServer(("127.0.0.1", 0), lambda *a, **kw: _SiteHandler(*a, directory=str(FIXTURES_DIR), **kw))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


# ── 真实浏览器引擎 ──────────────────────────────────────────────────────────
#: 浏览器候选：先试 bundled chromium，再退化到系统 Chrome / Edge。
#: 实测（2026-09-14，Playwright 1.62）：``ms-playwright`` 里已有 1.62 要求的
#: ``chromium-1234``（Chrome 151.0.7922.34），所以**第一项就命中** ——
#: 套件跑的是 bundled，不是系统 Chrome。退化项保留，因为别的机器上可能一个都没有
#: （那时 ``browser_channel`` 会 **skip** 而不是 fail）。
#: 探测放在**子进程**里做，理由有两条：
#:   1. 失败的那次 ``sync_playwright()`` 会把事件循环状态留在进程里，导致同一个进程里
#:      第二次 ``start()`` 报「Sync API inside the asyncio loop」；
#:   2. 探测与运行完全隔离，pytest 进程里只会启动唯一一个引擎。
_BROWSER_CANDIDATES: tuple[tuple[str, Optional[str]], ...] = (
    ("bundled-chromium", None),
    ("chrome", "chrome"),
    ("msedge", "msedge"),
)


def _probe_chromium(channel: Optional[str]) -> tuple[bool, str]:
    """在子进程里真实启动一次浏览器；返回 (是否成功, 首行错误信息)。"""
    kwargs = "{}" if channel is None else "{'channel': %r}" % channel
    code = (
        "from playwright.sync_api import sync_playwright\n"
        "p = sync_playwright().start()\n"
        f"b = p.chromium.launch(**{kwargs})\n"
        "b.close()\n"
        "p.stop()\n"
    )
    try:
        result = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=180,
            cwd=str(REPO_ROOT),
        )
    except subprocess.TimeoutExpired:
        return False, "启动超时"
    if result.returncode == 0:
        return True, ""
    first_line = next((line for line in (result.stderr or "").splitlines() if line.strip()), "")
    return False, first_line


@pytest.fixture(scope="session")
def browser_channel() -> Optional[str]:
    """探测可用的浏览器通道；一个都没有时 **skip**（而不是 fail）。"""
    failures: list[str] = []
    for label, channel in _BROWSER_CANDIDATES:
        ok, error = _probe_chromium(channel)
        if ok:
            return channel
        failures.append(f"{label}: {error}")
    pytest.skip("没有可用的浏览器（未下载浏览器二进制，且系统 Chrome/Edge 也不可用）：" + " | ".join(failures))


@pytest.fixture(scope="session")
def engine(site_url: str, browser_channel):
    """会话级引擎（浏览器进程跨用例复用；隔离单元是 context，不是浏览器）。"""
    candidate = Engine(EngineOptions(headless=True, channel=browser_channel, base_url=site_url))
    try:
        candidate.start()
    except Exception as exc:  # noqa: BLE001 - 环境问题一律 skip，不伪装成代码缺陷
        pytest.skip(f"浏览器探测通过（channel={browser_channel}），但进程内启动失败：{type(exc).__name__}: {exc}")
    yield candidate
    candidate.shutdown()


@pytest.fixture
def scope(engine):
    """每个用例一个作用域（一个 BrowserContext + 一个初始页面）。"""
    with Scope.open(engine, identity="test") as active_scope:
        yield active_scope


@pytest.fixture
def doubles():
    """替身集合的便捷入口。"""
    from _doubles import CallLog, FakeBrowser, FakeContext, FakePage, FakePlaywright

    return {
        "CallLog": CallLog,
        "FakePage": FakePage,
        "FakeContext": FakeContext,
        "FakeBrowser": FakeBrowser,
        "FakePlaywright": FakePlaywright,
    }


class FakeScopeBundle(NamedTuple):
    """替身作用域的一揽子句柄。"""

    scope: Any
    raw: Any
    log: Any
    stack: Any
    context: Any = None


@pytest.fixture
def fake_scope() -> FakeScopeBundle:
    """不依赖浏览器的 Scope：用替身驱动 engine / scope / ui / adapter 四层。

    这正是文档「engine 的公开 API 只接收与返回框架类型」那条约束换来的能力——
    没有它，异常翻译、严格模式、retry 白名单都只能在真实浏览器上碰运气验证。
    """
    from _doubles import CallLog, FakeContext
    from ui_ops.engine.context import Context
    from ui_ops.engine.stack import ResourceStack
    from ui_ops.scope.scope import Scope

    log = CallLog()
    raw = FakeContext(log=log)
    raw.new_page()
    stack = ResourceStack()
    context = Context(raw, stack=stack, owner="scope#fake")
    return FakeScopeBundle(scope=Scope(context), raw=raw, log=log, stack=stack)


# ── Phase 2：不依赖浏览器的引擎工厂 ─────────────────────────────────────────
class FakeEngineBundle(NamedTuple):
    """替身引擎一揽子对象。"""

    engine: Any
    fake: Any
    log: Any


@pytest.fixture
def make_engine(monkeypatch):
    """工厂夹具：把 ``sync_playwright`` 换成替身并构造 :class:`Engine`。

    做两件事，都是为了让引擎层的单测**毫秒级**且**不碰浏览器**：

    * 装上 :class:`FakePlaywright`（只替换 ``ui_ops.engine.engine`` 里那一个名字）；
    * 默认把 ``Timeouts.shutdown_grace`` 置 0——关闭时的宽限期是**真实行为**
      （旧包硬编码的 2 秒），但每个单测都真睡 2 秒会让这一层失去「快速回归」的价值。
      宽限期本身由 ``test_shutdown_grace_is_configurable_and_real`` 专门验证。
    """
    from _doubles import FakePlaywright, install_fake_playwright
    from ui_ops import Engine, EngineOptions, Timeouts

    def build(**overrides: Any) -> FakeEngineBundle:
        fake = FakePlaywright()
        install_fake_playwright(monkeypatch, fake)
        overrides.setdefault("timeouts", Timeouts(shutdown_grace=0))
        engine = Engine(EngineOptions(**overrides))
        return FakeEngineBundle(engine=engine, fake=fake, log=fake.log)

    return build


@pytest.fixture
def make_scope():
    """工厂夹具（Phase 3）：造任意多个**不依赖浏览器**的作用域，用来验证作用域语义。

    与 ``fake_scope`` 的区别：那个固定给一个；这个每次调用都产出**全新的** context，
    因此「两个作用域互不干扰」「同一个 context 只对应一个作用域」这类断言才有意义。
    默认把轮询间隔压到 10ms——``settle`` 的收敛用例不该按 0.25s 的真实节奏跑。
    """
    from _doubles import CallLog, FakeContext
    from ui_ops import Timeouts
    from ui_ops.engine.context import Context
    from ui_ops.engine.stack import ResourceStack
    from ui_ops.scope.scope import Scope

    def build(
        *,
        base_url: Optional[str] = None,
        activate_new_pages: bool = True,
        identity: Optional[str] = None,
        poll: float = 0.01,
    ):
        log = CallLog()
        raw = FakeContext(log=log)
        raw.new_page()
        stack = ResourceStack()
        context = Context(
            raw,
            stack=stack,
            owner=f"scope#{next(_SCOPE_SEQ)}",
            timeouts=Timeouts(poll=poll, shutdown_grace=0),
        )
        scope = Scope(
            context,
            identity=identity,
            base_url=base_url,
            owner=context.owner,
            activate_new_pages=activate_new_pages,
        )
        return FakeScopeBundle(scope=scope, raw=raw, log=log, stack=stack, context=context)

    return build


def pytest_configure(config) -> None:
    """注册自定义标记。

    ``manual``：需要**真实外部环境**（例如一个已经以 ``--remote-debugging-port`` 启动的
    Chrome）才能跑的用例。它们默认跳过，理由写在每个用例里；
    设了对应环境变量（``UI_OPS_CDP_ENDPOINT`` / ``UI_OPS_WS_ENDPOINT``）时才会真的执行。
    这类用例**不做替身降级**：CDP / WS 的参数装配已经由替身单测覆盖，
    这里要回答的是「真实连接能不能建起来」，用替身跑等于什么都没验证。
    """
    config.addinivalue_line("markers", "manual: 需要真实外部环境，默认跳过（见测试内说明）")


def pytest_report_header(config) -> str:
    """在测试抬头标注真实浏览器可用性，便于阅读报告。"""
    return "ui_ops: 真实浏览器用例在无可用二进制时自动 skip（架构测试与替身单测始终真实运行）"
