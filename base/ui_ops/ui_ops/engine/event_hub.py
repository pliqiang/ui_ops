"""EventHub：Context 的订阅/派发协作对象（决策 6 的**机械面**）。

阶段3.2 从 :mod:`ui_ops.engine.context` 抽出（以阶段2 修复后的实现为准）：
处理器表、原生监听登记（context 级 + 页面级，含「同一 (event_type, page) 只挂一个
dispatch」的去重）、投递与**引用计数归零即摘除**。

边界（与拆分前完全一致，只是换了个住处）：

* 这里只有**机械**：订阅谁、怎么挂、怎么摘、怎么投递。「何时订阅」「页面关闭后
  剪除记账」「等待编排（``expect`` / ``track``）」都还在 :class:`~ui_ops.engine.context.Context`
  ——hub 不认识资源栈，也不认识页面登记表；
* ``PageOpened`` 的派发需要**先收养页面**：收养是 Context 的职责，hub 通过构造期
  注入的 ``adopt`` 回调拿到它（都在 engine 层内，没有新的跨层依赖）；
* 原生监听登记（``_raw_bindings``）是 hub **私有**的：close 时由 :meth:`EventHub.detach_all`
  逐个摘除，页面剪除时由 :meth:`EventHub.forget_page` 按页清理。
"""

from __future__ import annotations

import logging
from typing import Any, Callable, Optional

from .events import EventBindings

_LOG = "ui_ops.engine.event_hub"


def remove_listener_quietly(target: Any, event: str, dispatch: Callable[[Any], None]) -> None:
    """摘掉一个原生监听器；引擎对象不支持或已失效时静默降级（记 debug）。

    Context（页面 close 监听）、EventHub（事件派发）、NetworkRing（网络记录）
    三处都要做同一件事，因此收成 engine 内共享的一个函数——摘除失败不许打断
    订阅管理与释放链。
    """
    remove = getattr(target, "remove_listener", None)
    if remove is None:
        logging.getLogger(_LOG).debug("原生对象不支持 remove_listener，无法摘除 %s 监听器", event)
        return
    try:
        remove(event, dispatch)
    except Exception as exc:  # noqa: BLE001 - 摘除失败不许打断订阅管理/释放链
        logging.getLogger(_LOG).debug("摘除 %s 监听器失败（已忽略）：%s", event, exc)


class EventHub:
    """订阅/派发中心：同一个事件只挂一个 dispatch、投递隔离异常、退订到零即摘原生监听。"""

    def __init__(self, *, raw_context: Any, adopt: Optional[Callable[[Any], Any]] = None) -> None:
        self._raw = raw_context
        #: ``PageOpened`` 派发前先收养页面（收养是 Context 的职责，回调注入）
        self._adopt = adopt
        self._handlers: dict[type, list[Callable[[Any], None]]] = {}
        #: 已经挂到**引擎对象**上的 context 级事件类型（避免重复挂 → 重复投递）
        self._context_listeners: set[type] = set()
        #: 页面级事件监听的挂载登记：键 ``(事件类型, id(原生页面))`` → ``(原生页面, 引擎事件名, 派发函数)``。
        #: 「同一 (event_type, page) 只挂一个 dispatch」的判据；订阅槽位清空时按它逐页摘原生监听。
        self._page_listeners: dict[tuple[type, int], tuple[Any, str, Callable[[Any], None]]] = {}
        #: 挂到原生对象上的监听器：(目标对象, 引擎事件名, 派发函数)，关闭时逐个摘掉
        self._raw_bindings: list[tuple[Any, str, Callable[[Any], None]]] = []

    # ── 观测 ────────────────────────────────────────────────────────────────
    @property
    def listener_count(self) -> int:
        """当前登记的框架事件处理器数量（泄漏诊断与回归断言用）。"""
        return sum(len(handlers) for handlers in self._handlers.values())

    # ── 订阅 ────────────────────────────────────────────────────────────────
    def on(self, event_type: type, handler: Callable[[Any], None]) -> Callable[[], None]:
        """订阅一个框架事件；返回取消订阅的可调用对象（幂等；引用计数归零即摘原生监听）。

        页面级事件的**原生挂载**由 Context 在订阅时对自己的收养表逐页调用
        :meth:`attach_page_event` 完成——hub 不持有收养表（那是页面所有权的登记，
        归 Context 管）。退订到零时由 hub 自己按登记表逐页摘除。
        """
        binding = EventBindings.get(event_type)
        handlers = self._handlers.setdefault(event_type, [])
        handlers.append(handler)
        if binding.source == "context":
            # 引擎对象上的监听只挂一次，内部广播给全部处理器（避免重复投递）。
            # 判据是「这个事件类型是否已经挂过」而不是「handlers 长度是否为 1」——
            # 后者在「取消订阅后重新订阅」时会**再挂一次**，于是每个事件被投递两遍。
            if event_type not in self._context_listeners:
                dispatch = self._make_context_dispatch(event_type)
                self._raw.on(binding.raw, dispatch)
                self._raw_bindings.append((self._raw, binding.raw, dispatch))
                self._context_listeners.add(event_type)

        def unsubscribe() -> None:
            try:
                handlers.remove(handler)
            except ValueError:  # 已经取消过：幂等
                return
            # 引用计数归零即摘除：该事件类型的最后一个处理器退订后，槽位清空，
            # 原生对象上的监听必须真正摘掉——只清框架侧表的话，原生 dispatch 仍会被调用
            #（白跑一趟，且「谁还在监听」变得不可回答，与 close 的说明同一条纪律）。
            # 摘除之后重新订阅会重新挂上（判据不变：登记表/集合里有没有），监听数恒定。
            if not handlers:
                if binding.source == "page":
                    self._detach_page_event(event_type)
                else:
                    self._detach_context_event(event_type)

        return unsubscribe

    def attach_subscribed_page_events(self, raw_page: Any, handle: Any) -> None:
        """给新收养的页面挂上「已经订阅过」的那些页面级事件监听。"""
        for event_type in tuple(self._handlers):
            binding = EventBindings.TABLE.get(event_type)
            if binding is not None and binding.source == "page" and self._handlers[event_type]:
                self.attach_page_event(raw_page, handle, event_type)

    # ── 摘除与清理 ──────────────────────────────────────────────────────────
    def forget_page(self, raw_page: Any) -> None:
        """页面被剪除时，同步清掉它名下的监听登记（原生监听随页面一起失效）。"""
        self._raw_bindings = [entry for entry in self._raw_bindings if entry[0] is not raw_page]
        self._page_listeners = {
            key: entry for key, entry in self._page_listeners.items() if entry[0] is not raw_page
        }

    def detach_all(self) -> None:
        """把挂在原生对象上的全部监听器逐个摘掉并清空登记（close 路径）。"""
        for target, event, dispatch in self._raw_bindings:
            remove_listener_quietly(target, event, dispatch)
        self._raw_bindings.clear()

    def clear(self) -> None:
        """清空框架侧的处理器表与登记（**不碰原生对象**；借来的 context 也允许做）。"""
        self._handlers.clear()
        self._context_listeners.clear()
        self._page_listeners.clear()

    # ── 内部 ────────────────────────────────────────────────────────────────
    def attach_page_event(self, raw_page: Any, handle: Any, event_type: type) -> None:
        """把某个页面级事件挂到一页上（**同一 (event_type, page) 只挂一个 dispatch**）。

        去重的判据是 :attr:`_page_listeners` 登记表，而不是「处理器表长度」：
        后者在多次订阅（订阅 A → 订阅 B → 退订 A）下会重复挂载，
        同一个原生事件就被投递多遍——处理器被调用的次数成倍放大。
        """
        binding = EventBindings.get(event_type)
        key = (event_type, id(raw_page))
        if key in self._page_listeners:
            return
        dispatch = self._make_page_dispatch(event_type, handle)
        raw_page.on(binding.raw, dispatch)
        entry = (raw_page, binding.raw, dispatch)
        self._raw_bindings.append(entry)
        self._page_listeners[key] = entry

    def _detach_page_event(self, event_type: type) -> None:
        """摘掉某事件类型挂在**全部页面**上的原生监听（该类型的框架侧处理器已清空时）。"""
        doomed = [key for key in self._page_listeners if key[0] is event_type]
        for key in doomed:
            raw_page, event, dispatch = self._page_listeners.pop(key)
            remove_listener_quietly(raw_page, event, dispatch)
            try:
                self._raw_bindings.remove((raw_page, event, dispatch))
            except ValueError:  # noqa: PT011 - 登记已被剪除时无需重复摘
                pass

    def _detach_context_event(self, event_type: type) -> None:
        """摘掉 context 级事件的原生监听（该类型的框架侧处理器已清空时）。"""
        if event_type not in self._context_listeners:
            return
        binding = EventBindings.get(event_type)
        self._context_listeners.discard(event_type)
        for index, (target, event, dispatch) in enumerate(self._raw_bindings):
            if target is self._raw and event == binding.raw:
                del self._raw_bindings[index]
                remove_listener_quietly(target, event, dispatch)
                return

    def _make_page_dispatch(self, event_type: type, handle: Any) -> Callable[[Any], None]:
        """构造页面级事件的投递函数（捕获该页的句柄）。"""
        binding = EventBindings.get(event_type)

        def dispatch(raw_event: Any) -> None:
            self._deliver(event_type, binding.build(raw_event, handle))

        return dispatch

    def _make_context_dispatch(self, event_type: type) -> Callable[[Any], None]:
        """构造 context 级事件的投递函数（新页面要先收养再交付）。"""
        binding = EventBindings.get(event_type)

        def dispatch(raw_event: Any) -> None:
            adopt = self._adopt
            handle = adopt(raw_event) if (binding.adopts_page and adopt is not None) else None
            self._deliver(event_type, binding.build(raw_event, handle))

        return dispatch

    def _deliver(self, event_type: type, event: Any) -> None:
        """把事件交给全部处理器。

        **处理器抛异常时记 warning 并继续**：处理器是在引擎的事件循环里被调用的，
        让异常穿出去会打断引擎的事件派发（后续事件全部丢失，且报错点离真正原因很远）。
        这不是静默——日志里带完整堆栈。
        """
        for handler in tuple(self._handlers.get(event_type, ())):
            try:
                handler(event)
            except Exception:  # noqa: BLE001 - 见方法文档
                logging.getLogger(_LOG).warning(
                    "事件处理器 %r 处理 %s 时抛异常（已忽略，避免打断引擎的事件派发）",
                    handler,
                    event_type.__name__,
                    exc_info=True,
                )
