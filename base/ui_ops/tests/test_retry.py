"""``scope.retry`` 的语义测试（全部用替身，不需要浏览器）。

这是本阶段最关键的 API：它要承接旧包 348 处 ``wait.timeout`` 里那 94 处
「点击 → sleep → 点击」。因此每一条不变量都单独测出来：

* 先判后做（进入时条件成立 → 动作执行 0 次）
* 每次尝试前重判（不重复执行已经生效的动作）
* 只重试瞬时白名单；``TimeoutExceeded`` / ``TypeError`` 立即抛出
* 不提供 ``*args`` 透传
* 返回 ``action()`` 的返回值（保住链式）
* 记录尝试轨迹
* ``desc`` 自动推导（Element 元数据 → ``file:line`` 兜底）
"""

from __future__ import annotations

import re

import pytest
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from ui_ops import Element, L
from ui_ops import View
from ui_ops.errors import RetryExhausted, TargetDetached, TargetNotActionable, TargetNotMatched, TimeoutExceeded
from ui_ops.scope.retry import SKIPPED


class RetryView(View):
    """替身页面的 View：只用到两个元素。"""

    btn = L.css("#btn").desc("按钮")
    panel = L.css("#panel").desc("面板")


@pytest.fixture
def view(fake_scope) -> RetryView:
    """绑定到替身作用域的 View。"""
    fake_scope.raw.pages[0].setup_locator("#btn", matches=1)
    fake_scope.raw.pages[0].setup_locator("#panel", matches=1, visible=False)
    return RetryView(fake_scope.scope)


def _is_element(value: object, desc: str) -> bool:
    """断言「拿回来的是那个 Element」——注意每次属性访问都会重新构造 Element，
    因此**不能**用 ``is view.btn`` 比较对象身份。"""
    return isinstance(value, Element) and value.desc == desc


def test_until_is_checked_before_action(fake_scope, view):
    """★ 先判后做：条件在进入时就成立 → 动作执行 0 次。"""
    result = fake_scope.scope.retry(view.btn.click, until=lambda: True)
    assert fake_scope.log.count("click") == 0, "条件已成立时不应该执行动作"
    # 动作是绑定方法 → 返回它的接收者，链式仍然成立
    assert _is_element(result, "按钮")
    assert result.fill("x") is result  # 链式继续可用
    trace = fake_scope.scope.retry_records[-1]
    assert trace.skipped is True
    assert trace.executed == 0


def test_skipped_returns_sentinel_for_lambda(fake_scope, view):
    """动作不是绑定方法时拿不到接收者，返回 SKIPPED 哨兵（并记录轨迹，不静默）。"""
    result = fake_scope.scope.retry(lambda: 42, until=lambda: True)
    assert result is SKIPPED
    assert fake_scope.scope.retry_records[-1].skipped is True


def test_retry_reevaluates_before_every_attempt(fake_scope, view):
    """每次尝试前重判：动作生效后**不会**再多点一次。

    时序：第 1 次先判不成立 → 执行 → 后判不成立（效果有延迟）→ 间隔 → 第 2 次先判成立
    → 直接返回，动作仍然只执行了 1 次。
    """
    calls: list = []

    def action() -> object:
        calls.append(1)
        return view.btn.click()

    state = {"ready": False}
    fake_scope.raw.pages[0].setup_locator(
        "#btn",
        matches=1,
        effects={"click": lambda locator: state.__setitem__("ready", True)},
    )
    result = fake_scope.scope.retry(action, until=lambda: state["ready"], attempts=3, interval=0)
    assert len(calls) == 1, "动作生效之后不应再执行"
    assert _is_element(result, "按钮")
    trace = fake_scope.scope.retry_records[-1]
    assert trace.executed == 1 and trace.satisfied is True


def test_retry_returns_action_result(fake_scope, view):
    """返回 ``action()`` 的返回值——交互方法 ``return self``，因此链式自然延续。"""
    fake_scope.raw.pages[0].setup_locator(
        "#btn",
        matches=1,
        effects={"click": lambda locator: fake_scope.raw.pages[0].setup_locator("#panel", visible=True)},
    )
    result = fake_scope.scope.retry(view.btn.click, until=view.panel.is_visible)
    assert _is_element(result, "按钮")
    assert result.fill("x") is result  # 链式继续可用


def test_retry_refuses_positional_arguments(fake_scope, view):
    """不提供 ``*args`` 透传：``retry(click, 5)`` 必须报错，而不是把 5 绑成 ``force``。"""
    with pytest.raises(TypeError):
        fake_scope.scope.retry(view.btn.click, 5)  # type: ignore[misc]


def test_retry_requires_until(fake_scope, view):
    """``until`` 必填：没有后置条件的重试就是 sleep 换皮。"""
    with pytest.raises(TypeError):
        fake_scope.scope.retry(view.btn.click)  # type: ignore[call-arg]


def test_retry_rejects_non_callable_until(fake_scope, view):
    """``until`` 必须是可调用对象。"""
    with pytest.raises(TypeError):
        fake_scope.scope.retry(view.btn.click, until=True)  # type: ignore[arg-type]


def test_timeout_is_not_retried(fake_scope, view):
    """``TimeoutExceeded`` 立即抛出：动作超时说明元素真的不可点，重试只是把 15 秒变成 90 秒。"""
    fake_scope.raw.pages[0].setup_locator(
        "#btn", matches=1, raise_on={"click": PlaywrightTimeoutError("Timeout 15000ms exceeded.")}
    )
    calls: list = []

    def action() -> None:
        calls.append(1)
        view.btn.click()

    with pytest.raises(TimeoutExceeded):
        fake_scope.scope.retry(action, until=lambda: False, attempts=3, interval=0)
    assert len(calls) == 1, "超时类异常必须立刻抛出，不得重试"


def test_not_matched_is_not_retried(fake_scope, view):
    """「匹配到 0 个」立即抛出（它已经确定页面上没有这个元素，不是「等不到」）。"""
    fake_scope.raw.pages[0].setup_locator("#btn", matches=0)
    calls: list = []

    def action() -> None:
        calls.append(1)
        view.btn.click()

    with pytest.raises(TargetNotMatched):
        fake_scope.scope.retry(action, until=lambda: False, attempts=3, interval=0)
    assert len(calls) == 1


def test_type_error_is_not_retried(fake_scope, view):
    """``TypeError`` 之类代码 bug 立即抛出，否则参数写错的 bug 会被掩盖 3 秒才暴露。"""
    calls: list = []

    def action() -> None:
        calls.append(1)
        raise TypeError("参数写错了")

    with pytest.raises(TypeError):
        fake_scope.scope.retry(action, until=lambda: False, attempts=3, interval=0)
    assert len(calls) == 1


def test_transient_errors_are_retried(fake_scope, view):
    """瞬时白名单（``TargetDetached`` / ``TargetNotActionable``）会被重试。"""
    errors = [TargetDetached("元素被重渲染替换", selector="#btn"), TargetNotActionable("被遮挡", selector="#btn")]
    state = {"ready": False}
    fake_scope.raw.pages[0].setup_locator(
        "#btn",
        matches=1,
        raise_on={"click": errors},
        effects={"click": lambda locator: state.__setitem__("ready", True)},
    )
    fake_scope.scope.retry(view.btn.click, until=lambda: state["ready"], attempts=3, interval=0)
    assert errors == [], "两个注入的瞬时异常都应被消费掉（即被重试了两次）"
    trace = fake_scope.scope.retry_records[-1]
    assert trace.executed == 1
    assert [record.error is not None for record in trace.records] == [True, True, False]


def test_exhausted_retry_carries_trace(fake_scope, view):
    """用尽尝试后抛 ``RetryExhausted``，并带上「点了 N 次、条件始终不成立」的轨迹。"""
    calls: list = []

    def action() -> None:
        calls.append(1)

    with pytest.raises(RetryExhausted) as info:
        fake_scope.scope.retry(action, until=lambda: False, attempts=3, interval=0)
    error = info.value
    assert len(calls) == 3
    assert error.attempts == 3
    assert error.executed == 3
    assert len(error.trace) == 3
    assert "3" in str(error)
    assert fake_scope.scope.retry_records[-1].satisfied is False


def test_on_error_widens_whitelist(fake_scope, view):
    """默认不重试的异常，用 ``on_error=`` 显式声明后才重试（不靠猜）。"""
    page = fake_scope.raw.pages[0]
    state = {"ready": False}

    # 默认白名单里没有 ValueError → 第一次就直接抛出去，列表因此没被消费完
    errors: list = [ValueError("偶发")]
    page.setup_locator("#btn", matches=1, raise_on={"click": errors})
    with pytest.raises(ValueError):
        fake_scope.scope.retry(view.btn.click, until=lambda: state["ready"], attempts=3, interval=0)
    assert errors == []

    # 显式声明 on_error=ValueError 之后：重试并成功
    errors = [ValueError("偶发")]
    page.setup_locator(
        "#btn",
        matches=1,
        raise_on={"click": errors},
        effects={"click": lambda locator: state.__setitem__("ready", True)},
    )
    fake_scope.scope.retry(
        view.btn.click, until=lambda: state["ready"], attempts=3, interval=0, on_error=ValueError
    )
    assert state["ready"] is True
    assert errors == []


def test_on_error_rejects_base_exception(fake_scope, view):
    """``on_error=BaseException`` 被拒绝：那会吞掉 KeyboardInterrupt，等于重试一切。"""
    with pytest.raises(TypeError):
        fake_scope.scope.retry(view.btn.click, until=lambda: False, on_error=BaseException)
    with pytest.raises(TypeError):
        fake_scope.scope.retry(view.btn.click, until=lambda: False, on_error="not-an-error")


def test_desc_derived_from_element_metadata(fake_scope, view):
    """``desc`` 省略时从 Element 元数据推导，拼成一句人能读的话。"""
    fake_scope.raw.pages[0].setup_locator(
        "#btn",
        matches=1,
        effects={"click": lambda locator: fake_scope.raw.pages[0].setup_locator("#panel", visible=True)},
    )
    fake_scope.scope.retry(view.btn.click, until=view.panel.is_visible)
    desc = fake_scope.scope.retry_records[-1].desc
    assert "按钮" in desc and "click" in desc
    assert "面板" in desc and "is_visible" in desc


def test_desc_falls_back_to_file_line(fake_scope, view):
    """推导不出 Element 元数据时退化为 ``file:line``（仍然可定位，只是可读性差些）。"""
    fake_scope.scope.retry(lambda: 1, until=lambda: True)
    desc = fake_scope.scope.retry_records[-1].desc
    assert re.fullmatch(r"test_retry\.py:\d+", desc), desc


def test_explicit_desc_wins(fake_scope, view):
    """显式传 ``desc`` 时不再推导。"""
    fake_scope.scope.retry(lambda: 1, until=lambda: True, desc="业务化描述")
    assert fake_scope.scope.retry_records[-1].desc == "业务化描述"


def test_retry_validates_attempts_and_interval(fake_scope, view):
    """``attempts`` / ``interval`` 的非法取值立刻报错，而不是静默当成 1 次。"""
    with pytest.raises(ValueError):
        fake_scope.scope.retry(view.btn.click, until=lambda: False, attempts=0)
    with pytest.raises(ValueError):
        fake_scope.scope.retry(view.btn.click, until=lambda: False, interval=-1)


# ══════════════════════════════════════════════════════════════════════════
# 回归：动作抛过瞬时异常之后条件才成立时，轨迹不许说「动作执行 0 次」
# ══════════════════════════════════════════════════════════════════════════
def test_trace_does_not_claim_zero_executions_after_transient_failure(fake_scope, view):
    """★ 回归：第 1 次动作抛瞬时异常，第 2 次条件成立。

    原先 ``skipped = executed == 0``——而 ``executed`` 只统计**成功**的动作调用，
    所以「动作抛了异常」和「压根没试过」被混为一谈。结果是轨迹自相矛盾：

    * ``skipped=True`` / ``executed=0`` → ``summary()`` 说「条件进入时已成立，动作执行 0 次」
    * 而同一条 trace 的 ``records`` 里明明记着 ``executed=True`` 且带 error 的那一次

    这条消息会经 ``on_trace`` 进 ``scope.retry_records``，最终进证据包——恰好是
    人工排查失败原因时要读的材料，说错话的代价比沉默更大。

    用 ``run`` 直接调用并注入 ``sleep`` 替身，是为了让「条件在第 2 次尝试前成立」
    变得确定：``Scope.retry`` 不透传 ``sleep``，靠真实 ``time.sleep`` 无法稳定构造。
    """
    from ui_ops.scope import retry as retry_lib

    state = {"ready": False}
    calls: list = []

    def action() -> None:
        calls.append(1)
        raise TargetDetached("元素被重渲染替换", selector="#btn")

    traces: list = []
    result = retry_lib.run(
        action,
        until=lambda: state["ready"],
        attempts=3,
        interval=0,
        sleep=lambda _s: state.__setitem__("ready", True),  # 睡一下就收敛，模拟页面自己缓过来
        on_trace=traces.append,
        desc="点确定直到弹窗关闭",
    )

    trace = traces[-1]
    assert len(calls) == 1, "第 2 次尝试前条件已成立，不该再点一次"
    assert trace.records[0].executed is True and trace.records[0].error is not None, (
        "前提：第 1 次确实执行了动作并抛了异常"
    )
    assert trace.skipped is False, "尝试过动作就不算 skipped——skipped 只表示「一次都没尝试」"
    assert "动作执行 0 次" not in trace.summary(), (
        f"轨迹在说谎：动作明明执行过并失败了一次，却声称执行 0 次（{trace.summary()}）"
    )
    assert trace.summary() == (
        f"{trace.desc}：第 2 次才生效（动作执行 1 次，高频重试说明页面存在竞态）"
    )
    assert trace.attempted == 1, "attempted 要如实反映「动作跑过 1 次」"
    # 返回值：动作最后一次被调用时**抛了异常**，所以没有可用结果，返回 None。
    # 这里不假装它是 SKIPPED 哨兵（那表示「没执行过」）——两种情况必须能被区分：
    # 「到底做没做」看 trace.skipped；「结果是什么」看返回值。
    assert result is None


def test_transient_failure_then_success_returns_real_result(fake_scope, view):
    """走 ``Scope.retry`` 的集成路径：动作抛过异常后成功，不能返回 SKIPPED 哨兵。

    条件由**动作自身的副作用**置为成立（与 ``test_transient_errors_are_retried`` 同一手法），
    不依赖 ``sleep``。
    """
    state = {"ready": False}
    page = fake_scope.raw.pages[0]
    page.setup_locator(
        "#btn",
        matches=1,
        raise_on={"click": [TargetDetached("元素被重渲染替换", selector="#btn")]},
        effects={"click": lambda locator: state.__setitem__("ready", True)},
    )
    result = fake_scope.scope.retry(
        view.btn.click, until=lambda: state["ready"], attempts=3, interval=0
    )
    trace = fake_scope.scope.retry_records[-1]
    assert trace.skipped is False
    assert trace.executed == 1
    assert "动作执行 0 次" not in trace.summary()
    # 第 1 次抛异常 → 第 2 次成功；动作是绑定方法 → 返回它的接收者而不是哨兵
    assert result is not SKIPPED, "动作执行过就不能返回「没执行」的哨兵"
    assert _is_element(result, "按钮")


def test_skipped_still_true_when_condition_held_on_entry(fake_scope, view):
    """边界：进入时条件就成立、动作**一次都没尝试** → 仍必须是 ``skipped``。

    这条守住上面修复的边界——不能为了修「抛过异常」把真正的 skipped 也一起改掉。
    """
    result = fake_scope.scope.retry(lambda: 42, until=lambda: True, desc="进入即成立")
    trace = fake_scope.scope.retry_records[-1]
    assert trace.skipped is True
    assert trace.executed == 0
    assert trace.records and all(record.executed is False for record in trace.records)
    assert "动作执行 0 次" in trace.summary(), "真正没试过的情况，这条消息是对的"
    assert result is SKIPPED
