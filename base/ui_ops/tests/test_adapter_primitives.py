"""Phase 3 回归：adapter 原语完整化 + ``scope.retry`` / ``scope.pause`` 的九条要求。

对应 ``doc/tasks/phase-3-adapter-scope.md`` 第三节的清单
（``test_resolve_*`` … ``test_pause_requires_reason``）。

两类用例分得很清：

* **替身单测**（毫秒级）：异常翻译、严格模式的三种结果、retry 的全部不变量、原语返回值。
  这些正是「真实浏览器上很难稳定构造」的场景（0 匹配 / 多匹配 / 瞬时异常 / 白名单外异常）；
* **真实浏览器用例**：只有在真实 DOM 上才说得清的语义——frame 链、可见性收窄、
  逐字输入与按键事件的差别、拖拽、上传、以及 ``settle`` 的引擎往返。

刻意没有为了变绿而降低断言强度：例如 ``test_retry_rejects_positional_args`` 断言的是
「意图 5 次 → 会静默变成 ``click(force=5)``」这类误绑**必须报错**，
而不是「反正没抛异常就行」。
"""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Any

import pytest
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from ui_ops import Element, L, Locator, View, check
from ui_ops.adapter import actions, expectations, locator as locator_module, translate, waits
from ui_ops.adapter.translate import MatchInfo, OpContext
from ui_ops.errors import (
    ConfigError,
    FrameworkError,
    RetryExhausted,
    TargetAmbiguous,
    TargetDetached,
    TargetNotActionable,
    TargetNotMatched,
    TimeoutExceeded,
)
from ui_ops.scope.retry import SKIPPED

TESTS_DIR = Path(__file__).resolve().parent
PACKAGE_DIR = TESTS_DIR.parent / "ui_ops"


# ══════════════════════════════════════════════════════════════════════════
# View 契约
# ══════════════════════════════════════════════════════════════════════════
class PrimitiveView(View):
    """替身页面的契约：几个元素足够覆盖 adapter 的全部原语。"""

    btn = L.css("#btn").desc("按钮")
    panel = L.css("#panel").desc("面板")
    field = L.css("#field").desc("输入框")
    frame_text = L.css("#inside").frame("#frame").desc("iframe 内部文本")


class Phase3View(View):
    """真实夹具 ``phase3.html`` 的契约。"""

    route = "/phase3.html"

    title = L.css("#title").desc("标题")
    typed = L.css("#typed").desc("逐字输入框")
    typed_events = L.css("#typed_events").desc("输入事件计数")
    focus_a = L.css("#focus_a").desc("焦点 A")
    focus_b = L.css("#focus_b").desc("焦点 B")
    focus_state = L.css("#focus_state").desc("焦点状态")
    opts = L.css("li.opt").many().desc("选项集合")
    role_items = L.role("listitem").desc("角色项（非 CSS 基：visible 收窄不支持）")
    drag_src = L.css("#drag_src").desc("拖拽源")
    drag_dst = L.css("#drag_dst").desc("拖拽落点")
    drag_state = L.css("#drag_state").desc("拖拽状态")
    upload = L.css("#upload").desc("上传控件")
    checkbox = L.css("#cb").desc("勾选框")
    select = L.css("#sel").desc("下拉框")
    add_rows = L.css("#add_rows").desc("出现 3 行")
    rows = L.css("#rows_host .row").many().desc("动态行")
    download_link = L.css("#dl").desc("下载链接")
    frame_text = L.css("#inside").frame("#frame").desc("iframe 内部文本")

    def drag(self) -> None:
        """意图方法：把源拖到落点。"""
        self.drag_src.drag_to(self.drag_dst)


@pytest.fixture
def view(fake_scope) -> PrimitiveView:
    """绑定到替身作用域的 View（默认 ``#btn`` 命中 1 个、``#panel`` 隐藏）。"""
    fake_scope.raw.pages[0].setup_locator("#btn", matches=1)
    fake_scope.raw.pages[0].setup_locator("#panel", matches=1, visible=False)
    return PrimitiveView(fake_scope.scope)


# ══════════════════════════════════════════════════════════════════════════
# 3.1 定位解析：三种匹配结果可区分 + frame 链 + 元数据
# ══════════════════════════════════════════════════════════════════════════
def test_resolve_single_match(fake_scope, view):
    """恰好 1 个匹配：正常返回，且元数据（selector / desc）一路带到底。"""
    raw = locator_module.resolve(fake_scope.raw.pages[0], view.btn.spec)
    assert raw.count() == 1
    assert view.btn.spec.selector_text() == "css=#btn"
    assert view.btn.desc == "按钮"
    assert view.btn.selector == "css=#btn"
    view.btn.click()
    assert fake_scope.log.count("click", target="page1:#btn") == 1


def test_resolve_zero_match_raises_not_matched(fake_scope, view):
    """0 个匹配 → ``TargetNotMatched``（明确告知「页面上没有」，而不是一句超时）。"""
    fake_scope.raw.pages[0].setup_locator("#btn", matches=0)
    with pytest.raises(TargetNotMatched) as info:
        view.btn.click(timeout=0.2)
    error = info.value
    assert error.matches == 0
    assert error.selector == "css=#btn"
    assert isinstance(error.__cause__, PlaywrightTimeoutError)


def test_resolve_multi_match_raises_ambiguous(fake_scope, view):
    """多个匹配 → ``TargetAmbiguous``，且**携带匹配数**（旧包用 .first 把这个信息丢了）。"""
    fake_scope.raw.pages[0].setup_locator("#btn", matches=3)
    with pytest.raises(TargetAmbiguous) as info:
        view.btn.click()
    error = info.value
    assert error.matches == 3
    assert "3" in str(error)
    # 读值同样严格：不是只有动作才做唯一性检查
    with pytest.raises(TargetAmbiguous):
        _ = view.btn.text


def test_resolve_frame_chain(fake_scope, view):
    """frame 链是 resolver 的一段：``L.css(...).frame(sel)`` 逐段下钻，次序可断言。

    P0 起帧链元素是 :class:`~ui_ops.adapter.locator.FrameSpec`（不再是裸字符串），
    因此这里断言**文本形式**而不是内部值：``frame_chain_text()`` 才是对外的稳定契约
    （``errors`` / ``evidence`` 消费的就是它）。
    """
    assert view.frame_text.spec.frame_chain_text() == ("#frame",)
    # 字符串写法仍然被规范化成 FrameSpec（向后兼容）
    assert view.frame_text.spec.frames[0].selector == "#frame"
    fake_scope.log.reset()
    raw = locator_module.resolve(fake_scope.raw.pages[0], view.frame_text.spec)
    assert raw is not None
    assert fake_scope.log.names() == ["frame_locator", "locator"], fake_scope.log.names()
    frame_call = fake_scope.log.calls[0]
    assert frame_call[2] == ("#frame",)
    assert "#inside" in view.frame_text.selector


# ══════════════════════════════════════════════════════════════════════════
# 3.2 / 3.3 adapter 原语：返回值、参数单位、覆盖完整
# ══════════════════════════════════════════════════════════════════════════
def test_action_returns_match_info(fake_scope, view):
    """操作原语返回匹配信息（任务 3.2）：动作 / 定位器 / 匹配数 / 耗时。"""
    raw = locator_module.resolve(fake_scope.raw.pages[0], view.btn.spec)
    ctx = OpContext(action="click", selector=view.btn.selector, url="about:blank", timeout=1.0, locator=raw)
    info = actions.click(raw, ctx)
    assert isinstance(info, MatchInfo)
    assert info.action == "click"
    assert info.selector == "css=#btn"
    assert info.matches == 1, "matches 惰性求值：访问时才问引擎"
    assert info.elapsed >= 0.0
    assert "click" in info.describe() and "css=#btn" in info.describe()

    # 多个匹配时也数得出来（count() 不走严格模式）——这正是排查定位器最关键的信息
    fake_scope.raw.pages[0].setup_locator("#btn", matches=3)
    multi_raw = locator_module.resolve(fake_scope.raw.pages[0], view.btn.spec)
    multi = MatchInfo(action="click", selector="css=#btn", locator=multi_raw)
    assert multi.matches == 3
    # 没有原生 Locator 时（纯数据构造）数不出来，返回 None 而不是抛异常
    assert MatchInfo(action="click", selector="css=#btn").matches is None


def test_actions_cover_documented_primitives():
    """文档 03 篇第四节列的交互原语，adapter 必须一个不少（缺一个就是静默的功能缺口）。"""
    documented = (
        "click",
        "dblclick",
        "right_click",
        "hover",
        "fill",
        "clear",
        "press",
        "press_sequentially",
        "check",
        "uncheck",
        "select_option",
        "set_input_files",
        "drag_to",
        "scroll_into_view",
        "focus",
        "blur",
    )
    missing = [name for name in documented if not callable(getattr(actions, name, None))]
    assert not missing, f"adapter.actions 缺少这些原语：{missing}"
    assert "press_sequentially" in actions.__all__ and "drag_to" in actions.__all__


def test_translate_preserves_cause(fake_scope, view):
    """翻译一律 ``raise ... from err``：``__cause__`` 必须是**原始引擎异常对象**。

    旧包 ``handle_element_error`` 的 ``type(e)(msg)`` 重建手法会丢掉它的自有属性。
    """
    original = PlaywrightError("Element is not attached to the DOM")
    fake_scope.raw.pages[0].setup_locator("#btn", matches=1, raise_on={"click": original})
    with pytest.raises(TargetDetached) as info:
        view.btn.click()
    assert info.value.__cause__ is original


def test_translate_pointer_events_is_not_actionable():
    """被遮挡 → ``TargetNotActionable``（瞬时白名单：``retry`` 默认会重试它）。"""
    ctx = OpContext(action="click", selector="css=#btn", timeout=15.0)
    err = translate.translate(
        PlaywrightError(
            "locator.click: Timeout 15000ms exceeded.\n"
            " - <div class=mask>…</div> from <div id=app>…</div> subtree intercepts pointer events"
        ),
        ctx,
    )
    assert isinstance(err, TargetNotActionable)
    assert "遮挡" in str(err)


def test_translate_timeout_is_timeout_exceeded():
    """超时（匹配数 > 0）→ ``TimeoutExceeded``；0 匹配才是 ``TargetNotMatched``。"""
    ctx = OpContext(action="click", selector="css=#btn", timeout=15.0, matches=1)
    err = translate.translate(PlaywrightTimeoutError("Timeout 15000ms exceeded."), ctx)
    assert isinstance(err, TimeoutExceeded)
    assert err.matches == 1
    zero = translate.translate(
        PlaywrightTimeoutError("Timeout 15000ms exceeded."), ctx.with_matches(0)
    )
    assert isinstance(zero, TargetNotMatched)


def test_translate_closed_page_is_engine_error():
    """页面已被关闭 → ``EngineError``：那是生命周期问题，不是元素问题。"""
    from ui_ops.errors import EngineError

    ctx = OpContext(action="click", selector="css=#btn", timeout=1.0)
    err = translate.translate(
        PlaywrightError("Target page, context or browser has been closed"), ctx
    )
    assert isinstance(err, EngineError)


def test_translate_covers_every_error_class():
    """``errors.py`` 里每个异常要么进翻译出口，要么显式归类为框架自身语义。

    这条守护的语义是：**不允许出现「定义了但没人抛、也没人说明」的异常类**——
    那正是「异常层次看起来完整、实际是装饰」的失效模式。
    """
    from ui_ops import errors

    declared = set(errors.__all__)
    covered = {cls.__name__ for cls in translate.TRANSLATED} | {
        cls.__name__ for cls in translate.FRAMEWORK_ORIGIN
    }
    # FrameworkError 既是翻译透传的出口，也是其余异常的基类，单独说明即可
    missing = declared - covered
    assert not missing, f"这些异常既不在 TRANSLATED 也不在 FRAMEWORK_ORIGIN：{sorted(missing)}"
    for cls in translate.TRANSLATED:
        assert issubclass(cls, FrameworkError)


def test_no_type_error_rebuild_in_package():
    """旧包的 ``type(e)(msg)`` 重建手法在包内必须**一处都没有**（任务 3.6）。"""
    offenders: list[str] = []
    for path in sorted(PACKAGE_DIR.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if (
                isinstance(func, ast.Call)
                and isinstance(func.func, ast.Name)
                and func.func.id == "type"
            ):
                offenders.append(f"{path.relative_to(PACKAGE_DIR)}:{node.lineno}")
    assert not offenders, f"这些地方在重建异常（会丢 __cause__）：{offenders}"


def test_only_one_ms_conversion_point():
    """秒→毫秒换算唯一（与 ``test_skeleton`` 的同源断言；这里额外验证原语真的用了它）。"""
    from ui_ops import units

    assert translate.ms is units.ms
    fake = units.ms
    assert fake(0.5) == 500 and fake(None) is None


def test_waits_accept_seconds(fake_scope, view):
    """等待原语一律以**秒**为参数（换算只发生在 ``ms`` 里）。"""
    view.btn.wait_until_visible(timeout=0.05)
    recorded = fake_scope.log.calls[-1]
    assert recorded[1] == "wait_for"
    assert recorded[3]["timeout"] == 50, f"0.05 秒应换算成 50 毫秒，实际 {recorded[3]}"

    # 页面级等待（Phase 3 新增）：wait_for_url / wait_for_load_state
    raw_page = fake_scope.raw.pages[0]
    ctx = OpContext(action="idle", timeout=0.5)
    waits.wait_for_url(raw_page, ctx, lambda url: True)
    waits.wait_for_load_state(raw_page, ctx, "networkidle")
    assert fake_scope.log.calls[-2][3]["timeout"] == 500
    assert fake_scope.log.calls[-1][2] == ("networkidle",)
    assert fake_scope.log.calls[-1][3]["timeout"] == 500

    # 元素一直不可见 → 超时翻译成框架异常
    fake_scope.raw.pages[0].setup_locator("#btn", matches=1, visible=False)
    with pytest.raises(TimeoutExceeded):
        view.btn.wait_until_visible(timeout=0.05)


def test_expectations_is_only_expect_caller():
    """全包只有 ``adapter/expectations.py`` 调用 Playwright 的 ``expect()``（任务 3.4）。"""
    offenders: list[str] = []
    for path in sorted(PACKAGE_DIR.rglob("*.py")):
        relative = path.relative_to(PACKAGE_DIR)
        if relative.parts == ("adapter", "expectations.py"):
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    if alias.name == "expect":
                        offenders.append(f"{relative}:{node.lineno} 导入了 expect")
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                if node.func.id == "expect":
                    offenders.append(f"{relative}:{node.lineno} 调用了 expect()")
    assert not offenders, f"断言原语必须只有一处出口：{offenders}"


def test_expectations_report_matches_on_failure(fake_scope, view):
    """断言失败时给出上下文与匹配数（``ExpectationError`` 的 selector / matches）。"""
    # 先验证真实浏览器上的语义由 test_vertical_slice 覆盖；这里只验证失败消息的上下文拼装
    error = expectations._failure(
        "to_have_text",
        ("不存在的文案",),
        AssertionError("expected text"),
        OpContext(action="check", selector="css=#btn", url="about:blank", matches=1, frame_chain=("#f",)),
        "按钮文案",
    )
    assert "按钮文案" in str(error)
    assert error.selector == "css=#btn"
    assert error.matches == 1
    assert error.frame_chain == ("#f",)


# ══════════════════════════════════════════════════════════════════════════
# 3.10c retry：十一条不变量（任务表 11a ~ 11p）
# ══════════════════════════════════════════════════════════════════════════
def test_retry_requires_until(fake_scope, view):
    """11a：``until`` 是必填参数，省略即 ``TypeError``（没有后置条件的重试就是 sleep 换皮）。"""
    with pytest.raises(TypeError):
        fake_scope.scope.retry(view.btn.click)  # type: ignore[call-arg]


def test_retry_desc_is_optional(fake_scope, view):
    """11b：``desc`` 可省略（与 ``pause(reason=)`` 的必填形成对照：前者鼓励，后者是坏味道）。"""
    fake_scope.scope.retry(view.btn.click, until=lambda: True, desc=None)
    trace = fake_scope.scope.retry_records[-1]
    assert trace.desc, "省略 desc 时必须自动推导出一个可读描述，而不是留空"
    assert "按钮" in trace.desc or ":" in trace.desc  # 元素元数据或 file:line 兜底


def test_retry_desc_derived_from_element_metadata(fake_scope, view):
    """11b2：传绑定方法时从 ``__self__.desc``（Element 元数据）推导出可读描述。"""
    fake_scope.raw.pages[0].setup_locator(
        "#panel",
        matches=1,
        visible=False,
        effects={"click": lambda locator: fake_scope.raw.pages[0].setup_locator("#panel", visible=True)},
    )
    fake_scope.scope.retry(view.panel.click, until=view.panel.is_visible, attempts=2, interval=0)
    desc = fake_scope.scope.retry_records[-1].desc
    assert "按钮" not in desc
    assert "面板" in desc and "click" in desc and "is_visible" in desc


def test_retry_desc_falls_back_to_call_site(fake_scope, view):
    """11b3：传 lambda 时退化为 ``file:line``，不报错。"""
    fake_scope.scope.retry(lambda: 1, until=lambda: True)
    desc = fake_scope.scope.retry_records[-1].desc
    assert re.fullmatch(r"test_adapter_primitives\.py:\d+", desc), desc


def test_retry_checks_condition_before_acting(fake_scope, view):
    """11c：**先判后做**——条件进入时已成立，动作执行 0 次。"""
    result = fake_scope.scope.retry(view.btn.click, until=lambda: True)
    assert fake_scope.log.count("click") == 0
    # 绑定方法 → 返回接收者（Element），链式继续可用
    assert isinstance(result, Element) and result.desc == "按钮"
    assert result.fill("x") is result


def test_retry_records_zero_action_when_skipped(fake_scope, view):
    """11c2：0 次执行这一事实记入证据，不静默（lambda 形态拿不到接收者 → ``SKIPPED``）。"""
    result = fake_scope.scope.retry(lambda: "不该被执行", until=lambda: True)
    assert result is SKIPPED
    trace = fake_scope.scope.retry_records[-1]
    assert trace.skipped is True and trace.executed == 0
    assert "0 次" in trace.summary()

    trace_element = fake_scope.scope.retry(view.btn.click, until=lambda: True)
    assert isinstance(trace_element, Element)
    assert fake_scope.scope.retry_records[-1].skipped is True


def test_retry_repeats_until_condition_true(fake_scope, view):
    """11d：条件未成立时重复动作，**成立后立即停止**（每次尝试前重判）。"""
    state = {"ready": False}
    fake_scope.raw.pages[0].setup_locator(
        "#btn",
        matches=1,
        effects={"click": lambda locator: state.__setitem__("ready", True)},
    )
    calls: list[int] = []

    def action() -> Element:
        calls.append(1)
        return view.btn.click()

    trace = fake_scope.scope.retry(action, until=lambda: state["ready"], attempts=3, interval=0)
    assert len(calls) == 1, "第 2 次尝试前条件已成立，不应再点"
    assert isinstance(trace, Element)
    assert fake_scope.scope.retry_records[-1].executed == 1


def test_retry_stops_after_attempts_and_raises_retry_exhausted(fake_scope, view):
    """11e：达上限抛 ``RetryExhausted``，并携带尝试轨迹。"""
    with pytest.raises(RetryExhausted) as info:
        fake_scope.scope.retry(lambda: None, until=lambda: False, attempts=4, interval=0)
    error = info.value
    assert error.attempts == 4 and error.executed == 4
    assert len(error.trace) == 4
    assert all(not record.satisfied for record in error.trace)
    assert "4" in str(error)


def test_retry_does_not_wrap_implicitly(fake_scope, view):
    """11f：**绝不隐式自动重试**——不显式调用 ``retry`` 时 ``click()`` 只执行一次。

    这是最危险的一条：提交 / 删除 / 发送类动作被自动重试就是重复提交。
    """
    errors: list[BaseException] = [TargetNotActionable("被遮挡", selector="#btn")]
    fake_scope.raw.pages[0].setup_locator("#btn", matches=1, raise_on={"click": errors})
    with pytest.raises(TargetNotActionable):
        view.btn.click()
    assert errors == [], "瞬时异常必须直接抛给调用方，而不是被静默重试"
    assert fake_scope.log.count("click", target="page1:#btn") == 0

    # 动作级糖（click_until）也**不存在**：形态 B 会让「随手加重试」变成零成本
    assert not hasattr(Element, "click_until")
    assert not hasattr(Element, "fill_until")


def test_retry_returns_action_result(fake_scope, view):
    """11g：返回 ``action()`` 的返回值（交互方法 ``return self``，链式自然延续）。"""
    fake_scope.raw.pages[0].setup_locator(
        "#panel",
        matches=1,
        visible=False,
        effects={"click": lambda locator: fake_scope.raw.pages[0].setup_locator("#panel", visible=True)},
    )
    result = fake_scope.scope.retry(view.panel.click, until=view.panel.is_visible, attempts=2, interval=0)
    assert isinstance(result, Element) and result.desc == "面板"


def test_retry_accepts_bound_element_predicate(fake_scope, view):
    """11h：``until`` 可直接传 Element 的瞬时判定方法（``dialog.is_hidden``），无需 lambda。"""
    fake_scope.raw.pages[0].setup_locator("#panel", matches=0)  # is_hidden 包含「元素不存在」
    assert view.panel.is_hidden() is True
    fake_scope.scope.retry(lambda: None, until=view.panel.is_hidden)
    assert fake_scope.scope.retry_records[-1].skipped is True


def test_retry_retries_transient_exception(fake_scope, view):
    """11i：瞬时白名单（``TargetDetached`` / ``TargetNotActionable``）触发重试。"""
    errors: list[BaseException] = [
        TargetDetached("被重渲染替换", selector="#btn"),
        TargetNotActionable("暂时不可点", selector="#btn"),
    ]
    state = {"ready": False}
    fake_scope.raw.pages[0].setup_locator(
        "#btn",
        matches=1,
        raise_on={"click": errors},
        effects={"click": lambda locator: state.__setitem__("ready", True)},
    )
    fake_scope.scope.retry(view.btn.click, until=lambda: state["ready"], attempts=3, interval=0)
    assert errors == [], "两个瞬时异常都应被消费（即被重试了两次）"


def test_retry_does_not_retry_timeout_exceeded(fake_scope, view):
    """11j：``TimeoutExceeded`` 立即抛出——否则 15 秒会变成 90 秒。"""
    fake_scope.raw.pages[0].setup_locator(
        "#btn", matches=1, raise_on={"click": PlaywrightTimeoutError("Timeout 15000ms exceeded.")}
    )
    calls: list[int] = []

    def action() -> None:
        calls.append(1)
        view.btn.click()

    with pytest.raises(TimeoutExceeded):
        fake_scope.scope.retry(action, until=lambda: False, attempts=3, interval=0)
    assert len(calls) == 1


def test_retry_does_not_retry_type_error(fake_scope, view):
    """11k：``TypeError``（代码 bug）立即暴露，不被重试掩盖。"""
    calls: list[int] = []

    def action() -> None:
        calls.append(1)
        raise TypeError("参数写错了")

    with pytest.raises(TypeError):
        fake_scope.scope.retry(action, until=lambda: False, attempts=3, interval=0)
    assert len(calls) == 1


def test_retry_on_error_extends_whitelist(fake_scope, view):
    """11l：``on_error=`` 显式扩大重试范围（不靠猜）。"""
    page = fake_scope.raw.pages[0]
    state = {"ready": False}

    errors: list[BaseException] = [ValueError("偶发")]
    page.setup_locator("#btn", matches=1, raise_on={"click": errors})
    with pytest.raises(ValueError):
        fake_scope.scope.retry(view.btn.click, until=lambda: state["ready"], attempts=3, interval=0)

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

    with pytest.raises(TypeError):
        fake_scope.scope.retry(view.btn.click, until=lambda: False, on_error=BaseException)


def test_retry_rejects_positional_args(fake_scope, view):
    """11m：**不提供 ``*args`` 透传**——``retry(click, 5)`` 必须报错。

    真正的危险是「5 被静默绑成 ``force``」：``click(force=False, timeout=15, **kwargs)``
    的第一个位置参数就是 ``force``，于是「重试 5 次」变成「强制点击一次」，不报错还改了行为。
    """
    with pytest.raises(TypeError):
        fake_scope.scope.retry(view.btn.click, 5)  # type: ignore[misc]
    # 参数一个都不许位置传：attempts 也只能用关键字
    with pytest.raises(TypeError):
        fake_scope.scope.retry(view.btn.click, view.panel.is_visible)  # type: ignore[misc]


def test_retry_records_attempt_trace_in_evidence(fake_scope, view):
    """11n：每次尝试的后置条件结果进证据包（失败时可见「点了 N 次、当时条件如何」）。"""
    fake_scope.raw.pages[0].setup_locator("#btn", matches=1)
    with pytest.raises(RetryExhausted) as info:
        fake_scope.scope.retry(view.btn.click, until=view.panel.is_visible, attempts=3, interval=0)
    trace = fake_scope.scope.retry_records[-1]
    assert [record.executed for record in trace.records] == [True, True, True]
    assert [record.satisfied for record in trace.records] == [False, False, False]
    assert trace.attempt is None and trace.satisfied is False
    assert [record.index for record in trace.records] == [1, 2, 3]
    # 同一个轨迹也挂在异常上（两处证据指向同一份记录）
    assert len(info.value.trace) == 3


def test_retry_success_reports_attempt_number(fake_scope, view):
    """11o：第 N 次才生效时报告标注 N（让高频重试暴露出来，而不是「用例终于过了」）。"""
    state = {"clicks": 0}

    def effect(locator: Any) -> None:
        state["clicks"] += 1
        if state["clicks"] >= 2:
            fake_scope.raw.pages[0].setup_locator("#panel", visible=True)

    fake_scope.raw.pages[0].setup_locator("#panel", matches=1, visible=False)
    fake_scope.raw.pages[0].setup_locator("#panel_trigger", matches=1, effects={"click": effect})
    trigger = Element(fake_scope.scope, L.css("#panel_trigger").desc("触发按钮").spec)
    fake_scope.scope.retry(trigger.click, until=view.panel.is_visible, attempts=3, interval=0)
    trace = fake_scope.scope.retry_records[-1]
    assert trace.attempt == 2 and trace.executed == 2
    assert "第 2 次才生效" in trace.summary()


def test_pause_requires_reason(fake_scope):
    """11p：``pause`` 的 ``reason`` 必填（与 ``retry`` 的 ``desc`` 可选形成对照）。"""
    with pytest.raises(TypeError):
        fake_scope.scope.pause(0.01)  # type: ignore[call-arg]
    fake_scope.scope.pause(0.01, reason="等第三方动画（确无状态可查）")
    assert fake_scope.scope.pauses[-1].reason.startswith("等第三方动画")
    assert re.search(r":\d+$", fake_scope.scope.pauses[-1].location)


# ══════════════════════════════════════════════════════════════════════════
# 真实浏览器：只有真实 DOM 说得清的语义
# ══════════════════════════════════════════════════════════════════════════
@pytest.fixture
def phase3(scope) -> Phase3View:
    """导航到真实夹具 ``phase3.html``。"""
    return scope.goto(Phase3View)


def test_frame_chain_real_browser(scope, phase3):
    """frame 链在真实 iframe 上成立（``L.css(...).frame(sel)``）。"""
    assert phase3.frame_text.spec.frame_chain_text() == ("#frame",)
    check(phase3.frame_text).to_have_text("iframe 内部文本")
    phase3.frame_text.click()


def test_where_visible_narrows_real_browser(scope, phase3):
    """``where(visible=...)`` 在真实 DOM 上按可见性收窄；非 CSS 基选择器明确报错。

    历史：Playwright 1.48 的 ``Locator.filter()`` **没有** ``visible`` 参数，
    因此实现方式是给 CSS 基选择器追加 ``:visible`` / ``:not(:visible)``。
    """
    assert phase3.opts.count == 3
    assert phase3.opts.where(visible=True).count == 2
    assert phase3.opts.where(visible=False).count == 1
    assert phase3.opts.where(visible=True).texts == ["可见 A", "可见 C"]

    with pytest.raises(ConfigError):
        phase3.role_items.where(visible=True), "非 CSS 基选择器不能追加 :visible，必须报错"
    with pytest.raises(ConfigError):
        phase3.opts.where()


def test_press_sequentially_fires_input_events_real_browser(scope, phase3):
    """``press_sequentially`` 真的发出按键事件（``fill`` 不触发 input 事件）。"""
    assert phase3.typed_events.text == "0"
    phase3.typed.press_sequentially("abc")
    assert phase3.typed.value == "abc"
    assert int(phase3.typed_events.text) >= 3, "逐字输入应触发 input 事件"

    phase3.typed.fill("xyz")  # fill 直接设值
    assert phase3.typed.value == "xyz"


def test_focus_and_blur_real_browser(scope, phase3):
    """焦点原语：``focus`` / ``blur`` 在真实页面上真的改变了焦点状态。"""
    phase3.focus_a.focus()
    check(phase3.focus_state).to_have_text("focused:focus_a")
    phase3.focus_b.focus()
    check(phase3.focus_state).to_have_text("focused:focus_b")
    assert phase3.focus_b.blur() is not None
    check(phase3.focus_state).to_have_text("blurred:focus_b")


def test_drag_to_real_browser(scope, phase3):
    """拖拽原语在真实页面上的落点生效（目标由 Element 声明，解析同一条链）。"""
    assert phase3.drag_state.text == "idle"
    phase3.drag_src.drag_to(phase3.drag_dst)
    check(phase3.drag_state).to_have_text("dropped")


def test_upload_and_select_real_browser(scope, phase3, tmp_path):
    """文件上传、下拉选择、勾选在真实页面上生效。"""
    target = tmp_path / "上传样例.txt"
    target.write_text("阶段三上传内容", encoding="utf-8")
    phase3.upload.upload(str(target))
    assert phase3.upload.value, "file input 的 value 应指向已选文件"

    phase3.select.select_option("two")
    assert phase3.select.value == "two"
    phase3.checkbox.check()
    assert phase3.checkbox.is_checked() is True
    phase3.checkbox.uncheck()
    assert phase3.checkbox.is_checked() is False


def test_settle_uses_engine_round_trip_real_browser(scope, phase3):
    """``settle`` 的谓词读 ``count``（引擎往返）时收敛；纯 sleep 做不到（见第零节实测）。"""
    phase3.add_rows.click()
    assert phase3.rows.count != 3, "300ms 延迟内不应已经有 3 行"
    scope.settle(lambda: phase3.rows.count == 3, desc="列表出现 3 行", timeout=5)
    check(phase3.rows).to_have_count(3)
