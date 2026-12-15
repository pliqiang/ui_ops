"""Phase 4 · Check（断言）、软断言与失败取证的回归网。

设计依据：``doc/tasks/phase-4-ui-verify.md`` 第三节清单第 31~40 条，
``doc/architecture/03-core-concepts.md`` 第六节，``doc/architecture/05-lifecycle-and-scope.md`` 第三节。

四条主线：

1. **不发明新词汇**：``Check`` 的方法名必须逐条对得上 Playwright ``expect``（第 31 条）；
2. **失败是有材料的**：``ExpectationError`` 携带 :class:`EvidenceBundle`，
   而且证据取自**失败发生的那一页**（第 32~35 条）；
3. **软断言**：失败不中断、``Scope.__exit__`` 时汇总；用例本身已失败时不覆盖原异常（第 36 条）；
4. **报告是可选的**：``NullReporter`` 默认、Allure 未安装时降级、报告后端坏掉不阻塞断言（第 37~39 条）。
"""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Any

import playwright.sync_api as sync_api
import pytest

from ui_ops import ConfigError, Element, ExpectationError, L, Scope, View, check
from ui_ops.adapter import expectations
from ui_ops.evidence.bundle import EvidenceBundle
from ui_ops.evidence.reporter import MIME_TEXT, MemoryReporter, NullReporter, attach_evidence
from ui_ops.verify.check import Check, _PAGE_ONLY

# ══════════════════════════════════════════════════════════════════════════
# View 契约
# ══════════════════════════════════════════════════════════════════════════
class CheckView(View):
    """``phase4.html`` 的契约（本文件只用得上其中几个）。"""

    route = "/phase4.html"

    title = L.css("#title").desc("标题")
    greeting = L.css("#greeting").desc("问候语")
    rows = L.css("#panel .row").many().desc("行集合")
    open_btn = L.css("#open").desc("打开按钮")
    late = L.css("#late").desc("迟到元素")

    def read_title(self) -> str:
        """意图方法：给「自动记步骤」用。"""
        return self.title.text

    def read_twice(self) -> str:
        """意图方法里再调另一个意图方法（验证步骤嵌套）。"""
        return self.read_title()


class StubCheckTarget:
    """伪装成 Element 的断言目标：**元数据里的 page 与作用域当前页故意不同**。

    用来证明「证据取自失败发生的那一页」不是靠「取证时恰好读了 scope.page」蒙对的。
    ``target=`` 可选：给了就进元数据（模拟 ``Element._expect_target`` 同时带
    ``page`` 与 ``target`` 的完整承诺），取证路径于是还会采集定位器解析结果。
    """

    def __init__(self, scope, page, raw, selector: str, target: Any = None) -> None:
        self.scope = scope
        self._page = page
        self._raw = raw
        self._selector = selector
        self._target = target

    def _expect_target(self):
        meta: dict = {"selector": self._selector, "url": self._page.url(), "page": self._page}
        if self._target is not None:
            meta["target"] = self._target
        return ("locator", self._raw, meta)


@pytest.fixture
def view(scope) -> CheckView:
    """导航到 ``phase4.html`` 并返回绑定好的 View。"""
    return scope.goto(CheckView)


# ══════════════════════════════════════════════════════════════════════════
# 31. 方法名与 Playwright expect 一致
# ══════════════════════════════════════════════════════════════════════════
def _expect_method_names(assertions_cls: type) -> set[str]:
    """一个断言类上全部 ``to_*`` / ``not_to_*`` 方法名。"""
    return {
        name for name in dir(assertions_cls) if name.startswith("to_") or name.startswith("not_to_")
    }


def test_check_methods_match_playwright_names(view):
    """第 31 条：``Check`` 的词汇是 ``expect`` 的**子集**——不自造、不漂移。

    **2026-09-19 加强**：原断言只有「是子集」一条，因此**缺口它检测不到**——
    `Check` 少 36 个方法时测试照样全绿（这正是 E2 记录的弱点）。
    现在补第二条：**Playwright 有而我们没有的，必须在 `NOT_YET_SUPPORTED` 里
    显式登记理由**。于是 Playwright 升级带来新方法时，这条会变红并要求二选一：
    实现它，或写下不收的理由。
    """
    locator_names = _expect_method_names(sync_api.LocatorAssertions)
    page_names = _expect_method_names(sync_api.PageAssertions)
    ours = _expect_method_names(Check)

    assert ours, "Check 至少要提供一组 to_* 断言"
    assert ours <= (locator_names | page_names), (
        f"这些名字不是 expect 的既有词汇：{sorted(ours - locator_names - page_names)}"
    )
    assert ours <= set(expectations.SUPPORTED), (
        f"Check 暴露了适配层不认识的方法：{sorted(ours - set(expectations.SUPPORTED))}"
    )

    # ── 缺口必须显式登记（新增：原断言检测不到缺口）──
    everything = locator_names | page_names
    not_yet = set(expectations.NOT_YET_SUPPORTED)
    unaccounted = everything - ours - not_yet
    assert not unaccounted, (
        "Playwright 有这些断言，但 Check 既没实现、也没在 "
        f"expectations.NOT_YET_SUPPORTED 里登记理由：{sorted(unaccounted)}"
    )

    # 反向：登记了「暂不支持」的必须真的存在于 Playwright（防止写了不存在的名字）
    for name in expectations.NOT_YET_SUPPORTED:
        assert name in everything, f"NOT_YET_SUPPORTED 里的 {name!r} 并不是 expect 的方法"

    # 反向：登记了理由的就不能同时被实现（否则那份理由是过期文档）
    assert not (not_yet & set(expectations.SUPPORTED)), (
        f"这些名字既在 SUPPORTED 又在 NOT_YET_SUPPORTED：{sorted(not_yet & set(expectations.SUPPORTED))}"
    )

    # 引擎侧支持的名字必须真实存在（否则 check 会拖到运行期才炸）
    for name in expectations.SUPPORTED:
        assert name in locator_names or name in page_names, f"expect 不提供 {name!r}"

    # 页面级方法只能落在 PageAssertions 上，元素级只能落在 LocatorAssertions 上
    for name in ours:
        if name in _PAGE_ONLY:
            assert name in page_names, f"{name} 应当是页面级断言"
        else:
            assert name in locator_names, f"{name} 应当是元素级断言"

    # 词汇对得上还不够，真跑一遍
    check(view.title).to_be_visible()
    check(view.title).to_have_text("Phase4 主页")
    check(view.title).to_contain_text("Phase4")
    check(view.rows).to_have_count(3)
    check(view.title).to_have_id("title")
    check(view.title).to_have_attribute("id", "title")
    check(view.open_btn).to_be_enabled()
    check(view.scope.page).to_have_url(re.compile(r"phase4\.html$"))

    # 目标类型用错必须在装配期报错，而不是静默通过
    with pytest.raises(ConfigError):
        check(view.title).to_have_url("http://example.com")
    with pytest.raises(ConfigError):
        check(view.scope.page).to_have_count(1)

    # 完全不是断言目标的东西也要给出可读失败（目标协议在**执行断言时**校验）
    with pytest.raises(ConfigError) as info:
        check("这是一段字符串").to_be_visible()  # type: ignore[arg-type]
    assert "_expect_target" in str(info.value)


# ══════════════════════════════════════════════════════════════════════════
# 32 / 33. 失败抛 ExpectationError 且携带证据包
# ══════════════════════════════════════════════════════════════════════════
def test_check_failure_raises_expectation_error(view):
    """第 32 条：失败抛 ``ExpectationError``（不是裸 ``AssertionError``），并带定位上下文。"""
    with pytest.raises(ExpectationError) as info:
        check(view.title, desc="标题文案断言", timeout=0.3).to_have_text("不存在的文案")

    error = info.value
    assert "标题文案断言" in str(error), "业务描述必须进失败消息"
    assert error.selector == "css=#title"
    assert error.context.get("expectation") == "to_have_text", "断言方法名进上下文"
    assert error.url.endswith("phase4.html")
    assert isinstance(error.__cause__, AssertionError), "原始 AssertionError 保留在 __cause__"

    # 通过时返回 self，可以链式写多条断言
    chained = check(view.title).to_be_visible().to_have_text("Phase4 主页")
    assert isinstance(chained, Check)


def test_check_failure_carries_evidence(view):
    """第 33 条：失败自动取证——截图 / DOM / 定位解析 / 页面信息 / 警告。"""
    with pytest.raises(ExpectationError) as info:
        check(view.title, desc="标题取证", timeout=0.3).to_have_text("不存在的文案")

    bundle = info.value.evidence
    assert isinstance(bundle, EvidenceBundle)
    assert bundle.reason == "check 失败"
    assert bundle.message and "标题取证" in bundle.message

    assert bundle.page is not None
    assert bundle.page.url.endswith("phase4.html")
    assert bundle.page.tabs and len(bundle.page.tabs) == 1, "活动页信息要包含标签列表"

    assert bundle.screenshot, "真实浏览器上必须真的截到图（PNG 字节）"
    assert bundle.dom and "<html" in bundle.dom.lower()

    assert bundle.resolution is not None
    assert bundle.resolution.matches == 1, "定位器解析结果要数出当时匹配到几个"
    assert bundle.resolution.selector == "css=#title"

    # 证据包必须**完全可序列化**（不含引擎对象），并且能按 mime 变成报告材料
    assert bundle.as_dict()["screenshot_bytes"] > 0
    assert {name for name, _, _ in bundle.attachments()} >= {"失败截图", "证据摘要"}
    assert "证据包" in bundle.summary()
    assert "调用方未指定失败页" not in "；".join(bundle.warnings), (
        "check 必须显式把失败页交给采集器，而不是退回「当前活动页」再记一条 warning"
    )


# ══════════════════════════════════════════════════════════════════════════
# 34. 证据取自失败发生的那一页
# ══════════════════════════════════════════════════════════════════════════
def test_evidence_uses_failing_page(scope, view):
    """第 34 条：证据取自**失败发生的那一页**，不是「取证那一刻的当前活动页」。"""
    scope.new_page(activate=False)
    failing = scope.alive_pages[-1]
    failing.goto(scope.absolute("/phase4b.html"))
    assert scope.page is not failing, "当前活动页仍然是 A 页"

    stub = StubCheckTarget(scope, failing, scope.page.raw.locator("#title"), "css=#title")
    with pytest.raises(ExpectationError) as info:
        check(stub, desc="证据取自失败页", timeout=0.3).to_have_text("绝不可能匹配")

    bundle = info.value.evidence
    assert bundle.page.url.endswith("phase4b.html"), (
        "证据必须来自失败发生的那一页（B 页），而不是当前活动页（A 页）"
    )
    assert bundle.page.title == "Phase4 B 页"
    assert len(bundle.page.tabs) == 2, "标签列表要能看出失败时开着两个标签"
    assert any(url.endswith("phase4.html") for url in bundle.page.tabs)
    assert any(url.endswith("phase4b.html") for url in bundle.page.tabs)
    assert bundle.page.active_index == 1, (
        "下标跟着**失败页**走（B 页在标签列表里是下标 1）；"
        "若取证退回当前活动页，这里会是 0 且 url 会是 A 页"
    )
    assert bundle.dom and "marker" in bundle.dom, "DOM 也必须是失败页（B 页）的"


def test_evidence_resolution_samples_come_from_failing_page(scope, view):
    """★ 第 34 条的**定位器一半**：matches/samples 也必须采自失败页，而非当前活动页。

    ``collect`` 的截图 / DOM / 页面信息早就用「调用方传入的失败页」；
    唯独 ``_resolution`` 曾自己读 ``scope.page``（取证那一刻的当前活动页）——
    多标签下失败页是后台标签时，同一选择器在两页上都长得出来，采样就会张冠李戴
    （截的是 B 页、数的是 A 页）。本测试在后台标签 B 上**真的制造断言失败**
    （断言就在 B 的 locator 上跑、真的失败），并兑现 ``Element._expect_target``
    元数据带 ``page``/``target`` 的设计承诺：证据包的解析结果必须与失败页同源。
    """
    from ui_ops.adapter.locator import match_count

    scope.new_page(activate=False)
    failing = scope.alive_pages[-1]
    failing.goto(scope.absolute("/phase4b.html"))
    assert scope.page is not failing, "前置：B 页是后台标签，当前活动页仍是 A 页"

    # 同一条选择器在两页上都匹配，但条数与文本都不同——这正是「采错页」可被检测的原因
    spec = L.css("#loose li").many().spec
    assert match_count(scope.page, spec) == 3, "对照组：A 页（活动页）上是 3 条松一/松二/松三"

    element = Element(scope, spec)
    raw_on_b = failing.raw.locator("#loose li")
    stub = StubCheckTarget(scope, failing, raw_on_b, "css=#loose li", target=element)

    with pytest.raises(ExpectationError) as info:
        check(stub, desc="采样自失败页", timeout=0.3).to_have_count(99)

    bundle = info.value.evidence
    assert bundle.page.url.endswith("phase4b.html"), "失败页是后台标签 B"
    resolution = bundle.resolution
    assert resolution is not None
    assert resolution.matches == 2, "B 页只有 2 条——数的是失败页，不是活动页 A 的 3 条"
    assert resolution.samples == ("B松一", "B松二"), "文本片段也必须来自失败页 B"
    assert "调用方未指定失败页" not in "；".join(bundle.warnings), (
        "check 显式交了失败页，不许再出现「退回当前活动页」的警告"
    )


# ══════════════════════════════════════════════════════════════════════════
# 35. 取证失败不掩盖原始断言
# ══════════════════════════════════════════════════════════════════════════
def test_evidence_collection_failure_does_not_mask_assertion(scope, view, monkeypatch):
    """第 35 条：取证整条链炸掉，原始断言照常抛出；单项失败只记 warning。"""

    def boom(**kwargs):
        raise RuntimeError("取证自己炸了")

    monkeypatch.setattr(scope, "capture", boom)
    with pytest.raises(ExpectationError) as info:
        check(view.title, desc="取证炸了也要看到断言", timeout=0.3).to_have_text("不存在的文案")
    assert "取证炸了也要看到断言" in str(info.value)
    assert info.value.evidence is None

    monkeypatch.undo()

    # 单项失败（截图拿不到）不中断：其余材料照常采，失败原因记进 warnings
    handle = scope.page

    def broken_screenshot(*args, **kwargs):
        raise RuntimeError("截图后端坏了")

    monkeypatch.setattr(handle, "screenshot", broken_screenshot)
    bundle = scope.capture(reason="manual", page=handle, message="单项失败演练")
    assert bundle.screenshot is None
    assert bundle.dom, "截图失败不该影响 DOM 采集"
    assert any("截图" in item for item in bundle.warnings), bundle.warnings
    assert bundle.page is not None


# ══════════════════════════════════════════════════════════════════════════
# 36. 软断言
# ══════════════════════════════════════════════════════════════════════════
def test_soft_check_collects_and_continues(scope, view):
    """第 36 条：``check.soft`` 失败**不中断**，失败进作用域账本（不是模块级全局）。"""
    scope.soft.clear()
    check.soft(view.title, desc="软断言 A", timeout=0.3).to_have_text("不存在的文案")
    check.soft(view.greeting, desc="软断言 B", timeout=0.3).to_have_text("也不存在")

    # 关键：上面两行都没抛，用例继续跑到了这里
    assert len(scope.soft) == 2
    assert bool(scope.soft) is True
    assert [error.context.get("expectation") for error in scope.soft.failures] == [
        "to_have_text",
        "to_have_text",
    ]
    assert "软断言 A" in str(scope.soft.failures[0])
    assert "软断言 B" in str(scope.soft.failures[1])

    # 软失败同样带证据（失败现场照样取证）
    assert all(isinstance(error.evidence, EvidenceBundle) for error in scope.soft.failures)

    # 后续的硬断言照常工作，通过的软断言不记账
    check(view.title).to_have_text("Phase4 主页")
    check.soft(view.title, desc="软断言 C").to_be_visible()
    assert len(scope.soft) == 2

    summary = scope.soft.summary()
    assert "软断言失败 2 处" in summary and "软断言 A" in summary
    assert repr(scope.soft) == "<SoftAssertions failures=2>"

    scope.soft.clear()
    assert len(scope.soft) == 0, "清账后 teardown 不会再抛"


def test_soft_scope_exit_raises_aggregate_and_keeps_original_exception(engine):
    """第 36 条的后半：``Scope.__exit__`` 统一 ``raise_if_any``；用例已失败时不覆盖原异常。"""
    scope = Scope.open(engine, identity="soft-exit")
    scope.goto(CheckView)
    scoped_view = scope.view(CheckView)

    with pytest.raises(ExpectationError) as info:
        with scope:
            check.soft(scoped_view.title, desc="出口软断言一", timeout=0.3).to_have_text("X")
            check.soft(scoped_view.greeting, desc="出口软断言二", timeout=0.3).to_have_text("Y")
            assert len(scope.soft) == 2, "用例体自己继续跑到了这里"
    print("\n[Scope.__exit__ 软断言汇总抛出]\n" + str(info.value))
    assert "2 处软断言失败" in str(info.value)
    assert "出口软断言一" in str(info.value) and "出口软断言二" in str(info.value)
    assert info.value.context.get("soft_failures") == 2
    assert isinstance(info.value.evidence, tuple) and len(info.value.evidence) == 2, (
        "汇总异常的 evidence 是**每条失败的证据包元组**（硬断言的 evidence 是单个包）"
    )
    assert scope.closed is True, "汇总之前必须先释放作用域"

    # 用例本身已经失败时，原始异常优先，软断言只进报告（绝不顶掉真实原因）
    second = Scope.open(engine, identity="soft-original")
    second.goto(CheckView)
    reporter = MemoryReporter()
    second.set_reporter(reporter)
    second_view = second.view(CheckView)

    with pytest.raises(RuntimeError) as original:
        with second:
            check.soft(second_view.title, desc="会被顶掉的软断言", timeout=0.3).to_have_text("X")
            raise RuntimeError("用例体自己的失败")
    assert "用例体自己的失败" in str(original.value), "原始异常绝不能被软断言汇总顶掉"
    assert any("会被顶掉的软断言" in message for message, _ in reporter.failures)


# ══════════════════════════════════════════════════════════════════════════
# 37 / 38. Reporter：零依赖默认实现与 Allure 降级
# ══════════════════════════════════════════════════════════════════════════
def test_null_reporter_is_default(scope, make_scope):
    """第 37 条：``NullReporter`` 是默认实现，报告永远不阻塞断言。"""
    assert isinstance(scope.reporter, NullReporter)

    # 两个作用域各有各的报告后端（不是全局单例）
    other = make_scope().scope
    reporter = MemoryReporter()
    scope.set_reporter(reporter)
    assert isinstance(other.reporter, NullReporter)
    assert scope.reporter is reporter

    # 缺方法的对象在装配期被拒绝，而不是等到失败那一刻才炸
    with pytest.raises(ConfigError):
        scope.set_reporter(object())
    with pytest.raises(ConfigError):
        scope.set_reporter(None)

    # NullReporter 的三个协议方法都是可安全调用的空实现
    null = NullReporter()
    with null.step("空步骤"):
        pass
    null.attach("名字", "内容", mime=MIME_TEXT)
    null.fail("失败说明")
    assert repr(null) == "<NullReporter>"

    # MemoryReporter 同样零依赖：步骤 / 附件 / 失败都记在实例里
    memory = MemoryReporter()
    scope.set_reporter(memory)
    with scope.begin_step("步骤一"):
        pass
    assert memory.steps == ("步骤一",)
    assert memory.open_steps == ()
    assert memory.attachment("不存在") is None


def test_allure_adapter_degrades_when_missing(monkeypatch):
    """第 38 条：未安装 allure 时降级为 ``NullReporter`` 且**不报错**。"""
    import ui_ops.evidence.adapters.allure as adapter

    source = Path(adapter.__file__).read_text(encoding="utf-8")
    top_level = {
        alias.name.split(".")[0]
        for node in ast.parse(source).body
        if isinstance(node, (ast.Import, ast.ImportFrom))
        for alias in node.names
    }
    assert "allure" not in top_level, "模块层不许 import allure（延迟导入是这个适配器的全部意义）"

    # 先记录**本机真实情况**（不假设装没装），再分别演练两条路径
    real = adapter.is_available()
    print(f"\n[allure 可用性实测] find_spec('allure') -> {real}")
    if real:
        # 装了就用真适配器（构造它本身不需要 allure 到位）
        assert isinstance(adapter.create_reporter(), adapter.AllureReporter)

    # 未安装的路径
    monkeypatch.setattr(adapter, "is_available", lambda: False)
    degraded = adapter.create_reporter()
    assert isinstance(degraded, NullReporter)
    with degraded.step("步骤"):
        pass
    degraded.attach("附件", "内容", mime=MIME_TEXT)
    degraded.fail("失败")

    # 「探测通过但导入失败」的半坏状态同样降级，而不是把用例打断
    def broken():
        raise ImportError("allure 装了一半")

    monkeypatch.setattr(adapter, "is_available", lambda: True)
    monkeypatch.setattr(adapter, "_allure", broken)
    assert isinstance(adapter.create_reporter(), NullReporter)

    # 显式不要 allure 时直接给空实现
    assert isinstance(adapter.create_reporter(prefer_allure=False), NullReporter)

    # 构造 AllureReporter 本身不需要 allure；调用时逐项降级
    reporter = adapter.AllureReporter()
    with reporter.step("无 allure 的步骤"):
        pass
    reporter.attach("附件", "内容", mime=MIME_TEXT)
    reporter.fail("失败说明", evidence=None)
    assert repr(reporter) == "<AllureReporter>"


# ══════════════════════════════════════════════════════════════════════════
# 39. 业务描述进报告
# ══════════════════════════════════════════════════════════════════════════
def test_check_desc_included_in_report(scope, view):
    """第 39 条：``desc=`` 既进失败消息，也成为一个报告步骤；证据附到报告上。"""
    reporter = MemoryReporter()
    scope.set_reporter(reporter)

    check(view.title, desc="标题文案断言").to_have_text("Phase4 主页")
    assert reporter.steps == ("断言：标题文案断言",)
    assert reporter.open_steps == ()

    with pytest.raises(ExpectationError) as info:
        check(view.title, desc="失败也要有描述", timeout=0.3).to_have_text("X")

    assert "失败也要有描述" in str(info.value)
    assert reporter.steps[-1] == "断言：失败也要有描述"
    assert reporter.failures, "失败必须经 reporter.fail 记录"
    assert any("失败也要有描述" in message for message, _ in reporter.failures)
    assert any(evidence is info.value.evidence for _, evidence in reporter.failures), (
        "证据包必须原样经 reporter.fail 交给报告后端"
    )
    names = {name for name, _, _ in reporter.attachments}
    assert {"证据摘要", "证据包（JSON）"} <= names, names

    # 不给 desc 时不开步骤（断言都当步骤会让报告全是噪音）
    before = len(reporter.steps)
    check(view.title).to_be_visible()
    assert len(reporter.steps) == before

    # 报告后端坏掉也不许影响断言结果
    class BrokenReporter:
        def step(self, title):
            raise RuntimeError("报告后端坏了")

        def attach(self, name, content, *, mime=MIME_TEXT):
            raise RuntimeError("报告后端坏了")

        def fail(self, message, *, evidence=None):
            raise RuntimeError("报告后端坏了")

    scope.set_reporter(BrokenReporter())
    check(view.title, desc="报告坏了断言也该过").to_have_text("Phase4 主页")
    with pytest.raises(ExpectationError):
        check(view.title, desc="报告坏了失败也要抛", timeout=0.3).to_have_text("X")


# ══════════════════════════════════════════════════════════════════════════
# 40. View 意图方法自动记步骤
# ══════════════════════════════════════════════════════════════════════════
def test_view_intent_method_records_step(scope, view):
    """第 40 条：调用意图方法时**自动**开报告步骤（替代手工 ``with step(...)``）。"""
    reporter = MemoryReporter()
    scope.set_reporter(reporter)

    assert view.read_title() == "Phase4 主页"
    assert reporter.steps == ("CheckView.read_title",), reporter.steps
    assert reporter.open_steps == ()
    assert scope.step_stack == (), "退出时必须把步骤栈弹干净"

    # 嵌套：意图方法里再调另一个意图方法 → 报告里是层级，栈仍然配对
    assert view.read_twice() == "Phase4 主页"
    assert reporter.steps[1:] == ("CheckView.read_twice", "CheckView.read_title")
    assert reporter.open_steps == ()
    assert scope.step_stack == ()

    # 意图方法自己抛异常时步骤也要闭合（否则证据里的步骤栈会一直是脏的）
    saved = CheckView.read_title
    CheckView.read_title = _stepped(CheckView, "read_title", _boom)  # type: ignore[assignment]
    try:
        with pytest.raises(RuntimeError):
            view.read_title()
        assert reporter.open_steps == ()
        assert scope.step_stack == ()
    finally:
        CheckView.read_title = saved  # type: ignore[assignment]

    # 步骤栈进证据：失败现场能看到「当时在哪个 View 的哪个意图方法里」
    with pytest.raises(ExpectationError) as info:
        with scope.begin_step("外层次"):
            check(view.title, desc="步骤栈进证据", timeout=0.3).to_have_text("X")
    print("\n[失败取证摘要]\n" + info.value.evidence.summary())
    assert info.value.evidence.steps == ("外层次",)


def _boom(self):
    """意图方法的失败替身。"""
    raise RuntimeError("意图方法自己失败")


def _stepped(cls, name, fn):
    """按 View 自己的规则包一个步骤（复用被测实现，不另写一份）。"""
    from ui_ops.ui.view import _stepped as wrap

    return wrap(cls, name, fn)


# ══════════════════════════════════════════════════════════════════════════
# 附：证据附加的单项失败语义
# ══════════════════════════════════════════════════════════════════════════
def test_attach_evidence_reports_partial_failures():
    """``attach_evidence`` 单项失败不中断：返回**真正附加成功**的名字。"""
    bundle = EvidenceBundle(reason="manual", message="部分材料附不上", dom="<html></html>")
    assert bundle.attachments(), "即使没有任何材料，也至少有摘要与 JSON"

    class HalfBroken:
        def __init__(self):
            self.ok = []

        def attach(self, name, content, *, mime=MIME_TEXT):
            if name == "失败页 DOM":
                raise RuntimeError("这个报告后端不接 HTML")
            self.ok.append(name)

    backend = HalfBroken()
    attached = attach_evidence(backend, bundle)
    assert "失败页 DOM" not in attached
    assert "证据摘要" in attached
    assert attached == tuple(backend.ok)


# ══════════════════════════════════════════════════════════════════════════
# 回归：``eventually`` 不给超时时必须自己解出一个秒数
# ══════════════════════════════════════════════════════════════════════════
def _capture_poll(monkeypatch) -> dict:
    """把 ``verify.check`` 里用到的 ``poll_until`` 换成记录参数的替身。

    直接盯 ``poll_until`` 的入参，而不是「跑一遍看会不会崩」：后者在
    ``expectation`` 恰好等于框架默认值时分辨不出「取了作用域的超时」和「退回了默认值」。
    """
    from importlib import import_module

    # 不能用 ``from ui_ops.verify import check``——那拿到的是被重导出的 **函数** ``check``，
    # 不是模块（名字撞了）。必须按模块路径导入才能 monkeypatch 模块里的 ``poll_until``。
    check_module = import_module("ui_ops.verify.check")

    seen: dict = {}

    def fake_poll(predicate, *, desc, timeout, raise_timeout, interval=0.25, pump=None, swallow=()):
        seen["timeout"] = timeout
        seen["pump"] = pump
        seen["desc"] = desc

    monkeypatch.setattr(check_module, "poll_until", fake_poll)
    return seen


def _scope_with_expectation(expectation: float):
    """造一个不依赖浏览器、且 ``expectation`` 可辨认的作用域。"""
    from _doubles import CallLog, FakeContext
    from ui_ops import Timeouts
    from ui_ops.engine.context import Context
    from ui_ops.engine.stack import ResourceStack
    from ui_ops.scope.scope import Scope

    raw = FakeContext(log=CallLog())
    raw.new_page()
    context = Context(
        raw,
        stack=ResourceStack(),
        owner=f"scope#expectation={expectation}",
        timeouts=Timeouts(expectation=expectation, poll=0.01, shutdown_grace=0),
    )
    return Scope(context, owner=context.owner)


def test_eventually_resolves_missing_timeout_from_scope(monkeypatch):
    """回归：``check(...).eventually(...)`` 不给超时时曾直接 ``float(None)`` 崩掉。

    ``_assert`` 可以把 ``None`` 透传给下游（``ms(None)`` 的含义是「交给引擎默认」），
    但 ``eventually`` 走的是 **Python 侧轮询**（``poll_until``），没有「引擎默认超时」
    可退，必须自己解析出一个秒数——口径与 ``Scope.settle`` 一致：取作用域的
    ``timeouts.expectation``。

    用 ``expectation=7.5`` 这个**区别于框架默认 15.0** 的值：否则「取到了作用域的
    超时」和「退回了 ``Timeouts().expectation``」这两种实现都恰好等于 15.0，测不出区别。
    """
    scope = _scope_with_expectation(7.5)

    seen = _capture_poll(monkeypatch)
    check(scope.page, desc="最终一致").eventually(lambda: True, desc="某个条件")

    assert seen["timeout"] == 7.5, "没给超时时必须取作用域的 expectation"
    assert isinstance(seen["timeout"], float), "传给 poll_until 的必须是真秒数，不能是 None"
    assert seen["pump"] is not None, "eventually 必须自带泵（与 settle 对齐）"


def test_eventually_explicit_timeout_wins(monkeypatch):
    """显式 ``timeout=`` 优先于作用域默认值（不能被上面的回退逻辑吃掉）。"""
    scope = _scope_with_expectation(7.5)

    seen = _capture_poll(monkeypatch)
    check(scope.page, desc="最终一致").eventually(lambda: True, desc="某个条件", timeout=0.25)

    assert seen["timeout"] == 0.25


def test_eventually_without_scope_falls_back_to_framework_default(monkeypatch):
    """目标反查不到作用域时退回框架默认值，**不是** ``None``、也不崩。"""
    from ui_ops import Timeouts

    seen = _capture_poll(monkeypatch)
    # 裸 object() 既没有 .scope 也过不了 to_scope，正好压中「拿不到作用域」这条支路
    check(object(), desc="无作用域").eventually(lambda: True, desc="某个条件")

    assert seen["timeout"] == Timeouts().expectation
    assert seen["timeout"] is not None


# ══════════════════════════════════════════════════════════════════════════
# N1：页面级「无 JS 报错」断言（playwright >= 1.56 的读取式 API）
# ══════════════════════════════════════════════════════════════════════════
def _throw(scope, message: str = "炸了") -> None:
    """在页面里制造一个**没人接住**的异常，并等它真的到达（``pageerror`` 是异步的）。"""
    import time

    scope.page.raw.evaluate(
        "(msg) => { setTimeout(() => { throw new Error(msg); }, 0); }", message
    )
    time.sleep(0.4)


def test_console_messages_are_readable_and_pure_data(scope):
    """★ ``console_messages()`` 是**读取式**的：无需订阅，一次读整场。

    这正是它相对 ``on(...)`` 订阅的价值 —— 订阅只覆盖订阅**之后**发生的事，
    而且漏摘监听器就是泄漏；读取式两条都不欠。
    """
    from ui_ops.engine.page import ConsoleMessage

    scope.page.raw.evaluate(
        '() => { console.log("你好"); console.warn("当心"); console.error("主动报错"); }'
    )
    messages = scope.console_messages()

    assert messages, "刚打过日志，应当读得到"
    assert all(isinstance(item, ConsoleMessage) for item in messages)
    kinds = {item.type for item in messages}
    assert {"log", "warning", "error"} <= kinds, kinds
    texts = [item.text for item in messages]
    assert "你好" in texts and "主动报错" in texts
    assert all(item.describe() for item in messages), "每条都要能一行描述（排查时不能先抛）"


def test_page_errors_only_catch_uncaught_exceptions(scope):
    """★ ``page_errors()`` **只收没人接住的异常** —— ``console.error`` 不算。

    这两者故意分开：``console.error`` 包含被主动打出来的东西（第三方库的告警也走这条），
    拿它当「无 JS 报错」的判据会让断言在真实页面上永远红着，于是被无视 ——
    一个被无视的断言比没有断言更糟。
    """
    scope.page.raw.evaluate('() => console.error("主动报错，不是异常")')
    assert scope.page_errors() == (), "主动 console.error 不该进 page_errors"

    _throw(scope, "真的炸了")
    errors = scope.page_errors()
    assert len(errors) == 1, errors
    assert errors[0].name == "Error" and errors[0].message == "真的炸了"
    assert errors[0].stack, "栈是排查的关键，必须抄下来"
    assert "真的炸了" in errors[0].describe()


def test_check_no_page_errors_passes_when_clean_and_fails_loudly(scope):
    """★ 闭合验收缺口的那一条：干净页面通过；有异常时**失败并列出每一条**。"""
    from ui_ops.verify import check_no_page_errors

    scope.page.raw.evaluate('() => console.log("一切正常")')
    check_no_page_errors(scope, desc="加载后无报错")  # 不抛即通过

    _throw(scope, "提交时炸了")
    with pytest.raises(ExpectationError) as info:
        check_no_page_errors(scope, desc="提交后无报错")

    message = str(info.value)
    assert "提交后无报错" in message, "业务描述必须进消息（否则报告里看不出在验什么）"
    assert "提交时炸了" in message, "要列出具体异常，不能只说「有 1 个」"
    assert "1 个" in message
    assert info.value.evidence is not None, "失败必须带证据包（与元素断言同一条纪律）"


def test_check_no_page_errors_allow_list_is_in_the_test_source(scope):
    """容许清单写在**用例里**，因此可被 review —— 不是某个看不见的全局忽略表。"""
    from ui_ops.verify import check_no_page_errors

    _throw(scope, "第三方脚本的老毛病")
    with pytest.raises(ExpectationError):
        check_no_page_errors(scope, desc="不容许")

    check_no_page_errors(scope, desc="容许已知噪声", allow=("第三方脚本",))
    # 容许的是**子串**，别的异常照样拦得住
    _throw(scope, "我们自己的新问题")
    with pytest.raises(ExpectationError) as info:
        check_no_page_errors(scope, desc="容许已知噪声", allow=("第三方脚本",))
    assert "我们自己的新问题" in str(info.value)


def test_check_no_page_errors_soft_records_and_continues(scope):
    """软断言路径：不中断，记进账本，作用域结束时统一汇总。"""
    from ui_ops.verify import check_no_page_errors

    _throw(scope, "软报错")
    check_no_page_errors(scope, desc="软断言", soft=True)  # 不抛
    failures = scope.soft.failures
    assert failures, "应当记进软断言账本"
    assert "软报错" in str(failures[0]), "账本里要留着具体是哪条异常"

    # 这条用例自己在验账本，所以清掉它 —— 否则作用域收尾时会**再抛一次**（那是设计行为，
    # 见 test_soft_scope_exit_raises_aggregate_and_keeps_original_exception），
    # 而在这里它只会变成一条与断言无关的 teardown 错误。
    scope.soft.clear()


def test_check_no_page_errors_needs_a_scope():
    """反查不到作用域时明确报错，而不是静默通过 —— 静默通过就是假绿。"""
    from ui_ops.verify import check_no_page_errors

    with pytest.raises(ConfigError) as info:
        check_no_page_errors(object(), desc="没有作用域")
    assert "作用域" in str(info.value)
