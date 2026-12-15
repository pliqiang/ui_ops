"""``Scope`` 的**全局键盘**职责（mixin）：快捷键、Tab 顺序、不针对元素的按键。

**为什么需要单独一块**（`REMAINING_WORK.md` §八 的 **E4**）：
``Element.press()`` 是**元素级**的——它先把焦点给某个元素再发键。
但有一整类键盘交互**没有目标元素**：

* **快捷键**：``Ctrl+S`` 保存、``Ctrl+A`` 全选、``F5`` 刷新、``Escape`` 关弹窗；
* **Tab 顺序**：连续 ``Tab`` 走一遍焦点链（表单可访问性验证）；
* **画布 / 编辑器**：焦点在 ``<canvas>`` 或 contenteditable 上时，按键发给页面而非元素。

这些此前只能 ``scope.page.raw.keyboard.press(...)``——``raw`` 是文档写明
「仅供适配层」的毛细管，碰它就破坏了分层（与 :mod:`ui_ops.scope.storage` 当初的处境同型）。
本模块把「键盘是框架的一等能力」这件事在代码结构上立起来。

**与 ``Element.press`` 的分工**：

=================  ============================  ================================
场景               用哪个                        为什么
=================  ============================  ================================
给某个输入框回车     ``el.press("Enter")``         需要先把焦点给那个元素
页面级快捷键         ``scope.press("Control+s")``  焦点在哪都行（发给页面）
走一遍 Tab 顺序      ``scope.press("Tab")`` 连发   焦点自己移动，没有固定目标
=================  ============================  ================================

**本模块的契约**：宿主类必须提供 :attr:`page`。本模块**不定义** ``__init__``、
不持有任何实例状态。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Optional, Sequence, TypeVar, Union

if TYPE_CHECKING:  # 仅静态分析可见：只出现在宿主契约声明里，运行期不需要
    from ..engine.page import PageHandle

#: 「返回 self」的写法（为什么不用 ``typing.Self`` / ``typing_extensions``：见 :mod:`ui_ops.scope.nav`）。
_M = TypeVar("_M", bound="KeyboardMixin")


class KeyboardMixin:
    """全局键盘：发给**页面**而不是某个元素。"""

    if TYPE_CHECKING:
        # ── 宿主契约（由 :class:`~ui_ops.scope.scope.Scope` 提供；仅供静态分析） ──
        @property
        def page(self) -> PageHandle: ...

    # ── 单个按键 ────────────────────────────────────────────────────────────
    def press(self: _M, key: str, **kwargs: Any) -> _M:
        """在**页面级**按一次键（不针对任何元素）。

        :param key: 引擎的键名。单个键直接写（``"Enter"`` / ``"Escape"`` / ``"Tab"`` /
            ``"F5"``）；**组合键用 ``+`` 连接**（``"Control+s"`` / ``"Control+Shift+ArrowLeft"``）。
            键名与修饰符的完整清单见 Playwright 的 ``keyboard`` 文档——本框架
            **不重新定义词汇**（与 ``check`` 对齐 ``expect`` 是同一条纪律）。
        :param kwargs: 透传给引擎（如 ``delay=`` 毫秒）。
        :returns: ``self``，可链式。

        .. code-block:: python

            scope.press("Control+s")      # 保存
            scope.press("Escape")         # 关弹窗
            scope.press("Tab")            # 焦点移到下一个
        """
        self.page.keyboard_press(key, **kwargs)
        return self

    # ── 连续按键（Tab 顺序 / 逐字输入到页面） ────────────────────────────────
    def press_keys(self: _M, keys: Union[str, Sequence[str]], **kwargs: Any) -> _M:
        """依次按下多个键（**焦点随按键移动**，这是与 ``press`` 的唯一区别）。

        存在的理由是「Tab 顺序」这类场景：焦点没有固定目标，它自己往下走，
        所以必须**连续**发键，且每一步之间可能要有间隔（前端有 debounce）。

        :param keys: 键名序列，如 ``["Tab", "Tab", "Enter"]``；
            传字符串时按**单键**处理（等价于 :meth:`press`，便于统一调用）
        :param kwargs: 透传给每一次按键
        :returns: ``self``，可链式

        .. code-block:: python

            scope.press_keys(["Tab", "Tab"])   # 焦点走过两个控件
        """
        sequence: Sequence[str] = [keys] if isinstance(keys, str) else list(keys)
        for key in sequence:
            self.page.keyboard_press(key, **kwargs)
        return self

    # ── 按住 / 松开（拖拽、范围选择） ───────────────────────────────────────
    def hold(self: _M, key: str) -> _M:
        """按住某个键（配合其它操作，如 ``Shift`` + 点击做范围选择）。

        **必须与 :meth:`release` 配对**：引擎没有「自动松开」，
        忘记松开会让后续所有操作都带着这个修饰键——而且**不报错**，
        只表现为「后面的点击行为莫名其妙」。因此本方法在文档里显式标注这条。
        """
        self.page.keyboard_down(key)
        return self

    def release(self: _M, key: str) -> _M:
        """松开 :meth:`hold` 按住的键。"""
        self.page.keyboard_up(key)
        return self
