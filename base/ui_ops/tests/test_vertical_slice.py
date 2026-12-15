"""Phase 1 纵切：用最小实现跑通一条真实链路，并验证五个设计假设。

设计依据：``doc/tasks/phase-1-vertical-slice.md``（本仓库把它收敛到本地夹具上的五个假设）。

夹具是 ``tests/fixtures/slice.html`` / ``slice2.html``，由 conftest 里的本地 HTTP 站点提供。
夹具里两个**刻意设计的延迟**是本次验证的核心：

* 点 ``#open`` 之后 **400ms** 才插入 ``#dialog``；
* 点 ``#dialog .confirm`` 之后 **200ms** 才移除 ``#dialog``。

它们复现的正是真实项目里「点击已发出、JS 尚未就绪 → 应用静默无反应」的场景，
也就是 Playwright 的 actionability 检查**覆盖不到**的那一半（见 04 篇「修正说明」）。
"""

from __future__ import annotations

import re
import time

import pytest
from playwright.sync_api import Error as PlaywrightError

from ui_ops import Scope
from ui_ops import Engine, EngineOptions, L, Locator, ResourceStack, TargetAmbiguous, TimeoutExceeded, Timeouts, View, check
from ui_ops.adapter import locator as locator_module
from ui_ops.errors import ScopeError
from ui_ops.verify.check import Check

from _doubles import FakePlaywright, install_fake_playwright


# ── View 契约 ──────────────────────────────────────────────────────────────
class SliceView(View):
    """切片页 A 的契约：定位器是数据，方法才是意图。"""

    route = "/slice.html"

    title = L.css("#title").desc("标题")
    greeting = L.css("#greeting").desc("问候语")
    open_btn = L.css("#open").desc("打开弹窗按钮")
    open_count = L.css("#open_count").desc("打开次数")
    confirm_count = L.css("#confirm_count").desc("确认次数")
    dialog = L.css("#dialog").desc("弹窗")
    confirm = L.css("#dialog .confirm").desc("确定按钮")
    rows = L.css("#list li.row").many().desc("行集合")
    any_row = L.css("li.row").desc("任意一行（未收窄，严格模式会报错）")
    first_row = L.css("#list li.row").first().desc("第一行")
    newtab = L.css("#newtab").desc("新标签链接")
    ping_btn = L.css("#ping").desc("发送请求按钮")
    ping_result = L.css("#ping_result").desc("请求结果")
    text_input = L.css("#text_input").desc("文本输入框")
    agree = L.css("#checkbox_a").desc("同意条款")
    options = L.css("#select_a").desc("下拉选择")


class Slice2View(View):
    """切片页 B 的契约（新标签的目标页）。"""

    route = "/slice2.html"

    title = L.css("#title").desc("标题")
    marker = L.css("#marker").desc("已知文本断言目标")


class StrictReportView(View):
    """H3 的统计用 View：在同一个真实页面上声明 14 个定位器。

    其中 ``loose_row`` / ``loose_item`` / ``any_li`` 是**故意写松**的（命中 3 个），
    用来量出「默认严格在真实页面上会不会大面积误报」。
    """

    route = "/slice.html"

    title = L.css("#title")
    greeting = L.css("#greeting")
    open_btn = L.css("#open")
    open_count = L.css("#open_count")
    dialog = L.css("#dialog")
    list_root = L.css("#list")
    rows = L.css("#list li.row").many()
    first_row = L.css("#list li.row").first()
    newtab = L.css("#newtab")
    ping_btn = L.css("#ping")
    text_input = L.css("#text_input")
    agree = L.css("#checkbox_a")
    # ── 以下三个写松了：.row / li / #list li 都会命中 3 个 ──
    loose_row = L.css(".row")
    loose_item = L.css("li")
    any_li = L.css("#list li")


@pytest.fixture
def view(scope) -> SliceView:
    """导航到切片页 A，返回绑定好的 View。"""
    return scope.goto(SliceView)


def _match_count(scope, target) -> int:
    """不经过严格模式地数出一个目标匹配到几个元素（H3 统计用）。"""
    raw = locator_module.resolve(scope.page.raw, target.spec)
    return int(raw.count())


# ══════════════════════════════════════════════════════════════════════════
# 端到端链路
# ══════════════════════════════════════════════════════════════════════════
def test_vertical_slice_end_to_end(scope, view):
    """一条完整链路：导航 → 断言 → 收窄 → 输入 → 延迟点击 → 重试 → 事件 → 多标签。"""
    # 导航 + 断言（H4 的词汇表：与 Playwright expect 同名）
    check(view.title).to_have_text("切片 A")
    check(view.rows).to_have_count(3)
    check(view.first_row).to_have_text("第一行")
    check(view.rows.where(text="第二行").first).to_have_text("第二行")
    assert view.rows.texts == ["第一行", "第二行", "第三行"]

    # 链式交互
    view.text_input.fill("季度报表").press("Tab")
    check(view.text_input).to_have_value("季度报表")

    # 「点击已发出但没生效」→ retry 解决
    scope.retry(view.open_btn.click, until=view.dialog.is_visible, attempts=3, interval=0.5)
    check(view.dialog).to_be_visible()
    assert view.open_count.text == "1", "先判后做：动作生效后不应重复点击"

    # 「点确定直到弹窗关闭」—— 旧包 exchange_dialog_page.py:156 那 6 次手写循环的映射
    scope.retry(view.confirm.click, until=view.dialog.is_hidden, attempts=3, interval=0.5)
    check(view.dialog).to_be_hidden()
    assert view.confirm_count.text == "1"

    # 业务事件等待
    with scope.track("POST", "/api/ping") as response:
        view.ping_btn.click()
    assert response.status == 200
    assert response.json()["code"] == 0
    check(view.ping_result).to_have_text("0")

    # 多标签
    other = scope.expect_view(Slice2View, action=lambda: view.newtab.click())
    check(other.marker).to_have_text("这是切片 B 里已知的断言目标文本")
    check(scope.page).to_have_url(re.compile(r"slice2\.html"))
    assert len(scope.alive_pages) == 2
    assert any("[重试" in record.summary() or "执行" in record.summary() for record in scope.retry_records)


# ══════════════════════════════════════════════════════════════════════════
# H1 Scope 是页面权威
# ══════════════════════════════════════════════════════════════════════════
def test_scope_is_single_page_authority(scope, view):
    """H1：View / Element / 实际操作全部落到 ``scope.page`` 那一页。"""
    assert view.scope is scope
    assert view.title.scope is scope

    # 直接改当前页的 DOM → 同一个 View 立刻反映出来（说明它没有缓存旧页）
    scope.page.raw.evaluate("document.getElementById('title').textContent = '当前页被改写'")
    check(view.title).to_have_text("当前页被改写")

    # 开新标签并激活 → 元素解析跟着走到新页
    scope.new_page(activate=True)
    assert scope.page.raw is not None
    assert view.title.exists() is False, "新页是 about:blank，元素不应该还在"

    # 切回原页 → 元素又回来了
    scope.activate(0)
    check(view.title).to_have_text("当前页被改写")
    assert scope.page.url().endswith("slice.html")


def test_scope_is_page_authority_for_actions(fake_scope):
    """H1（替身版）：动作**落在哪一页**是可断言的事实，不是推断。"""
    from ui_ops import Locator, View as BaseView

    class DoubleView(BaseView):
        btn = L.css("#btn").desc("按钮")

    view = DoubleView(fake_scope.scope)
    view.btn.click()
    assert fake_scope.log.count("click", target="page1:#btn") == 1

    fake_scope.scope.new_page()  # 新页并激活
    assert fake_scope.scope.page.raw is fake_scope.raw.pages[1]
    view.btn.click()
    assert fake_scope.log.count("click", target="page1:#btn") == 1
    assert fake_scope.log.count("click", target="page2:#btn") == 1, "同一个 view 的动作应落到新页"


# ══════════════════════════════════════════════════════════════════════════
# H2 描述符每次访问重新解析
# ══════════════════════════════════════════════════════════════════════════
def test_descriptor_reresolves_after_page_switch(scope, view):
    """H2：切页后**同一个 view 对象**的定位器自动落到新页，也能切回来。"""
    check(view.title).to_have_text("切片 A")

    other = scope.expect_view(Slice2View, action=lambda: view.newtab.click())
    check(other.title).to_have_text("切片 B")

    # 关键断言：用 view（而不是 other）访问，说明描述符是「每次重新解析」
    check(view.title).to_have_text("切片 B")
    assert scope.page.url().endswith("slice2.html")

    # 切回原标签，同一个 view 又回到 A
    scope.activate(0)
    check(view.title).to_have_text("切片 A")
    assert scope.page.url().endswith("slice.html")


def test_locator_needs_no_thunk_across_pages(scope, view):
    """H2 的推论：绑定方法（``view.btn.click``）在跨页时也有效。

    因为 Element 每次操作都重新解析 ``scope.page``，而不是在写这一行时锁定页面。
    """
    bound_click = view.newtab.click  # 绑定方法只解析一次描述符
    other = scope.expect_view(Slice2View, action=bound_click)
    check(other.marker).to_be_visible()
    check(view.title).to_have_text("切片 B")


# ══════════════════════════════════════════════════════════════════════════
# H3 默认严格
# ══════════════════════════════════════════════════════════════════════════
def test_strict_mode_raises_on_multi_match(scope, view):
    """H3：多匹配时抛 ``TargetAmbiguous``，并携带 ``matches`` 与原始异常。"""
    assert view.rows.count == 3  # 集合视图不受影响

    with pytest.raises(TargetAmbiguous) as info:
        view.any_row.click(timeout=2)
    error = info.value
    assert error.matches == 3, "必须告诉调用方匹配到几个"
    assert error.selector == "css=li.row"
    assert error.url.endswith("slice.html")
    assert isinstance(error.__cause__, PlaywrightError), "翻译必须保留原始异常（__cause__）"
    assert "3" in str(error)

    # 读值同样严格（不是只有动作才检查）
    with pytest.raises(TargetAmbiguous):
        _ = view.any_row.text

    # 显式收窄之后不再报错：R1 要求「要第一个必须写出来」
    check(view.any_row.first).to_have_text("第一行")
    view.first_row.click()


def test_strict_mode_real_page_report(scope, capsys):
    """H3 记录的实测统计：在真实页面上声明 14 个定位器，数出严格模式报错（误报）几个。

    这是「记录型测试」：数字写在断言里，夹具一改就会失败，逼迫重新统计而不是拍脑袋。
    """
    report_view = scope.goto(StrictReportView)
    names = report_view.locator_names()
    assert len(names) == 15, f"统计样本应为 15 个定位器，实际 {len(names)}"

    measured: list[tuple[str, int, bool]] = []
    for name in names:
        target = getattr(report_view, name)
        count = _match_count(scope, target)
        strict = not target.spec.many
        measured.append((name, count, strict and count > 1))

    ambiguous = sorted(name for name, _, is_ambiguous in measured if is_ambiguous)
    lines = [f"{name:<12} 匹配 {count} 个  严格模式报错={flag}" for name, count, flag in measured]
    print("\n[H3] 真实页面严格模式统计（夹具 slice.html）:\n  " + "\n  ".join(lines))

    assert ambiguous == ["any_li", "loose_item", "loose_row"], ambiguous
    assert len(ambiguous) == 3
    # 3/15 = 20%：全部来自「写松了」的定位器（.row / li / #list li），没有一个是收窄过的
    assert round(len(ambiguous) / len(measured) * 100) == 20
    assert capsys is not None


# ══════════════════════════════════════════════════════════════════════════
# H4 check 与 expect 同词汇
# ══════════════════════════════════════════════════════════════════════════
def test_check_matches_expect_vocabulary(scope, view):
    """H4：``check`` 的方法名必须是 Playwright ``expect`` 的既有词汇，且真实可用。"""
    import playwright.sync_api as sync_api

    expect_vocabulary = {
        name
        for name in dir(sync_api.LocatorAssertions)
        if name.startswith("to_")
    } | {name for name in dir(sync_api.PageAssertions) if name.startswith("to_")}
    ours = {name for name in dir(Check) if name.startswith("to_")}
    assert ours, "Check 至少要提供一组 to_* 断言"
    assert ours <= expect_vocabulary, f"这些名字不是 expect 的既有词汇：{sorted(ours - expect_vocabulary)}"

    # 真实跑一遍（方法名对不代表语义对）
    check(view.title).to_be_visible()
    check(view.title).to_have_text("切片 A")
    check(view.title).to_contain_text("切片")
    check(view.rows).to_have_count(3)
    check(view.open_btn).to_be_enabled()
    check(view.text_input).to_be_editable()
    check(view.title).to_have_id("title")
    check(scope.page).to_have_url(re.compile("slice.html"))

    # 用错目标类型要明确报错，而不是静默通过
    from ui_ops.errors import ConfigError, ExpectationError

    with pytest.raises(ConfigError):
        check(view.title).to_have_url("http://example.com")
    # 失败抛 ExpectationError，且带业务描述
    with pytest.raises(ExpectationError) as info:
        check(view.title, desc="标题文案断言", timeout=0.2).to_have_text("不存在的文案")
    assert "标题文案断言" in str(info.value)
    # 软断言：Phase 1 时是显式占位（抛 NotImplementedError），Phase 4 已实现真实语义
    # （收集到 scope.soft 桶里，Scope.__exit__ 时统一抛出）。这里只验证「可用且通过时不记录失败」；
    # 「失败不立即中断 + 汇总抛出」的专项断言见 Phase 4 的软断言测试。
    scope.soft.clear()
    check.soft(view.title, desc="软断言可用性验证").to_be_visible()
    assert len(scope.soft) == 0, "软断言通过时不应记录失败"


# ══════════════════════════════════════════════════════════════════════════
# H5 retry 解决「点击已发出但未生效」
# ══════════════════════════════════════════════════════════════════════════
def test_h5_bare_click_does_not_take_effect(scope, view):
    """H5 对照组：点完之后立刻判定 —— 弹窗还没出现（这就是那 348 处 sleep 的真正用途）。"""
    view.open_btn.click()
    assert view.dialog.is_visible() is False, "400ms 延迟内，裸 click 之后看不到弹窗"
    assert view.open_count.text == "1"
    # 断言侧能等（check 自带等待），因此「等待」与「重试动作」是两件事
    check(view.dialog).to_be_visible()
    assert view.open_count.text == "1", "check 只等待，不重复执行动作"


def test_h5_retry_solves_late_effect(scope, view):
    """H5 实验组：包进 ``scope.retry`` 之后通过，且动作只执行了一次。"""
    scope.retry(view.open_btn.click, until=view.dialog.is_visible, attempts=3, interval=0.5)
    check(view.dialog).to_be_visible()
    assert view.open_count.text == "1", "先判后做：第 2 次尝试前条件已成立，不再点击"

    trace = scope.retry_records[-1]
    assert trace.satisfied is True and trace.executed == 1

    # 第二段延迟：点「确定」后 200ms 才移除弹窗
    scope.retry(view.confirm.click, until=view.dialog.is_hidden, attempts=3, interval=0.5)
    check(view.dialog).to_be_hidden()
    assert view.confirm_count.text == "1"

    # 行为完全对应旧包 exchange_dialog_page.py:156 的 6 次手写循环
    verbose = scope.retry(
        view.open_btn.click,
        until=lambda: view.open_count.text != "1",
        attempts=2,
        interval=0.1,
        desc="演示显式描述",
    )
    assert verbose is not None


def test_h5_retry_exhausted_reports_trace(scope, view):
    """H5 的失败侧：条件永不成立时给出「执行了几次、为什么」，而不是一句超时。"""
    from ui_ops.errors import RetryExhausted

    with pytest.raises(RetryExhausted) as info:
        scope.retry(
            lambda: view.title.text,
            until=lambda: False,
            attempts=2,
            interval=0.05,
            desc="演示用：条件永不成立",
        )
    error = info.value
    assert error.executed == 2
    assert error.desc == "演示用：条件永不成立"
    assert len(error.trace) == 2


# ══════════════════════════════════════════════════════════════════════════
# 其余等待出口与资源释放
# ══════════════════════════════════════════════════════════════════════════
def test_settle_waits_for_condition(scope, view):
    """``settle``：唯一允许轮询的出口，``desc`` 必填。"""
    view.open_btn.click()
    scope.settle(lambda: view.dialog.is_visible(), desc="弹窗出现", timeout=5)
    check(view.dialog).to_be_visible()

    with pytest.raises(TimeoutExceeded):
        scope.settle(lambda: False, desc="永不成立的条件", timeout=0.3)

    with pytest.raises(TypeError):
        scope.settle(lambda: True)  # type: ignore[call-arg]


def test_track_captures_business_request(scope, view):
    """``track``：拿到响应对象直接断言，替代「先挂钩子再 sleep」。"""
    with scope.track("POST", "/api/ping") as response:
        view.ping_btn.click()
    assert response.status == 200
    assert response.method == "POST"
    assert response.json()["code"] == 0
    assert "/api/ping" in response.url
    check(view.ping_result).to_have_text("0")

    # 谓词不匹配时必须超时，而不是静默返回一个不相干的响应
    with pytest.raises(TimeoutExceeded):
        with scope.track("GET", "/api/never", timeout=0.3):
            view.ping_btn.click()


def test_pause_requires_reason_and_is_audited(scope):
    """``pause`` 是唯一允许 sleep 的出口，且必须自证理由。"""
    with pytest.raises(TypeError):
        scope.pause(0.01)  # type: ignore[call-arg]

    started = time.monotonic()
    scope.pause(0.2, reason="等第三方动画（夹具里确无状态可查）")
    assert time.monotonic() - started >= 0.15, "Windows 定时器有粒度，留出余量只断言「真的等了」"
    assert scope.pauses[-1].reason.startswith("等第三方动画")
    assert scope.pauses[-1].location.endswith(".py:") is False  # file:line 形式的定位


def test_scope_errors_when_no_page_left(scope, view):
    """没有存活页面时 ``scope.page`` 必须明确报错，而不是返回一个死页面。"""
    scope.close_current()
    assert scope.alive_pages == []
    with pytest.raises(ScopeError):
        _ = scope.page


def test_route_template_is_formatted(scope):
    """``route`` 里的 ``{param}`` 占位符按 ``scope.goto(View, **params)`` 格式化。"""

    class SecondSliceView(View):
        route = "/slice{index}.html"
        marker = L.css("#title")

    view = scope.goto(SecondSliceView, index=2)
    check(view.marker).to_have_text("切片 B")
    assert scope.page.url().endswith("slice2.html")

    # 未声明 route 的 View 不能导航（但可以绑定当前页）
    class NoRouteView(View):
        title = L.css("#title")

    with pytest.raises(ScopeError):
        scope.goto(NoRouteView)
    assert scope.view(NoRouteView).title.text == "切片 B"

    # 既不是 View 子类的东西也不能被当成 View
    with pytest.raises(ScopeError):
        scope.view(dict)  # type: ignore[arg-type]


def test_resource_stack_releases_in_reverse_order():
    """资源栈：逆序释放、按 owner 分层、单个失败不影响其余。"""
    released: list[str] = []

    class Resource:
        def __init__(self, name: str) -> None:
            self.name = name

        def close(self) -> None:
            released.append(self.name)

    stack = ResourceStack()
    stack.open(lambda: Resource("engine"), owner="engine")
    stack.open(lambda: Resource("context"), owner="scope#1")
    stack.open(lambda: Resource("page"), owner="scope#1")
    assert stack.owners == ("engine", "scope#1")

    assert stack.close_own("scope#1") == 2
    assert released == ["page", "context"], "必须逆序释放"
    assert stack.owners == ("engine",)
    assert stack.close_all() == 1
    assert released == ["page", "context", "engine"]

    # 单个资源释放失败不中断其余
    class Broken:
        def close(self) -> None:
            raise RuntimeError("释放失败")

    stack = ResourceStack()
    stack.open(lambda: Broken(), owner="engine")
    stack.open(lambda: Resource("after-broken"), owner="engine")
    assert stack.close_all() == 2
    assert released[-1] == "after-broken"


def test_interleaved_owners_release_independently():
    """交错 owner 的释放：两个 context 的页面在栈里是交错的，各自只释放自己的。

    这正是文档伪代码（「弹出栈顶连续属于该 owner 的那一段」）会静默失效的场景：
    ``[ctxA, pageA, ctxB, pageB]`` 里关闭 ctxA 时栈顶是 ctxB 的资源。
    """
    released: list[str] = []

    class Resource:
        def __init__(self, name: str) -> None:
            self.name = name

        def close(self) -> None:
            released.append(self.name)

    stack = ResourceStack()
    stack.register(Resource("ctxA"), owner="engine")
    stack.register(Resource("pageA"), owner="scope#1")
    stack.register(Resource("ctxB"), owner="engine")
    stack.register(Resource("pageB"), owner="scope#2")

    assert stack.close_own("scope#1") == 1
    assert released == ["pageA"], "只应释放 scope#1 自己的页面"
    assert stack.owners == ("engine", "scope#2")


def test_two_scopes_release_independently(engine):
    """两个作用域（两个 context）互不干扰地释放——多身份场景的基础保证。"""
    first = Scope.open(engine, identity="admin")
    second = first.new_scope(identity="guest")

    assert first.identity == "admin" and second.identity == "guest"
    first.ensure_page()
    second.ensure_page()
    assert len(engine.stack.owners) == 3  # engine + 两个 scope

    first.close()
    assert second.alive_pages, "关掉第一个作用域不应影响第二个"
    assert engine.owner in engine.stack.owners

    second.close()
    assert engine.stack.owners == (engine.owner,)


def test_resource_stack_releases_on_exception(monkeypatch):
    """异常路径也要释放资源：``Scope.__exit__`` 关 context，``Engine.shutdown`` 逆序关浏览器。"""
    install_fake_playwright(monkeypatch, FakePlaywright())
    engine = Engine(EngineOptions(timeouts=Timeouts(shutdown_grace=0)))
    engine.start()
    assert engine.started

    scope = Scope.open(engine)
    scope.ensure_page()
    assert engine.stack.owners == (engine.owner, "scope#1")

    with pytest.raises(RuntimeError):
        with scope:
            raise RuntimeError("用例体失败")

    # scope 层已释放干净，engine 层仍在（不跨层代管）
    assert engine.stack.owners == (engine.owner,)
    # 栈里只剩引擎层自己的两件资源：驱动适配器 + 浏览器。
    # （Phase 2 起 Context.close() 会把句柄从栈里摘掉，因此关闭过的 context 不再留在栈里；
    #  驱动也从裸对象换成了 Driver 适配器——裸驱动只有 stop() 没有 close()，
    #  资源栈会静默跳过它，见 PHASE2_FINDINGS.md）
    assert [kind for _, kind in engine.stack.entries] == ["Driver", "FakeBrowser"]

    engine.shutdown()
    assert len(engine.stack) == 0
    assert not engine.started


def test_engine_start_failure_rolls_back(monkeypatch):
    """引擎启动失败必须回滚已经登记的资源，不留半成品状态。

    Phase 2 起公开 API 只抛框架异常：``Engine.start()`` 抛 :class:`EngineError`，
    原始引擎异常保留在 ``__cause__`` 里（决策 5：翻译一律 ``raise ... from err``，
    绝不丢失原始诊断）。因此这条断言同时检查「类型归一到框架语言」与「原因可追溯」。
    """
    from ui_ops.errors import EngineError

    fake = FakePlaywright()
    fake.chromium.launch_error = PlaywrightError("Executable doesn't exist")
    install_fake_playwright(monkeypatch, fake)

    engine = Engine(EngineOptions(timeouts=Timeouts(shutdown_grace=0)))
    with pytest.raises(EngineError) as info:
        engine.start()
    assert isinstance(info.value.__cause__, PlaywrightError), "原始异常必须保留在 __cause__"
    assert "Executable doesn't exist" in str(info.value)
    assert len(engine.stack) == 0, "启动失败后资源栈必须是空的"
    assert not engine.started

    # 引擎未启动时创建 context 要明确报错
    with pytest.raises(EngineError):
        engine.new_context()

    # 连接类策略缺 endpoint 时必须是装配期错误，而不是静默按 launch 处理
    from ui_ops.errors import ConfigError

    with pytest.raises(ConfigError):
        Engine(EngineOptions(strategy="cdp")).start()

    # 未知策略名同样在装配期被拒绝
    with pytest.raises(ValueError):
        EngineOptions(strategy="selenium")
