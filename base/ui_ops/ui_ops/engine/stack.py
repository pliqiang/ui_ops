"""资源栈：登记即拥有，按 owner 分层释放。

设计依据：``doc/architecture/04-engine-layer.md`` 决策 2。

四条不变量：

1. **登记即拥有**：资源一旦交给栈，释放责任就转移给栈，调用方不需要写 ``finally``；
2. **逆序释放**：后创建的先释放（``Page`` 先于 ``Context``，``Context`` 先于 ``Browser``）；
3. **异常隔离**：单个资源释放失败只记日志，不中断其余资源的释放；
4. **幂等**：重复释放同一个资源是安全的（``close_own`` 只弹出还在栈里的对象）。

与文档伪代码的一处修正：``owner`` 必须是**实例唯一标识**，不能只用层名（``"scope"``）。
文档写 ``close_own("scope")``，但一个 Engine 下可以有多个 Scope（多身份、多 context），
同名 owner 会让后开的 scope 关掉先开的 scope 的资源。因此调用方应传 ``f"scope#{n}"``。
"""

from __future__ import annotations

import logging
from typing import Any, Callable, Optional, TypeVar

T = TypeVar("T")


class ResourceStack:
    """所有者分层的资源登记表。"""

    def __init__(self) -> None:
        self._items: list[tuple[str, Any]] = []

    # ── 登记 ────────────────────────────────────────────────────────────────
    def open(self, factory: Callable[[], T], *, owner: str) -> T:
        """执行 ``factory`` 并把结果登记到 ``owner`` 名下。"""
        return self.register(factory(), owner=owner)

    def register(self, obj: T, *, owner: str) -> T:
        """登记一个**已经创建好**的对象。

        用于引擎的「收养」场景：浏览器自己开的新标签（``target=_blank``）不是我们调
        ``new_page()`` 建的，但仍然要纳入本作用域的释放责任。
        """
        self._items.append((owner, obj))
        return obj

    # ── 释放 ────────────────────────────────────────────────────────────────
    def close_own(self, owner: str) -> int:
        """只释放 ``owner`` 名下**全部**资源（逆序），返回释放个数。

        不碰任何其他 owner 的资源——这就是「不跨层代管」。

        与文档伪代码的一处实现差异：文档写的是「只弹出栈顶连续属于该 owner 的那一段」，
        那在**嵌套**场景下成立，但在交错场景下会静默什么都不做——
        例如 ``[ctxA(engine), pageA(scope#1), ctxB(engine), pageB(scope#2)]`` 里
        关闭 ``scope#1`` 时栈顶是 ``scope#2`` 的资源，while 循环一次都不会进。
        而「一个 Engine 下有两个 Scope」正是多身份/多 context 的常态。
        因此这里改成「按 owner 过滤 + 逆序释放」，语义仍然是「只关自己那一层」。
        """
        targets = [(owner_name, obj) for owner_name, obj in self._items if owner_name == owner]
        if not targets:
            return 0
        self._items = [(owner_name, obj) for owner_name, obj in self._items if owner_name != owner]
        for _, obj in reversed(targets):
            self._release(obj)
        return len(targets)

    def close_all(self) -> int:
        """逆序释放栈内全部资源（会话收尾的兜底路径）。"""
        released = 0
        while self._items:
            _, obj = self._items.pop()
            self._release(obj)
            released += 1
        return released

    def release(self, obj: Any) -> bool:
        """把一个**已经释放过**的对象从登记表里摘掉（幂等，按身份比较）。

        用途：资源自己先关掉了——``Scope.close()`` 会调 ``Context.close()``，
        页面也会被 ``close_current()`` 单独关掉。若不摘掉，这些对象会一直躺在栈里
        直到引擎 ``shutdown()``：

        * 诊断视图失真（``stack.entries`` 里一堆已经关掉的 Context）；
        * 长会话里作用域栈无界增长。

        注意：本方法**不调用** ``close()``（调用方已经关过了），只负责记账。
        """
        for index, (_, item) in enumerate(self._items):
            if item is obj:
                del self._items[index]
                return True
        return False

    def _release(self, obj: Any) -> None:
        """释放单个资源：异常隔离，绝不因为一个资源失败而中断释放链。

        对象没有 ``close()`` 时**记 warning**而不是静默跳过：Phase 1 就吃过这个亏——
        ``Engine`` 把驱动对象登记进栈，而驱动的释放方法是 ``stop()`` 不是 ``close()``，
        于是「登记即拥有」变成了一句空话（栈把它跳过，驱动进程一直留着）。
        这类静默跳过必须在日志里出声。
        """
        closer: Optional[Callable[[], Any]] = getattr(obj, "close", None)
        if closer is None:
            logging.getLogger("ui_ops.engine.stack").warning(
                "资源 %r 没有 close()，无法释放（已跳过）：请给它一个 close() 适配，或不要登记它", obj
            )
            return
        try:
            closer()
        except Exception as exc:  # noqa: BLE001 - 释放阶段必须吞掉一切
            logging.getLogger("ui_ops.engine.stack").warning(
                "释放 %r 失败（已忽略，继续释放其余资源）：%s", obj, exc
            )

    # ── 观测 ────────────────────────────────────────────────────────────────
    @property
    def entries(self) -> tuple[tuple[str, str], ...]:
        """只读快照：``((owner, 类型名), ...)``，供断言释放顺序与诊断泄漏。"""
        return tuple((owner, type(obj).__name__) for owner, obj in self._items)

    @property
    def owners(self) -> tuple[str, ...]:
        """当前仍登记着资源的 owner（去重后保持出现顺序）。"""
        seen: list[str] = []
        for owner, _ in self._items:
            if owner not in seen:
                seen.append(owner)
        return tuple(seen)

    def __len__(self) -> int:
        return len(self._items)

    def __repr__(self) -> str:  # noqa: D105 - 诊断用
        return f"ResourceStack({list(self.entries)!r})"
