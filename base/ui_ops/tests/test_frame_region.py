"""iframe **区域**（:class:`~ui_ops.ui.locator.Frame`）与帧链选择的回归。

**这一组测试对照的是 `business/` 里已经存在的真实需求**，而不是凭空设计的能力。
证据（迁移前统计）：

* ``zoffice_edit_page.py``（29 处）—— ``#IBM-iframe`` 内嵌 ``#editorFrame``，**嵌套**
* ``preview_page.py``（15 处）—— ``get_largest_frame()``，**靠面积猜**（而 iframe 可能无宽高）
* ``file_release_page.py``（34 处）—— ``iframe[src*='file_release']``，**手写 CSS 按 URL 找**

三条对应本文件的三组测试：**嵌套**、**无宽高也能选中**、**按 URL/id/class 找**。

**刻意的非目标**（写在测试里是为了让「不做」也可被检索到）：
**不自动递归查找嵌套 iframe**。跨域 iframe 进不去（``SecurityError``），
自动递归只会在某层静默停住；且它把「多候选先找到谁算谁」变成默认行为——
正是本包严格模式要消灭的失效模式。层级必须显式写出。
"""

from __future__ import annotations

import pytest

from ui_ops import L, Locator, View
from ui_ops.adapter.locator import FrameSpec, flatten_frames, frame_spec_of
from ui_ops.errors import ConfigError
from ui_ops.ui.locator import Frame


# ══════════════════════════════════════════════════════════════════════════
# FrameSpec：值对象契约
# ══════════════════════════════════════════════════════════════════════════
def test_frame_spec_requires_a_basis():
    """★ 至少要给一个选择依据——「说不出选哪个」是配置错误，构造期就拒绝。

    这与 ``settle(desc=)`` / ``pause(reason=)`` 是同一条纪律：
    说不出在等什么、说不出选哪个，都不该被默默接受。
    """
    with pytest.raises(ConfigError) as info:
        FrameSpec()

    assert "依据" in str(info.value)


def test_frame_spec_accepts_each_basis_individually():
    """四种依据各自独立可用（不要求组合）。"""
    assert FrameSpec(selector="#a").describe() == "#a"
    assert FrameSpec(src_contains="/x").describe() == "src~/x"
    assert FrameSpec(title_contains="预览").describe() == "title~预览"
    assert FrameSpec(name="editor").describe() == "name=editor"


def test_frame_spec_describe_is_readable():
    """描述文本要能直接进异常与证据（人读得懂，不用去查代码）。"""
    spec = FrameSpec(src_contains="/file_release")

    assert "file_release" in spec.describe()


# ══════════════════════════════════════════════════════════════════════════
# 需求 1：嵌套 iframe
# ══════════════════════════════════════════════════════════════════════════
def test_frame_nesting_builds_a_chain_from_the_root():
    """★ 嵌套按**从页面根算起**的顺序展开（``zoffice_edit_page`` 的形状）。"""
    ibm = Frame("#IBM-iframe")
    editor = ibm.frame("#editorFrame")

    chain = [item.describe() for item in flatten_frames((editor.spec,))]

    assert chain == ["#IBM-iframe", "#editorFrame"]


def test_nested_frame_locator_carries_the_whole_chain():
    """区域里取出的定位器带着完整帧链（这是「元素在哪个 iframe」的唯一依据）。"""
    editor = Frame("#IBM-iframe").frame("#editorFrame")

    locator = editor.css("#save")

    assert locator.spec.frame_chain_text() == ("#IBM-iframe", "#editorFrame")


def test_nesting_is_immutable():
    """``ibm.frame(...)`` **不改动** ``ibm``（派生新对象，与 ``Locator`` 的修饰器一致）。"""
    ibm = Frame("#IBM-iframe")

    ibm.frame("#editorFrame")

    assert ibm.describe() == "#IBM-iframe"
    assert flatten_frames((ibm.spec,)) == (ibm.spec,)


def test_three_level_nesting():
    """三层嵌套也成立（「一层 iframe 里嵌多个」的实际深度可能更深）。"""
    a = Frame("#a")
    b = a.frame("#b")
    c = b.frame("#c")

    assert [x.describe() for x in flatten_frames((c.spec,))] == ["#a", "#b", "#c"]


def test_nested_chain_survives_locator_frame_call():
    """区域链与 ``Locator.frame()`` 叠加时顺序不乱。"""
    editor = Frame("#IBM-iframe").frame("#editorFrame")

    locator = editor.css("#inner").frame("#deeper")

    assert locator.spec.frame_chain_text() == ("#IBM-iframe", "#editorFrame", "#deeper")


# ══════════════════════════════════════════════════════════════════════════
# 需求 2：无宽高也能选中（取代「按面积取最大」）
# ══════════════════════════════════════════════════════════════════════════
def test_filter_by_content_is_available():
    """★ ``filter(has=...)``：按「里面有没有目标元素」选，**不依赖宽高**。

    旧包 ``get_largest_frame()`` 算 ``width*height`` 取最大——iframe 没有宽高时会选错
    （``preview_page.py`` 至今用着它）。这个依据在有/无宽高的 iframe 上都成立。
    """
    frame = Frame("iframe").filter(has=L.css("#editor .paging"))

    assert "has" in frame.describe()
    assert ".paging" in frame.describe()


def test_filter_keeps_selector_basis():
    """``filter`` 保留原有的选择依据（不是替换掉）。"""
    frame = Frame("#container").filter(has=L.css("#inner"))

    described = frame.describe()

    assert "#container" in described and "has" in described


def test_filter_result_can_hold_locators():
    """按内容选出的区域照样能声明定位器（链文本同时保留选择器与 has 依据）。"""
    preview = Frame("iframe").filter(has=L.css("#editor .paging"))

    locator = preview.css("#toolbar")

    chain = locator.spec.frame_chain_text()
    assert len(chain) == 1
    assert "iframe" in chain[0] and ".paging" in chain[0]


def test_filter_rejects_target_with_steps():
    """★ ``has`` 里的目标**不能带步骤链**：``:has()`` 是引擎选择器语法，表达不了下钻。

    与其悄悄丢掉后半段（静默降级），不如明确拒绝——这条纪律在本包里一以贯之。
    """
    with pytest.raises(ConfigError) as info:
        Frame("iframe").filter(has=L.css("#a").nth(0))

    assert "步骤" in str(info.value)


def test_filter_rejects_target_with_frame_chain():
    """``has`` 里的目标也不能自带 frame 链（``:has()`` 跨不了 iframe）。"""
    with pytest.raises(ConfigError) as info:
        Frame("iframe").filter(has=L.css("#a").frame("#f"))

    assert "frame" in str(info.value)


# ══════════════════════════════════════════════════════════════════════════
# filter(has=...) 的运行时归类：未命中 / 多命中是「当时的事实」，结构错误才是「配置」
# ══════════════════════════════════════════════════════════════════════════
class _FakeLocator:
    """只实现 ``_enter_frame_by_content`` 用到的判据：``count()``。"""

    def __init__(self, count: int) -> None:
        self._count = count

    def count(self) -> int:
        return self._count


class _FakeFrame:
    """按内容挑 iframe 需要的最小协议：``frames``（帧树快照）与 ``locator(t).count()``。"""

    def __init__(self, name: str, markers: tuple[str, ...] = ()) -> None:
        self.name = name
        self._markers = set(markers)
        self.frames: tuple["_FakeFrame", ...] = ()

    def locator(self, target: str) -> _FakeLocator:
        return _FakeLocator(1 if target in self._markers else 0)


def _fake_page_with(*children: _FakeFrame) -> _FakeFrame:
    """主 frame 在前、子 frame 随后（与 ``page.frames`` 的深度优先顺序一致）。"""
    root = _FakeFrame("page")
    root.frames = (root, *children)
    return root


def test_filter_runtime_zero_hit_raises_target_not_matched():
    """★ 运行时 0 命中 → ``TargetNotMatched``（不再是 ConfigError）：这是「当时的事实」。

    iframe 可能尚未加载完成（``page.frames`` 是当时的快照），消息因此显式指向
    「settle 后重试」。归类错误的代价：调用方按 ConfigError 去改声明，
    而页面其实只是还没就绪——排查方向被带偏。
    另外，这两个 Target 异常**刻意不进** retry 的瞬时白名单：
    ``filter(has=...)`` 是按当前帧树重新求值的廉价操作，settle 后重新定位即可；
    无脑重试只会把确定性失败放大成 N 倍耗时（与「0 匹配是明确失败，不是超时」同纪律）。
    """
    from ui_ops.adapter import locator as locator_module
    from ui_ops.errors import TargetAmbiguous, TargetNotMatched
    from ui_ops.scope.retry import TRANSIENT

    root = _fake_page_with(_FakeFrame("left"), _FakeFrame("right"))
    layer = Frame("iframe").filter(has=L.css("#marker")).spec

    with pytest.raises(TargetNotMatched) as info:
        locator_module._enter_frame_by_content(root, layer, root)

    assert not isinstance(info.value, ConfigError)
    assert info.value.selector == "#marker"
    assert "settle" in str(info.value), "消息必须提示「iframe 可能尚未加载完成，settle 后重试」"
    assert "iframe" in str(info.value)
    assert TargetNotMatched not in TRANSIENT and TargetAmbiguous not in TRANSIENT, (
        "这两类异常刻意不进 retry 瞬时白名单（白名单只有 TargetDetached / TargetNotActionable）"
    )


def test_filter_runtime_multi_hit_raises_target_ambiguous():
    """★ 运行时多命中 → ``TargetAmbiguous`` 且携带命中数（与严格模式同一纪律）。

    静默取第一个会把「选错」变成默认行为；「命中几个候选」必须直接告诉调用方。
    """
    from ui_ops.adapter import locator as locator_module
    from ui_ops.errors import TargetAmbiguous

    root = _fake_page_with(
        _FakeFrame("left", markers=("#marker",)),
        _FakeFrame("right", markers=("#marker",)),
    )
    layer = Frame("iframe").filter(has=L.css("#marker")).spec

    with pytest.raises(TargetAmbiguous) as info:
        locator_module._enter_frame_by_content(root, layer, root)

    assert not isinstance(info.value, ConfigError)
    assert info.value.matches == 2, "「命中几个候选」要直接进异常上下文"
    assert "#marker" in str(info.value)
    assert "收窄" in str(info.value), "报错要给出下一步（怎么把依据写清楚）"


def test_filter_runtime_structural_error_stays_config_error():
    """★ 结构错误（has 带步骤链）仍是 ``ConfigError``，与两类 Target 异常分属两类。

    「怎么重跑都不会对」（声明写错了）与「当时没就绪」（0 命中）必须分开：
    前者改代码，后者等页面——异常类型就是排查方向。
    """
    from dataclasses import replace as dc_replace

    from ui_ops.adapter import locator as locator_module
    from ui_ops.adapter.locator import IndexStep
    from ui_ops.errors import TargetAmbiguous, TargetNotMatched

    root = _fake_page_with(_FakeFrame("left", markers=("#marker",)))
    layer = Frame("iframe").filter(has=L.css("#marker")).spec
    broken = dc_replace(layer, has=L.css("#marker").spec.with_(steps=(IndexStep(0),)))

    with pytest.raises(ConfigError) as info:
        locator_module._enter_frame_by_content(root, broken, root)

    assert "步骤" in str(info.value)
    assert not isinstance(info.value, (TargetNotMatched, TargetAmbiguous))


# ══════════════════════════════════════════════════════════════════════════
# 需求 3：按 URL / id / class 找 iframe
# ══════════════════════════════════════════════════════════════════════════
def test_frame_by_src_fragment():
    """★ 按 ``src`` 片段找 iframe —— 这是 ``file_release_page.py:27`` 手写 CSS 的替代。

    旧写法：``self.iframe.get_iframe("iframe[src*='file_release']")``（字符串拼 CSS）。
    新写法：``Frame(src_contains="file_release")``（结构化参数，不用记 CSS 语法）。
    """
    frame = Frame(src_contains="file_release")

    assert frame.spec.src_contains == "file_release"
    assert "file_release" in frame.describe()


def test_frame_by_title_and_name():
    """标题与 name 同样是一等依据（无宽高 iframe 的常见可识别属性）。"""
    assert Frame(title_contains="文档预览").spec.title_contains == "文档预览"
    assert Frame(name="editor").spec.name == "editor"


def test_locator_frame_accepts_keyword_basis():
    """``Locator.frame(src_contains=...)`` 也可用（不必先建区域对象）。"""
    locator = L.css("#save").frame(src_contains="/file_release")

    assert locator.spec.frame_chain_text() == ("src~/file_release",)


def test_locator_frame_selector_text_includes_attributes():
    """``src_contains`` 要真的翻译进引擎选择器（否则「按 URL 找」只是说法）。"""
    from ui_ops.adapter import locator as locator_module

    spec = FrameSpec(src_contains="file_release")

    assert 'src*="file_release"' in locator_module._selector_text(spec)


def test_locator_frame_selector_text_combines_bases():
    """多个依据合并成一条选择器（一次往返，而不是多次试）。"""
    from ui_ops.adapter import locator as locator_module

    spec = FrameSpec(selector="#box", title_contains="预览")

    text = locator_module._selector_text(spec)

    assert "#box" in text and 'title*="预览"' in text


# ══════════════════════════════════════════════════════════════════════════
# 向后兼容：字符串写法不变
# ══════════════════════════════════════════════════════════════════════════
def test_string_frame_is_normalized_to_spec():
    """★ 既有的 ``.frame("#x")`` 写法**继续可用**（迁移期不能因为它改一遍全量代码）。"""
    spec = frame_spec_of("#frame")

    assert isinstance(spec, FrameSpec)
    assert spec.selector == "#frame"


def test_framespec_passed_through_unchanged():
    """已经是 ``FrameSpec`` 时原样返回（不重复包装）。"""
    original = FrameSpec(selector="#a")

    assert frame_spec_of(original) is original


def test_bad_frame_element_is_rejected():
    """帧链元素类型不对时明确报错（不静默忽略这一层）。"""
    with pytest.raises(ConfigError):
        frame_spec_of(123)  # type: ignore[arg-type]


def test_locator_frame_rejects_positional_and_keyword_together():
    """位置参数与关键字不能同时给（避免「到底哪个生效」的歧义）。"""
    with pytest.raises(ConfigError):
        L.css("#a").frame("#x", src_contains="/y")


def test_locator_frame_requires_something():
    """什么都不给时明确报错。"""
    with pytest.raises(ConfigError):
        L.css("#a").frame()


# ══════════════════════════════════════════════════════════════════════════
# 区域作为 View 的类属性
# ══════════════════════════════════════════════════════════════════════════
class RegionView(View):
    """区域声明的典型形态（对照 ``zoffice_edit_page`` / ``preview_page``）。"""

    route = "/phase3.html"

    ibm = Frame("#IBM-iframe")
    editor = ibm.frame("#editorFrame")

    outside = L.css("#outside").desc("页面根上的元素")
    inside = editor.css("#inside").desc("iframe 内元素")
    by_src = Frame(src_contains="file_release").css("#release").desc("按 src 找的 iframe 内")

    def read_outside(self) -> str:
        """意图方法：让 ``outside`` 被真实使用（契约自检要求定位器有用武之地）。"""
        return self.outside.text

    def read_inside(self) -> str:
        """意图方法：让 ``inside`` 被使用。"""
        return self.inside.text

    def read_by_src(self) -> str:
        """意图方法：让 ``by_src`` 被使用。"""
        return self.by_src.text


def test_frame_is_not_transformed_on_access():
    """★ ``Frame`` 是**区域**，访问时返回自己——不会变成 ``Element``。

    这是「组合而非继承 ``Locator``」的原因：``Locator`` 是描述符，
    访问会变身成 ``Element``，那样 ``editor.css(...)`` 就无法使用了。
    """
    assert isinstance(RegionView.editor, Frame)


def test_region_access_through_instance_still_works():
    """通过实例访问区域同样返回 ``Frame``（描述符协议在实例上也成立）。"""
    class FakeScope:
        class timeouts:  # noqa: N801 - 测试替身
            action = 1.0

    instance = RegionView(FakeScope())

    assert isinstance(instance.editor, Frame)
    assert isinstance(instance.ibm, Frame)


def test_locator_declared_in_region_keeps_the_chain():
    """区域里声明的定位器带着帧链（声明处一眼可见「这个元素在 iframe 里」）。"""
    assert RegionView.inside.spec.frame_chain_text() == ("#IBM-iframe", "#editorFrame")


def test_locator_declared_outside_has_no_chain():
    """页面根上的元素**没有**帧链（穿插混乱的根源就是这里说不清）。"""
    assert RegionView.outside.spec.frame_chain_text() == ()


def test_region_by_src_chain():
    """按 ``src`` 找的区域，其链文本如实反映依据。"""
    assert RegionView.by_src.spec.frame_chain_text() == ("src~file_release",)


def test_regions_do_not_appear_as_locators():
    """★ 区域**不**进入 ``__locators__``（它不是定位目标，别混进契约校验）。"""
    names = set(RegionView.__locators__)

    assert "inside" in names and "outside" in names
    assert "ibm" not in names and "editor" not in names


def test_region_contract_check_does_not_report_false_problems():
    """区域的存在不该让契约自检误报（重复 key / 未使用）。"""
    assert RegionView.contract_problems() == ()


# ══════════════════════════════════════════════════════════════════════════
# 刻意的非目标
# ══════════════════════════════════════════════════════════════════════════
def test_no_automatic_recursive_frame_discovery():
    """★ **不做自动递归查找嵌套 iframe** —— 这是设计决定，不是未实现。

    理由（三条，都可验证）：

    1. **跨域 iframe 进不去**：连 ``contentWindow.addEventListener`` 都会 ``SecurityError``，
       自动递归必然在某层断掉，而「断在哪一层」对使用者完全不可见；
    2. **O(n) 次协议往返**：要进去逐个探测，同步 API 下每次都是真实往返；
    3. **把「选错」变成默认**：多个候选时「先找到谁算谁」，正是严格模式要消灭的失效模式。

    因此帧链必须**显式声明**。本测试断言：``Frame`` 不提供任何「自动找」入口。
    """
    forbidden = {"auto", "auto_find", "find_deep", "recursive", "search", "largest"}

    assert not (forbidden & set(dir(Frame))), "Frame 上出现了「自动查找」类入口"


def test_no_size_based_frame_selection():
    """★ **不做按面积选 iframe**（旧包 ``get_largest_frame`` 的做法）。

    iframe 可能没有宽高（用户实测场景），此时按面积取最大必然选错——
    而它不会报错，只会选到一个「看起来也像」的 iframe。
    """
    assert not hasattr(Frame, "largest")
    assert not hasattr(Frame, "by_area")
