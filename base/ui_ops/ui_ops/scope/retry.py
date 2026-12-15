"""带后置条件的动作重试——本框架最重要的一个动作原语。

设计依据：``doc/architecture/03-core-concepts.md`` 第二节「关于等待」，以及
``doc/architecture/04-engine-layer.md`` 修正说明（第 4 条曾经是错的）。

要解决的问题是 Playwright **检测不到**的那一类失败：元素可见可点、点击成功派发，
但应用静默无反应（JS 尚未就绪 / 节点被重渲染替换 / loading mask 吞掉事件）。
实测 348 处 ``wait.timeout`` 中约 40% 的下一行就是另一个交互动作，
业务层已经手写了 8 处循环来对抗它——本模块把那 8 处循环收成一个原语。

七条不变量（顺序即优先级）：

1. ``until`` 必填——没有后置条件的重试就是 sleep 换皮；
2. **先判后做**——进入时条件已成立则动作执行 0 次；每次尝试前重判，绝不重复执行已经生效的动作；
3. 只重试瞬时异常白名单（:data:`TRANSIENT` + ``on_error`` 显式声明）；
   ``TimeoutExceeded`` / ``TypeError`` 之类**立即抛出**；
4. **不提供 ``*args`` 透传**——``retry(click, 5)`` 会把 5 绑成 ``force``，造成静默的强制点击；
5. 返回 ``action()`` 的返回值（交互方法 ``return self``，链式自然延续）；
6. 记录尝试轨迹（成功与失败都记）：失败时能看出「点了 6 次，弹窗始终可见」，
   成功时标注「第 N 次才生效」——高频重试是页面竞态的信号，不许被「用例终于过了」掩盖；
7. 只包**单个动作**，不包流程——包住流程时失败点无法定位。
"""

from __future__ import annotations

import enum
import os
import sys
import time
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Optional, Sequence, Tuple, TypeVar, Union

from ..errors import RetryExhausted, TargetDetached, TargetNotActionable

#: ``run`` 把 ``action()`` 的返回值原样带回（不变量 5），返回类型跟着 ``action`` 走；
#: 「进入时条件已成立且 ``action`` 不是绑定方法」时返回 :data:`SKIPPED` 哨兵，故是联合。
_R = TypeVar("_R")

#: 默认的瞬时异常白名单：元素被重渲染替换 / 暂时不可点
TRANSIENT: Tuple[type[BaseException], ...] = (TargetDetached, TargetNotActionable)


class RetryOutcome(enum.Enum):
    """``retry`` 在没有可返回的动作结果时的返回值。"""

    SKIPPED = "skipped"


#: 进入时条件已成立且 ``action`` 不是绑定方法（拿不到接收者）时返回本哨兵
SKIPPED = RetryOutcome.SKIPPED


@dataclass(frozen=True)
class AttemptRecord:
    """一次尝试的记录。"""

    index: int
    executed: bool
    satisfied: bool
    error: Optional[str] = None

    def describe(self) -> str:
        """一行的可读描述。"""
        if self.error:
            return f"第 {self.index} 次：动作抛瞬时异常（{self.error}）"
        if not self.executed:
            return f"第 {self.index} 次：条件已成立，未执行动作"
        return f"第 {self.index} 次：动作已执行，条件{'成立' if self.satisfied else '不成立'}"


@dataclass(frozen=True)
class RetryTrace:
    """一次 ``retry`` 的完整轨迹（进证据包）。

    :param attempt: 条件**在第几次尝试**被满足；未满足时为 ``None``。
        「第 N 次才生效」正是要暴露的信号——频繁重试说明页面有竞态，
        而不是「用例终于过了」。
    """

    desc: str
    attempts: int
    executed: int
    skipped: bool
    satisfied: bool
    records: Tuple[AttemptRecord, ...]
    attempt: Optional[int] = None

    @property
    def attempted(self) -> int:
        """**尝试**执行动作的次数（含抛瞬时异常的那几次）。

        与 :attr:`executed` 的区别是这里要回答「动作到底跑过没有」：``executed``
        只统计**成功**的调用，所以「每次都抛异常」会让它是 0——那正是「是否 skipped」
        与「动作执行几次」这两条消息原先会说错话的原因。
        """
        return sum(1 for record in self.records if record.executed or record.error)

    def summary(self) -> str:
        """一句话总结，用于日志与失败消息。

        ``skipped`` 只表示「**一次都没尝试过动作**」（进入时条件就已成立）；一旦尝试过
        ——哪怕每次尝试都抛了瞬时异常、一次都没成功——就不再是 ``skipped``，消息必须如实
        说明「第几次才生效」，否则会与 ``records`` 里记着的那次失败自相矛盾。

        计数用 :attr:`attempted` 而不是 :attr:`executed`：后者只数成功次数，
        在「试过但都抛异常」时会显示「动作执行 0 次」，与它自己记录的失败次数打架。
        """
        if self.skipped:
            return f"{self.desc}：条件进入时已成立，动作执行 0 次"
        if self.satisfied:
            if self.attempt is not None and self.attempt > 1:
                return (
                    f"{self.desc}：第 {self.attempt} 次才生效"
                    f"（动作执行 {self.attempted} 次，高频重试说明页面存在竞态）"
                )
            return f"{self.desc}：第 1 次即生效（动作执行 {self.attempted} 次）"
        return f"{self.desc}：执行 {self.attempted} 次，条件始终不成立"


def run(
    action: Callable[[], _R],
    *,
    until: Callable[[], Any],
    attempts: int = 3,
    interval: float = 0.5,
    desc: Optional[str] = None,
    on_error: Optional[Any] = None,
    sleep: Callable[[float], None] = time.sleep,
    on_trace: Optional[Callable[[RetryTrace], None]] = None,
) -> Union[_R, RetryOutcome]:
    """执行 ``action`` 直到 ``until()`` 成立。

    :param action: 零参可调用；推荐直接传绑定方法（``confirm.click``）
    :param until: 零参可调用，**必须是瞬时判定**（``dialog.is_hidden``），里面不许等待
    :param attempts: 最多尝试次数（含第一次）
    :param interval: 两次尝试之间的间隔（秒）
    :param desc: 人类可读描述；省略时自动推导
    :param on_error: 追加到瞬时白名单的异常类型（单个类型或元组）
    :raises RetryExhausted: 用尽尝试后条件仍不成立
    """
    if not callable(action):
        raise TypeError("action 必须是零参可调用（推荐直接传绑定方法，如 confirm.click）")
    if not callable(until):
        raise TypeError(
            "until 必须是零参可调用；推荐直接传 Element 的瞬时判定方法（如 dialog.is_hidden）"
        )
    if attempts < 1:
        raise ValueError("attempts 必须 >= 1")
    if interval < 0:
        raise ValueError("interval 不能为负")

    retryable = _retryable(on_error)
    resolved_desc = desc or derive_desc(action, until)
    records: list[AttemptRecord] = []
    executed = 0
    last_result: Any = None
    last_error: Optional[BaseException] = None

    for index in range(1, attempts + 1):
        if _satisfied(until):
            # ★ 先判后做：条件成立就不再执行动作（每次尝试前都重判，避免多余动作）
            #
            # ``skipped`` 的判据是「**一次都没尝试过动作**」，不是 ``executed == 0``。
            # ``executed`` 只统计**成功**的动作调用，所以「动作抛了瞬时异常」也会让它保持 0；
            # 用 ``executed == 0`` 会让这种情况被误判成「条件进入时已成立」——
            # 轨迹会声称「动作执行 0 次」，而它自己的 records 里明明记着带 error 的那一次。
            # 这条消息最终进证据包，是人工排查失败原因时要读的材料，说错话比沉默更糟。
            attempted = any(record.executed or record.error for record in records)
            skipped = not attempted
            records.append(AttemptRecord(index=index, executed=False, satisfied=True))
            _emit(
                on_trace,
                _trace(resolved_desc, attempts, executed, skipped, True, records, attempt=index),
            )
            if skipped:
                # 动作一次都没执行：绑定方法返回它的接收者，lambda 返回 SKIPPED
                receiver = getattr(action, "__self__", None)
                return receiver if receiver is not None else SKIPPED
            return last_result

        try:
            last_result = action()
        except retryable as err:  # 白名单内：记下来，继续下一次
            last_error = err
            records.append(
                AttemptRecord(
                    index=index,
                    executed=True,
                    satisfied=False,
                    error=f"{type(err).__name__}: {err}".strip(),
                )
            )
        except BaseException:
            # 白名单外（TimeoutExceeded / TypeError / 断言失败…）：立即抛出，绝不掩盖
            raise
        else:
            executed += 1
            if _satisfied(until):
                records.append(AttemptRecord(index=index, executed=True, satisfied=True))
                _emit(
                    on_trace,
                    _trace(resolved_desc, attempts, executed, False, True, records, attempt=index),
                )
                return last_result
            records.append(AttemptRecord(index=index, executed=True, satisfied=False))

        if index < attempts:
            sleep(interval)

    _emit(on_trace, _trace(resolved_desc, attempts, executed, False, False, records))
    # 消息里的次数用「尝试过几次动作」（含抛异常的），而不是 executed（只数成功）：
    # 全都抛瞬时异常时 executed 是 0，写成「动作执行 0 次」等于否认了刚刚发生过的 3 次尝试。
    attempted = sum(1 for record in records if record.executed or record.error)
    raise RetryExhausted(
        f"重试 {attempts} 次仍未满足条件：{resolved_desc}（动作执行 {attempted} 次）",
        desc=resolved_desc,
        attempts=attempts,
        executed=executed,
        trace=tuple(records),
        last_error=last_error,
    ) from last_error


def derive_desc(action: Callable[[], Any], until: Callable[[], Any]) -> str:
    """推导 ``desc``：能拿到 Element 元数据就用它，否则退化为调用点的 ``file:line``。"""
    action_element = getattr(action, "__self__", None)
    until_element = getattr(until, "__self__", None)
    action_desc = getattr(action_element, "desc", None)
    until_desc = getattr(until_element, "desc", None)
    if action_desc or until_desc:
        action_name = getattr(action, "__name__", "<匿名动作>")
        until_name = getattr(until, "__name__", "<匿名条件>")
        left = f"「{action_desc}」的 {action_name}" if action_desc else f"匿名动作（{action_name}）"
        right = f"「{until_desc}」的 {until_name}" if until_desc else f"匿名条件（{until_name}）"
        return f"重试 {left}，直到 {right}"
    return caller_location()


def caller_location(depth: int = 1) -> str:
    """返回第一个 **ui_ops 包外**的调用点，形如 ``test_x.py:42``。"""
    package_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    frame = sys._getframe(depth)
    while frame is not None:
        filename = frame.f_code.co_filename
        if not os.path.abspath(filename).startswith(package_dir):
            return f"{os.path.basename(filename)}:{frame.f_lineno}"
        frame = frame.f_back
    return "<未知调用点>"


# ── 内部 ────────────────────────────────────────────────────────────────────
def _satisfied(until: Callable[[], Any]) -> bool:
    """求值后置条件；条件本身抛错时**不吞**，直接向上抛（那是代码问题，不是瞬时问题）。"""
    return bool(until())


def _retryable(on_error: Optional[Any]) -> Tuple[type[BaseException], ...]:
    """把默认白名单与调用方显式声明的异常类型合并。

    返回类型是 ``tuple[type[BaseException], ...]`` 而不是 ``tuple[type, ...]``：
    下面逐个校验过 ``issubclass(item, BaseException)``，所以这是**事实**而非宽泛声明；
    写成裸 ``type`` 会让 ``except retryable`` 被检查器判成「不是合法的异常类」。
    """
    if on_error is None:
        return TRANSIENT
    extra: Iterable[Any] = on_error if isinstance(on_error, tuple) else (on_error,)
    checked: list[type[BaseException]] = []
    for item in extra:
        if not (isinstance(item, type) and issubclass(item, BaseException)):
            raise TypeError(f"on_error 必须是异常类型或异常类型的元组，收到 {item!r}")
        if item is BaseException:
            raise TypeError(
                "on_error 不允许用 BaseException 兜底——那会吞掉 KeyboardInterrupt，等于重试一切"
            )
        checked.append(item)
    return TRANSIENT + tuple(checked)


def _trace(
    desc: str,
    attempts: int,
    executed: int,
    skipped: bool,
    satisfied: bool,
    records: Sequence[AttemptRecord],
    attempt: Optional[int] = None,
) -> RetryTrace:
    return RetryTrace(
        desc=desc,
        attempts=attempts,
        executed=executed,
        skipped=skipped,
        satisfied=satisfied,
        records=tuple(records),
        attempt=attempt,
    )


def _emit(sink: Optional[Callable[[RetryTrace], None]], trace: RetryTrace) -> None:
    if sink is not None:
        sink(trace)
