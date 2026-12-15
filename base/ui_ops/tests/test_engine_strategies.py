"""Phase 2 回归测试 10~13：四种连接策略。

对应 ``doc/tasks/phase-2-engine.md`` 回归测试清单：

* 10 ``test_local_strategy_owns_browser``
* 11 ``test_cdp_strategy_does_not_own_browser``
* 12 ``test_persistent_strategy_returns_context_only``
* 13 ``test_ws_strategy_connects_endpoint``

**为什么用替身**：CDP / WebSocket 策略要连的是**已经在别处跑着的**调试端点，
而套件自己起的浏览器不提供这样一个「别人的」端点 ——
缺的从来不是浏览器（本机 bundled 浏览器齐备：1.62 要的 ``chromium-1234`` 已装），
而是一个可连接的外部端点。
因此这里用替身验证**参数装配**与**资源登记（所有权）**——那是策略里真正会写错的部分；
真实连接另有两个 ``@pytest.mark.manual`` 用例，默认跳过，
需要在有真实端点时设 ``UI_OPS_CDP_ENDPOINT`` / ``UI_OPS_WS_ENDPOINT`` 才运行。
**替身不能替代真实连接验证**，这一点在 ``PHASE2_FINDINGS.md`` 里写明。
"""

from __future__ import annotations

import os
from types import MappingProxyType

import pytest

from _doubles import FakePlaywright
from ui_ops.engine.engine import SUPPORTED_STRATEGIES
from ui_ops.engine.options import ContextOptions, EngineOptions, STRATEGY_NAMES, Timeouts
from ui_ops.engine.profile import Profile, Profiles
from ui_ops.engine.stack import ResourceStack
from ui_ops.engine.strategies import (
    CdpConnect,
    LaunchStrategy,
    LocalLaunch,
    PersistentLaunch,
    Strategies,
    WsConnect,
)
from ui_ops.errors import ConfigError
from ui_ops.scope.scope import Scope


def test_local_strategy_owns_browser():
    """本地启动：browser 由我们启动 → ``owns_browser=True`` 且**登记即拥有**。"""
    fake = FakePlaywright()
    stack = ResourceStack()
    options = EngineOptions(channel="chrome", slow_mo_ms=50)

    result = LocalLaunch().open(fake, options, stack, owner="engine#1")

    assert result.owns_browser is True
    assert result.browser is fake.chromium.last_browser
    assert result.context is None, "本地启动不产出 context：它由 Engine 按需创建"
    # 参数装配：通道、slow_mo（毫秒）与超时（秒 → 毫秒）都到位
    kwargs = fake.chromium.launch_kwargs[-1]
    assert kwargs["channel"] == "chrome"
    assert kwargs["slow_mo"] == 50
    assert kwargs["timeout"] == 30000, "超时以秒配置，装配时才换成毫秒"
    # 登记即拥有：browser 进了资源栈，shutdown 时会被关
    assert stack.owners == ("engine#1",)
    assert len(stack) == 1

    # 未知浏览器名是装配期错误
    with pytest.raises(ConfigError):
        LocalLaunch().open(fake, EngineOptions(browser="netscape"), stack, owner="engine#1")


def test_cdp_strategy_does_not_own_browser():
    """连上去的浏览器**不登记**（登记即拥有 → 不登记就不可能被关）。"""
    fake = FakePlaywright()
    stack = ResourceStack()
    options = EngineOptions(strategy="cdp", endpoint="http://127.0.0.1:9222", slow_mo_ms=5)

    result = CdpConnect().open(fake, options, stack, owner="engine#1")

    assert result.owns_browser is False
    assert result.browser is fake.chromium.last_browser
    assert fake.chromium.connect_endpoints == ["http://127.0.0.1:9222"]
    assert fake.chromium.connect_kwargs[-1] == {"slow_mo": 5, "timeout": 30000}
    assert len(stack) == 0, "别人的浏览器绝不进资源栈——这正是 shutdown() 不会误关它的原因"

    # endpoint 缺失是**装配期**错误，不是连接时的超时
    with pytest.raises(ConfigError) as info:
        CdpConnect().open(fake, EngineOptions(strategy="cdp"), stack, owner="engine#1")
    assert "endpoint" in str(info.value)

    # 连接失败翻译成框架异常，并保留原始原因
    broken = FakePlaywright()
    broken.chromium.launch_error = OSError("connect ECONNREFUSED")
    from ui_ops.errors import EngineError

    with pytest.raises(EngineError) as info:
        CdpConnect().open(broken, options, stack, owner="engine#1")
    assert isinstance(info.value.__cause__, OSError)


def test_persistent_strategy_returns_context_only():
    """持久化模式：拿不到独立 browser（``None``），所有权由 context 承担。"""
    fake = FakePlaywright()
    stack = ResourceStack()
    options = EngineOptions(
        strategy="persistent",
        user_data_dir="C:/tmp/ui-ops-profile",
        context=ContextOptions(viewport={"width": 1280, "height": 800}),
    )

    result = PersistentLaunch().open(fake, options, stack, owner="engine#1")

    assert result.browser is None, "持久化上下文不可达独立的 browser（引擎的既定行为）"
    assert result.context is fake.chromium.last_context
    assert result.owns_browser is False, "没有独立的 browser 可以关，因此 owns_browser=False"
    assert fake.chromium.persistent_dirs == ["C:/tmp/ui-ops-profile"]
    # 浏览器级与上下文级参数合并装配（同一个签名）
    kwargs = fake.chromium.persistent_kwargs[-1]
    assert kwargs["headless"] is True
    assert kwargs["viewport"] == {"width": 1280, "height": 800}
    assert kwargs["timeout"] == 30000
    # context 登记即拥有：关掉它就等于关掉浏览器进程
    assert len(stack) == 1

    # 缺 user_data_dir 是装配期错误
    with pytest.raises(ConfigError) as info:
        PersistentLaunch().open(fake, EngineOptions(strategy="persistent"), stack, owner="engine#1")
    assert "user_data_dir" in str(info.value)


def test_ws_strategy_connects_endpoint():
    """WebSocket 连接：端点走位置参数，浏览器同样不登记。"""
    fake = FakePlaywright()
    stack = ResourceStack()
    endpoint = "ws://127.0.0.1:9222/devtools/browser/6f0c1b2d"
    options = EngineOptions(strategy="ws", endpoint=endpoint, slow_mo_ms=10)

    result = WsConnect().open(fake, options, stack, owner="engine#1")

    assert result.owns_browser is False
    assert fake.chromium.connect_endpoints == [endpoint]
    assert fake.chromium.connect_kwargs[-1] == {"slow_mo": 10, "timeout": 30000}
    assert len(stack) == 0

    with pytest.raises(ConfigError):
        WsConnect().open(fake, EngineOptions(strategy="ws"), stack, owner="engine#1")


def test_strategy_registry_matches_names_and_protocol():
    """注册表、配置层的策略名常量与协议三者一致（防止只改一处的漂移）。"""
    assert Strategies.names() == STRATEGY_NAMES
    assert SUPPORTED_STRATEGIES == STRATEGY_NAMES

    for name in Strategies.names():
        strategy = Strategies.get(name)
        assert isinstance(strategy, LaunchStrategy), f"{name} 必须满足 LaunchStrategy 协议"
        assert strategy.name == name

    with pytest.raises(ConfigError) as info:
        Strategies.get("selenium")
    assert "selenium" in str(info.value)


def test_strategy_registry_view_is_read_only():
    """公开面是只读视图：赋值 / 删除当场 ``TypeError``（与四张兄弟表同一约定）。"""
    assert isinstance(Strategies.TABLE, MappingProxyType)

    with pytest.raises(TypeError):
        Strategies.TABLE["selenium"] = LocalLaunch  # type: ignore[index]
    with pytest.raises(TypeError):
        del Strategies.TABLE["launch"]  # type: ignore[attr-defined]


def test_registered_strategy_is_usable_end_to_end():
    """自定义策略登记后**全链路可用**：``names()`` / ``get()`` / ``EngineOptions`` / 档位声明。

    这条是本轮对齐的实质验收：只加 ``register`` 而校验仍读出厂常量
    :data:`~ui_ops.engine.options.STRATEGY_NAMES` 的话，``EngineOptions(strategy="tunnel")``
    会在构造期被拒——注册表就成了装饰品。校验读活注册表才让扩展点真的成立。
    """

    class TunnelConnect:
        """最小的自定义策略：只满足协议（三个成员），不真的连接。"""

        name = "tunnel"
        requires_endpoint = True

        def open(self, playwright, options, stack, *, owner):  # pragma: no cover - 本用例不启动
            raise AssertionError("本用例只验证登记与校验，不启动连接")

    try:
        Strategies.register("tunnel", TunnelConnect)

        assert "tunnel" in Strategies.names()
        assert isinstance(Strategies.get("tunnel"), LaunchStrategy)

        options = EngineOptions(strategy="tunnel")
        assert options.resolved_strategy == "tunnel"

        profile = Profile(
            name="intranet-tunnel",
            strategy="tunnel",
            backend="playwright",
            summary="自定义策略的档位声明——校验必须读活注册表才通得过",
            requires=frozenset(),
            defaults={},
            policy=Profiles.get("playwright").policy,
        )
        assert profile.strategy == "tunnel"
    finally:
        Strategies._TABLE.pop("tunnel", None)

    assert "tunnel" not in Strategies.names(), "快照必须还原，不把自定义策略泄漏进进程级注册表"


def test_register_rejects_bad_input_and_duplicates():
    """坏入参在**登记那一刻**报 ``ConfigError``，且失败的登记不改动注册表。"""
    before = Strategies.names()

    try:
        with pytest.raises(ConfigError, match="非空字符串"):
            Strategies.register("", LocalLaunch)
        with pytest.raises(ConfigError, match="需要一个策略类"):
            Strategies.register("tunnel", LocalLaunch())  # type: ignore[arg-type] - 传实例而不是类
        with pytest.raises(ConfigError, match="已被占用"):
            Strategies.register("launch", LocalLaunch)

        class NotAStrategy:
            """既没有 ``name`` 也没有 ``open``。"""

        with pytest.raises(ConfigError, match="不满足 LaunchStrategy 协议"):
            Strategies.register("tunnel", NotAStrategy)

        class NeedsArgs:
            """不能无参构造——而 ``Strategies.get`` 正是用 ``cls()`` 实例化。"""

            name = "tunnel"

            def __init__(self, required):  # pragma: no cover - 构造即失败
                self.required = required

            def open(self, *args, **kwargs):  # pragma: no cover - 到不了这里
                raise AssertionError

        with pytest.raises(ConfigError, match="无参构造"):
            Strategies.register("tunnel", NeedsArgs)
    finally:
        # 防御性还原：本用例**不该**登记成功；真登记成功时（断言写错了）
        # 也要保证不把 "tunnel" 泄漏给后面的用例——首版就是踩了这个坑。
        Strategies._TABLE.pop("tunnel", None)

    assert Strategies.names() == before, "失败的登记不得改动注册表"


# ══════════════════════════════════════════════════════════════════════════
# 真实连接（默认跳过；本机没有可连的调试端点）
# ══════════════════════════════════════════════════════════════════════════
@pytest.mark.manual
def test_cdp_strategy_real_connection():
    """真实 CDP 连接：需要一个已经以 ``--remote-debugging-port=9222`` 启动的 Chrome。

    运行方式（**建议在独立进程里跑**，避免与其它真实浏览器用例共用驱动）：

        $env:UI_OPS_CDP_ENDPOINT="http://127.0.0.1:9222"
        .venv\\Scripts\\python.exe -m pytest base/ui_ops/tests/test_engine_strategies.py -q -k manual
    """
    endpoint = os.environ.get("UI_OPS_CDP_ENDPOINT")
    if not endpoint:
        pytest.skip("需要真实调试端点：请先启动 Chrome --remote-debugging-port=9222 并设置 UI_OPS_CDP_ENDPOINT")

    from ui_ops import Engine, EngineOptions, Timeouts

    engine = Engine(
        EngineOptions(strategy="cdp", endpoint=endpoint, timeouts=Timeouts(shutdown_grace=0))
    )
    engine.start()
    try:
        assert engine.owns_browser is False, "连上去的浏览器不该被我们拥有"
        scope = Scope.open(engine, identity="cdp")
        assert scope.page is not None, "应当能在别人的浏览器上开自己的 context 与页面"
        assert not scope.page.is_closed()
    finally:
        engine.shutdown()
    # shutdown 之后浏览器应当**仍然存活**（我们不是它的所有者）——真实环境里由人工确认
    assert not engine.started


@pytest.mark.manual
def test_ws_strategy_real_connection():
    """真实 WebSocket 连接：需要 ``ws://.../devtools/browser/<id>`` 端点。"""
    endpoint = os.environ.get("UI_OPS_WS_ENDPOINT")
    if not endpoint:
        pytest.skip("需要真实 WebSocket 端点：设置 UI_OPS_WS_ENDPOINT 后重跑")

    from ui_ops import Engine, EngineOptions, Timeouts

    engine = Engine(
        EngineOptions(strategy="ws", endpoint=endpoint, timeouts=Timeouts(shutdown_grace=0))
    )
    engine.start()
    try:
        assert engine.owns_browser is False
        assert Scope.open(engine, identity="ws").page is not None
    finally:
        engine.shutdown()
