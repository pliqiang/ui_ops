"""Phase 2 回归测试 18：事件类型与事件源。

对应 ``doc/tasks/phase-2-engine.md`` 回归测试清单第 18 条
``test_events_use_framework_types_only``，外加事件**投递链路**的测试。

决策 6 的边界：事件**类型**归一化，事件的**策略**不归一化。
因此这里既断言「四个事件全是 frozen dataclass 且字段不含引擎类型」，
也断言「引擎把事件原样交付、不替上层做任何决定」。

真实浏览器部分验证三件事：新标签事件、下载事件（含产物路径）、请求失败事件，
以及对话框事件**必须先决断再返回**这一危险点（注册监听后引擎不再自动关闭对话框）。
"""

from __future__ import annotations

import dataclasses
import typing
from pathlib import Path
from types import MappingProxyType

import pytest
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from _doubles import FakeContext, FakeDialog, FakeDownload
from ui_ops import Scope
from ui_ops import EngineOptions, L, Timeouts, View
from ui_ops.engine.context import Context
from ui_ops.engine.events import (
    DialogOpened,
    DownloadStarted,
    EventBinding,
    EventBindings,
    PageOpened,
    RequestFailed,
)
from ui_ops.engine.handles import DialogHandle, DownloadHandle
from ui_ops.engine.page import PageHandle
from ui_ops.engine.stack import ResourceStack
from ui_ops.errors import ConfigError, EngineError, TimeoutExceeded


class LinkView(View):
    """真实浏览器用例用的最小 View：一个打开新标签的链接。"""

    route = "/slice.html"

    newtab = L.css("#newtab").desc("新标签链接")


def _resolved_types(annotation: typing.Any) -> list[type]:
    """展开注解里的真实类型（含 ``Optional[...]`` 这类泛型）。"""
    if isinstance(annotation, type):
        return [annotation]
    found: list[type] = []
    for argument in getattr(annotation, "__args__", ()):
        found.extend(_resolved_types(argument))
    return found


# ══════════════════════════════════════════════════════════════════════════
# 18：事件类型本身
# ══════════════════════════════════════════════════════════════════════════
def test_events_use_framework_types_only():
    """四个事件都是 frozen dataclass，字段**不含任何引擎类型**。"""
    expected = {
        PageOpened: ("page",),
        DownloadStarted: ("download", "page"),
        DialogOpened: ("dialog", "page"),
        RequestFailed: ("url", "method", "failure", "page", "resource_type"),
    }

    for event_type, field_names in expected.items():
        assert dataclasses.is_dataclass(event_type), f"{event_type.__name__} 必须是 dataclass"
        assert event_type.__dataclass_params__.frozen is True, f"{event_type.__name__} 必须 frozen"
        assert tuple(field.name for field in dataclasses.fields(event_type)) == field_names

        for name, hint in typing.get_type_hints(event_type).items():
            for resolved in _resolved_types(hint):
                module = getattr(resolved, "__module__", "").split(".")[0]
                assert module != "playwright", (
                    f"{event_type.__name__}.{name} 的类型 {resolved} 来自引擎库——"
                    f"事件必须只携带框架类型（决策 6）"
                )

    # 不可变：事件是「事实」，不允许事后改写
    event = PageOpened(page=object())  # type: ignore[arg-type]
    with pytest.raises(Exception):
        event.page = object()  # type: ignore[misc]

    # 绑定表覆盖全部四种事件，且事件源是引擎真实存在的事件名
    assert set(EventBindings.TABLE) == set(expected)
    assert EventBindings.get(PageOpened).source == "context"
    assert EventBindings.get(PageOpened).raw == "page"
    assert EventBindings.get(PageOpened).adopts_page is True
    for event_type in (DownloadStarted, DialogOpened, RequestFailed):
        binding = EventBindings.get(event_type)
        assert binding.source == "page"
        assert binding.raw in {"download", "dialog", "requestfailed"}

    # 非事件类型必须给出可读的失败，而不是 KeyError
    with pytest.raises(Exception) as info:
        EventBindings.get(str)  # type: ignore[arg-type]
    assert "str" in str(info.value)


def test_event_bindings_are_class_level_declarations():
    """绑定表是类属性（声明式数据），不是模块级可变全局。

    阶段 4.1 起 ``TABLE`` 公开面是 ``MappingProxyType`` 只读视图——
    「可注册（``EventBindings.register``）、不可改写」由类型保证。
    """
    assert isinstance(EventBindings.TABLE, MappingProxyType)
    assert EventBindings.names() == ("PageOpened", "DownloadStarted", "DialogOpened", "RequestFailed")


def test_register_custom_event_binding_and_table_view_is_read_only():
    """阶段 4.1：业务侧为自有事件源补绑定；重名/坏入参当场报错，``TABLE`` 只读。

    注册键是**事件类型本身**（不是名字字符串），因此 register 的签名比其余注册表
    多一个键参数。注册表是进程级类状态，用例退出前必须还原。
    """
    snapshot = dict(EventBindings._TABLE)
    try:

        @dataclasses.dataclass(frozen=True)
        class ConsoleEcho:
            """业务自定义事件：字段同样只带框架/纯类型（决策 6 的边界）。"""

            text: str

        def _build_console_echo(raw: typing.Any, handle: typing.Any) -> ConsoleEcho:
            return ConsoleEcho(text=str(getattr(raw, "text", "")))

        binding = EventBinding(source="page", raw="console", build=_build_console_echo)
        assert EventBindings.register(ConsoleEcho, binding) is binding
        assert EventBindings.get(ConsoleEcho) is binding
        assert "ConsoleEcho" in EventBindings.names()

        with pytest.raises(ConfigError) as info:
            EventBindings.register(ConsoleEcho, binding)
        assert "已登记" in str(info.value)

        with pytest.raises(ConfigError):
            EventBindings.register("console", binding)  # type: ignore[arg-type]
        with pytest.raises(ConfigError):
            EventBindings.register(ConsoleEcho, "not-a-binding")  # type: ignore[arg-type]

        assert isinstance(EventBindings.TABLE, MappingProxyType)
        with pytest.raises(TypeError):
            EventBindings.TABLE[ConsoleEcho] = binding  # type: ignore[index]
    finally:
        EventBindings._TABLE.clear()
        EventBindings._TABLE.update(snapshot)


# ══════════════════════════════════════════════════════════════════════════
# 事件投递链路（替身驱动）
# ══════════════════════════════════════════════════════════════════════════
def _context_with_page(log: object = None) -> tuple[Context, object]:
    """构造一个「一个 context + 一个页面」的替身场景。"""
    stack = ResourceStack()
    raw = FakeContext()
    context = Context(raw, stack=stack, owner="scope#1")
    handle = context.adopt(raw.new_page())
    return context, handle


def test_page_opened_event_is_delivered_with_framework_handle():
    """``PageOpened``：新标签被**先收养**再交付，处理器拿到的是框架句柄。"""
    context, _ = _context_with_page()
    seen: list[PageOpened] = []
    unsubscribe = context.on(PageOpened, seen.append)

    opened = context.raw.open_page(url="http://127.0.0.1/slice2.html")
    assert len(seen) == 1
    assert isinstance(seen[0], PageOpened)
    assert isinstance(seen[0].page, PageHandle)
    assert seen[0].page.raw is opened
    # 收养的副作用也可观测：事件交付前页面已经登记进栈（登记即拥有）
    assert context.owner in context._stack.owners  # noqa: SLF001 - 断言登记行为

    # 取消订阅是幂等的，取消后不再投递
    unsubscribe()
    unsubscribe()
    context.raw.open_page()
    assert len(seen) == 1

    # 多处理器：引擎对象上的监听只挂一次，内部广播
    first: list[object] = []
    second: list[object] = []
    context.on(PageOpened, first.append)
    context.on(PageOpened, second.append)
    context.raw.open_page()
    assert len(first) == 1 and len(second) == 1


def test_download_dialog_and_request_failed_events_are_delivered():
    """三个页面级事件：都交付框架句柄 / 纯字符串事实。"""
    context, page = _context_with_page()
    downloads: list[DownloadStarted] = []
    dialogs: list[DialogOpened] = []
    failures: list[RequestFailed] = []
    context.on(DownloadStarted, downloads.append)
    context.on(DialogOpened, dialogs.append)
    context.on(RequestFailed, failures.append)

    fake_download = FakeDownload(suggested_filename="报表.xlsx")
    fake_dialog = FakeDialog(type="prompt", message="请输入名称", default_value="默认值")
    page.raw.emit("download", fake_download)
    page.raw.emit("dialog", fake_dialog)
    page.raw.emit(
        "requestfailed",
        type("RawRequest", (), {"url": "http://127.0.0.1/api/x", "method": "POST", "failure": "net::ERR_FAILED", "resource_type": "xhr"})(),
    )

    assert isinstance(downloads[0].download, DownloadHandle)
    assert downloads[0].download.suggested_filename == "报表.xlsx"
    assert downloads[0].page is page

    assert isinstance(dialogs[0].dialog, DialogHandle)
    assert dialogs[0].dialog.type == "prompt"
    assert dialogs[0].dialog.message == "请输入名称"
    assert dialogs[0].dialog.default_value == "默认值"

    assert failures[0].url == "http://127.0.0.1/api/x"
    assert failures[0].method == "POST"
    assert failures[0].failure == "net::ERR_FAILED"
    assert failures[0].resource_type == "xhr"
    assert failures[0].page is page

    # 句柄转发动作（引擎动作 → 框架语言）
    downloads[0].download.save_as("C:/tmp/报表.xlsx")
    assert fake_download.saved_as == ["C:/tmp/报表.xlsx"]
    dialogs[0].dialog.accept("季度报表")
    assert fake_dialog.accepted == ["季度报表"]


def test_new_page_after_subscription_still_gets_page_level_listeners():
    """先订阅、后开新标签：新页面也必须挂上页面级监听（否则事件会漏）。"""
    context, _ = _context_with_page()
    dialogs: list[DialogOpened] = []
    context.on(DialogOpened, dialogs.append)

    later = context.new_page()
    later.raw.emit("dialog", FakeDialog())
    assert len(dialogs) == 1, "订阅之后才创建的页面同样要挂监听"


def test_expect_waits_for_event_and_returns_framework_type():
    """``Context.expect``：执行动作 + 等待事件，返回框架事件对象。"""
    context, page = _context_with_page()
    page.raw.queue_event("dialog", FakeDialog(message="确定吗"))

    event = context.expect(DialogOpened, action=lambda: None)
    assert isinstance(event, DialogOpened)
    assert event.dialog.message == "确定吗"
    assert event.page is page

    # 等不到事件必须超时（而不是返回 None）
    with pytest.raises(TimeoutExceeded):
        context.expect(DialogOpened, action=lambda: None, timeout=0.05)

    # PageOpened 走 context 级等待：动作为「浏览器开了一个新标签」
    def open_tab() -> None:
        context.raw.open_page(url="http://127.0.0.1/from-expect")

    opened = context.expect(PageOpened, action=open_tab, timeout=1)
    assert isinstance(opened, PageOpened)
    assert opened.page.url() == "http://127.0.0.1/from-expect"

    with pytest.raises(TimeoutExceeded):
        context.expect(PageOpened, action=lambda: None, timeout=0.05)


def test_expect_refuses_to_guess_the_target_page():
    """多页面时必须显式点名：引擎**不维护「当前页」**（决策「明确不做什么」第 6 条）。"""
    context, _ = _context_with_page()
    second = context.adopt(context.raw.open_page(url="http://127.0.0.1/second"))
    second.raw.queue_event("dialog", FakeDialog())

    with pytest.raises(EngineError) as info:
        context.expect(DialogOpened, action=lambda: None)
    assert "显式指定 page" in str(info.value)

    # 显式点名就能用
    event = context.expect(DialogOpened, action=lambda: None, page=second)
    assert event.page is second

    # 一个页面都没有时是另一种明确的失败
    empty = Context(FakeContext(), stack=ResourceStack(), owner="scope#empty")
    with pytest.raises(EngineError) as info:
        empty.expect(DialogOpened, action=lambda: None)
    assert "没有存活页面" in str(info.value)


def test_event_default_timeouts_come_from_timeouts_config():
    """事件等待的默认超时按语义取 ``Timeouts`` 里的对应项（单位秒）。"""
    stack = ResourceStack()
    context = Context(
        FakeContext(),
        stack=stack,
        owner="scope#1",
        timeouts=Timeouts(navigation=1.0, download=2.0, event=3.0),
    )
    assert context._event_timeout(PageOpened, None) == 1.0  # noqa: SLF001
    assert context._event_timeout(DownloadStarted, None) == 2.0  # noqa: SLF001
    assert context._event_timeout(RequestFailed, None) == 3.0  # noqa: SLF001
    assert context._event_timeout(PageOpened, 0.25) == 0.25  # noqa: SLF001 - 显式值优先


# ══════════════════════════════════════════════════════════════════════════
# 阶段2：(a) 监听器生命周期 —— 去重挂载 + 引用计数归零即摘除
# ══════════════════════════════════════════════════════════════════════════
def test_page_event_listeners_are_deduped_and_detached_on_last_unsubscribe():
    """★ 同一 ``(event_type, page)`` 只挂一个 dispatch；最后一个处理器退订即摘原生监听。

    旧行为的两个缺口：每次 ``on()`` 都往同一页**再**挂一个 dispatch（同一事件被
    投递多遍，处理器调用次数成倍放大）；退订只清框架侧处理器表，原生 dispatch
    仍被调用（白跑一趟，且「谁还在监听」变得不可回答）。
    """
    context, page = _context_with_page()
    raw_event = EventBindings.get(DialogOpened).raw
    listeners = page.raw._listeners  # noqa: SLF001 - 替身的原生监听表，计数用

    seen: list[DialogOpened] = []
    unsub1 = context.on(DialogOpened, seen.append)
    assert len(listeners[raw_event]) == 1
    unsub2 = context.on(DialogOpened, seen.append)
    assert len(listeners[raw_event]) == 1, "同一 (事件类型, 页面) 只挂一个 dispatch"

    page.raw.emit("dialog", FakeDialog())
    assert len(seen) == 2, "两个处理器各收到一次（不是 dispatch 重复投递的 4 次）"

    unsub1()
    assert len(listeners[raw_event]) == 1, "还有处理器在听：原生监听不摘"
    page.raw.emit("dialog", FakeDialog())
    assert len(seen) == 3

    unsub2()
    assert len(listeners[raw_event]) == 0, "最后一个处理器退订后，原生监听必须真正摘除"
    page.raw.emit("dialog", FakeDialog())
    assert len(seen) == 3, "退订后不再回调"

    # 订阅/退订循环 N 次：每次挂 1 个、退订摘干净，原生监听数恒定
    for _ in range(5):
        unsub = context.on(DialogOpened, seen.append)
        assert len(listeners[raw_event]) == 1
        page.raw.emit("dialog", FakeDialog())
        unsub()
        assert len(listeners[raw_event]) == 0
    assert len(seen) == 8, "循环期每次事件只投递一遍（3 + 5）"


def test_context_event_listener_detached_after_last_unsubscribe():
    """context 级事件同理：循环订阅/退订，原生监听数恒定、退订到零即摘除。"""
    context, _ = _context_with_page()
    opened: list[PageOpened] = []

    for _ in range(3):
        unsub = context.on(PageOpened, opened.append)
        assert len(context.raw._listeners["page"]) == 1  # noqa: SLF001
        context.raw.open_page()
        unsub()

    assert len(context.raw._listeners["page"]) == 0, "退订到零：原生监听摘除"
    before = len(opened)
    context.raw.open_page()
    assert len(opened) == before, "全部退订后不再投递"

    # 重新订阅会重新挂上，且仍然只有一个监听
    unsub = context.on(PageOpened, opened.append)
    assert len(context.raw._listeners["page"]) == 1  # noqa: SLF001
    unsub()


# ══════════════════════════════════════════════════════════════════════════
# 阶段2：(c) 等待路径错误保真 —— 页面关闭/崩溃报 EngineError，真超时仍 TimeoutExceeded
# ══════════════════════════════════════════════════════════════════════════
class _BoomExpect:
    """``expect_event`` 替身：``__exit__`` 时抛注入的引擎异常。"""

    def __init__(self, error: BaseException) -> None:
        self._error = error

    def __enter__(self) -> "_BoomExpect":
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> bool:
        if exc_type is not None:
            return False
        raise self._error


def test_page_gone_marker_matches_closed_and_crashed():
    """closed / crashed 标记命中即算「页面已没了」；普通超时不命中（维持 TimeoutExceeded）。"""
    from ui_ops.engine.context import _page_gone  # noqa: PLC0415 - 就近导入被测常量与函数

    assert _page_gone(PlaywrightError("Target page, context or browser has been closed"))
    assert _page_gone(PlaywrightError("Target closed"))
    assert _page_gone(PlaywrightError("Target page, context or browser has been crashed"))
    assert not _page_gone(PlaywrightTimeoutError("Timeout 30000ms exceeded."))


def test_response_waiter_reports_page_gone_as_engine_error():
    """★ ``track`` 路径：等待期间页面关闭/崩溃 → ``EngineError``（真实原因），不再伪装成超时。"""
    context, _ = _context_with_page()
    waiter = context.response_waiter(lambda response: False, timeout=5, desc="业务请求")
    waiter.__enter__()
    waiter._cm = _BoomExpect(  # noqa: SLF001 - 注入「页面已关闭」的引擎异常
        PlaywrightError("Target page, context or browser has been closed")
    )

    with pytest.raises(EngineError) as info:
        waiter.__exit__(None, None, None)

    assert "已关闭或崩溃" in str(info.value)
    assert isinstance(info.value.__cause__, PlaywrightError), "原始引擎异常保留在 __cause__"


def test_response_waiter_timeout_still_raises_timeout_exceeded():
    """对照：真超时（等不到事件）仍然抛 ``TimeoutExceeded``——两种失败不许混。"""
    context, _ = _context_with_page()
    waiter = context.response_waiter(lambda response: False, timeout=0.01, desc="业务请求")
    waiter.__enter__()

    with pytest.raises(TimeoutExceeded):
        waiter.__exit__(None, None, None)


def test_expect_reports_page_gone_as_engine_error(monkeypatch):
    """★ ``expect`` 路径（页面级与 context 级）：页面关闭/崩溃 → ``EngineError``。"""
    context, page = _context_with_page()

    # 页面级：expect_event 的退出抛「页面已关闭」
    monkeypatch.setattr(
        page.raw,
        "expect_event",
        lambda *args, **kwargs: _BoomExpect(
            PlaywrightError("Target page, context or browser has been closed")
        ),
    )
    with pytest.raises(EngineError) as info:
        context.expect(DialogOpened, action=lambda: None, page=page, timeout=1)
    assert "已关闭或崩溃" in str(info.value)
    assert isinstance(info.value.__cause__, PlaywrightError)

    # context 级（PageOpened 走 expect_page）：同样保真
    monkeypatch.setattr(
        context.raw,
        "expect_page",
        lambda *args, **kwargs: _BoomExpect(
            PlaywrightError("Target page, context or browser has been crashed")
        ),
    )
    with pytest.raises(EngineError) as context_level:
        context.expect(PageOpened, action=lambda: None, timeout=1)
    assert "已关闭或崩溃" in str(context_level.value)


def test_expect_timeout_still_raises_timeout_exceeded():
    """对照：``expect`` 真超时仍抛 ``TimeoutExceeded``。"""
    context, page = _context_with_page()
    with pytest.raises(TimeoutExceeded):
        context.expect(DialogOpened, action=lambda: None, page=page, timeout=0.05)


# ══════════════════════════════════════════════════════════════════════════
# 真实浏览器：事件链路端到端
#
# ⚠️ 下面每个等待循环里都夹了一次 ``wait_for_timeout``（一次引擎调用），
# 这不是凑数：同步 API **只在执行引擎调用时才派发事件处理器**，
# 纯 ``time.sleep`` 轮询期间事件不派发、``context.pages`` 也不更新（实测见 PHASE2_FINDINGS）。
# 因此这里不用 ``scope.settle`` 直接轮询列表，而是每次轮询前先进入一次引擎调用；
# 更推荐的写法是 :meth:`Context.expect`（在引擎调用里阻塞等待，天然正确）。
# ══════════════════════════════════════════════════════════════════════════
def _pump_until(predicate, page, *, attempts: int = 25, interval_ms: int = 100) -> bool:
    """轮询引擎事件：每次轮询前先做一次引擎调用（否则事件永远不会被派发）。"""
    for _ in range(attempts):
        if predicate():
            return True
        page.raw.wait_for_timeout(interval_ms)  # noqa: SLF001 - 这是「让引擎派发事件」的机械动作
    return predicate()


def test_real_page_opened_event_blocking(engine, site_url):
    """真实新标签（``target=_blank``）→ ``Context.expect(PageOpened)`` 阻塞等待。

    这是框架**推荐**的写法：等待发生在引擎调用内部，因此事件一定能被派发。
    """
    with Scope.open(engine, base_url=site_url) as scope:
        view = scope.goto(LinkView)
        event = scope.context.expect(PageOpened, action=lambda: view.newtab.click(), timeout=10)
        assert isinstance(event.page, PageHandle)
        assert not event.page.is_closed()
        # 事件在新标签「刚出现」时就交付，此时它可能还没完成导航——因此这里等 URL 落地
        assert _pump_until(lambda: "slice2.html" in event.page.url(), scope.page, attempts=50)


def test_real_page_opened_event_subscription(engine, site_url):
    """真实新标签 → 订阅式投递（``Context.on``）。

    订阅式是「后台事件」的用法，代价是：调用方等待时必须**进入引擎调用**才能收到事件
    （这就是下面这个循环每次都要 ``wait_for_timeout`` 的原因）。
    """
    with Scope.open(engine, base_url=site_url) as scope:
        context = scope.context
        seen: list[PageOpened] = []
        context.on(PageOpened, seen.append)

        page = scope.ensure_page()
        page.raw.evaluate("() => window.open('about:blank', '_blank')")

        assert _pump_until(lambda: len(seen) == 1, page), "订阅路径必须能收到 PageOpened"
        assert isinstance(seen[0].page, PageHandle)
        assert not seen[0].page.is_closed()


def test_real_request_failed_event(engine):
    """真实请求失败（连不上的端口）→ ``RequestFailed``（只有字符串事实，不携带原生对象）。"""
    with Scope.open(engine) as scope:
        seen: list[RequestFailed] = []
        scope.context.on(RequestFailed, seen.append)
        page = scope.ensure_page()

        with pytest.raises(EngineError):
            page.goto("http://127.0.0.1:9/definitely-down", timeout=5)

        assert _pump_until(
            lambda: any("127.0.0.1:9" in event.url for event in seen), page
        ), "请求失败事件必须被交付"
        assert seen[0].method == "GET"
        assert isinstance(seen[0].page, PageHandle)


def test_real_download_event_and_artifact(engine, site_url):
    """真实下载 → ``DownloadStarted``，并可用 ``DownloadHandle.path()`` 拿到真实产物。"""
    with Scope.open(engine, base_url=site_url) as scope:
        seen: list[DownloadStarted] = []
        scope.context.on(DownloadStarted, seen.append)
        scope.goto(LinkView)
        page = scope.page

        page.raw.evaluate(  # noqa: SLF001 - 用原生点击触发浏览器下载（框架层点击在 Phase 3）
            "() => { const a = document.createElement('a');"
            "a.href = location.href; a.download = 'slice-copy.html';"
            "document.body.appendChild(a); a.click(); }"
        )
        assert _pump_until(lambda: len(seen) == 1, page, attempts=50), "下载事件必须被交付"

        download = seen[0].download
        assert isinstance(download, DownloadHandle)
        assert download.suggested_filename == "slice-copy.html"
        assert download.failure() is None
        assert Path(download.path()).exists(), "下载完成后应当能取到真实文件"


def test_real_dialog_event_must_be_handled(engine, site_url):
    """真实对话框 → ``DialogOpened``；处理器 accept 之后页面才继续。

    这条用例同时是那条文档警告的可执行版本：**订阅了就必须决断**，
    否则页面会一直停在模态对话框上（引擎的自动关闭只对「无人监听」生效）。
    """
    with Scope.open(engine, base_url=site_url) as scope:
        seen: list[DialogOpened] = []

        def decide(event: DialogOpened) -> None:
            seen.append(event)
            event.dialog.accept()

        scope.context.on(DialogOpened, decide)
        scope.goto(LinkView)
        page = scope.page

        page.raw.evaluate("() => { setTimeout(() => confirm('确定吗'), 0); }")  # noqa: SLF001
        assert _pump_until(lambda: len(seen) == 1, page), "对话框事件必须被交付"

        assert isinstance(seen[0].dialog, DialogHandle)
        assert seen[0].dialog.type == "confirm"
        assert seen[0].dialog.message == "确定吗"
        # 对话框已被处理：页面可以继续交互
        assert page.raw.evaluate("() => 1 + 1") == 2  # noqa: SLF001


def test_real_engine_options_round_trip(engine):
    """真实引擎上的配置往返：``EngineOptions`` 是不可变的，策略名（解析值）与所有权都可观测。"""
    assert engine.options.strategy is None, "未显式指定的策略保持哨兵 None"
    assert engine.options.resolved_strategy == "launch"
    assert engine.owns_browser is True
    assert engine.timeouts().navigation == EngineOptions().timeouts.navigation
