"""Phase 2 回归测试 14~17：所有权红线、资源登记、启动重试、公开 API 只收发框架类型。

对应 ``doc/tasks/phase-2-engine.md`` 回归测试清单：

* 14 ``test_engine_shutdown_skips_non_owned_browser``（**本阶段最重要的红线**）
* 15 ``test_duplicate_create_context_is_tracked``
* 16 ``test_engine_retries_launch_with_backoff``
* 17 ``test_engine_public_api_is_mockable``

绝大部分用替身驱动：这一层要验证的是「谁负责释放什么」，
真实浏览器上反而看不出来（真实浏览器被关掉时不会报警）。
唯一一个真实浏览器用例验证的是正面的那一半（本地启动 → 我们拥有 → 我们关）。
"""

from __future__ import annotations

import logging
import typing

import pytest
from playwright.sync_api import Error as PlaywrightError

from _doubles import CallLog, FakePlaywright, install_fake_playwright
from ui_ops.engine import engine as engine_module
from ui_ops.engine.context import Context
from ui_ops.engine.engine import Engine
from ui_ops.engine.events import PageOpened
from ui_ops.engine.options import EngineOptions, Timeouts
from ui_ops.engine.page import PageHandle
from ui_ops.errors import ConfigError, EngineError
from ui_ops.scope.scope import Scope

#: 引擎库的类型名前缀（判定「注解里泄漏了引擎类型」用）
_ENGINE_MODULE_PREFIX = "playwright"


def _annotation_types(func: typing.Any) -> list[type]:
    """把函数的注解解析成真实类型对象（``from __future__ import annotations`` 下注解是字符串）。"""
    try:
        hints = typing.get_type_hints(func)
    except Exception:  # noqa: BLE001 - 解析不了的注解由别的测试守护
        return []
    found: list[type] = []
    for value in hints.values():
        found.extend(_flatten_type(value))
    return found


def _flatten_type(value: typing.Any) -> list[type]:
    """展开 ``list[Any]`` / ``Union[str, bytes]`` 这类泛型，取出其中的真实类型。"""
    if isinstance(value, type):
        return [value]
    found: list[type] = []
    for argument in getattr(value, "__args__", ()):
        found.extend(_flatten_type(argument))
    return found


def test_engine_shutdown_skips_non_owned_browser(make_engine, caplog):
    """``owns_browser=False`` 时 ``shutdown()`` **绝不**关浏览器。

    这是本阶段唯一的红线：用 CDP 连到用户自己开的浏览器时，
    旧包的 ``stop()`` 会把用户的浏览器一起关掉。这里的判据不是「代码里有没有 if」，
    而是「浏览器根本不在资源栈里」——不登记就不可能被关。

    两条路径都验证：

    * A 上层漏关（引擎兜底释放我们自己的 context）；
    * B 上层正常关闭作用域。

    两种情况下别人的浏览器都必须活着，我们自己的 context / 页面必须关掉，
    我们自己启动的驱动进程必须停掉。
    """
    # ── A：上层漏关 scope，引擎兜底 ──────────────────────────────────────
    bundle = make_engine(strategy="cdp", endpoint="http://127.0.0.1:9222")
    engine, fake, log = bundle.engine, bundle.fake, bundle.log
    engine.start()
    assert engine.owns_browser is False
    browser = fake.chromium.last_browser
    assert browser is not None and browser.is_closed is False

    scope = Scope.open(engine, identity="guest")
    context = scope.context
    assert scope.alive_pages, "我们确实在别人的浏览器上开了自己的 context 与页面"

    with caplog.at_level(logging.WARNING, logger="ui_ops.engine"):
        engine.shutdown()

    assert log.count("close", "browser") == 0, "红线：别人的浏览器绝不能被我们关掉"
    assert browser.is_closed is False
    assert context.is_closed is True, "我们自己的 context 必须关掉（哪怕上层漏关）"
    assert scope.alive_pages == [], "我们自己的页面也必须关掉"
    assert fake.stopped is True, "但我们自己启动的驱动进程要停"
    assert len(engine.stack) == 0
    assert any("未释放的作用域资源" in record.message for record in caplog.records), (
        "上层漏关必须告警，不能静默兜底"
    )

    # ── B：上层正常关闭作用域 ────────────────────────────────────────────
    caplog.clear()
    second = make_engine(strategy="cdp", endpoint="http://127.0.0.1:9222")
    engine2, fake2, log2 = second.engine, second.fake, second.log
    engine2.start()
    browser2 = fake2.chromium.last_browser
    with caplog.at_level(logging.WARNING, logger="ui_ops.engine"):
        with Scope.open(engine2, identity="admin") as scope2:
            assert scope2.alive_pages
        engine2.shutdown()

    assert log2.count("close", "browser") == 0
    assert browser2.is_closed is False
    assert fake2.stopped is True
    assert len(engine2.stack) == 0
    assert not [r for r in caplog.records if "未释放的作用域资源" in r.message], (
        "正常关闭时不该出现泄漏告警"
    )


def test_local_engine_owns_real_browser(engine):
    """真实浏览器上的另一半：本地启动 → 我们拥有 → 由我们关闭。

    「不关别人的浏览器」无法在真实环境里稳定构造（那会真的关掉用户浏览器），
    因此那条红线由上面的替身用例覆盖，这里只验证正面路径。
    """
    assert engine.started is True
    assert engine.owns_browser is True, "本地启动的浏览器归我们所有"
    with Scope.open(engine, identity="owner-check") as scope:
        assert scope.alive_pages
    assert engine.owner in engine.stack.owners, "驱动与浏览器仍登记在引擎层"
    assert engine.options.resolved_strategy == "launch"


def test_duplicate_create_context_is_tracked(make_engine):
    """重复创建 context 全部被登记、全部可释放（旧包此处会泄漏无主 context）。"""
    bundle = make_engine()
    engine = bundle.engine
    engine.start()

    contexts = [engine.new_context() for _ in range(3)]
    owners = [context.owner for context in contexts]
    assert owners == ["scope#1", "scope#2", "scope#3"], "每个 context 都必须有自己的唯一 owner"
    assert engine.contexts == tuple(contexts)

    # 每个 context 各开一页：页面登记在各自 owner 名下，互不干扰
    for context in contexts:
        context.new_page()
    assert set(engine.stack.owners) == {engine.owner, *owners}

    # 三个 context 全部释放后，栈里只剩引擎层自己的资源（驱动适配器 + 浏览器）
    for context in contexts:
        context.close()
    assert engine.stack.owners == (engine.owner,)
    assert [kind for _, kind in engine.stack.entries] == ["Driver", "FakeBrowser"]

    engine.shutdown()
    assert len(engine.stack) == 0


def test_duplicate_create_context_on_persistent_mode_is_refused(make_engine):
    """持久化模式只能有一个 context：第二次创建必须报错，而不是让两个作用域悄悄共享它。"""
    bundle = make_engine(strategy="persistent", user_data_dir="C:/tmp/ui-ops-profile")
    engine = bundle.engine
    engine.start()
    first = engine.new_context()
    assert isinstance(first, Context)
    with pytest.raises(EngineError) as info:
        engine.new_context()
    assert "persistent" in str(info.value)
    engine.shutdown()

    # 覆盖参数同样只能报错：context 在启动时就创建好了，改配置等于假装生效
    second = make_engine(strategy="persistent", user_data_dir="C:/tmp/ui-ops-profile")
    second.engine.start()
    with pytest.raises(ConfigError):
        second.engine.new_context(locale="zh-CN")
    second.engine.shutdown()


def test_engine_retries_launch_with_backoff(monkeypatch):
    """启动重试：3 次尝试 + 递增退避（沿用旧包语义）；**驱动本身不重试**。"""
    fake = FakePlaywright()
    fake.chromium.launch_error = PlaywrightError("Executable doesn't exist")
    install_fake_playwright(monkeypatch, fake)

    sleeps: list[float] = []
    monkeypatch.setattr(engine_module.time, "sleep", sleeps.append)

    engine = Engine(
        EngineOptions(startup_attempts=3, startup_backoff=0.5, timeouts=Timeouts(shutdown_grace=0))
    )
    with pytest.raises(EngineError) as info:
        engine.start()

    assert len(fake.chromium.launch_kwargs) == 3, "默认尝试 3 次"
    assert sleeps == [0.5, 1.0], "退避是 attempt * startup_backoff（旧包写死 (attempt+1)*0.5）"
    assert isinstance(info.value.__cause__, PlaywrightError), "原始异常必须保留"
    assert "已尝试 3 次" in str(info.value)

    # 驱动只启动一次：同进程里重复「试错式启动」会踩 asyncio 事件循环陷阱（Phase 1 findings 第 10 条）
    assert fake.log.count("start", "playwright") == 1
    assert len(engine.stack) == 0, "启动失败后不留半成品"
    assert engine.started is False


def test_engine_start_recovers_on_second_attempt(monkeypatch):
    """第二次尝试成功时重试链正常收尾（重试不是装饰）。"""
    fake = FakePlaywright()
    fake.chromium.launch_error = PlaywrightError("浏览器进程还没退干净")
    install_fake_playwright(monkeypatch, fake)

    sleeps: list[float] = []

    def on_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        fake.chromium.launch_error = None  # 第二次尝试成功

    monkeypatch.setattr(engine_module.time, "sleep", on_sleep)

    engine = Engine(
        EngineOptions(startup_attempts=3, startup_backoff=0.5, timeouts=Timeouts(shutdown_grace=0))
    )
    engine.start()

    assert engine.started is True
    assert len(fake.chromium.launch_kwargs) == 2
    assert sleeps == [0.5]
    assert len(engine.stack) == 2, "驱动 + 浏览器"
    engine.shutdown()


def test_shutdown_grace_is_configurable_and_skipped_for_connected_browser(monkeypatch):
    """关闭宽限期是配置项：只有**我们启动过浏览器进程**时才等（连别人的浏览器时白等没意义）。"""
    sleeps: list[float] = []
    monkeypatch.setattr(engine_module.time, "sleep", sleeps.append)

    launched = FakePlaywright()
    install_fake_playwright(monkeypatch, launched)
    owner_engine = Engine(EngineOptions(timeouts=Timeouts(shutdown_grace=1.5)))
    owner_engine.start()
    owner_engine.shutdown()
    assert sleeps == [1.5], "本地启动过进程：按配置等宽限期"

    sleeps.clear()
    connected = FakePlaywright()
    install_fake_playwright(monkeypatch, connected)
    guest = Engine(
        EngineOptions(
            strategy="cdp", endpoint="http://127.0.0.1:9222", timeouts=Timeouts(shutdown_grace=1.5)
        )
    )
    guest.start()
    guest.shutdown()
    assert sleeps == [], "连别人的浏览器：不等待"


def test_engine_public_api_is_mockable(make_engine):
    """公开 API 只接收与返回框架类型——这正是「引擎层可无浏览器单测」的前提。

    两半一起断言：

    * **静态**：``Engine`` / ``Context`` / ``PageHandle`` 的公开成员注解解析出来的类型
      没有一个来自引擎库（用 ``typing.get_type_hints`` 解析，避免字符串误判）；
    * **行为**：替身驱动下走一遍公开流程，拿到的东西全是框架类型。
    """
    inspected = 0
    offenders: list[str] = []
    for cls in (Engine, Context, PageHandle):
        for name, member in sorted(vars(cls).items()):
            if name.startswith("_"):
                continue
            function = member.fget if isinstance(member, property) else member
            if not callable(function):
                continue
            for resolved in _annotation_types(function):
                inspected += 1
                if getattr(resolved, "__module__", "").split(".")[0] == _ENGINE_MODULE_PREFIX:
                    offenders.append(f"{cls.__name__}.{name} -> {resolved}")
    assert inspected >= 5, "扫描本身失效了（没有解析到任何注解）"
    assert not offenders, f"公开 API 的注解里泄漏了引擎类型：{offenders}"

    bundle = make_engine()
    engine, fake = bundle.engine, bundle.fake
    engine.start()
    context = engine.new_context()
    assert isinstance(context, Context)

    page = context.new_page()
    assert isinstance(page, PageHandle)
    assert type(page).__module__ == "ui_ops.engine.page"

    # 事件按 context 隔离：另一个 context 上的新页面不会投递到本 context
    other_context = fake.chromium.last_browser.new_context()
    received: list[object] = []
    context.on(PageOpened, received.append)
    other_context.new_page()
    assert received == []

    # 本 context 的新页面（含浏览器自己开的标签）会带上框架句柄交付
    delivered: list[object] = []
    context.on(PageOpened, delivered.append)
    opened = context.raw.open_page(url="http://127.0.0.1/opened")
    assert len(delivered) == 1
    event = delivered[0]
    assert isinstance(event, PageOpened)
    assert isinstance(event.page, PageHandle)
    assert event.page.raw is opened
    assert type(event.page).__module__ == "ui_ops.engine.page"

    engine.shutdown()
    assert len(engine.stack) == 0


def test_context_event_handler_exception_does_not_break_engine(make_engine, caplog):
    """事件处理器抛异常：记 warning 并继续投递给其余处理器，绝不打断引擎的事件派发。"""
    bundle = make_engine()
    engine = bundle.engine
    engine.start()
    context = engine.new_context()

    seen: list[str] = []

    def bad(event: object) -> None:
        raise RuntimeError("处理器自己的 bug")

    context.on(PageOpened, bad)
    context.on(PageOpened, lambda event: seen.append("ok"))

    with caplog.at_level(logging.WARNING, logger="ui_ops.engine.context"):
        context.raw.open_page(url="http://127.0.0.1/x")

    assert seen == ["ok"], "一个处理器失败不该影响另一个"
    assert any("处理器" in record.message for record in caplog.records)
    engine.shutdown()


def test_context_and_page_are_released_from_stack_on_close(make_engine):
    """Context/Page 关闭后会从资源栈里摘掉自己（会话内不留已关闭资源）。"""
    bundle = make_engine()
    engine = bundle.engine
    engine.start()
    context = engine.new_context()
    page = context.new_page()

    assert len(engine.stack) == 4, "驱动 + 浏览器 + context 句柄 + 页面"
    page.close()
    assert len(engine.stack) == 3, "关掉的页面不该继续留在栈里"

    context.close()
    assert len(engine.stack) == 2, "关掉的 context 同样摘掉"
    assert [kind for _, kind in engine.stack.entries] == ["Driver", "FakeBrowser"]

    engine.shutdown()


def test_call_log_double_is_used_consistently():
    """替身自检：``CallLog.count(method, target)`` 的语义（红线断言依赖它）。"""
    log = CallLog()
    log.record("browser", "close")
    log.record("context", "close")
    assert log.count("close", "browser") == 1
    assert log.count("close") == 2
    assert log.count("close", "page") == 0
