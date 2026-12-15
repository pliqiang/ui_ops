"""Phase 4 · Target 语义（R1/R2/R3）与链式契约的回归网。

设计依据：``doc/tasks/phase-4-ui-verify.md`` 第三节清单第 10~30 条，
以及 ``doc/architecture/03-core-concepts.md`` 第四、五节的 API 表与链式契约表。

三类用例分工明确：

* **真实浏览器**（``scope`` / ``view`` 夹具，夹具是 ``phase4.html``）：
  验证语义在真页面上的行为——严格模式、下钻链、可见性收窄、属性等待；
* **替身**（``fake_scope`` / ``dview``）：验证**调用次数**这类真实浏览器上量不准的事实
  （任务 4.2b 的「一次遍历只发生 1 次解析」必须在替身上数 IPC）；
* **静态**：验证「刻意不提供的能力」（``ElementList`` 没有 click、``Element`` 不可调用）。
"""

from __future__ import annotations

import time

import pytest
from playwright.sync_api import Error as PlaywrightError

from ui_ops import ConfigError, Element, ElementList, L, Locator, TargetAmbiguous, TargetNotMatched, View
from ui_ops.adapter.locator import FrameStep, IndexStep

# ══════════════════════════════════════════════════════════════════════════
# View 契约
# ══════════════════════════════════════════════════════════════════════════
class Phase4View(View):
    """``phase4.html`` 的契约。"""

    route = "/phase4.html"

    title = L.css("#title").desc("标题")
    greeting = L.css("#greeting").desc("问候语")

    # ── R1 默认严格：一条刻意写松的定位器（命中 3 个） ──
    loose = L.css("#loose li.loose").desc("写松的定位器（命中 3 个）")
    missing = L.css("#never_exists").desc("页面上没有的元素")

    # ── R3 下钻 ──
    panel = L.css("#panel").desc("面板")
    any_row = L.css("#panel .row").desc("行（未显式收窄）")
    rows = L.css("#panel .row").many().desc("行集合")
    cell = L.css(".cell").desc("单元格（页面级声明，供 has= 用）")
    click_log = L.css("#click_log").desc("点击回写")

    # ── where(visible=) 的判别点 ──
    vis_panel = L.css("#vis_panel").desc("可见性面板")
    vis_rows = L.css("#vis_panel .vrow").many().desc("可见性行集合")
    opts = L.css("#vis_list li.opt").many().desc("可见性选项集合")
    role_items = L.role("listitem").desc("角色项（非 CSS 基选择器）")
    frame4 = L.css("#frame4").desc("iframe")

    # ── 等待 / 交互 ──
    open_btn = L.css("#open").desc("打开按钮")
    late = L.css("#late").desc("迟到元素")
    text_input = L.css("#text_input").desc("输入框")
    checkbox = L.css("#checkbox_a").desc("勾选框")
    select = L.css("#select_a").desc("下拉框")
    newtab = L.css("#newtab").desc("新标签链接")

    # ── 意图方法（参数化收窄，一行写法） ──
    def row_named(self, name: str) -> Element:
        """参数化收窄：返回**单个** Element（R2：集合 → 单个必须显式）。"""
        return self.rows.where(text=name).first

    def second_row_cell(self) -> Element:
        """下钻链的一行写法：面板 → 第 2 行 → 单元格。"""
        return self.panel.find(".row").nth(1).find(".cell")

    def click_every_cell(self) -> None:
        """批量动作必须显式用 each（ElementList 不提供 click）。"""
        self.rows.each(lambda row: row.find(".cell").click())


class DoubleRowView(View):
    """替身页面用的契约（选择器与 ``fake_scope`` 里 setup 的行为一一对应）。"""

    rows = L.css("#rows .row").many().desc("行集合")
    single = L.css("#rows .row").desc("单行（多匹配会报错）")
    btn = L.css("#btn").desc("按钮")
    absent = L.css("#absent").desc("不存在")


@pytest.fixture
def view(scope) -> Phase4View:
    """导航到 ``phase4.html`` 并返回绑定好的 View。"""
    return scope.goto(Phase4View)


@pytest.fixture
def dview(fake_scope) -> DoubleRowView:
    """绑定到替身页面的 View：3 行集合 + 1 个按钮 + 1 个永不存在的元素。"""
    page = fake_scope.raw.pages[0]
    page.setup_locator("#rows .row", matches=3, texts=["第一行", "第二行", "第三行"])
    page.setup_locator("#btn", matches=1)
    page.setup_locator("#absent", matches=0)
    return DoubleRowView(fake_scope.scope)


# ══════════════════════════════════════════════════════════════════════════
# R1 默认严格（清单 10、11）
# ══════════════════════════════════════════════════════════════════════════
def test_single_target_strict_raises_on_multi_match(scope, view):
    """R1：单元素视图多匹配 → ``TargetAmbiguous``，且**必须携带 matches**。"""
    assert view.rows.count == 3, "集合视图不受严格模式影响"

    with pytest.raises(TargetAmbiguous) as info:
        view.loose.click(timeout=2)
    error = info.value
    assert error.matches == 3, "「匹配到 N 个」是排查定位器最有用的一条信息"
    assert error.selector == "css=#loose li.loose"
    assert error.url.endswith("phase4.html")
    assert isinstance(error.__cause__, PlaywrightError), "翻译必须保留原始异常（__cause__）"
    assert "3" in str(error)

    # 读值同样严格：不是只有动作才做唯一性检查
    with pytest.raises(TargetAmbiguous):
        _ = view.loose.text

    # 显式收窄之后不再报错
    assert view.loose.first.text == "松一"


def test_single_target_raises_on_zero_match(scope, view):
    """R1：0 匹配 → ``TargetNotMatched``（「页面上没有」与「等不到」必须分得清）。"""
    with pytest.raises(TargetNotMatched) as info:
        view.missing.click(timeout=0.3)
    error = info.value
    assert error.matches == 0
    assert error.selector == "css=#never_exists"
    assert isinstance(error.__cause__, PlaywrightError)
    assert "未匹配到元素" in str(error)


def test_zero_and_multi_match_on_doubles(dview):
    """R1 的替身版：0 匹配与多匹配在**不碰浏览器**时也走同一条出口。"""
    with pytest.raises(TargetAmbiguous) as multi:
        dview.single.click()
    assert multi.value.matches == 3

    with pytest.raises(TargetNotMatched) as zero:
        dview.absent.click()
    assert zero.value.matches == 0


# ══════════════════════════════════════════════════════════════════════════
# R2 显式转换（清单 12~15）
# ══════════════════════════════════════════════════════════════════════════
def test_explicit_first_takes_first(view):
    """R2：要第一个必须**显式写出来**（``.first`` 是属性，不是方法）。"""
    assert view.rows.first.text == "行一"
    assert view.loose.first.text == "松一"
    assert view.panel.find(".row").first.text == "行一"


def test_many_declaration_returns_element_list(view):
    """``.many()`` 声明的定位器解析成 ``ElementList``。"""
    assert isinstance(view.rows, ElementList)
    assert not isinstance(view.rows, Element)
    assert view.rows.count == 3
    assert view.rows.texts == ["行一", "行二", "行三"]


def test_element_all_upgrades_to_list(view):
    """R2：单个 → 集合（``el.all``）；``el.first.all`` 要丢掉末尾索引，否则集合只有一个。"""
    upgraded = view.loose.all
    assert isinstance(upgraded, ElementList)
    assert upgraded.count == 3

    narrowed_then_upgraded = view.loose.first.all
    assert narrowed_then_upgraded.count == 3, "el.first.all 必须丢掉末尾的索引步骤"
    assert narrowed_then_upgraded.texts == ["松一", "松二", "松三"]


def test_list_nth_returns_element(view):
    """R2：集合 → 单个（``nth`` / ``first`` / ``last`` 都返回 ``Element``）。"""
    second = view.rows.nth(1)
    assert isinstance(second, Element)
    assert second.text == "行二"

    assert isinstance(view.rows.first, Element)
    assert isinstance(view.rows.last, Element)
    assert view.rows.first.text == "行一"
    assert view.rows.last.text == "行三"


# ══════════════════════════════════════════════════════════════════════════
# R3 下钻即组合 resolver（清单 16、17）
# ══════════════════════════════════════════════════════════════════════════
def test_find_composes_resolver(view):
    """R3：``find`` / ``find_all`` 把步骤追加到同一条解析链上（不是新开一条）。"""
    assert view.panel.find_all(".row").count == 3, "find_all 保持集合语义"

    cell = view.panel.find(".row").nth(1).find(".cell")
    assert cell.text == "行二"
    assert cell.selector == "css=#panel >> css=.row >> nth(1) >> css=.cell"

    # 每一步都留在 steps 里（没有把链拆成多条）
    kinds = [type(step).__name__ for step in cell.spec.steps]
    assert kinds == ["FindStep", "IndexStep", "FindStep"]


def test_frame_narrows_scope_chain(view):
    """R3：``frame()`` 是同一条链上的一段（frame 链从页面根算起）。"""
    inside = view.panel.frame("#frame4").find("#inside")
    assert inside.text == "iframe 内部文本"

    steps = inside.spec.steps
    assert isinstance(steps[0], FrameStep) and steps[0].selector == "#frame4"
    assert inside.spec.frames == (), "el.frame() 是步骤，不是声明式 frame 链"
    assert "frame(#frame4)" in inside.selector

    # 声明式 frame 链（Locator.frame）走的是另一条路径，两者都落到同一条解析逻辑上。
    # P0 起帧链元素是 FrameSpec（不再是裸字符串），文本形式才是对外契约。
    declared = L.css("#inside").frame("#frame4")
    assert declared.spec.frame_chain_text() == ("#frame4",)


# ══════════════════════════════════════════════════════════════════════════
# 收窄语义（清单 18）+ where(visible=) 的实测约束
# ══════════════════════════════════════════════════════════════════════════
def test_where_narrows_by_text(view):
    """语义收窄：``where(text=)`` / ``not_text=`` / ``index=`` / ``has=``。"""
    only = view.rows.where(text="行二")
    assert isinstance(only, ElementList), "集合上的 where 不带 index 时保持集合语义"
    assert only.count == 1
    assert only.first.text == "行二"

    assert view.rows.where(not_text="行二").count == 2

    # 带 index 时退化为单个元素（R2：集合 → 单个必须显式）
    indexed = view.rows.where(index=1)
    assert isinstance(indexed, Element)
    assert indexed.text == "行二"

    # has=：包含某个子元素的那些行。
    # ★ 传进去的元素必须**相对当前元素**可解析（Playwright filter(has=) 的约定）：
    #   传一条已经下钻过的链（例如 view.rows.first.find(".cell")）会得到 0 个匹配。
    assert view.panel.find_all(".row").where(has=view.cell).count == 3

    # 一个条件都不给是明确的配置错误，不是静默返回原集合
    with pytest.raises(ConfigError):
        view.rows.where()
    with pytest.raises(ConfigError):
        view.panel.where()
    with pytest.raises(ConfigError):
        view.panel.find(".row").where()


def test_where_has_accepts_locator_not_only_element(view):
    """★ 回归：``where(has=...)`` 必须接受 ``Locator``，不能只认 ``Element``。

    原先的实现是 ``has.spec if isinstance(has, Element) else has``——那个 ``else``
    把 ``Locator`` **原样**塞进 ``FilterStep.has``（槽位类型是 ``TargetSpec``），
    于是 ``row.where(has=L.css(".cell"))`` 能构造成功，却直到失败取证时才炸成
    ``AttributeError: 'Locator' object has no attribute 'describe'``。

    这个写法不是凭空想的：``Frame.filter(has=...)`` 的文档示例就是
    ``Frame("iframe").filter(has=L.css("#editor .paging"))``，
    测试里也大量这么写——平移到 ``Element.where`` 上是极自然的事。
    """
    # Locator 与 Element 必须**完全等价**（同一个 css=.cell，只是换了个包装）
    by_element = view.panel.find_all(".row").where(has=view.cell)
    by_locator = view.panel.find_all(".row").where(has=L.css(".cell"))
    assert by_locator.count == by_element.count == 3

    # 集合入口同样接受 Locator
    assert view.rows.where(has=L.css(".cell")).count == by_element.count

    # 真正要防的回归：装进 FilterStep 的必须是 TargetSpec，而不是裸 Locator。
    # 原先正是在这条路径上抛 AttributeError（消费点会调 .describe() / 读 .frames）。
    from ui_ops.adapter.locator import FilterStep

    def last_filter_spec(target):
        step = target._spec.steps[-1]
        assert isinstance(step, FilterStep), "where(has=) 应当追加一个 FilterStep"
        return step.has

    from_locator = last_filter_spec(by_locator)
    from_element = last_filter_spec(by_element)
    assert from_locator is not None and from_element is not None
    assert type(from_locator) is type(from_element), "两种写法必须产出同一种内部表示"
    assert not hasattr(from_locator, "spec"), "装进去的不该还是 Locator（那正是原先的 bug）"
    # 描述与校验都能正常工作——原先这两处都会 AttributeError
    assert from_locator.describe() == "css=.cell"
    assert from_locator.frames == () and from_locator.steps == ()


def test_where_has_rejects_non_locator_at_call_site(view):
    """非法 ``has=`` 必须在**调用点**抛 ``ConfigError``，而不是拖到解析或取证时。

    「配置错误越早报越省事」是本包反复强调的口径；更重要的是：拖到取证时才炸，
    恰好发生在**测试已经失败、最需要诊断信息**的那一刻。
    """
    for bad in ("#panel", 42, ["x"], object()):
        with pytest.raises(ConfigError) as info:
            view.rows.where(has=bad)
        assert "has=..." in str(info.value), "错误消息要指出是哪个参数错了"
        assert "Locator" in str(info.value), "错误消息要给出正确写法"

        # 单个元素入口走的是同一份实现，行为必须一致
        with pytest.raises(ConfigError):
            view.panel.where(has=bad)


def test_where_visible_narrows_collection_on_css_base(view):
    """``where(visible=)`` 在真实 DOM 上按可见性收窄（CSS ``:visible`` 伪类）。"""
    visible = view.opts.where(visible=True)
    assert isinstance(visible, ElementList)
    assert visible.count == 2
    assert visible.texts == ["可见 A", "可见 C"]

    hidden = view.opts.where(visible=False)
    assert hidden.count == 1
    assert hidden.texts == ["隐藏 B"]


def test_where_visible_applies_to_the_drilled_selector(view):
    """★ ``where(visible=)`` 必须作用在**被下钻的那个选择器**上。

    ``#vis_panel`` 本身可见，两条 ``.vrow`` 里只有一条可见。因此：
    正确语义（把 ``:visible`` 追加到 ``.vrow``）→ 命中 1 条；
    错误语义（把 ``:visible`` 追加到基选择器 ``#vis_panel``）→ 命中 2 条。
    """
    narrowed = view.vis_panel.find_all(".vrow").where(visible=True)
    assert narrowed.count == 1, "visible 收窄必须落在下钻后的选择器上，而不是基选择器上"
    assert narrowed.first.text == "可见行"

    assert view.vis_panel.find_all(".vrow").where(visible=False).count == 1
    # 基选择器上没有追加任何伪类（否则链的语义就被改写了）
    assert narrowed.selector == "css=#vis_panel >> css=.vrow:visible"


def test_where_visible_requires_css_base(view):
    """非 CSS 基选择器 → ``ConfigError``（**绝不静默忽略**该参数）。"""
    with pytest.raises(ConfigError) as info:
        view.role_items.where(visible=True)
    assert "CSS" in str(info.value)

    # 非 CSS 的下钻步骤同样不能追加伪类
    with pytest.raises(ConfigError):
        view.panel.find(L.role("listitem")).where(visible=True)

    # 已经收窄过（索引 / 过滤）的链上不允许再追加伪类：宁可变红也不猜语义
    with pytest.raises(ConfigError):
        view.rows.nth(0).where(visible=True)
    with pytest.raises(ConfigError):
        view.rows.where(text="行二").where(visible=True)


# ══════════════════════════════════════════════════════════════════════════
# 集合语义的边界（清单 19~21）
# ══════════════════════════════════════════════════════════════════════════
def test_element_list_has_no_click(view):
    """集合**不提供** click / fill：批量动作必须用 ``each()`` 显式表达。"""
    for name in ("click", "fill", "press", "hover", "dblclick", "check"):
        assert not hasattr(ElementList, name), f"ElementList 不该提供 {name}"
        assert not hasattr(view.rows, name), f"集合实例上不该出现 {name}"
    assert hasattr(ElementList, "each"), "批量动作的显式出口是 each"


def test_element_list_each_applies_action(view, dview, fake_scope):
    """``each()``：对每个元素施加动作（真实浏览器 + 替身各验一次）。"""
    view.click_every_cell()
    assert view.click_log.text == "点击了:行三", "each 按顺序施加，最后一个动作留下痕迹"

    fake_scope.log.reset()
    dview.rows.each(lambda row: row.click())
    assert fake_scope.log.count("click") == 3


def test_element_list_iteration_and_index(view):
    """迭代与索引：``for`` / ``[i]`` / ``[-1]`` / ``len()``。"""
    assert [row.text for row in view.rows] == ["行一", "行二", "行三"]
    assert [row.text for row in view.rows] == ["行一", "行二", "行三"], "同一集合可重复遍历"
    assert view.rows[0].text == "行一"
    assert view.rows[-1].text == "行三"
    assert len(view.rows) == 3
    assert view.rows.map(lambda row: row.text) == ["行一", "行二", "行三"]


# ══════════════════════════════════════════════════════════════════════════
# 「属性即取值、方法即状态」（清单 22、23）
# ══════════════════════════════════════════════════════════════════════════
def test_property_read_waits(scope, view):
    """属性读是**取值**：元素还没出现时会等（等待由引擎的 auto-wait 负责）。"""
    view.open_btn.click()  # 夹具在 300ms 后才插入 #late
    assert view.late.exists() is False, "夹具确保元素此刻还不存在"

    started = time.monotonic()
    assert view.late.text == "迟到内容"
    waited = time.monotonic() - started
    assert waited >= 0.2, f"属性读必须真的等待元素出现（实测等了 {waited:.3f}s）"


def test_boolean_query_does_not_wait(scope, view):
    """判定方法是**问状态**：立即返回，绝不等待（因此可以直接做 ``retry`` 的 until）。"""
    started = time.monotonic()
    assert view.late.exists() is False
    assert view.late.is_visible() is False
    assert view.late.is_hidden() is True
    elapsed = time.monotonic() - started

    assert elapsed < 1.0, (
        f"布尔查询真的等待了 {elapsed:.3f}s（action 超时是 {scope.timeouts.action}s）——"
        f"「方法即状态」这条契约被破坏"
    )
    assert isinstance(view.title.exists(), bool)
    assert isinstance(view.title.is_visible(), bool)


# ══════════════════════════════════════════════════════════════════════════
# 刻意不提供的能力（清单 24）与参数化收窄（清单 25）
# ══════════════════════════════════════════════════════════════════════════
def test_element_is_not_callable(view):
    """``Element`` **不实现** ``__call__``：``view.title()`` 是明确错误。

    （注意：``Element`` 作为**类**本身当然可调用——类调用即构造；这里断言的是
    「实例不可调用」，也就是类里没有定义 ``__call__``。）
    """
    assert "__call__" not in vars(Element)
    assert "__call__" not in vars(ElementList)
    assert not callable(view.title)
    assert not callable(view.rows)
    with pytest.raises(TypeError):
        view.title()  # type: ignore[operator]
    with pytest.raises(TypeError):
        view.rows()  # type: ignore[operator]


def test_parameterized_locator_returns_narrowed_element(view):
    """参数化收窄：意图方法里一行表达「这次要找哪一个」。"""
    assert view.row_named("行二").text == "行二"
    assert isinstance(view.row_named("行二"), Element)

    # 与「声明里只放怎么找、方法里只放找哪一个」这条一致的另一种写法
    assert view.second_row_cell().text == "行二"
    assert view.second_row_cell().selector == "css=#panel >> css=.row >> nth(1) >> css=.cell"


# ══════════════════════════════════════════════════════════════════════════
# 链式契约（清单 26~30）
# ══════════════════════════════════════════════════════════════════════════
def test_interaction_chain_returns_self(view):
    """交互类 ``return self``：``fill().press()`` 落在**同一个** Element 上。"""
    element = view.text_input
    assert element.fill("季度报表") is element
    assert element.press("Tab") is element
    assert view.text_input.value == "季度报表"

    checkbox = view.checkbox
    assert checkbox.check() is checkbox
    assert checkbox.uncheck() is checkbox

    select = view.select
    assert select.select_option("b") is select
    assert select.value == "b"


def test_wait_chain_returns_self(view):
    """等待类 ``return self``：``wait_until_visible().click()``。"""
    element = view.title
    assert element.wait_until_visible() is element
    assert element.wait_until_attached() is element
    assert element.wait_until_enabled() is element
    assert element.click() is element

    hidden = view.late
    assert hidden.wait_until_hidden() is hidden


def test_drill_chain_composes(view):
    """下钻链：``panel.find().nth().find().click()`` 一条链走到底。"""
    chain = view.panel.find(".row").nth(1).find(".cell")
    assert chain.click() is chain, "交互方法 return self，链可以继续往下接"
    assert view.click_log.text == "点击了:行二"


def test_value_access_terminates_chain(view):
    """取值类返回值（链在此终止）：``str`` / ``int`` / ``dict`` / ``bool``。"""
    assert isinstance(view.title.text, str)
    assert isinstance(view.text_input.value, str)
    assert isinstance(view.title.html, str)
    assert isinstance(view.title.attrs, dict)
    assert isinstance(view.rows.count, int)
    assert isinstance(view.rows.texts, list)
    assert isinstance(view.title.exists(), bool)


def test_collection_iteration_chain(view):
    """集合遍历链：``for row in view.rows: row.find(...).click()``。"""
    clicks = 0
    for row in view.rows:
        row.find(".cell").click()
        clicks += 1
    assert clicks == 3
    assert view.click_log.text == "点击了:行三"


# ══════════════════════════════════════════════════════════════════════════
# 任务 4.2b：ElementList 的取值次数与缓存/失效策略
# ══════════════════════════════════════════════════════════════════════════
def test_element_list_traversal_resolves_count_exactly_once(dview, fake_scope):
    """★ 任务 4.2b：**一次遍历只发生 1 次集合级解析**（``count`` 只求值一次）。

    现有实现选择的是「**不缓存**集合内容，但一次遍历只数一次」：
    ``__iter__`` 是惰性生成器，``range(self.count)`` 在进入循环时求值**一次**，
    之后每个元素各自用自己的解析链取值。因此集合级 IPC = 1，元素级 IPC = N。
    """
    fake_scope.log.reset()
    texts = [row.text for row in dview.rows]

    assert texts == ["第一行", "第二行", "第三行"]
    assert fake_scope.log.count("count") == 1, (
        f"一次遍历只应数一次匹配数，实际 {fake_scope.log.count('count')} 次"
    )
    assert fake_scope.log.count("inner_text") == 3
    assert fake_scope.log.count("nth") == 3, "元素是通过 nth(i) 惰性派生的"


def test_element_list_len_plus_indexed_reads_is_n_plus_one(dview, fake_scope):
    """任务 4.2b 的实测数字：``len()`` + 逐个取值 = **N+1** 次往返。"""
    fake_scope.log.reset()
    rows = dview.rows
    total = len(rows)
    values = [rows.nth(index).text for index in range(total)]

    assert values == ["第一行", "第二行", "第三行"]
    ipc = fake_scope.log.count("count") + fake_scope.log.count("inner_text")
    assert ipc == total + 1, f"应为 N+1={total + 1} 次往返，实际 {ipc}"


def test_element_list_texts_is_batched_but_attrs_is_not(dview, fake_scope):
    """★ 同类批量取值，一个批量、一个逐个——这是实现里的**不一致**，用断言记录下来。

    ``texts`` / ``values`` 走引擎的 ``all_inner_texts()`` / ``all_input_values()``（1 次往返），
    而 ``attrs(name)`` 是 ``[item.attribute(name) for item in self]``（N 次往返）。
    """
    fake_scope.log.reset()
    assert dview.rows.texts == ["第一行", "第二行", "第三行"]
    assert fake_scope.log.count("all_inner_texts") == 1
    assert fake_scope.log.count("inner_text") == 0

    fake_scope.log.reset()
    attributes = dview.rows.attrs("data-x")
    assert attributes == [None, None, None]
    assert fake_scope.log.count("get_attribute") == 3, "attrs 目前是逐个取值（N 次往返）"


def test_element_list_is_not_cached_across_actions(dview, fake_scope):
    """不缓存的证据：每次访问 / 每次动作都重新向引擎要一次。

    这条与「一次遍历只数一次」并不矛盾：解析次数按**集合级操作**计，
    而不是按元素级操作计。若将来改成缓存，这条断言会变红，逼迫重新讨论失效策略。
    """
    fake_scope.log.reset()
    assert dview.rows.count == 3
    assert dview.rows.count == 3
    assert fake_scope.log.count("count") == 2, "两次 count 访问 = 两次解析（没有缓存）"

    fake_scope.log.reset()
    row = dview.rows.nth(0)
    assert row.text == "第一行"
    assert row.text == "第一行"
    assert fake_scope.log.count("inner_text") == 2, "同一个 Element 对象也每次都重新解析"
