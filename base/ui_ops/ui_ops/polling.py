"""轮询收敛：**全包唯一的轮询实现**（中立叶子模块）。

设计依据：``doc/architecture/03-core-concepts.md`` 第二节「关于等待」与
``base/ui_ops/PHASE2_FINDINGS.md`` 第零节（同步 API 只在引擎调用期间刷新世界）。

为什么要单独一个模块：Phase 1 的 ``Scope.settle`` 与 ``Check.eventually`` 各自写了一遍
``while True: if predicate(): return; sleep(interval)``，于是「唯一允许轮询的出口」这句话
在代码里其实有两个出口。本模块把那份循环收成一处，并把三条纪律固定下来：

1. **谓词求值前先泵一次**（``pump``）。同步 API 的事件派发与本地状态刷新只发生在引擎调用期间，
   纯 ``time.sleep`` 轮询看到的是一个冻结的世界（Phase 2 实测：点击 ``target=_blank`` 后
   纯 sleep 轮询 3 秒，``context.pages`` 恒为 1；插入一次引擎调用后立刻变成 2）。
   因此轮询方**必须**为谓词提供一次引擎往返；谁提供由调用方决定（``Scope`` 传自己的
   ``_pump``），而不是让每个使用者自己记得。
2. **零秒超时也至少求值一次**（``timeout=0`` 用于「只看当前状态」的探询）。
3. **超时异常由调用方给工厂**：``settle`` 抛 :class:`~ui_ops.errors.TimeoutExceeded`，
   ``Check.eventually`` 抛 :class:`~ui_ops.errors.ExpectationError`——
   两者语义不同（「没等到」vs「断言不成立」），本模块不替它们决定。

**本模块不认识引擎，也不认识异常层次**：因此它既可以被 ``scope`` 用，也可以被 ``verify`` 用，
不会把任何一层变成另一层的依赖。
"""

from __future__ import annotations

import time
from typing import Any, Callable, Optional, Sequence, Tuple, Type

__all__ = ["Predicate", "condition", "poll_until"]


class Predicate:
    """带**自述**的可调用条件：可以组合，且组合后不丢失「在等什么」。

    为什么需要它：``settle(predicate, desc=...)`` 与 ``Check.eventually(predicate, desc=...)``
    都要求 ``desc`` 必填——强迫调用方说明「在等什么」是这个框架的一条纪律。
    但裸 lambda 一旦组合就说不清自己是什么了::

        scope.settle(lambda: rows.count == 3 and dialog.is_hidden(), desc=???)   # 描述写不出来

    组合起来只能写一句笼统的话（或干脆复制粘贴），于是 ``desc`` 这条纪律**在组合场景下失效**。
    ``Predicate`` 让每个条件自己带描述，组合时描述**自动拼出来**::

        rows_loaded = Predicate(lambda: rows.count == 3, "文件行数到 3")
        dialog_gone = Predicate(lambda: dialog.is_hidden(), "弹窗已关闭")
        scope.settle(rows_loaded & dialog_gone)      # desc 自动为 "(文件行数到 3 且 弹窗已关闭)"

    它**同时是可调用的**（``__call__`` 转发到内层函数），因此既有的
    ``settle`` / ``eventually`` 不必改签名：裸 lambda 与 ``Predicate`` 都能传。

    三条刻意的设计：

    * **只做布尔组合，不做求值时机的事**：泵、轮询间隔、超时全在 :func:`poll_until` 手里，
      本类只回答「条件成立与否」，不碰引擎（因此能留在中立叶子里）；
    * **短路求值**：``a & b`` 在 ``a`` 为假时**不求值** ``b``——因此可以写
      「先等列表出现，再数它的行数」这类有先后依赖的组合，不会因为前半没成立
      就去访问后半的页面对象；
    * **不吞异常**：某一半抛异常就照常往上抛（``eventually`` 的 ``AssertionError``
      由 ``poll_until`` 的 ``swallow`` 决定），本类不改变异常语义。
    """

    __slots__ = ("_fn", "_desc")

    def __init__(self, fn: Callable[[], Any], desc: str) -> None:
        if not callable(fn):
            raise TypeError("Predicate 的第一个参数必须是零参可调用")
        if not desc or not desc.strip():
            raise ValueError("Predicate 必须有说明（desc）——它正是本类存在的理由")
        self._fn = fn
        self._desc = desc

    # ── 求值与自述 ──────────────────────────────────────────────────────────
    def __call__(self) -> Any:
        return self._fn()

    @property
    def desc(self) -> str:
        """这个条件在等什么（组合后是拼出来的整句）。"""
        return self._desc

    # ── 组合 ────────────────────────────────────────────────────────────────
    def __and__(self, other: "Predicate | Callable[[], Any]") -> "Predicate":
        """``a & b``：两者都成立。短路——``a`` 为假时不求值 ``b``。"""
        right = _as_predicate(other)
        return Predicate(lambda: bool(self()) and bool(right()), f"({self._desc} 且 {right.desc})")

    def __or__(self, other: "Predicate | Callable[[], Any]") -> "Predicate":
        """``a | b``：任一成立。短路——``a`` 为真时不求值 ``b``。"""
        right = _as_predicate(other)
        return Predicate(lambda: bool(self()) or bool(right()), f"({self._desc} 或 {right.desc})")

    def __invert__(self) -> "Predicate":
        """``~a``：条件不成立。"""
        return Predicate(lambda: not bool(self()), f"(非 {self._desc})")

    def __repr__(self) -> str:  # noqa: D105 - 诊断用
        return f"<Predicate {self._desc}>"


def wrap(predicate: Any, desc: str) -> Predicate:
    """把任意可调用（含裸 lambda）适配成 :class:`Predicate`。

    :class:`Predicate` 自己原样返回（已带描述，不再套一层——
    否则反复包装会让 ``desc`` 长出多级括号）；其余可调用用给定的 ``desc`` 包装。
    """
    if isinstance(predicate, Predicate):
        return predicate
    if not callable(predicate):
        raise TypeError(f"条件必须是可调用的，收到 {type(predicate).__name__}")
    return Predicate(predicate, desc)


def _as_predicate(other: Any) -> Predicate:
    """组合运算符的右操作数：``Predicate`` 原样用，裸可调用给一个通用描述。

    裸可调用**没有**描述可用，因此这里如实标成 ``<匿名条件>`` 而不是编造一个——
    「说不出在等什么」应当在消息里显形，而不是被一个漂亮但错误的描述盖住。
    """
    if isinstance(other, Predicate):
        return other
    if not callable(other):
        raise TypeError(f"只能与可调用对象组合，收到 {type(other).__name__}")
    return Predicate(other, "<匿名条件>")


def condition(predicate: Any, desc: Optional[str], *, where: str) -> Predicate:
    """``settle`` / ``eventually`` 共用的入参规范化。

    规则只有一条，但它是**纪律**而不是便利：

    * 传 :class:`Predicate` —— 它自带描述，``desc`` 可省略；显式给了就用显式的（覆盖）；
    * 传裸可调用 —— 必须显式给 ``desc``，否则报错。

    为什么对裸可调用坚持必填：``desc`` 是「说不出在等什么就别等」这条纪律的载体
    （与 ``pause(reason=)`` 同源）。若这里退让成「不给就自动生成一个」，
    那条纪律就失效了——而它正是旧包 348 处无说明 ``wait.timeout`` 的直接解药。

    :raises TypeError: ``predicate`` 不是可调用；或裸可调用却没有 ``desc``

    ★ 缺 ``desc`` 时抛的是 **``TypeError``**，与「``desc`` 是必填关键字参数」时期
    由 Python 自己抛出的类型一致——既有契约（``test_settle_timeout_raises`` 用
    ``pytest.raises(TypeError)`` 钉住它）因此**一行都不用改**。
    """
    if isinstance(predicate, Predicate):
        if desc is not None and desc.strip():
            return Predicate(predicate, desc)
        return predicate
    if not callable(predicate):
        raise TypeError(f"{where} 的条件必须是可调用的，收到 {type(predicate).__name__}")
    if desc is None or not desc.strip():
        raise TypeError(
            f"{where} 的条件必须说明在等什么（desc=...）；"
            f"要么传 desc，要么用 Predicate(lambda: ..., \"描述\") 组合出带描述的条件"
        )
    return Predicate(predicate, desc)


def poll_until(
    predicate: Callable[[], Any],
    *,
    desc: str,
    timeout: float,
    raise_timeout: Callable[[float], BaseException],
    interval: float = 0.25,
    pump: Optional[Callable[[], Any]] = None,
    swallow: Sequence[Type[BaseException]] = (),
) -> None:
    """轮询 ``predicate`` 直到它为真；超时则抛 ``raise_timeout(timeout)`` 造出的异常。

    :param predicate: 零参可调用，返回真值即收敛
    :param desc: 人类可读描述（进超时消息，逼迫调用方说明在等什么）
    :param timeout: 超时（**秒**）
    :param raise_timeout: 超时异常工厂（由调用方决定异常类型）
    :param interval: 轮询间隔（秒）
    :param pump: 每次谓词求值**之前**调用一次（引擎往返；``None`` 表示调用方自行保证世界新鲜）。
        返回值被丢弃，因此标注是 ``Callable[[], Any]`` 而不是 ``Callable[[], None]``——
        ``Scope._pump`` 返回 ``bool``（「这次是否真的发起了一次往返」），
        标成 ``None`` 会让那个真实且有意义的返回值在调用点变成假错误。
    :param swallow: 谓词抛这些异常时视为「条件不成立」继续轮询（例如 ``Check.eventually``
        的 ``AssertionError``）；默认不吞，谓词自身的 bug 立即暴露
    """
    if not callable(predicate):
        raise TypeError("轮询的 predicate 必须是零参可调用")
    if interval < 0:
        raise ValueError(f"轮询间隔不能为负：{interval!r}")

    swallowed: Tuple[Type[BaseException], ...] = tuple(swallow)
    deadline = time.monotonic() + float(timeout)
    while True:
        if pump is not None:
            pump()
        try:
            if predicate():
                return
        except swallowed:  # 只有调用方显式声明的异常才被当作「条件不成立」
            pass
        if time.monotonic() >= deadline:
            raise raise_timeout(timeout)
        time.sleep(interval)
