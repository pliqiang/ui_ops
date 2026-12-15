"""等待原语：全包唯一调用引擎 ``wait_for_*`` 的地方。

对应 ``Element`` 的 ``wait_until_*`` 家族（``return self``，可继续链式），
以及页面级的导航 / 加载态等待（``wait_for_url`` / ``wait_for_load_state``，
``Scope.idle`` 与 ``Scope.login`` 用它）。

显式等待是**动作前的补强**，不是同步手段：多数场景由 Playwright 的 auto-wait 覆盖，
业务状态收敛用 ``scope.settle``，业务事件用 ``scope.track``，
「点了没生效」用 ``scope.retry``。

**关于「响应与下载事件」**（任务 3.3 的第 3 项）：这两件事的实现**不在本模块**，
而在引擎的事件层（决策 6：事件类型归一化）——
``Context.expect(DownloadStarted, ...)`` / ``Context.response_waiter(...)``，
上层入口是 ``scope.track(...)`` 与 ``scope.expect_download(...)``。
理由：直接调 ``page.expect_download()`` 会绕开引擎的「等哪一页」消歧规则与
按事件语义选超时（``Timeouts.download`` vs ``Timeouts.event``）这两件已经做过的事，
再用一遍等于把归一化打回原形。本模块只保留**页面级等待**这一类原语。

**页面参数是鸭子类型**：既接受 ``PageHandle``（框架句柄，取 ``.raw``），
也接受原生页面——前者是上层（``scope``）的用法，后者是适配层内部的用法。
上层因此永远不需要自己碰原生对象。
"""

from __future__ import annotations

from typing import Any, Optional

from playwright.sync_api import Error as PlaywrightError

from .translate import OpContext, ms, translate

__all__ = [
    "wait_visible",
    "wait_hidden",
    "wait_attached",
    "wait_detached",
    "wait_enabled",
    "wait_for_url",
    "wait_for_load_state",
]


def _wait(locator: Any, ctx: OpContext, state: str) -> None:
    try:
        locator.wait_for(state=state, timeout=ms(ctx.timeout))
    except PlaywrightError as err:
        raise translate(err, ctx) from err


def _page_raw(page: Any) -> Any:
    """取出原生页面：``PageHandle`` 取 ``.raw``，其余原样（适配层内部的合法毛细管）。"""
    return getattr(page, "raw", page)


def wait_visible(locator: Any, ctx: OpContext) -> None:
    """等待元素可见。"""
    _wait(locator, ctx, "visible")


def wait_hidden(locator: Any, ctx: OpContext) -> None:
    """等待元素隐藏（含元素不存在）。"""
    _wait(locator, ctx, "hidden")


def wait_attached(locator: Any, ctx: OpContext) -> None:
    """等待元素出现在 DOM 中。"""
    _wait(locator, ctx, "attached")


def wait_detached(locator: Any, ctx: OpContext) -> None:
    """等待元素从 DOM 中移除。"""
    _wait(locator, ctx, "detached")


def wait_enabled(locator: Any, ctx: OpContext) -> None:
    """等待元素可用。

    Playwright 没有 ``wait_for(state="enabled")``，用 ``expect`` 的轮询式断言表达；
    为避免「等待逻辑散落」，这里复用 :mod:`ui_ops.adapter.expectations`。
    """
    from . import expectations  # 局部导入：waits 与 expectations 同层，避免模块级环形引用

    expectations.apply(locator, "to_be_enabled", ctx=ctx, timeout=ctx.timeout)


# ── 页面级：导航与加载态（参数一律是秒，换算只在 translate.ms 发生一次） ───────
def wait_for_url(
    page: Any,
    ctx: OpContext,
    url: Any,
    *,
    wait_until: Optional[str] = None,
) -> None:
    """等待页面 URL 匹配 ``url``（glob / 正则 / ``Callable[[str], bool]``，与引擎同名参数同义）。

    与 ``check(scope.page).to_have_url(...)`` 的分工：这里只等不判定，
    失败抛 :class:`~ui_ops.errors.TimeoutExceeded`；断言该由 ``check`` 表达。
    """
    kwargs: dict[str, Any] = {"timeout": ms(ctx.timeout)}
    if wait_until is not None:
        kwargs["wait_until"] = wait_until
    try:
        _page_raw(page).wait_for_url(url, **kwargs)
    except PlaywrightError as err:
        raise translate(err, ctx) from err


def wait_for_load_state(page: Any, ctx: OpContext, state: str = "load") -> None:
    """等待页面到达某个加载态：``domcontentloaded`` / ``load`` / ``networkidle``。

    ``scope.idle()`` 就是 ``state="networkidle"``——替代旧包 52 处
    ``wait.network_idle()``，但走引擎自己的判定（长连接与请求计数由引擎管，
    框架自己数会对不上）。
    """
    try:
        _page_raw(page).wait_for_load_state(state, timeout=ms(ctx.timeout))
    except PlaywrightError as err:
        raise translate(err, ctx) from err
