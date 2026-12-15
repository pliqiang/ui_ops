"""档位与引擎的**结合处**：所有权一致性校验（§2.3.2）与 context 语义（§5.3/§5.5）。

设计依据：``doc/architecture/07-launch-profiles.md`` §2.3.2、§5.3、§5.4、§5.5。

前两个模块（``profile.py`` / ``policy.py``）各自是纯数据，能在构造期发现的问题
都在构造期发现了。本文件守的是**两者交接的那一处**：档位**声明**的运行语义
必须与策略**实际**返回的事实一致 —— 否则「登记即拥有」会做出错误判断，
两个方向的后果都很重：

* 声明 ``OURS`` 但实际 ``owns_browser=False`` → 漏登记 → **进程泄漏**；
* 声明 ``EXTERNAL`` 但实际 ``owns_browser=True`` → 多登记 → **关掉使用者的浏览器**。

这里用 ``_doubles.install_fake_playwright``（既有替身），因为要验证的是
「校验发生在拿到 ``OpenResult`` 之后」，而不是真实浏览器能不能起。
"""

from __future__ import annotations

import pytest

from _doubles import CallLog, FakeContext, FakePlaywright, install_fake_playwright

from ui_ops.engine.engine import Engine
from ui_ops.engine.options import EngineOptions
from ui_ops.engine.policy import (
    IsolationPolicy,
    LifecyclePolicy,
    Mutability,
    Ownership,
    ProfilePolicy,
)
from ui_ops.engine.profile import Profiles
from ui_ops.errors import ConfigError, EngineError


def _policy(ownership: Ownership, *, context_scope: str = "per_worker") -> ProfilePolicy:
    return ProfilePolicy(
        ownership=ownership,
        mutability=Mutability.FULL,
        isolation=IsolationPolicy("per_worker", context_scope, "none"),  # type: ignore[arg-type]
        lifecycle=LifecyclePolicy(close_browser=True, cleanup_context=True, single_worker=False),
    )


# ── §2.3.2 声明与事实必须一致 ────────────────────────────────────────────────


def test_ownership_mismatch_is_reported_as_framework_defect(monkeypatch):
    """声明 ``OURS`` 但 ``launch`` 策略的事实是对的 —— 先确认**正常路径不报错**。

    没有这一半，下面的「不一致要报错」可能只是因为「永远报错」而通过。
    """
    install_fake_playwright(monkeypatch)
    options = EngineOptions(strategy="launch", profile="playwright", policy=_policy(Ownership.OURS))
    engine = Engine(options)
    with engine:
        assert engine.started is True


def test_declared_external_but_strategy_owns_browser_fails(monkeypatch):
    """声明 ``EXTERNAL`` 但 ``launch`` 策略返回 ``owns_browser=True`` → 必须报错。

    这一条对应「多登记 → 关掉使用者的浏览器」：若放过它，
    ``ResourceStack`` 会把一个本该属于使用者的浏览器登记成我们的，然后关掉它。
    """
    install_fake_playwright(monkeypatch)
    # launch 策略必然 owns_browser=True，因此声明 EXTERNAL 就是不一致
    options = EngineOptions(
        strategy="launch", profile="docker", policy=_policy(Ownership.EXTERNAL)
    )
    engine = Engine(options)

    with pytest.raises(EngineError) as info:
        engine.start()
    message = str(info.value)
    assert "owns_browser" in message
    # 归为框架缺陷而不是配置错误 —— 使用者没写错任何东西
    assert "框架实现缺陷" in message
    assert "docker" in message

    # 失败后不留半成品状态：可以再次启动（不会因为上次失败而卡住）
    assert engine.started is False
    monkeypatch.undo()


def test_declared_ours_but_strategy_does_not_own_browser_fails(monkeypatch):
    """声明 ``OURS`` 但 ``cdp`` 策略返回 ``owns_browser=False`` → 必须报错。

    这一条对应「漏登记 → 进程泄漏」。
    """
    install_fake_playwright(monkeypatch)
    options = EngineOptions(
        strategy="cdp",
        endpoint="http://127.0.0.1:9222",
        profile="attached",
        policy=_policy(Ownership.OURS),
    )
    engine = Engine(options)

    with pytest.raises(EngineError) as info:
        engine.start()
    message = str(info.value)
    assert "owns_browser" in message
    assert "attached" in message


def test_no_profile_means_no_ownership_check(monkeypatch):
    """没用档位时（``policy is None``）不做校验 —— 既有行为一个字节都不变。"""
    install_fake_playwright(monkeypatch)
    engine = Engine(EngineOptions(strategy="launch"))
    with engine:
        assert engine.started is True


# ── §5.3 context='existing'：**借用**已存在的 context（``attached`` 档位） ───


def _attached(monkeypatch):
    """起一个 ``attached`` 档位的引擎，并交出它连上的那个浏览器替身。

    ``attached`` 的语义是「接进使用者**已经开着**的浏览器」，所以浏览器里的 context
    必须由测试**预置**——这正是它与 ``launch`` 的区别：没有「我们新建」这一步。

    必须经 :meth:`Profiles.expand` 展开：``Engine`` 接收的是**已展开**的
    ``EngineOptions``（``policy`` 由 expand 填充，使用者不直接写它）——
    这与 pytest 插件里的调用点是同一个（``pytest_plugin.py`` 的
    ``PluginOptions.engine_options()``）。
    """
    fake = install_fake_playwright(monkeypatch)
    engine = Engine(
        Profiles.expand(
            EngineOptions(strategy="cdp", profile="attached", endpoint="http://127.0.0.1:9222")
        )
    )
    engine.start()
    return engine, fake.chromium.last_browser


def _user_context(browser, *, pages: int = 1) -> FakeContext:
    """在「使用者的浏览器」里预置一个 context（含若干标签页）并返回它。"""
    context = FakeContext(log=CallLog(), name="user")
    for _ in range(pages):
        context.new_page()
    browser.contexts.append(context)
    return context


def test_attached_borrows_the_existing_context(monkeypatch):
    """``attached`` 拿到的是**已存在**的那个 context，而不是新建的。"""
    engine, browser = _attached(monkeypatch)
    try:
        user = _user_context(browser)
        handle = engine.new_context()
        assert handle.raw is user, "必须是使用者开着的那个 context"
        assert handle.borrowed is True
        assert len(browser.contexts) == 1, "不得新建 context——新建了它就不是 attached 了"
    finally:
        engine.shutdown()


def test_borrowed_context_is_never_closed(monkeypatch):
    """★ 借来的 context 在句柄关闭时**不被关闭**——``Mutability.READ_ONLY`` 的核心。

    这条是 ``attached`` 存在的全部理由：使用者的浏览器不该因为用例跑完就消失。
    """
    engine, browser = _attached(monkeypatch)
    try:
        user = _user_context(browser)
        handle = engine.new_context()
        handle.close()
        assert handle.is_closed is True, "我们自己的句柄应当已收尾"
        assert user.is_closed is False, "借来的 context 被关掉了（READ_ONLY 被违反）"
    finally:
        engine.shutdown()
    assert user.is_closed is False, "Engine.shutdown() 的兜底路径把它关掉了"


def test_borrowed_context_pages_are_never_closed(monkeypatch):
    """★ 借来的 context 里的**标签页**也不被关闭。

    页面比 context 更容易漏：``Context.adopt()`` 会把原生页面收养进来，而
    「收养即登记、登记即拥有」——照登记的话 ``close_own`` 会关掉使用者的标签页。
    """
    engine, browser = _attached(monkeypatch)
    try:
        user = _user_context(browser, pages=2)
        handle = engine.new_context()
        adopted = handle.pages
        assert len(adopted) == 2, "应当收养到使用者的两个标签页"
        # ``PageHandle.is_closed()`` 是**方法**（而 ``Context.is_closed`` 是 property）——
        # 这处不对称是引擎 API 原样透传的结果，替身里刻意保留（见 ``_doubles`` 的说明）。
        assert all(not page.is_closed() for page in adopted)
        handle.close()
        assert all(not page.is_closed() for page in adopted), "使用者至少有一个标签页被关了"
        assert user.is_closed is False
    finally:
        engine.shutdown()
    assert user.is_closed is False


def test_borrowed_context_pages_are_never_registered(monkeypatch):
    """★ 借来的 context 里收养的页面**不进资源栈**——「登记即拥有」的反面。

    **为什么这一条必须断言结构而不是结果**：破坏性验证发现，只断言「页面没被关」
    是**假绿**——``Context.close()`` 的借用分支同样跳过了 ``close_own``，所以
    「照常登记但没关」也能让那条通过。真正的不变式是
    **借来的 context 里一个资源都不登记**：不登记，就不可能在类型层面被误关，
    也不依赖任何「关之前先判断一下」的运行时条件（与 ``owns_browser=False`` 的
    browser 同一条纪律）。
    """
    engine, browser = _attached(monkeypatch)
    try:
        _user_context(browser, pages=2)
        handle = engine.new_context()
        before = engine._stack.entries
        adopted = handle.pages
        assert len(adopted) == 2, "应当收养到使用者的两个标签页"
        added = set(engine._stack.entries) - set(before)
        assert not added, (
            f"借来的 context 里的页面被登记进资源栈了：{sorted(added)}"
            "——登记即拥有，它们会在某条释放路径上被关掉"
        )
    finally:
        engine.shutdown()


def test_attached_without_existing_context_fails_loudly(monkeypatch):
    """0 个 context：报错，并指向最可能的原因（端点没接到真正开着的浏览器）。"""
    engine, browser = _attached(monkeypatch)
    try:
        assert browser.contexts == []
        with pytest.raises(EngineError) as info:
            engine.new_context()
        message = str(info.value)
        assert "一个 context 都没有" in message
        assert "--remote-debugging-port" in message
    finally:
        engine.shutdown()


def test_attached_with_multiple_contexts_fails_loudly(monkeypatch):
    """多个 context：**不替使用者猜**，报错并列出各自有几个页面。"""
    engine, browser = _attached(monkeypatch)
    try:
        _user_context(browser, pages=1)
        _user_context(browser, pages=3)
        with pytest.raises(EngineError) as info:
            engine.new_context()
        message = str(info.value)
        assert "有 2 个" in message
        assert "[0]" in message and "[1]" in message, "必须列出实际看到的每一个"
        assert "1 个页面" in message and "3 个页面" in message
    finally:
        engine.shutdown()


# ── §5.5 ``forbidden``：**仍然**明确报错，莫被上一条顺手放开 ──────────────────


def test_forbidden_context_scope_still_fails_loudly(monkeypatch):
    """``forbidden``（「一个都不许建」）照旧报错，**不退化成新建一个**。

    ``existing`` 在本次改动后从「报错」变成「可用」；这一条守着
    「不是所有非默认语义都被顺手放开了」——建了就是污染别人的共享资源。
    """
    install_fake_playwright(monkeypatch)
    options = EngineOptions(
        strategy="launch",
        profile="attached",
        policy=_policy(Ownership.OURS, context_scope="forbidden"),
    )
    engine = Engine(options)
    with engine:
        with pytest.raises(EngineError) as info:
            engine.new_context()
        assert "不允许创建 BrowserContext" in str(info.value)


def test_per_worker_context_scope_still_creates_context(monkeypatch):
    """对照：``per_worker``（三个 self-hosted 档位的语义）照常新建，不受上面影响。"""
    install_fake_playwright(monkeypatch)
    options = EngineOptions(
        strategy="launch", profile="stealth", policy=_policy(Ownership.OURS)
    )
    engine = Engine(options)
    with engine:
        handle = engine.new_context()
        assert handle is not None


# ── §5.4 单 worker 约束 ──────────────────────────────────────────────────────


def test_attached_policy_declares_single_worker():
    """``attached`` 的单 worker 是**语义**决定的（使用者的浏览器只有一个）。"""
    from ui_ops.engine.profile import Profiles

    assert Profiles.get("attached").policy.lifecycle.single_worker is True
    for name in ("playwright", "system", "stealth", "docker"):
        assert Profiles.get(name).policy.lifecycle.single_worker is False


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, 1),
        ("no", 1),
        ("0", 1),
        ("", 1),
        (4, 4),
        ("4", 4),
        (1, 1),
        ("1", 1),
        (0, 1),          # 0 = 不并行 → 归一成 1
        ("garbage", 1),  # 取值怪时不假装并行，也不崩
    ],
)
def test_worker_count_normalises_xdist_values(raw, expected):
    """``-n`` 的三种写法（``auto`` / 数字 / ``no``）、xdist 缺席、以及垃圾值。

    单独测这个函数是因为它守着「``attached`` 在 ``-n 4`` 下必须报错」这条语义，
    而判据藏在 ``config.option.numprocesses`` 的取值细节里 —— 很容易写错成
    「只要不是 None 就算并行」。
    """

    class _Config:
        class option:  # noqa: N801 - 模拟 argparse 的命名空间
            numprocesses = raw

    from ui_ops.pytest_plugin import worker_count

    assert worker_count(_Config) == expected


def test_worker_count_handles_auto_without_crashing():
    """``-n auto`` 依赖 CPU 数，只断言下界（本机 CPU 数可能变化）。"""
    from ui_ops.pytest_plugin import worker_count

    class _Config:
        class option:  # noqa: N801
            numprocesses = "auto"

    assert worker_count(_Config) >= 1


def test_worker_count_without_xdist_option():
    """没装 xdist 时 ``config.option`` 上根本没有这个属性 —— 必须优雅退化。"""

    class _Config:
        class option:  # noqa: N801
            pass

    from ui_ops.pytest_plugin import worker_count

    assert worker_count(_Config) == 1
    assert worker_count(object()) == 1


def test_clear_args_conflict_is_a_config_error():
    """``--po-clear-args`` 与 ``--po-args`` 互斥（构建期报错，不是靠猜优先级）。"""
    from ui_ops.pytest_plugin import PluginOptions

    with pytest.raises(ConfigError):
        PluginOptions(clear_args=True, args=("--disable-gpu",))
