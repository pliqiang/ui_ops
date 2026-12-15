"""NetworkRing：Context 的网络环形记录协作对象（证据「最近请求尾部」的来源）。

阶段3.2 从 :mod:`ui_ops.engine.context` 抽出：环形缓冲 + ``response`` /
``requestfailed`` 两个引擎事件的监听挂载（已存在的页面与之后收养的页面都覆盖）。

边界（与拆分前完全一致，只是换了个住处）：

* **这是一个动作的机械面，不是策略**：调用 :meth:`NetworkRing.start` 才开始记，
  不调用一点开销都没有——「何时开始记」是上层的策略（插件的 ``--po-*`` 组合），
  hub 与 ring 都不决定时机；
* 记录的时机是事件到达的**当场**：原生 ``Response`` 在页面关闭后就不可读了，
  而失败取证往往发生在页面刚被关掉的边界上——因此处理器在事件里**当场**把需要的
  字段抄成纯数据 :class:`NetworkRecord`（可序列化、可跨进程、可在页面关闭后继续读）；
* 原生监听登记是 ring **私有**的：close 时由 :meth:`NetworkRing.detach_all` 逐个摘除，
  页面剪除时由 :meth:`NetworkRing.forget_page` 按页清理。
"""

from __future__ import annotations

import logging
from collections import deque
from dataclasses import dataclass
from typing import Any, Callable, Deque, Iterable, Optional, Tuple

from .event_hub import remove_listener_quietly

_LOG = "ui_ops.engine.network_ring"


@dataclass(frozen=True)
class NetworkRecord:
    """一条网络记录的**纯数据**副本（不含任何引擎对象）。

    证据层要的是「最近发生了什么请求」，而原生 ``Response`` 一旦所属页面关闭就不可读，
    因此这里在**事件到达的当场**把需要的字段抄下来。所有字段都是 str/int——
    可以被序列化、可以跨进程、可以在 context 关闭之后继续读。
    """

    method: str = ""
    url: str = ""
    status: Optional[int] = None
    resource_type: str = ""
    #: 请求失败原因（成功为空串）
    failure: str = ""
    #: 发起该请求的页面 URL（多标签下判断「是哪一页发的」）
    page_url: str = ""

    def describe(self) -> str:
        """一行可读描述。"""
        status = self.status if self.status is not None else ("失败" if self.failure else "—")
        return f"{self.method} {self.url} → {status}"


class NetworkRing:
    """网络环形记录器：开始记 → 每页挂两个监听 → 事件当场抄成纯数据进环。"""

    def __init__(self) -> None:
        #: 环形缓冲（``None`` = 还没开始记；「没开」与「开了但没请求」是两种事实）
        self._ring: Optional[Deque[NetworkRecord]] = None
        #: 已挂监听的原生页面（同一页只挂一次）
        self._bound: list[Any] = []
        #: 挂到原生页面上的监听器：(目标页面, 引擎事件名, 处理器)，关闭时逐个摘掉
        self._raw_bindings: list[tuple[Any, str, Callable[[Any], None]]] = []

    # ── 观测 ────────────────────────────────────────────────────────────────
    @property
    def recording(self) -> bool:
        """是否已经开启网络记录。"""
        return self._ring is not None

    @property
    def records(self) -> Tuple[NetworkRecord, ...]:
        """已记录的网络条目（没有开启记录时是空元组）。"""
        return () if self._ring is None else tuple(self._ring)

    # ── 动作 ────────────────────────────────────────────────────────────────
    def start(self, *, limit: int) -> None:
        """开始记录（或调整环形缓冲大小，保留已有条目）。"""
        size = max(1, int(limit))
        if self._ring is None:
            self._ring = deque(maxlen=size)
        elif self._ring.maxlen != size:
            self._ring = deque(self._ring, maxlen=size)

    def attach_to_all(self, pages: Iterable[tuple[Any, Any]]) -> int:
        """给一批 ``(原生页面, 句柄)`` 挂监听；返回**本次新挂上**的页面数。"""
        attached = 0
        for raw_page, handle in pages:
            attached += 1 if self.attach(raw_page, handle) else 0
        return attached

    def attach(self, raw_page: Any, handle: Any) -> bool:
        """给一页挂上网络监听（已经挂过的跳过）；挂上返回 ``True``。

        **失败只记 warning**：网络记录是证据的附加材料，某些引擎对象不支持这两个事件时
        （或页面刚好在这一刻被关掉）不该让取证流程整体失败。
        """
        if any(existing is raw_page for existing in self._bound):
            return False
        page_url = self._safe_page_url(handle)
        response_handler = self._make_response_handler(page_url)
        failed_handler = self._make_failed_handler(page_url)
        bound = True
        for event, handler in (("response", response_handler), ("requestfailed", failed_handler)):
            try:
                raw_page.on(event, handler)
            except Exception as exc:  # noqa: BLE001 - 见方法文档
                bound = False
                logging.getLogger(_LOG).warning("挂载 %s 网络监听失败（已忽略）：%s", event, exc)
                continue
            self._raw_bindings.append((raw_page, event, handler))
        if bound:
            self._bound.append(raw_page)
        return bound

    # ── 摘除与清理 ──────────────────────────────────────────────────────────
    def forget_page(self, raw_page: Any) -> None:
        """页面被剪除时，同步清掉它名下的监听登记（原生监听随页面一起失效）。"""
        self._bound = [raw for raw in self._bound if raw is not raw_page]
        self._raw_bindings = [entry for entry in self._raw_bindings if entry[0] is not raw_page]

    def detach_all(self) -> None:
        """把挂在原生页面上的全部网络监听逐个摘掉并清空登记（close 路径）。"""
        for target, event, dispatch in self._raw_bindings:
            remove_listener_quietly(target, event, dispatch)
        self._raw_bindings.clear()
        self._bound.clear()

    # ── 内部 ────────────────────────────────────────────────────────────────
    def _append(self, record: NetworkRecord) -> None:
        """写入环形缓冲（没开记录时什么都不做）。"""
        if self._ring is not None:
            self._ring.append(record)

    def _make_response_handler(self, page_url: str) -> Callable[[Any], None]:
        """构造 ``response`` 处理器：**当场**把需要的字段抄成纯数据。"""

        def handler(raw_response: Any) -> None:
            try:
                request = getattr(raw_response, "request", None)
                self._append(
                    NetworkRecord(
                        method=str(getattr(request, "method", "") or ""),
                        url=str(getattr(raw_response, "url", "") or ""),
                        status=int(getattr(raw_response, "status", 0) or 0),
                        resource_type=str(getattr(request, "resource_type", "") or ""),
                        page_url=page_url,
                    )
                )
            except Exception as exc:  # noqa: BLE001 - 记录失败不许打断引擎的事件派发
                logging.getLogger(_LOG).debug("记录响应失败（已忽略）：%s", exc)

        return handler

    def _make_failed_handler(self, page_url: str) -> Callable[[Any], None]:
        """构造 ``requestfailed`` 处理器（失败请求也要进尾部，它们最常被用来排查）。"""

        def handler(raw_request: Any) -> None:
            try:
                failure = getattr(raw_request, "failure", None)
                self._append(
                    NetworkRecord(
                        method=str(getattr(raw_request, "method", "") or ""),
                        url=str(getattr(raw_request, "url", "") or ""),
                        status=None,
                        resource_type=str(getattr(raw_request, "resource_type", "") or ""),
                        failure=str(failure or ""),
                        page_url=page_url,
                    )
                )
            except Exception as exc:  # noqa: BLE001 - 见上
                logging.getLogger(_LOG).debug("记录失败请求失败（已忽略）：%s", exc)

        return handler

    @staticmethod
    def _safe_page_url(handle: Any) -> str:
        """尽最大努力取页面 URL（诊断字段，取不到就空串）。"""
        try:
            return str(handle.url())
        except Exception:  # noqa: BLE001 - 诊断增强
            return ""
