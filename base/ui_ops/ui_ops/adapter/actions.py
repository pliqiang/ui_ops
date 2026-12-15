"""操作、取值与判定原语：全包唯一调用引擎动作 API 的地方。

设计依据：``doc/architecture/04-engine-layer.md`` 三、模块清单。

本模块是**薄**的：每个函数只做三件事——换算超时、调用引擎、翻译异常。
任何「什么时候做」「失败要不要重试」的判断都不在这里（那是 ``scope`` 的策略）。

两处 Phase 3 的补强：

* **操作原语返回 :class:`~ui_ops.adapter.translate.MatchInfo`**（任务 3.2）：
  「这次动作作用在哪个定位器上、匹配到几个、花了多久」是调用方与证据层要用的事实，
  不该只留在日志里。``matches`` 惰性求值，热路径不多付一次往返。
* 补上文档里列了但 Phase 1/2 还没落地的两个原语：``press_sequentially``（逐字输入，
  给需要校验输入事件的页面用）与 ``drag_to``（拖拽）。

关于文件划分：文档把操作原语放在 ``actions.py``、把 ``wait_for_*`` 放在 ``waits.py``。
取值（``inner_text``）与判定（``is_visible``）既不是等待也不是动作，但同样是 locator 级调用，
放在本文件里以保持「adapter 只有五个文件」的既定结构，不再多拆一个 queries.py。
"""

from __future__ import annotations

import time
from typing import Any, Callable, Optional, Sequence, Union

from playwright.sync_api import Error as PlaywrightError

from .translate import MatchInfo, OpContext, ms, translate

__all__ = [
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
    "drag_to",
    "focus",
    "blur",
    "scroll_into_view",
    "set_input_files",
    "drop",
    "text",
    "value",
    "html",
    "attribute",
    "attrs",
    "box",
    "count",
    "all_texts",
    "all_values",
    "exists",
    "is_visible",
    "is_hidden",
    "is_enabled",
    "is_checked",
]


def _call(ctx: OpContext, fn: Callable[[], Any]) -> Any:
    """取值/判定的统一出口：调用引擎并把异常翻译成框架异常（``raise ... from err``）。"""
    try:
        return fn()
    except PlaywrightError as err:
        raise translate(err, ctx) from err


def _act(ctx: OpContext, fn: Callable[[], Any]) -> MatchInfo:
    """动作原语的统一出口：调用引擎、翻译异常、返回**匹配信息**。

    耗时用 ``time.monotonic()`` 量，只量引擎调用本身（不含框架侧的解析与超时等待）。
    """
    started = time.monotonic()
    try:
        fn()
    except PlaywrightError as err:
        raise translate(err, ctx) from err
    return MatchInfo(
        action=ctx.action,
        selector=ctx.selector,
        url=ctx.url,
        frame_chain=ctx.frame_chain,
        elapsed=time.monotonic() - started,
        locator=ctx.locator,
    )


# ── 操作原语（动作前由引擎做 actionability 检查；框架绝不隐式重试） ──────────────
def click(locator: Any, ctx: OpContext, **kwargs: Any) -> MatchInfo:
    """点击。``kwargs`` 原样下传引擎（``force`` / ``modifiers`` / ``button`` / ``click_count``…）。"""
    return _act(ctx, lambda: locator.click(timeout=ms(ctx.timeout), **kwargs))


def dblclick(locator: Any, ctx: OpContext, **kwargs: Any) -> MatchInfo:
    """双击。"""
    return _act(ctx, lambda: locator.dblclick(timeout=ms(ctx.timeout), **kwargs))


def right_click(locator: Any, ctx: OpContext, **kwargs: Any) -> MatchInfo:
    """右键点击。"""
    return _act(ctx, lambda: locator.click(timeout=ms(ctx.timeout), button="right", **kwargs))


def hover(locator: Any, ctx: OpContext, **kwargs: Any) -> MatchInfo:
    """悬停。"""
    return _act(ctx, lambda: locator.hover(timeout=ms(ctx.timeout), **kwargs))


def fill(locator: Any, ctx: OpContext, value: str, **kwargs: Any) -> MatchInfo:
    """填入文本（先清空）。"""
    return _act(ctx, lambda: locator.fill(value, timeout=ms(ctx.timeout), **kwargs))


def clear(locator: Any, ctx: OpContext, **kwargs: Any) -> MatchInfo:
    """清空输入框内容。"""
    return _act(ctx, lambda: locator.fill("", timeout=ms(ctx.timeout), **kwargs))


def press(locator: Any, ctx: OpContext, key: str, **kwargs: Any) -> MatchInfo:
    """按键（含组合键，如 ``"Control+A"``）。"""
    return _act(ctx, lambda: locator.press(key, timeout=ms(ctx.timeout), **kwargs))


def press_sequentially(locator: Any, ctx: OpContext, text: str, **kwargs: Any) -> MatchInfo:
    """逐字输入（会真的发出 keydown/keypress/input 事件）。

    与 :func:`fill` 的分工：``fill`` 直接设值（快，但不触发按键事件），
    逐字输入用于那些**监听输入事件**的前端（联想搜索、格式化输入框）。
    ``delay``（每次按键之间的毫秒数）由调用方通过 ``kwargs`` 显式给出——
    它不是超时，因此不参与「一律用秒」的超时约定。
    """
    return _act(ctx, lambda: locator.press_sequentially(text, timeout=ms(ctx.timeout), **kwargs))


def check(locator: Any, ctx: OpContext, **kwargs: Any) -> MatchInfo:
    """勾选复选框 / 单选框。"""
    return _act(ctx, lambda: locator.check(timeout=ms(ctx.timeout), **kwargs))


def uncheck(locator: Any, ctx: OpContext, **kwargs: Any) -> MatchInfo:
    """取消勾选。"""
    return _act(ctx, lambda: locator.uncheck(timeout=ms(ctx.timeout), **kwargs))


def select_option(locator: Any, ctx: OpContext, value: Any, **kwargs: Any) -> MatchInfo:
    """选择下拉项（接受 value / label）。"""
    return _act(ctx, lambda: locator.select_option(value, timeout=ms(ctx.timeout), **kwargs))


def drag_to(locator: Any, ctx: OpContext, target: Any, **kwargs: Any) -> MatchInfo:
    """把该元素拖拽到 ``target``（**原生 Locator**）。

    目标由调用方解析好再传进来：``Element.drag_to(other)`` 会先把 ``other`` 解析成
    同一页上的原生 Locator（一条解析链，避免适配层认识 ``Element``）。
    """
    return _act(ctx, lambda: locator.drag_to(target, timeout=ms(ctx.timeout), **kwargs))


def focus(locator: Any, ctx: OpContext, **kwargs: Any) -> MatchInfo:
    """聚焦。"""
    return _act(ctx, lambda: locator.focus(timeout=ms(ctx.timeout), **kwargs))


def blur(locator: Any, ctx: OpContext, **kwargs: Any) -> MatchInfo:
    """失焦。"""
    return _act(ctx, lambda: locator.blur(timeout=ms(ctx.timeout), **kwargs))


def scroll_into_view(locator: Any, ctx: OpContext, **kwargs: Any) -> MatchInfo:
    """滚动到可视区域。"""
    return _act(ctx, lambda: locator.scroll_into_view_if_needed(timeout=ms(ctx.timeout), **kwargs))


def set_input_files(locator: Any, ctx: OpContext, files: Union[str, Sequence[str]], **kwargs: Any) -> MatchInfo:
    """上传文件（file input）。"""
    return _act(ctx, lambda: locator.set_input_files(files, timeout=ms(ctx.timeout), **kwargs))


def drop(locator: Any, ctx: OpContext, payload: Any, **kwargs: Any) -> MatchInfo:
    """把文件/数据**拖放**到目标元素上（N4；Playwright 1.60+ 的 ``locator.drop()``）。

    与 :func:`set_input_files` 的分工是**两种不同的上传形态**：

    ====================  ========================================  ==================
    形态                   机制                                       适用
    ====================  ========================================  ==================
    ``set_input_files``   直接给 ``<input type=file>`` 设值          传统文件选择框
    ``drop``              在目标上派发原生 ``dragenter`` /           拖放区（``<div>``）、
                          ``dragover`` / ``drop`` 事件 + 合成          现代上传组件、粘贴图片
                          ``DataTransfer``
    ====================  ========================================  ==================

    **引擎语义的一条硬约束**（会以异常形式出现，因此必须知道）：
    若目标元素的 ``dragover`` 监听器**没有**调用 ``preventDefault()``，
    引擎认为该目标**拒绝了这次投放** —— 它派发 ``dragleave`` 并**抛异常**。
    这不是框架的判定，所以**不吞掉、不重试**：调用方看到的是引擎的原始错误
    （经 :func:`~ui_ops.adapter.translate.translate` 翻译后带上 selector / url）。

    :param payload: 形如 ``{"files": [...]}`` / ``{"data": {...}}`` / 两者都给。
        与 :meth:`~ui_ops.ui.element.Element.drop` 的参数同名同形，本函数不额外包装。
    """
    return _act(ctx, lambda: locator.drop(payload, timeout=ms(ctx.timeout), **kwargs))


# ── 取值原语（属性即取值：会等待元素就绪） ────────────────────────────────────
def text(locator: Any, ctx: OpContext, **kwargs: Any) -> str:
    """元素可见文本。"""
    return _call(ctx, lambda: locator.inner_text(timeout=ms(ctx.timeout), **kwargs))


def value(locator: Any, ctx: OpContext, **kwargs: Any) -> str:
    """表单元素的当前值。"""
    return _call(ctx, lambda: locator.input_value(timeout=ms(ctx.timeout), **kwargs))


def html(locator: Any, ctx: OpContext, **kwargs: Any) -> str:
    """元素内部 HTML。"""
    return _call(ctx, lambda: locator.inner_html(timeout=ms(ctx.timeout), **kwargs))


def attribute(locator: Any, ctx: OpContext, name: str, **kwargs: Any) -> Optional[str]:
    """取单个属性值。"""
    return _call(ctx, lambda: locator.get_attribute(name, timeout=ms(ctx.timeout), **kwargs))


def attrs(locator: Any, ctx: OpContext, **kwargs: Any) -> dict[str, str]:
    """取全部属性。"""
    script = (
        "el => Object.fromEntries(Array.from(el.attributes).map(a => [a.name, a.value]))"
    )
    return _call(ctx, lambda: locator.evaluate(script, timeout=ms(ctx.timeout), **kwargs))


def box(locator: Any, ctx: OpContext, **kwargs: Any) -> Optional[dict[str, float]]:
    """元素的包围盒。"""
    return _call(ctx, lambda: locator.bounding_box(timeout=ms(ctx.timeout), **kwargs))


def count(locator: Any, ctx: OpContext) -> int:
    """当前匹配数（属性语义：**不等待**）。"""
    return int(_call(ctx, locator.count))


def all_texts(locator: Any, ctx: OpContext, **kwargs: Any) -> list[str]:
    """集合的批量文本。"""
    return list(_call(ctx, lambda: locator.all_inner_texts(**kwargs)))


def all_values(locator: Any, ctx: OpContext, **kwargs: Any) -> list[str]:
    """集合的批量值。"""
    return list(_call(ctx, lambda: locator.all_input_values(**kwargs)))


# ── 判定原语（方法即问状态：**立即返回，绝不等待**） ──────────────────────────
def exists(locator: Any, ctx: OpContext) -> bool:
    """是否存在（不等待；多匹配时返回 True 而非报错——它是「有没有」的问题）。"""
    ctx = _with_action(ctx, "exists")
    return int(_call(ctx, locator.count)) > 0


def is_visible(locator: Any, ctx: OpContext) -> bool:
    """是否可见（不等待；元素不存在视为不可见）。"""
    return bool(_call(_with_action(ctx, "is_visible"), locator.is_visible))


def is_hidden(locator: Any, ctx: OpContext) -> bool:
    """是否隐藏（不等待；**包含「元素不存在」**，因此可以直接做 ``retry(until=...)``）。"""
    return bool(_call(_with_action(ctx, "is_hidden"), locator.is_hidden))


def is_enabled(locator: Any, ctx: OpContext) -> bool:
    """是否可用（不等待）。"""
    return bool(_call(_with_action(ctx, "is_enabled"), locator.is_enabled))


def is_checked(locator: Any, ctx: OpContext) -> bool:
    """是否被勾选（不等待）。"""
    return bool(_call(_with_action(ctx, "is_checked"), locator.is_checked))


def _with_action(ctx: OpContext, action: str) -> OpContext:
    """换一个动作名（判定原语复用调用方给的上下文）。"""
    return OpContext(
        action=action,
        selector=ctx.selector,
        url=ctx.url,
        frame_chain=ctx.frame_chain,
        matches=ctx.matches,
        timeout=ctx.timeout,
        locator=ctx.locator or None,
    )
