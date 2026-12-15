"""E4 · 全局键盘（`Scope.press` / `press_keys` / `hold` / `release`）的回归网。

**为什么需要它**：`Element.press()` 是**元素级**的——先把焦点给某个元素再发键。
但有一整类键盘交互**没有目标元素**：

* **快捷键**：`Ctrl+S` 保存、`Escape` 关弹窗；
* **Tab 顺序**：连续 `Tab` 走一遍焦点链（表单可访问性验证）；
* **按住修饰键**：按住 `Shift` 再点击做范围选择。

此前这些只能 `scope.page.raw.keyboard.press(...)`，而 `raw` 是文档写明
「仅供适配层」的毛细管——碰它就破坏了分层（与 `storage` 族当初的处境同型）。

夹具是 `fixtures/keyboard.html`：拦截 `Ctrl+S` / `Escape` 并回写、
记录 Tab 聚焦序列、记录点击时的 `shiftKey`。
"""

from __future__ import annotations

import pytest

from ui_ops import L, Scope, View

# ══════════════════════════════════════════════════════════════════════════
# 夹具页面契约
# ══════════════════════════════════════════════════════════════════════════
class KeyboardView(View):
    """``keyboard.html`` 的契约。"""

    route = "/keyboard.html"

    shortcut_log = L.css("#shortcut_log").desc("快捷键回写")
    focus_log = L.css("#focus_log").desc("Tab 聚焦序列")
    shift_log = L.css("#shift_log").desc("按住 Shift 的点击结果")
    field_a = L.css("#field_a").desc("输入框 A")
    field_b = L.css("#field_b").desc("输入框 B")
    shift_target = L.css("#shift_target").desc("Shift 点击目标")


@pytest.fixture
def kview(scope):
    """打开夹具页并返回它的 View。"""
    return scope.goto(KeyboardView)


# ══════════════════════════════════════════════════════════════════════════
# 一、快捷键（组合键）—— 这是 E4 最主要的使用场景
# ══════════════════════════════════════════════════════════════════════════
def test_press_combination_key(scope, kview):
    """`press("Control+s")` 发出组合键，页面能收到并拦截。

    **为什么不能靠 `Element.press`**：快捷键没有目标元素——
    焦点在哪儿都行，键是发给**页面**的。
    """
    scope.press("Control+s")
    assert kview.shortcut_log.text == "saved", "页面应收到 Ctrl+S 并回写"


def test_press_single_key(scope, kview):
    """单个键（`Escape`）同样可用。"""
    scope.press("Escape")
    assert kview.shortcut_log.text == "escaped"


def test_press_returns_scope_for_chaining(scope, kview):
    """`press` 返回 `self`（与其它 `Scope` 方法一致的链式契约）。"""
    result = scope.press("Escape")
    assert result is scope, "应返回 scope 自身以支持链式"


# ══════════════════════════════════════════════════════════════════════════
# 二、Tab 顺序 —— 焦点自己移动，必须**连发**
# ══════════════════════════════════════════════════════════════════════════
def test_press_keys_walks_tab_order(scope, kview):
    """`press_keys(["Tab", ...])` 连发按键，焦点随之移动。

    这是与 `press` 的**唯一区别**：`press` 是「按一次」，
    而 Tab 顺序需要「焦点随按键往下走」，因此必须连续发。
    """
    # 先把焦点放到第一个输入框（点击即聚焦）
    kview.field_a.click()
    scope.press_keys(["Tab", "Tab"])

    order = kview.focus_log.text
    assert order.startswith("field_a"), f"应记录到起点 A，实际 {order!r}"
    assert "field_b" in order, f"第一次 Tab 应到 B，实际 {order!r}"
    assert order.count("field_b") >= 1


def test_press_keys_accepts_a_single_string(scope, kview):
    """传字符串时按**单键**处理（便于统一调用，不要求调用方分支）。"""
    kview.field_a.click()
    scope.press_keys("Tab")
    assert "field_b" in kview.focus_log.text


# ══════════════════════════════════════════════════════════════════════════
# 三、按住 / 松开修饰键
# ══════════════════════════════════════════════════════════════════════════
def test_hold_and_release_modifier(scope, kview):
    """`hold("Shift")` + 点击 + `release("Shift")` —— 点击应带上 `shiftKey`。

    引擎**没有自动松开**：忘记 `release` 会让后续所有操作都带着这个修饰键，
    而且**不报错**，只表现为「后面的点击行为莫名其妙」。
    因此 `hold`/`release` 是成对的显式语义。
    """
    scope.hold("Shift")
    try:
        kview.shift_target.click()
    finally:
        scope.release("Shift")

    assert kview.shift_log.text == "shift-held", "点击时应带着 Shift"


def test_released_modifier_is_not_sticky(scope, kview):
    """**对照实验**：松开之后再点击，不应再带 `shiftKey`。

    这条证明 `release` 真的生效了——否则「按住」会变成全局副作用。
    """
    scope.hold("Shift")
    scope.release("Shift")
    kview.shift_target.click()
    assert kview.shift_log.text == "no-shift", "松开后不该再带 Shift"


def test_without_hold_click_has_no_modifier(scope, kview):
    """基线：没按过任何修饰键时，点击不带 `shiftKey`。"""
    kview.shift_target.click()
    assert kview.shift_log.text == "no-shift"


# ══════════════════════════════════════════════════════════════════════════
# 四、与 Element.press 的分工（不是替代关系）
# ══════════════════════════════════════════════════════════════════════════
def test_element_press_still_works_for_element_level(scope, kview):
    """`Element.press` 仍然可用且语义不变（元素级）。

    两者是**分工**不是替代：元素级按键（给输入框回车）用 `Element.press`，
    页面级快捷键用 `Scope.press`。
    """
    kview.field_a.click()
    kview.field_a.press("Tab")  # 元素级：焦点从 A 移走
    assert "field_b" in kview.focus_log.text, "元素级 press 也应能移动焦点"


def test_scope_has_keyboard_surface():
    """四个键盘方法都在 `Scope` 上（静态判据，防止被误删）。"""
    for name in ("press", "press_keys", "hold", "release"):
        assert hasattr(Scope, name), f"Scope 缺少键盘方法 {name}"
