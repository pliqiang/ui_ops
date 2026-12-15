"""失败**当场**取证（Phase 4 明确推迟到 Phase 5 的报告钩子）。

时序依据（05 篇第三节，pytest 的时序事实）：``pytest_runtest_makereport``
在 ``when == "call"`` 阶段被调用时，**fixture 的 teardown 还没跑**，
因此那一刻 context 与所有 page 都还活着。本模块的钩子就在那里取证，
并且把「失败时作用域的活动页」显式交给采集器——而不是旧包那样取 ``context.pages[-1]``。

三条必须做对的事：

1. **成败记在 item 上**，供夹具 teardown 使用（yield 夹具看不到用例体的异常）；
2. **证据取自失败时作用域的活动页**（``scope.page``），而不是标签列表的最后一页；
3. **取证本身出错绝不向上抛**——那会把真正的失败原因顶掉，是最难排查的一类事故。
"""

from __future__ import annotations

import logging
from typing import Any, Iterator

from ._settings import _LOG, _hookimpl
from ._stash import _get, _mark_failed, _put_evidence

__all__ = [
    "pytest_runtest_makereport",
    "_capture_on_report",
    "_active_page",
    "_message_of",
    "_pause",
]


@_hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item: Any, call: Any) -> Iterator[None]:
    """在 ``when == "call"`` 且失败时**当场**采集证据。"""
    outcome = yield
    report = outcome.get_result()
    if report.when != "call":
        return
    _mark_failed(item, report.failed)
    try:
        _capture_on_report(item, report)
    except Exception as exc:  # noqa: BLE001 - 见模块文档第 3 条
        logging.getLogger(_LOG).warning("失败取证整体失败（已忽略，不影响用例结果）：%s", exc)


def _capture_on_report(item: Any, report: Any) -> None:
    """报告判定之后的具体动作：取证 → 暂停（若策略允许）。"""
    handles = _get(item)
    if handles is None:
        return
    options = handles.options
    failed = bool(report.failed)
    if not options.policies.captures_evidence(failed=failed):
        return
    reason = "用例失败（when=call）" if failed else "capture=always 策略"
    bundle = handles.recording.capture(
        reason=reason,
        message=_message_of(report),
        page=_active_page(handles.scope),
    )
    if bundle is not None:
        _put_evidence(item, bundle)
    if failed and options.effective_pause:
        _pause(handles.scope)


def _active_page(active: Any) -> Any:
    """取失败时作用域的活动页；取不到（作用域已关 / 没有存活页）返回 ``None``。

    返回 ``None`` 时采集器会退回「当前活动页」并记一条 warning——
    这比在这里硬塞 ``pages[-1]`` 诚实：取不到就承认取不到。
    """
    try:
        return active.page
    except Exception:  # noqa: BLE001 - 取证路径不许再抛
        return None


def _message_of(report: Any) -> str:
    """把 pytest 报告里的失败信息截成一段可读文本，进证据包。"""
    try:
        text = str(report.longrepr)
    except Exception:  # noqa: BLE001 - 报告对象可能很怪
        return ""
    return text if len(text) <= 4000 else text[:4000] + "\n…（已截断）"


def _pause(active: Any) -> None:
    """进入 Inspector（只在 :attr:`PluginOptions.effective_pause` 为真时调用）。"""
    try:
        active.page.pause(reason="--po-pause-on-failure：用例失败，已进入 Inspector")
    except Exception as exc:  # noqa: BLE001 - 暂停失败不该改变用例结果
        logging.getLogger(_LOG).warning("进入 Inspector 失败（已忽略）：%s", exc)
