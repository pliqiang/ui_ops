"""失败消息的**可诊断性**：消息里必须有「下一步做什么」。

背景（P2 实测结论，与最初设想不同）：原计划是「按读取/操作分组措辞」，
但探针证明那条路收益极小——消息里第二段本来就是动作名，
而「读取超时且元素存在」这个类别几乎无法复现（``display:none`` 的元素
``inner_text`` 照读，``box`` / ``value`` / ``text`` 在元素存在时全部成功）。

真正扎眼的是**另一件事**：元素存在却超时时，框架只报一句「等待超时」，
把引擎写在 call log 里的**具体原因**（不可见 / 被禁用 / 不稳定 / 被遮挡）
全丢了。使用者拿到消息后仍然不知道该做什么，只能重跑一遍加日志。

因此本文件的断言对象是「消息里**有没有可执行的下一步**」，
而不是消息的措辞风格——前者是能力，后者是文风。
"""

from __future__ import annotations

import pytest

from ui_ops import L, Locator, View, check
from ui_ops.errors import TargetNotActionable, TimeoutExceeded

# ══════════════════════════════════════════════════════════════════════════
# 纯函数层：原因提取（不依赖浏览器，快且稳定）
# ══════════════════════════════════════════════════════════════════════════
def test_actionability_hint_extracts_not_visible():
    """★ 「不可见」要被识别出来，并给出下一步（而不只是复述引擎）。"""
    from ui_ops.adapter.translate import _actionability_hint

    message = (
        "Locator.click: Timeout 30000ms exceeded.\n"
        "Call log:\n"
        '  - waiting for locator("#hidden")\n'
        "  -   waiting for element to be visible, enabled and stable\n"
        "  -   element is not visible\n"
        "  - retrying click action, attempt #1"
    )

    hint = _actionability_hint(message)

    assert hint is not None
    assert "不可见" in hint
    # 关键：要有**下一步**，不能只是把引擎的话翻译一遍
    assert "先" in hint or "用" in hint


def test_actionability_hint_extracts_not_enabled():
    """「被禁用」要给出「先满足前置条件」这类可执行建议。"""
    from ui_ops.adapter.translate import _actionability_hint

    hint = _actionability_hint("...\n  -   element is not enabled\n...")

    assert hint is not None
    assert "禁用" in hint
    assert "wait_until_enabled" in hint


def test_actionability_hint_extracts_not_stable():
    """「不稳定」（动画未结束）要指向 settle。"""
    from ui_ops.adapter.translate import _actionability_hint

    hint = _actionability_hint("...\n  -   element is not stable\n...")

    assert hint is not None
    assert "settle" in hint


def test_actionability_hint_returns_none_when_unknown():
    """★ 认不出来时返回 ``None`` —— **绝不编造原因**。

    这是本组功能最重要的纪律：给一个错误的原因比不给原因更糟，
    因为使用者会照着它去排查一个不存在的问题。
    """
    from ui_ops.adapter.translate import _actionability_hint

    assert _actionability_hint("Timeout 30000ms exceeded.\nCall log:\n  - 什么都不认识") is None
    assert _actionability_hint("") is None


def test_blocking_node_extracts_the_tag():
    """★ 遮挡者标签要被摘出来（使用者不必自己翻 call log 找是谁挡住的）。"""
    from ui_ops.adapter.translate import _blocking_node

    message = (
        "Locator.click: Timeout 400ms exceeded.\n"
        "Call log:\n"
        '  -   <div id="mask"></div> intercepts pointer events'
    )

    assert _blocking_node(message) == '<div id="mask"></div>'


def test_blocking_node_returns_none_without_marker():
    """没有遮挡标志时不猜。"""
    from ui_ops.adapter.translate import _blocking_node

    assert _blocking_node("Timeout 30000ms exceeded.") is None
    assert _blocking_node("") is None


def test_blocking_node_ignores_non_tag_text():
    """★ marker 左边的文本不像标签时**不认**（引擎措辞变化时不至于报出垃圾）。"""
    from ui_ops.adapter.translate import _blocking_node

    message = "  -   some descriptive text here intercepts pointer events"
    assert _blocking_node(message) is None


# ══════════════════════════════════════════════════════════════════════════
# 真实浏览器：元素存在但不可交互
# ══════════════════════════════════════════════════════════════════════════
class UnactionableView(View):
    """元素存在、但各种原因导致点不到。"""

    route = "/phase3_unactionable.html"

    hidden = L.css("#hidden").desc("不可见元素")
    disabled = L.css("#disabled").desc("被禁用元素")
    covered = L.css("#covered").desc("被遮罩盖住元素")
    normal = L.css("#normal").desc("可正常点击")

    def click_hidden(self) -> None:
        """点不可见的元素（应当失败并说明原因）。"""
        self.hidden.click(timeout=0.6)

    def click_disabled(self) -> None:
        """点被禁用的元素（应当失败并说明原因）。"""
        self.disabled.click(timeout=0.6)

    def click_covered(self) -> None:
        """点被遮罩盖住的元素（应当失败并指出遮挡者）。"""
        self.covered.click(timeout=0.6)

    def click_normal(self) -> None:
        """点正常元素（应当成功，作为对照）。"""
        self.normal.click(timeout=0.6)


@pytest.fixture
def unactionable(scope) -> UnactionableView:
    """导航到「元素存在但不可交互」夹具。"""
    return scope.goto(UnactionableView)


def test_disabled_element_message_gives_next_step(unactionable):
    """★ 元素存在却被禁用：消息要说清「被禁用」并给出下一步。

    改动前的行为：只报「等待超时 0.6s：click 作用于 css=#disabled」——
    「元素存在」（matches=1）与「为什么点不动」都不在消息里。
    """
    with pytest.raises(TimeoutExceeded) as info:
        unactionable.click_disabled()

    message = str(info.value)
    assert "元素存在" in message, "要说清「元素确实在」，否则会被误读为定位器写错了"
    assert "禁用" in message
    assert "wait_until_enabled" in message


def test_hidden_element_message_gives_next_step(unactionable):
    """★ 元素存在但不可见：消息要指出「不可见」这个具体原因。"""
    with pytest.raises(TimeoutExceeded) as info:
        unactionable.click_hidden()

    message = str(info.value)
    assert "元素存在" in message
    assert "不可见" in message


def test_covered_element_reports_the_blocker(unactionable):
    """★ 被遮挡时要点名**遮挡者**（``TargetNotActionable``）。"""
    with pytest.raises(TargetNotActionable) as info:
        unactionable.click_covered()

    message = str(info.value)
    assert "遮挡" in message
    # 遮挡者要出现在消息里。用**引擎给出的标签形式**而不是我自己拼的 CSS：
    # 标签里带着 id/class，足够使用者去 DOM 里找它，而且不依赖我再解析一次。
    assert 'id="mask"' in message
    # 以及下一步
    assert "settle" in message or "关掉" in message


def test_normal_click_still_works(unactionable):
    """对照组：能点的照常能点（证明上面失败的是可交互性，不是功能坏了）。"""
    unactionable.click_normal()

    check(unactionable.normal).to_be_visible()


def test_missing_element_still_reports_not_matched(unactionable):
    """★ 元素**不存在**时仍然走 ``TargetNotMatched``（没有被新逻辑改坏）。

    这条与上面「元素存在」的两条合起来，界定了两类失败的边界：
    ``matches=0`` → 定位器问题；``matches>0`` 且超时 → 可交互性问题。
    """
    from ui_ops.errors import TargetNotMatched

    with pytest.raises(TargetNotMatched) as info:
        L.css("#does_not_exist").__get__(unactionable).click(timeout=0.5)

    assert "未匹配到元素" in str(info.value)
    assert info.value.matches == 0


# ══════════════════════════════════════════════════════════════════════════
# 其余失败出口也要带「下一步」（同一条纪律，逐个钉住）
# ══════════════════════════════════════════════════════════════════════════
def test_detached_message_says_how_to_recover():
    """★ 脱钩（DOM 被重渲染替换）要说明**怎么恢复**，而不只是描述现象。

    「元素已与 DOM 脱钩」是现象；使用者真正需要的是「下一步做什么」——
    本框架每次动作都重新解析，所以重新取一次通常就好了。
    """
    from playwright.sync_api import Error as PlaywrightError

    from ui_ops.adapter.translate import OpContext, translate
    from ui_ops.errors import TargetDetached

    err = PlaywrightError("Element is not attached to the DOM")
    ctx = OpContext(action="click", selector="css=#x", matches=1, timeout=1.0)

    result = translate(err, ctx)

    assert isinstance(result, TargetDetached)
    message = str(result)
    assert "重新取" in message or "retry" in message
    assert "settle" in message


def test_ambiguous_message_says_how_to_narrow():
    """严格模式多匹配：要说明**怎么收窄**（显式写 .first）。"""
    from playwright.sync_api import Error as PlaywrightError

    from ui_ops.adapter.translate import OpContext, translate
    from ui_ops.errors import TargetAmbiguous

    err = PlaywrightError('strict mode violation: locator(".opt") resolved to 3 elements')
    ctx = OpContext(action="click", selector="css=.opt", matches=3, timeout=1.0)

    result = translate(err, ctx)

    assert isinstance(result, TargetAmbiguous)
    assert ".first" in str(result)


def test_closed_page_message_points_at_lifecycle():
    """页面被关闭：要指出这是**生命周期问题**（而不是元素问题），并说明去哪查。"""
    from playwright.sync_api import Error as PlaywrightError

    from ui_ops.adapter.translate import OpContext, translate
    from ui_ops.errors import EngineError

    err = PlaywrightError("Target page, context or browser has been closed")
    ctx = OpContext(action="click", selector="css=#x", matches=None, timeout=1.0)

    result = translate(err, ctx)

    assert isinstance(result, EngineError)
    assert "生命周期" in str(result)
