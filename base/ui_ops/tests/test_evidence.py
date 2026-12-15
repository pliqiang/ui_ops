"""Phase 4 · evidence 层（证据包 / 采集器 / 报告后端）的回归网。

设计依据：``doc/tasks/phase-4-ui-verify.md`` 任务 4.8~4.12 与
``doc/architecture/05-lifecycle-and-scope.md`` 第三节。

本文件与 ``test_check.py`` 的分工：``test_check.py`` 走的是「``check`` 失败 → 自动取证」
这条**真实链路**（真浏览器）；这里是证据层自己的单元语义——
证据包是否物化、采集器**单项失败**是否只记 warning、
「匹配数用去掉末尾索引的基集合」是否成立、报告后端协议是否零依赖。

任务表把清单第 37/38 条（``NullReporter`` 默认、Allure 降级）放在 ``test_check.py`` 里，
本文件是**清单之外**的补充（已在 ``PHASE4_FINDINGS.md`` 里注明）。
"""

from __future__ import annotations

import dataclasses
import json

import pytest

from ui_ops import ElementList, L, View
from ui_ops.evidence import (
    MAX_SAMPLES,
    EngineInfo,
    EvidenceBundle,
    LocatorResolution,
    MemoryReporter,
    NetworkEntry,
    NullReporter,
    PageInfo,
    Reporter,
    attach_evidence,
    collect,
)
from ui_ops.evidence.reporter import MIME_HTML, MIME_JSON, MIME_PNG

# ══════════════════════════════════════════════════════════════════════════
# 采集器需要的**最小**协议替身（只用框架类型，不碰引擎对象）
# ══════════════════════════════════════════════════════════════════════════
class StubPage:
    """只实现采集器用得到的页面协议（``url`` / ``title`` / ``content`` / ``screenshot``）。"""

    def __init__(
        self,
        *,
        url: str = "http://stub/page.html",
        title: str = "替身页",
        html: str = "<html><body>替身</body></html>",
        shot: object = b"PNG",
        fail: tuple[str, ...] = (),
    ) -> None:
        self._url = url
        self._title = title
        self._html = html
        self._shot = shot
        self._fail = fail

    def url(self) -> str:
        if "url" in self._fail:
            raise RuntimeError("读 URL 失败")
        return self._url

    def title(self) -> str:
        if "title" in self._fail:
            raise RuntimeError("读标题失败")
        return self._title

    def content(self) -> str:
        if "content" in self._fail:
            raise RuntimeError("读 DOM 失败")
        return self._html

    def screenshot(self, *args, **kwargs) -> object:
        if "screenshot" in self._fail:
            raise RuntimeError("截图失败")
        return self._shot


class StubNetworkRecord:
    """引擎侧网络记录的替身（采集器只按属性名读，必须是纯数据）。"""

    def __init__(self, url: str, status: int = 200, method: str = "GET") -> None:
        self.method = method
        self.url = url
        self.status = status
        self.resource_type = "document"
        self.failure = ""
        self.page_url = "http://stub/page.html"


class StubScope:
    """只实现采集器用得到的作用域协议。"""

    def __init__(
        self,
        page: StubPage = None,
        *,
        alive=(),
        network=(),
        steps=(),
        identity: str = "stub-user",
        owner: str = "scope#stub",
    ) -> None:
        self._page = page or StubPage()
        self._alive = list(alive) or [self._page]
        self._network = tuple(network)
        self._steps = tuple(steps)
        self.identity = identity
        self.owner = owner

    @property
    def page(self):
        return self._page

    @property
    def alive_pages(self):
        return list(self._alive)

    @property
    def network_log(self):
        return self._network

    @property
    def step_stack(self):
        return self._steps


class Phase4View(View):
    """真实页面的契约（网络尾部与基集合两条用例要用真浏览器）。"""

    route = "/phase4.html"

    title = L.css("#title").desc("标题")
    rows = L.css("#panel .row").many().desc("行集合")


class DoubleRowView(View):
    """替身页面的契约（解析结果那条用例用）。"""

    rows = L.css("#rows .row").many().desc("行集合")


@pytest.fixture
def dview(fake_scope) -> DoubleRowView:
    """绑定到替身页面的 View：3 行集合。"""
    fake_scope.raw.pages[0].setup_locator(
        "#rows .row", matches=3, texts=["第一行", "第二行", "第三行"]
    )
    return DoubleRowView(fake_scope.scope)


# ══════════════════════════════════════════════════════════════════════════
# 证据包本身：纯数据、可序列化、可落盘
# ══════════════════════════════════════════════════════════════════════════
def test_evidence_bundle_is_frozen_pure_data():
    """证据是**事实快照**：frozen、全部字段可省略、不含任何引擎对象。"""
    bundle = EvidenceBundle(reason="manual")
    assert dataclasses.is_dataclass(bundle)
    assert bundle.__dataclass_params__.frozen is True
    assert bundle.to_json(), "即使什么都没采到，也要能序列化出一份（说明「采了但空」）"

    with pytest.raises(dataclasses.FrozenInstanceError):
        bundle.reason = "改一改"  # type: ignore[misc]

    # 缺少 reason 是装配期错误：不问「为什么」的取证等于噪声
    with pytest.raises(TypeError):
        EvidenceBundle()  # type: ignore[call-arg]

    rich = EvidenceBundle(
        reason="check 失败",
        message="期望可见",
        page=PageInfo(url="http://x/", title="X", tabs=("http://x/",), active_index=0),
        resolution=LocatorResolution(selector="css=#a", desc="甲", matches=2, samples=("甲", "乙")),
        screenshot=b"PNG",
        dom="<html></html>",
        network_tail=(NetworkEntry(method="GET", url="http://x/a", status=200),),
        steps=("View.act",),
        identity="admin",
    )
    payload = json.loads(rich.to_json())
    assert payload["reason"] == "check 失败"
    assert payload["page"]["url"] == "http://x/"
    assert payload["resolution"]["matches"] == 2
    assert payload["screenshot_bytes"] == 3, "JSON 里只留字节数（二进制不进文本）"
    assert payload["network_tail"][0]["method"] == "GET"

    text = rich.summary()
    assert "证据包（check 失败）" in text
    assert "匹配 2 个" in text
    assert "截图=有" in text and "DOM=有" in text

    kinds = {name: mime for name, _, mime in rich.attachments()}
    assert kinds["失败截图"] == MIME_PNG
    assert kinds["失败页 DOM"] == MIME_HTML
    assert kinds["证据包（JSON）"] == MIME_JSON


def test_evidence_bundle_save_writes_materials(tmp_path):
    """落盘是**呈现**能力，不决定时机（「何时取证」在 scope 层）。"""
    bundle = EvidenceBundle(
        reason="manual", screenshot=b"PNG-BYTES", dom="<html>证据</html>", message="落盘演练"
    )
    written = bundle.save(tmp_path / "evidence", prefix="case-1")
    names = sorted(path.split("\\")[-1].split("/")[-1] for path in written)
    assert names == ["case-1.html", "case-1.json", "case-1.png"]
    assert (tmp_path / "evidence" / "case-1.png").read_bytes() == b"PNG-BYTES"
    assert "证据" in (tmp_path / "evidence" / "case-1.html").read_text(encoding="utf-8")

    # 没有材料的项不写文件（不留零字节垃圾）
    empty = EvidenceBundle(reason="manual")
    assert len(empty.save(tmp_path / "empty", prefix="none")) == 1


def test_describe_helpers_are_readable():
    """三个 describe 都必须在「字段缺一半」时仍然可读（排查时不能先抛异常）。"""
    assert "匹配 未知" in LocatorResolution(selector="css=#a").describe()
    assert "样本" in LocatorResolution(selector="css=#a", matches=3, samples=("甲",)).describe()
    assert "解析失败" in LocatorResolution(selector="css=#a", error="数不出来").describe()

    page = PageInfo(url="http://x/a", title="甲", tabs=("http://x/a",), active_index=0)
    assert page.describe().startswith("[0]http://x/a")
    assert "2 个标签" in PageInfo(url="http://x/a", tabs=("a", "b")).describe()
    assert "<未知>" in PageInfo().describe()

    assert NetworkEntry(method="GET", url="/a", status=404).describe().endswith("404")
    assert "失败" in NetworkEntry(method="GET", url="/a", failure="net::ERR").describe()
    assert NetworkEntry(method="GET", url="/a").describe().endswith("—")


# ══════════════════════════════════════════════════════════════════════════
# 采集器：单项失败只记 warning（任务 4.10 的硬要求）
# ══════════════════════════════════════════════════════════════════════════
def test_collector_records_single_item_failures_as_warnings():
    """★ 任何单项失败都不中断取证，只往 warnings 里记一条。"""
    scope = StubScope(StubPage(fail=("title", "screenshot")))
    bundle = collect(scope, reason="manual", message="单项失败演练")

    assert bundle.page is not None, "标题读不到，页面信息本身仍然要留下"
    assert bundle.page.title == ""
    assert bundle.screenshot is None
    assert bundle.dom, "截图失败不该影响 DOM"
    assert any("读取页面标题失败" in item for item in bundle.warnings)
    assert any("截图失败" in item for item in bundle.warnings)

    # 页面对象整体坏掉时也只记 warning（返回一份「空但可读」的证据包）
    dead = StubScope(StubPage(fail=("url", "title", "content", "screenshot")))
    broken = collect(dead, reason="manual")
    assert broken.page is not None and broken.page.url == ""
    assert broken.screenshot is None and broken.dom is None
    assert len(broken.warnings) >= 4
    assert "证据包（manual）" in broken.summary()


def test_collector_falls_back_to_active_page_with_a_warning():
    """没显式给失败页时退回当前活动页，但**必须留痕**（静默退回会取错页面的证据）。"""
    page = StubPage(url="http://stub/active.html")
    scope = StubScope(page)

    fallback = collect(scope, reason="manual")
    assert fallback.page.url == "http://stub/active.html"
    assert any("未指定失败页" in item for item in fallback.warnings)

    explicit = collect(scope, reason="manual", page=page)
    assert not any("未指定失败页" in item for item in explicit.warnings)


def test_collector_empty_screenshot_becomes_none():
    """``b""``（截了个空）与「没截」是同一件事：都记成 ``None``，不产出假证据。"""
    assert collect(StubScope(StubPage(shot=b"")), reason="manual").screenshot is None
    assert collect(StubScope(StubPage(shot=bytearray(b"PNG"))), reason="manual").screenshot == b"PNG"


def test_collector_gathers_network_tail_and_steps():
    """最近网络尾部 + 步骤栈 + 身份/归属都要进证据包（纯数据副本）。"""
    scope = StubScope(
        StubPage(),
        network=[StubNetworkRecord("http://stub/a"), StubNetworkRecord("http://stub/b", status=500)],
        steps=("AView.submit", "断言：提交成功"),
    )
    bundle = collect(scope, reason="manual", steps=("显式步骤",))

    assert [entry.url for entry in bundle.network_tail] == ["http://stub/a", "http://stub/b"]
    assert bundle.network_tail[1].status == 500
    assert bundle.network_tail[0].resource_type == "document"
    assert bundle.steps == ("显式步骤",), "调用方给的步骤栈优先（那是失败当场的那一刻）"
    assert bundle.identity == "stub-user"
    assert bundle.scope_owner == "scope#stub"

    default_steps = collect(scope, reason="manual")
    assert default_steps.steps == ("AView.submit", "断言：提交成功")


def test_collector_resolution_uses_base_set_without_trailing_index(dview, fake_scope):
    """★ 定位器解析结果取的是**去掉末尾索引**之后的基集合。

    ``view.rows.first`` 只看末端永远匹配 1 个，那对「定位器是不是写松了」毫无帮助；
    有用的是「这条链的基集合当时有几个候选」。
    """
    target = dview.rows.first
    assert target.spec.steps, "first 应当是末尾的索引步骤"

    bundle = collect(fake_scope.scope, reason="manual", page=fake_scope.scope.page, target=target)
    assert bundle.resolution is not None
    assert bundle.resolution.matches == 3, "必须数基集合（3），而不是末端（1）"
    assert bundle.resolution.samples == ("第一行", "第二行", "第三行")
    assert "nth(0)" in bundle.resolution.selector

    # 样本上限：再多对排查没有增量价值
    assert MAX_SAMPLES == 5

    # 不是定位目标的（例如页面句柄）不产出解析结果，而不是抛异常
    assert collect(fake_scope.scope, reason="manual", target=object()).resolution is None


# ══════════════════════════════════════════════════════════════════════════
# 报告后端协议
# ══════════════════════════════════════════════════════════════════════════
def test_reporter_protocol_is_structural_and_zero_dependency():
    """``Reporter`` 是结构化协议：不需要继承，只要有三个方法就是后端。"""
    assert isinstance(NullReporter(), Reporter)
    assert isinstance(MemoryReporter(), Reporter)

    class Minimal:
        """只实现三个方法的最小后端。"""

        def step(self, title):
            return NullReporter().step(title)

        def attach(self, name, content, *, mime="text/plain"):
            pass

        def fail(self, message, *, evidence=None):
            pass

    assert isinstance(Minimal(), Reporter)
    assert not isinstance(object(), Reporter)

    memory = MemoryReporter()
    with memory.step("外层"):
        with memory.step("内层"):
            assert memory.open_steps == ("外层", "内层")
        assert memory.open_steps == ("外层",)
    assert memory.steps == ("外层", "内层")
    assert memory.open_steps == ()

    memory.attach("附件甲", "内容", mime=MIME_JSON)
    memory.attach("附件甲", "更新的内容", mime=MIME_JSON)
    assert memory.attachment("附件甲") == "更新的内容", "同名附件取最新的一份"
    memory.fail("失败", evidence=None)
    assert memory.failures == (("失败", None),)

    # 步骤块内的异常被记成「步骤内失败」，但不吞掉异常
    with pytest.raises(RuntimeError):
        with memory.step("会失败的步骤"):
            raise RuntimeError("块内失败")
    assert any("会失败的步骤" in message for message, _ in memory.failures)
    assert memory.open_steps == ()


def test_attach_evidence_is_best_effort():
    """附材料是附加价值：一项附不上不该让已经失败的用例再多一个失败。"""
    bundle = EvidenceBundle(reason="manual", dom="<html></html>", screenshot=b"PNG")
    names = [name for name, _, _ in bundle.attachments()]

    class Recording:
        def __init__(self):
            self.calls = []

        def attach(self, name, content, *, mime="text/plain"):
            self.calls.append(name)

    backend = Recording()
    assert attach_evidence(backend, bundle) == tuple(names)
    assert backend.calls == names


def test_allure_attachment_type_maps_zip_and_webm(monkeypatch):
    """★ 录制产物经 Allure 附加时**不得退化为 TEXT**：zip → ``ZIP``，webm → ``MP4``。

    allure-python 的 ``attachment_type`` **没有 WEBM 成员**——webm 字节按 MP4 类型挂载
    （同为视频容器，Allure 报告可正常内联播放）；漏映射时两类产物会以纯文本呈现，
    等于没录。用 fake allure 模块驱动真实映射表（与适配器的延迟导入边界一致，
    不需要本机装 allure）。
    """
    import ui_ops.evidence.adapters.allure as adapter
    from ui_ops.evidence.reporter import MIME_WEBM, MIME_ZIP

    recorded = []

    class _FakeAttachmentType:
        PNG = "PNG"
        HTML = "HTML"
        JSON = "JSON"
        TEXT = "TEXT"
        ZIP = "ZIP"
        MP4 = "MP4"

    class _FakeAllure:
        attachment_type = _FakeAttachmentType

        def attach(self, content, *, name, attachment_type=None):
            recorded.append((name, attachment_type))

    monkeypatch.setattr(adapter, "_allure", lambda: _FakeAllure())

    reporter = adapter.AllureReporter()
    reporter.attach("trace", b"PK\x03\x04", mime=MIME_ZIP)
    reporter.attach("video", b"\x1aE\xdf\xa3webm-bytes", mime=MIME_WEBM)

    assert recorded == [("trace", "ZIP"), ("video", "MP4")]
    assert all(kind != "TEXT" for _, kind in recorded), "两类录制产物都不许退化成 TEXT"


# ══════════════════════════════════════════════════════════════════════════
# 真实浏览器：网络尾部（证据的「最近请求」来源）
# ══════════════════════════════════════════════════════════════════════════
def test_network_tail_is_collected_when_recording(scope):
    """开启网络记录后，证据包里能看到「失败前的最近几条请求」。"""
    scope.record_network(limit=20)
    scope.goto(Phase4View)
    assert scope.network_log, "导航本身就会产生 document 请求"

    bundle = scope.capture(reason="manual")
    assert bundle.network_tail
    assert all(entry.url for entry in bundle.network_tail)
    assert any("phase4" in entry.url for entry in bundle.network_tail)
    assert any("未指定失败页" in item for item in bundle.warnings), "未指定页时退回并留痕"

    # 没开启记录的另一个作用域：network_log 是**空元组**（不是 None），
    # 证据层因此不必区分「没开记录」与「开了但还没请求」。
    # ★ 必须用 ``with`` 关闭它：作用域会在引擎的资源栈里登记一个 owner，
    #   泄漏出来会让 ``test_two_scopes_release_independently`` 变红（实测踩过）。
    with scope.new_scope() as other:
        assert other.network_log == ()
        assert other.capture(reason="manual").network_tail == ()


def test_capture_on_a_real_failing_locator_reports_matches(scope):
    """真浏览器上的证据解析结果：匹配数与样本都来自**当时**的页面。"""
    view = scope.goto(Phase4View)
    assert isinstance(view.rows, ElementList)
    bundle = scope.capture(reason="manual", target=view.rows, message="看看行集合")
    assert bundle.resolution.matches == 3
    assert bundle.resolution.samples == ("行一", "行二", "行三")
    assert bundle.screenshot, "真实浏览器上截图应当拿到字节"
    assert bundle.page.url.endswith("phase4.html")


# ══════════════════════════════════════════════════════════════════════════
# P11-④：**版本事实**必须进证据包（CLOAKBROWSER_API_REVIEW.md §12.7）
# ══════════════════════════════════════════════════════════════════════════
def test_engine_info_is_recorded_on_a_real_run(scope):
    """★ 真实浏览器：证据包里必须有**实际生效的版本事实**。

    为什么这是硬要求：反检测收益 100% 来自 CloakBrowser 那个独立二进制，
    而它**会自己后台升版本**（该文 §12.7.1：``binary_info()['version']`` 是「漂移后」的值）。
    失败现场若不知道「当时跑的是哪个构建」，**事后无法判断当初的实测结论还成不成立**。
    因此 ``browser`` 这一格不能为空 —— 那是这一项存在的全部意义。
    """
    bundle = scope.capture(reason="P11 版本事实", screenshot=False)

    assert bundle.engine is not None, "证据包里必须有版本事实"
    assert bundle.engine.playwright, "引擎版本不能为空"
    assert bundle.engine.required, "本项目铆住的那一版不能为空"
    assert bundle.engine.browser, "**实际启动的浏览器构建**不能为空"
    assert bundle.engine.strategy, "策略名不能为空"

    # 三处呈现都要带它，否则报告里看不到、等于没记
    assert "浏览器" in bundle.engine.describe()
    assert "引擎：" in bundle.summary()
    assert bundle.as_dict()["engine"]["browser"] == bundle.engine.browser
    payload = json.loads(bundle.to_json())
    assert payload["engine"]["playwright"] == bundle.engine.playwright


def test_engine_info_is_readable_when_fields_are_missing():
    """字段缺一半时仍可读、可序列化（与三个 describe 同一条纪律）。"""
    empty = EngineInfo()
    assert "<未知>" in empty.describe() and "<未启动>" in empty.describe()
    assert empty.as_dict()["browser"] == ""

    rich = EngineInfo(
        playwright="1.62.0",
        required="1.62.0",
        browser="151.0.7922.34",
        profile="stealth",
        strategy="launch",
        pairing_gap="组合没有实测记录",
    )
    text = rich.describe()
    assert "1.62.0" in text and "151.0.7922.34" in text
    assert "档位 stealth" in text and "策略 launch" in text
    assert "铆住" not in text, "铆住版本与引擎版本一致时不该重复啰嗦"


def test_engine_info_is_absent_with_a_warning_when_unreachable():
    """取不到引擎时**只记 warning**，取证本身照常完成（单项失败不中断）。"""

    class _NoEngine:
        """最小作用域替身：**故意**没有 ``engine`` 属性。"""

        page = None
        identity = "admin"
        owner = "scope#stub"
        alive_pages: tuple = ()
        step_stack: tuple = ()
        network_log: tuple = ()

    bundle = collect(_NoEngine(), reason="无引擎")
    assert bundle.engine is None
    assert any("引擎" in item for item in bundle.warnings), bundle.warnings
    assert bundle.to_json(), "取不到版本事实也要能出包"
