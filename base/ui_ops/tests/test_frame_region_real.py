"""iframe 区域的**真实浏览器**回归：嵌套、按内容选、按 URL 选。

这些用例跑真实 Chromium（与 ``test_adapter_primitives.py::test_frame_chain_real_browser`` 同一条路径）。
单独一个文件是因为它们验证的是 P0 新增的三条能力，而不是既有的单层 frame 链：

* **嵌套**：``#outer`` 内嵌 ``#inner``（对照 ``zoffice_edit_page`` 的 ``#IBM-iframe`` → ``#editorFrame``）
* **按内容选**：``Frame("iframe").filter(has=...)``（取代旧包按面积取最大）
* **按 URL 选**：``Frame(src_contains=...)``（对照 ``file_release_page.py`` 手写 ``iframe[src*=...]``）

用真实引擎而不是替身，是因为**这些能力的正确性完全落在引擎的选择器求值上**
（``frame_locator`` 链、``:has()`` 语法）：替身只能验证「我们传了什么」，
验证不了「引擎是否真的按那个语义选中了那一层」。
"""

from __future__ import annotations

import pytest

from ui_ops import L, View, check
from ui_ops.ui.locator import Frame

# ══════════════════════════════════════════════════════════════════════════
# 契约：对应 phase3_frames.html 的嵌套结构
# ══════════════════════════════════════════════════════════════════════════
class FramesView(View):
    """嵌套 iframe 页面（``#outer`` → ``#inner``）的契约。"""

    route = "/phase3_frames.html"

    # ── 区域声明 ──
    outer = Frame("#outer")
    inner = outer.frame("#inner")

    # ── 页面根上的元素（对照组：不在任何 iframe 里） ──
    page_root = L.css("#page_root").desc("页面根上的文本")
    page_only = L.css("#page_only").desc("只在页面根出现的元素")

    # ── 各层内部的元素（同名 id，靠区域区分） ──
    outer_marker = outer.css("#outer_marker").desc("外层 iframe 内的标记")
    inner_marker = inner.css("#inner_marker").desc("内层 iframe 内的标记")

    # ── 按 URL 找 iframe（src 含 by_src） ──
    by_src = Frame(src_contains="phase3_by_src").css("#by_src_marker").desc("按 src 找到的 iframe 内")

    # ── 按内容找 iframe（无 id 的那个） ──
    by_content = Frame("iframe").filter(has=L.css("#content_marker")).css(
        "#content_marker"
    ).desc("按内容找到的 iframe 内")

    # ── 层级反例用：故意写错层级，应当取不到 ──
    wrong_outer = outer.css("#inner_marker").desc("外层里的内层元素（应为空）")
    wrong_inner = inner.css("#outer_marker").desc("内层里的外层元素（应为空）")
    wrong_content = outer.css("#content_marker").desc("#outer 里的按内容标记（应为空）")

    # ── 意图方法（让契约自检不报「未使用」） ──
    def read_page_root(self) -> str:
        """读页面根上的文本。"""
        return self.page_root.text

    def read_page_only(self) -> str:
        """读只在页面根出现的元素。"""
        return self.page_only.text

    def read_outer(self) -> str:
        """读外层 iframe 内的文本。"""
        return self.outer_marker.text

    def read_inner(self) -> str:
        """读内层 iframe 内的文本。"""
        return self.inner_marker.text

    def read_by_src(self) -> str:
        """读按 src 找到的 iframe 内的文本。"""
        return self.by_src.text

    def read_by_content(self) -> str:
        """读按内容找到的 iframe 内的文本。"""
        return self.by_content.text

    def inner_marker_from_outer_exists(self) -> bool:
        """内层元素从外层能否取到（应当 False）。"""
        return self.wrong_outer.exists()

    def outer_marker_from_inner_exists(self) -> bool:
        """外层元素从内层能否取到（应当 False）。"""
        return self.wrong_inner.exists()

    def by_content_from_outer_exists(self) -> bool:
        """``#content_marker`` 能否从 ``#outer`` 里取到（应当 False）。"""
        return self.wrong_content.exists()

    def by_content_exists(self) -> bool:
        """按内容选中的区域里是否有 ``#content_marker``（应当 True）。"""
        return self.by_content.exists()


@pytest.fixture
def frames(scope) -> FramesView:
    """导航到嵌套 iframe 夹具。"""
    return scope.goto(FramesView)


# ══════════════════════════════════════════════════════════════════════════
# 需求 2：同页面内 iframe 内外穿插
# ══════════════════════════════════════════════════════════════════════════
def test_page_root_element_is_reachable(frames):
    """★ 页面根上的元素**不需要**任何 frame 声明就能取到（穿插混乱的一半）。"""
    assert frames.read_page_root() == "页面根文本"


def test_page_root_and_iframe_elements_coexist(frames):
    """★ 同一次流程里，页面根与 iframe 内的元素可以**交替**访问而不互相干扰。

    这正是「不在 iframe 和在 iframe 同时出现在一个 page 封装中」的核心诉求：
    声明处写清楚各自在哪一层，调用处就不需要切换任何状态。
    """
    assert frames.read_page_root() == "页面根文本"
    assert frames.read_outer() == "外层 iframe 文本"
    assert frames.read_page_only() == "只在页面根"
    assert frames.read_inner() == "内层 iframe 文本"
    # 再来一轮（交错方向相反），证明没有「切换后就回不去」的隐藏状态
    assert frames.read_inner() == "内层 iframe 文本"
    assert frames.read_page_root() == "页面根文本"


# ══════════════════════════════════════════════════════════════════════════
# 需求 1：嵌套 iframe
# ══════════════════════════════════════════════════════════════════════════
def test_nested_frame_is_reachable(frames):
    """★ 两层嵌套里的元素取得到（``#outer`` → ``#inner``）。"""
    assert frames.read_inner() == "内层 iframe 文本"


def test_outer_and_inner_are_distinct(frames):
    """★ 外层与内层各自取到**自己的**元素（证明链真的落到了正确那一层）。

    若帧链少了一层，``inner_marker`` 会找不到；若多了一层，``outer_marker`` 会找不到。
    因此这两个断言一起把「层级正确」钉死了。
    """
    assert frames.read_outer() == "外层 iframe 文本"
    assert frames.read_inner() == "内层 iframe 文本"


def test_inner_marker_is_not_visible_from_outer(frames):
    """★ 内层的元素**不能**从外层直接取到（层级必须严格对应）。

    这是「显式声明层级」的价值：如果框架偷偷递归查找，
    ``outer.css("#inner_marker")`` 也会成功——那样层级声明就失去了意义，
    写错层级也不会被发现。
    """
    assert not frames.inner_marker_from_outer_exists()


def test_outer_marker_is_not_visible_from_inner(frames):
    """反向也成立：内层取不到外层的元素（链没有「回退」的隐式行为）。"""
    assert not frames.outer_marker_from_inner_exists()


# ══════════════════════════════════════════════════════════════════════════
# 需求 3：按 URL / 内容找 iframe
# ══════════════════════════════════════════════════════════════════════════
def test_frame_by_src_fragment(frames):
    """★ 按 ``src`` 片段选中的 iframe 里的元素取得到（真实引擎求值）。"""
    assert frames.read_by_src() == "按 src 找到的文本"


def test_frame_by_content(frames):
    """★ 按「里面有没有目标元素」选中的 iframe 取得到——**不依赖宽高**。

    夹具里那个 iframe 刻意**没有设置宽高**（无 id、无 name、无 title），
    只有内容特征可辨。旧包 ``get_largest_frame()`` 在这个页面上会选错或选不出来。
    """
    assert frames.read_by_content() == "按内容找到的文本"


def test_frame_by_content_selects_the_right_one(frames):
    """按内容选中的是**那一个** iframe，不是碰巧第一个。"""
    # 页面里第一个 iframe 是 #outer，它里面没有 #content_marker
    assert not frames.by_content_from_outer_exists()
    # 而按内容选中的区域里确实有
    assert frames.by_content_exists()


# ══════════════════════════════════════════════════════════════════════════
# 与断言/证据的协同
# ══════════════════════════════════════════════════════════════════════════
def test_check_works_inside_iframe(frames):
    """断言在 iframe 里照常工作（``check`` 不关心作用域层级）。"""
    check(frames.inner_marker).to_have_text("内层 iframe 文本")


def test_frame_chain_is_reported_in_evidence(frames):
    """★ 失败时的证据里带着 **iframe 链**（「元素在第几层」是排查的第一手信息）。

    同样的定位器在页面根与在 iframe 里是完全不同的问题；没有这一项，
    排查时只能靠人工回忆「这个元素到底在不在 iframe 里」。
    """
    from ui_ops.errors import ExpectationError

    with pytest.raises(ExpectationError) as info:
        check(frames.inner_marker, desc="故意失败", timeout=0.5).to_have_text("不存在的文本")

    bundle = info.value.evidence
    assert bundle is not None
    assert bundle.resolution is not None
    # 两级嵌套如实出现在证据里
    assert bundle.resolution.frame_chain == ("#outer", "#inner")
    # 同时也进了可读描述（报告里一眼可见）
    assert "#outer" in bundle.resolution.describe()


def test_page_root_element_reports_no_frame_chain(frames):
    """页面根上的元素，证据里**没有** iframe 链（对照组，证明这一项真的在反映事实）。"""
    from ui_ops.errors import ExpectationError

    with pytest.raises(ExpectationError) as info:
        check(frames.page_root, desc="故意失败", timeout=0.5).to_have_text("不存在的文本")

    assert info.value.evidence.resolution.frame_chain == ()


# ══════════════════════════════════════════════════════════════════════════
# 歧义：按内容挑命中多个时必须报错
# ══════════════════════════════════════════════════════════════════════════
class AmbiguousView(View):
    """两个 iframe 的内容**完全一样**（``filter(has=...)`` 会命中多个）。"""

    route = "/phase3_dup_frames.html"

    ambiguous = Frame("iframe").filter(has=L.css("#dup_marker")).css(
        "#dup_marker"
    ).desc("依据不足的按内容选择")

    # 加上 id 依据后不再歧义
    narrowed = Frame("#dup_b").css("#dup_marker").desc("收窄后的选择")

    def read_ambiguous(self) -> str:
        """读那个「依据不足」的区域（应当抛错而不是返回某个 iframe）。"""
        return self.ambiguous.text

    def read_narrowed(self) -> str:
        """读收窄后的区域（应当能正常取到）。"""
        return self.narrowed.text


def test_ambiguous_has_selection_raises(scope):
    """★ 命中多个候选时**必须报错**，不许静默取第一个。

    这是与严格模式同一条纪律：``TargetAmbiguous`` 的存在理由就是
    「有多个候选时选哪个是一个决定，不该由框架替你猜」。
    按内容挑 iframe 若静默取第一个，会选到一个「看起来也像」的 iframe，
    而且全程没有任何提示——正是本包要消灭的失效模式。
    """
    from ui_ops.errors import FrameworkError

    view = scope.goto(AmbiguousView)

    with pytest.raises(FrameworkError) as info:
        view.read_ambiguous()

    message = str(info.value)
    assert "#dup_marker" in message
    # 报错要指出「有几个候选都命中」，并给出收窄建议
    assert "2" in message


def test_ambiguous_selection_can_be_narrowed(scope):
    """★ 加上 id 依据后就不再歧义（证明报错是「依据不足」而不是功能坏了）。"""
    view = scope.goto(AmbiguousView)

    assert view.read_narrowed() == "重复的标记"
    assert Frame("#dup_b").css("#dup_marker").spec.frame_chain_text() == ("#dup_b",)
