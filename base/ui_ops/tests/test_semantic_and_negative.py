"""E1 + E2 回归网：语义定位补全（`alt_text` / `title`）与否定形断言。

**这两个缺口来自 `REMAINING_WORK.md` §八 的表达力清单**：

* **E1**：定位族 8 缺 2 —— `L.alt_text()` / `L.title()` 此前不存在，
  图片按钮（`<img alt="上传">`）与 tooltip 图标按钮只能退化成 `L.css('[alt="…"]')`，
  丢了语义定位的可读性与稳定性（与 `L.role()` 同一条理由）；
* **E2**：`Check` 的否定形 —— 此前 20 个断言里只有 2 个否定式，
  「断言某东西不存在 / 不包含」只能绕道或写裸 `assert`。
  实测 Playwright 有 52 个 Locator 级 + 6 个 Page 级，我们缺 36 个。

本文件用**真实浏览器**验证这两项在真页面上确实工作——
夹具是 `fixtures/semantic.html`（含 alt / title / 重复 title / 勾选框 / 空元素）。

> **为什么单独一个夹具**：`phase4.html` 是为 R1/R2/R3 语义设计的，
> 里面没有 `alt` / `title` 元素。往它上面加会把两个关注点混在一起。
"""

from __future__ import annotations

import pytest

from ui_ops import ConfigError, L, Locator, TargetAmbiguous, View

# ══════════════════════════════════════════════════════════════════════════
# 夹具页面契约
# ══════════════════════════════════════════════════════════════════════════
class SemanticView(View):
    """``semantic.html`` 的契约。"""

    route = "/semantic.html"

    # ── E1：两种新定位方式 ──
    upload_icon = L.alt_text("上传文件").desc("上传图标（alt）")
    download_icon = L.alt_text("下载").desc("下载图标（alt）")
    save_tip = L.title("保存草稿").desc("保存按钮（title）")
    delete_tip = L.title("删除").desc("删除按钮（title）")
    dup_tips = L.title("重复提示").many().desc("重复 title 的按钮集合")
    #: 单个视图（未 .many()）——用于验证新 kind 同样受 R1 默认严格约束
    dup_title_single = L.title("重复提示").desc("重复 title（单元素视图）")

    # ── E2：否定形断言的目标 ──
    present = L.css("#present").desc("含「错误」二字的文本")
    absent_marker = L.css("#absent_marker").desc("正常文本")
    unchecked_box = L.css("#cb_unchecked").desc("未勾选的框")
    checked_box = L.css("#cb_checked").desc("已勾选的框")
    disabled_input = L.css("#inp_disabled").desc("禁用的输入框")
    empty_span = L.css("#empty_span").desc("空元素")
    nonempty_span = L.css("#nonempty_span").desc("非空元素")
    never = L.css("#never_exists_at_all").desc("页面上不存在的元素")


@pytest.fixture
def sview(scope):
    """打开夹具页并返回它的 View。"""
    return scope.goto(SemanticView)


# ══════════════════════════════════════════════════════════════════════════
# E1：alt_text / title
# ══════════════════════════════════════════════════════════════════════════
def test_alt_text_locates_image_by_alt(sview):
    """`L.alt_text()` 按图片的 alt 文本定位（E1 补的第一项）。"""
    icon = sview.upload_icon
    assert icon.exists()
    assert icon.attribute("id") == "icon_upload", "应定位到 alt=上传文件 的那张图"
    # 语义定位走的是引擎的 get_by_alt_text，不是自己拼 CSS：
    # 类属性上拿到的是 Locator 描述符，它的表达式类型就是 alt_text
    assert SemanticView.upload_icon.spec.selector.kind == "alt_text"


def test_title_locates_by_title_attribute(sview):
    """`L.title()` 按 title 属性定位（E1 补的第二项，tooltip 图标按钮）。"""
    assert sview.save_tip.exists()
    assert sview.save_tip.attribute("id") == "tip_save"
    assert sview.delete_tip.attribute("id") == "tip_delete"


def test_new_locators_keep_strict_mode(sview):
    """新定位方式必须**同样受 R1 默认严格**约束——两个同 title 的按钮应报多匹配。

    这是「补定位方式」最容易漏的一环：新 kind 若不进同一条解析链，
    就会悄悄绕过严格模式（那正是本框架要消灭的静默失效）。
    """
    with pytest.raises(TargetAmbiguous) as info:
        # 单个视图（非 .many()）在多匹配时必须报错
        _ = sview.dup_title_single.text
    assert "matches" in str(info.value).lower() or "重复提示" in str(info.value)


def test_new_locators_work_with_find(sview):
    """新定位方式必须能参与 `find()` 下钻链（两处入口都补齐了）。"""
    # 先定位到 body 内的图片，再下钻（下钻本身不该报错）
    scoped = sview.upload_icon.find("xpath=..")
    assert scoped is not None


def test_new_locator_kinds_are_validated():
    """未知的 kind 仍然报 ConfigError（新加两种没有破坏那条兜底）。"""
    from ui_ops.adapter.locator import SelectorSpec, build

    class _Node:
        def __getattr__(self, name):
            raise AssertionError(f"不该调用引擎方法 {name}")

    with pytest.raises(ConfigError):
        build(_Node(), SelectorSpec(kind="不存在的定位方式", value="x"))


def test_semantic_kinds_use_engine_semantic_api():
    """新定位方式必须走引擎的**语义 API**，而不是自己拼 CSS。

    **为什么需要这条**：补 `alt_text` / `title` 的全部理由就是「优先用语义定位
    （与 ``L.role()`` 同一条理由：最稳定，且官方文档可直接迁移）」。
    但把实现换成 ``node.locator('[alt="…"]')`` 时**行为等价**——
    上面那些行为测试照样全绿（实测验证过：这是唯一一处破坏性验证没抓住的地方）。
    因此意图必须**结构性**地守护：断言装配代码里调用的确实是语义方法。
    """
    import ast
    import inspect

    from ui_ops.adapter import locator as adapter_locator

    source = inspect.getsource(adapter_locator.build)
    tree = ast.parse(source)

    # 收集 build() 里出现的方法名（node.xxx(...) 形式）
    called = {
        node.func.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
    }

    assert "get_by_alt_text" in called, (
        "alt_text 必须走 node.get_by_alt_text()；"
        "拼 CSS（node.locator('[alt=…]')）行为等价但丢掉了语义定位的全部好处"
    )
    assert "get_by_title" in called, "title 必须走 node.get_by_title()"

    # 对照：既有的语义定位也都在（防止将来被一起改掉）
    for name in ("get_by_role", "get_by_placeholder", "get_by_label", "get_by_test_id", "get_by_text"):
        assert name in called, f"{name} 不应被改成拼 CSS"


# ══════════════════════════════════════════════════════════════════════════
# E2：否定形断言
# ══════════════════════════════════════════════════════════════════════════
def test_negative_text_assertions(sview):
    """否定形文本断言：`not_to_contain_text` / `not_to_have_text`（E2 最常用的两个）。"""
    from ui_ops import check

    check(sview.present).to_contain_text("错误")
    check(sview.present).not_to_contain_text("警告")
    check(sview.absent_marker).not_to_have_text("有错误")


def test_negative_visibility_assertions(sview):
    """`not_to_be_visible` / `not_to_be_attached`：断言「东西不在」。"""
    from ui_ops import check

    check(sview.never).not_to_be_visible()
    check(sview.never).not_to_be_attached()
    check(sview.present).to_be_visible()


def test_negative_state_assertions(sview):
    """`not_to_be_checked` / `not_to_be_enabled` / `not_to_be_editable`。"""
    from ui_ops import check

    check(sview.unchecked_box).not_to_be_checked()
    check(sview.checked_box).to_be_checked()
    check(sview.disabled_input).not_to_be_enabled()
    check(sview.disabled_input).to_be_disabled()
    check(sview.disabled_input).not_to_be_editable()


def test_empty_and_count_assertions(sview):
    """`to_be_empty` / `not_to_be_empty` / `not_to_have_count`。"""
    from ui_ops import check

    check(sview.empty_span).to_be_empty()
    check(sview.nonempty_span).not_to_be_empty()
    check(sview.dup_tips).to_have_count(2)
    check(sview.dup_tips).not_to_have_count(3)


def test_negative_attribute_and_class_assertions(sview):
    """`not_to_have_attribute` / `not_to_have_id` / `not_to_have_class`。"""
    from ui_ops import check

    check(sview.present).to_have_id("present")
    check(sview.present).not_to_have_id("absent_marker")
    check(sview.present).not_to_have_attribute("data-x", "anything")


def test_negative_assertion_failure_message_is_useful(sview):
    """否定形**失败**时消息要可读——这是 E2 的另一半价值（写得出也要看得懂）。"""
    from ui_ops import ExpectationError, check

    with pytest.raises(ExpectationError) as info:
        check(sview.present, desc="含错误的文本").not_to_contain_text("错误")

    message = str(info.value)
    assert "含错误的文本" in message, "应带上业务描述"
    assert "contain text" in message, "应说清期望（不含）什么"


def test_every_new_assertion_has_engine_backing():
    """新增的每个断言名都必须在 Playwright `expect` 上**真实存在**（不自造词汇）。

    这条与 `test_check.py` 的词汇守卫互补：那条比名字集合，这条**逐个核对
    引擎侧的 ``expect`` 真的提供它**，并确认 `Check` 上的对应方法可调用。

    > **为什么不逐个"在真页面上调用一遍"**：不同断言对目标类型有不同约束
    > （`not_to_have_values` 只对多选控件有意义、`not_to_have_value` 只对有 value
    > 的元素有意义）。硬凑成"必然成立的形式"会让测试本身变成一堆特例，
    > 反而降低可读性——**真实行为已由上面那些按语义分组的测试覆盖**。
    """
    from playwright.sync_api._generated import LocatorAssertions, PageAssertions

    from ui_ops.adapter import expectations
    from ui_ops.verify.check import Check

    def engine_names(cls):
        return {n for n in dir(cls) if n.startswith(("to_", "not_to_"))}

    everything = engine_names(LocatorAssertions) | engine_names(PageAssertions)

    # 1. 我们声明的每个名字，引擎侧都必须真的有
    missing_in_engine = sorted(set(expectations.SUPPORTED) - everything)
    assert not missing_in_engine, f"这些名字 Playwright expect 并不提供：{missing_in_engine}"

    # 2. `Check` 上必须真的挂着这些方法（不是只写在 SUPPORTED 里）
    ours = {n for n in dir(Check) if n.startswith(("to_", "not_to_"))}
    not_on_check = sorted(set(expectations.SUPPORTED) - ours)
    assert not not_on_check, f"SUPPORTED 里有但 Check 上没实现：{not_on_check}"

    # 3. 本次新增的否定形，确认在 `Check` 类上真实挂着且可调用
    assert callable(getattr(Check, "not_to_be_visible"))
    assert callable(getattr(Check, "not_to_contain_text"))
    assert callable(getattr(Check, "not_to_be_checked"))
