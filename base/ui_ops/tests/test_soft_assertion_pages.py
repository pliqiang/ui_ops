"""软断言的**分页取证**回归（跨页用例的失败归属）。

**这一组测试要回答的问题**：一个用例跑了多页，其中一页上有一条软断言失败，
用例继续跑完才结束。此时：

* 报告里能不能说清「这条失败发生在哪一页」？
* 会不会因为翻页而把失败弄丢、或重复上报？

**为什么现在才有**：软断言的全部意义是「跑完再看」（``PHASE5_FINDINGS.md`` 第 5 条
把它的汇总放在 ``Scope.__exit__``），而「跑完」时当前页早已不是「失败发生」时那一页。
证据截图本身在**失败当刻**就采了（``check._record_soft`` → ``scope.capture(page=...)``，
那条路径本来就是对的），但**失败记录本身不带页别信息**——
``ExpectationError`` 只带定位上下文，翻页后 ``scope.page`` 也再取不回旧页。
于是汇总出来的是一堆无页别的条目，只能靠人工回忆。

本组测试钉住补上的行为：每条失败在**发生时**绑定 URL / 标题，
并在**离开该页之前**（导航方法自动调用 ``flush_soft``）上报封存。

**对照 SeleniumBase**：它的 ``deferred_assert_*`` 文档明确要求使用方在跳页前手工调
``process_deferred_asserts()``，理由正是「截图要与该断言发生的 URL 对得上」。
本框架把这件容易忘的事做成**导航时自动发生**，因此使用方不必记得。

用真实浏览器夹具（与 ``test_check.py`` 同一条路径）：软断言涉及
「定位器解析 → 取证 → 记账」的完整链路，替身在这条链路上会失真
（``applies`` 走的是真实引擎的 ``expect``）。
"""

from __future__ import annotations

import pytest

from ui_ops import L, View, check
from ui_ops.errors import ExpectationError
from ui_ops.evidence.reporter import MemoryReporter
from ui_ops.verify.check import SoftAssertions, _SoftFailure

# ══════════════════════════════════════════════════════════════════════════
# 契约
# ══════════════════════════════════════════════════════════════════════════
class PageAView(View):
    """真实夹具 ``phase4.html``（当作「第一页」）。"""

    route = "/phase4.html"

    title = L.css("#title").desc("标题")


class PageBView(View):
    """真实夹具 ``phase4b.html``（当作「第二页」，与 A 不同文件）。"""

    route = "/phase4b.html"

    title = L.css("#title").desc("标题")


# ══════════════════════════════════════════════════════════════════════════
# 失败归属：记下失败发生时的页面
# ══════════════════════════════════════════════════════════════════════════
def test_soft_failure_records_url_of_the_failing_page(scope):
    """★ 软断言失败必须记录**失败发生时**的 URL。"""
    scope.goto(PageAView)
    url_at_failure = scope.page.url()

    check.soft(scope.view(PageAView).title, desc="A 页标题", timeout=0.3).to_have_text("不对")

    assert len(scope.soft.all_failures) == 1
    assert scope.soft.all_failures[0].url == url_at_failure
    scope.flush_soft()  # 收尾：否则夹具 __exit__ 会把未封存的失败汇总抛出（那是正确行为）


def test_soft_failure_records_title_of_the_failing_page(scope):
    """标题也记下来（URL 之外的第二重页别标识，人工对报告时更快）。"""
    scope.goto(PageAView)

    check.soft(scope.view(PageAView).title, desc="A 页标题", timeout=0.3).to_have_text("不对")

    assert scope.soft.all_failures[0].title, "标题应当被记下（真实页面一定有标题）"
    scope.flush_soft()


def test_recorded_url_survives_navigation_away(scope):
    """★ 翻页之后，记录里的 URL 仍然是**旧页**——这正是记录它的理由。

    若不记录，翻到 B 页后唯一能读到的 ``scope.page.url()`` 已经是 B 页，
    「这条失败属于 A 页」这个事实就永久丢失了。
    """
    scope.goto(PageAView)
    check.soft(scope.view(PageAView).title, desc="A 页失败", timeout=0.3).to_have_text("不对")
    recorded = scope.soft.all_failures[0].url

    scope.goto(PageBView)  # 导航自动封存

    assert scope.page.url() != recorded, "当前页确实已经变了（否则这条测试没有意义）"
    assert scope.soft.all_failures[0].url == recorded, "记录没有被翻页改写"


def test_soft_failure_describe_names_the_page(scope):
    """``describe()`` 给人看的文本里要出现 URL（报告读者不需要去查代码）。"""
    scope.goto(PageAView)
    check.soft(scope.view(PageAView).title, desc="A 页失败", timeout=0.3).to_have_text("不对")
    url = scope.soft.all_failures[0].url

    assert url in scope.soft.all_failures[0].describe()
    scope.flush_soft()


def test_soft_failure_without_url_says_unknown_not_fabricated():
    """取不到 URL 时如实说「页面未知」——**不编造**一个看起来正常的地址。"""
    record = _SoftFailure(error=ExpectationError("x"), url="", title="")

    assert "未知" in record.describe()
    assert "http" not in record.describe()


# ══════════════════════════════════════════════════════════════════════════
# 翻页前自动封存
# ══════════════════════════════════════════════════════════════════════════
def test_navigation_flushes_pending_soft_failures(scope):
    """★ 导航时**自动**封存：使用方不必记得手工调用。"""
    scope.goto(PageAView)
    check.soft(scope.view(PageAView).title, desc="A 页失败", timeout=0.3).to_have_text("不对")
    assert len(scope.soft) == 1

    scope.goto(PageBView)

    assert len(scope.soft) == 0, "翻页后未封存的账目应当清空"
    assert len(scope.soft.all_failures) == 1, "封存不是删除：事实仍然保留"


@pytest.mark.parametrize(
    "navigate",
    [
        pytest.param(lambda s: s.goto(PageBView), id="goto"),
        pytest.param(lambda s: s.goto_url("/phase4b.html"), id="goto_url"),
        pytest.param(lambda s: s.reload(), id="reload"),
        pytest.param(lambda s: s.go_back(), id="go_back"),
        pytest.param(lambda s: s.go_forward(), id="go_forward"),
    ],
)
def test_every_navigation_method_flushes(navigate, scope):
    """★ 五个导航方法**全部**封存——漏掉任何一个都会让那条路径上的失败失联。"""
    scope.goto(PageAView)
    check.soft(scope.view(PageAView).title, desc="失败", timeout=0.3).to_have_text("不对")
    assert len(scope.soft) == 1

    navigate(scope)

    assert len(scope.soft) == 0


def test_flush_does_not_duplicate_the_report(scope):
    """★ 翻页**不会**在报告里多写一条：失败在发生当刻已经上报过。

    这是一条真实的缺陷回归——第一版 ``flush`` 又往报告里写了一遍，
    于是同一处失败在报告里出现两次（噪音，不是严谨）。
    """
    scope.goto(PageAView)
    reporter = MemoryReporter()
    scope.set_reporter(reporter)
    check.soft(scope.view(PageAView).title, desc="A 页失败", timeout=0.3).to_have_text("不对")
    after_assertion = len(reporter.failures)

    scope.goto(PageBView)
    scope.reload()
    scope.go_back()

    assert len(reporter.failures) == after_assertion, (
        f"封存不该重复上报：断言后 {after_assertion} 条，翻页后 {len(reporter.failures)} 条"
    )


def test_flush_can_still_report_when_explicitly_asked(scope):
    """显式传 reporter 时才补上报（调用方明确要一条带页别的记录）。"""
    scope.goto(PageAView)
    check.soft(scope.view(PageAView).title, desc="A 页失败", timeout=0.3).to_have_text("不对")
    url = scope.soft.all_failures[0].url
    reporter = MemoryReporter()

    assert scope.soft.flush(reporter=reporter) == 1

    messages = [message for message, _ in reporter.failures]
    assert len(messages) == 1
    assert url in messages[0]


def test_flush_returns_count_and_is_idempotent(scope):
    """``flush_soft`` 返回封存条数；再次调用返回 0（无可封存）。"""
    scope.goto(PageAView)
    check.soft(scope.view(PageAView).title, desc="失败", timeout=0.3).to_have_text("不对")

    assert scope.flush_soft() == 1
    assert scope.flush_soft() == 0


def test_flush_with_no_ledger_returns_zero(scope):
    """没有用过软断言时（账本惰性构造、从未创建）不报错，返回 0。"""
    assert scope.flush_soft() == 0


# ══════════════════════════════════════════════════════════════════════════
# 不破坏既有汇总语义
# ══════════════════════════════════════════════════════════════════════════
def test_sealed_failures_do_not_raise_at_scope_exit(scope):
    """★ 已封存的失败**不再**在作用域结束时抛——封存 = 「已经如实上报过了」。

    语义分工：封存 = 已上报；未封存 = 还没人看过，结束时汇总抛出。
    若已封存的还要抛，用例的真实结果就会被一条重复的失败盖住。
    """
    scope.goto(PageAView)
    check.soft(scope.view(PageAView).title, desc="A 页失败", timeout=0.3).to_have_text("不对")

    scope.goto(PageBView)  # 触发封存

    scope.soft.raise_if_any(context="作用域结束时")  # 不该抛


def test_unsealed_failures_still_raise_at_scope_exit(scope):
    """同一页内的失败（没有翻页）照旧在结束时汇总抛出——原有契约不变。"""
    scope.goto(PageAView)
    check.soft(scope.view(PageAView).title, desc="同页失败", timeout=0.3).to_have_text("不对")

    with pytest.raises(ExpectationError) as info:
        scope.soft.raise_if_any()

    assert "1 处软断言失败" in str(info.value)
    scope.flush_soft()  # 已经手工验证过抛出，收尾避免夹具再抛一次


def test_summary_includes_page_for_each_failure(scope):
    """汇总文本里每条失败都带页别（这正是补上的可读性）。"""
    scope.goto(PageAView)
    url = scope.page.url()
    check.soft(scope.view(PageAView).title, desc="失败一", timeout=0.3).to_have_text("不对")

    assert url in scope.soft.summary()
    scope.flush_soft()


def test_clear_seals_into_all_failures(scope):
    """``clear()`` 与 ``flush()`` 一样把条目移进 ``all_failures``（事实不丢）。"""
    scope.goto(PageAView)
    check.soft(scope.view(PageAView).title, desc="失败", timeout=0.3).to_have_text("不对")

    scope.soft.clear()

    assert len(scope.soft) == 0
    assert len(scope.soft.all_failures) == 1


def test_repr_stays_quiet_until_something_is_sealed(scope):
    """``repr`` 在没封存过时保持原样（不打扰既有阅读习惯），封存后才多一项。"""
    scope.goto(PageAView)
    check.soft(scope.view(PageAView).title, desc="失败", timeout=0.3).to_have_text("不对")

    assert repr(scope.soft) == "<SoftAssertions failures=1>"

    scope.flush_soft()

    assert repr(scope.soft) == "<SoftAssertions failures=0 flushed=1>"


# ══════════════════════════════════════════════════════════════════════════
# 账本自身的单元契约（不需要页面）
# ══════════════════════════════════════════════════════════════════════════
def test_add_binds_page_and_defaults_to_empty():
    """``add`` 的页面参数可选（默认空 = 「页面未知」），不是必填。"""
    ledger = SoftAssertions()

    ledger.add(ExpectationError("没有页面信息"))

    assert len(ledger) == 1
    assert ledger.all_failures[0].url == ""
    assert "未知" in ledger.all_failures[0].describe()


def test_all_failures_keeps_order_across_sealing():
    """``all_failures`` 按发生顺序返回「已封存 + 未封存」，不因封存而乱序。"""
    ledger = SoftAssertions()
    ledger.add(ExpectationError("第一条"), url="https://a/1")
    ledger.flush()
    ledger.add(ExpectationError("第二条"), url="https://a/2")

    assert [item.url for item in ledger.all_failures] == ["https://a/1", "https://a/2"]
    assert len(ledger) == 1, "只有第二条还没封存"
