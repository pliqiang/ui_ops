"""公共异常层次。

设计依据：``doc/architecture/04-engine-layer.md`` 决策 5。

四条规则：

1. 所有框架异常都继承 :class:`FrameworkError`，调用方可以一次捕获「整个框架的失败」；
2. 定位类失败必须携带上下文（``selector`` / ``matches`` / ``url`` / ``frame_chain``）——
   「没找到」与「找到多个」是两种完全不同的失败，旧包靠 ``.first`` 把它们都退化成了超时；
3. 翻译引擎异常时一律 ``raise ... from err``，保留原始异常对象与它的子类属性（``__cause__``），
   绝不用 ``type(e)(msg)`` 重建；
4. 异常对象**不持有任何引擎对象**，因此本模块可以在没有安装浏览器的场景下被导入与单测。
"""

from __future__ import annotations

from typing import Any, Iterable, Optional, Sequence


class FrameworkError(Exception):
    """框架异常基类。

    :param message: 人类可读的失败描述（中文优先）
    :param selector: 出错的定位表达式；没有定位语义时为 ``None``
    :param matches: 该定位表达式当时匹配到的元素个数；未知时为 ``None``
    :param url: 出错时所在页面的 URL
    :param frame_chain: iframe 作用域链，最外层在前
    :param context: 其他补充上下文（例如 ``action`` / ``timeout``）
    """

    def __init__(
        self,
        message: str = "",
        *,
        selector: Optional[str] = None,
        matches: Optional[int] = None,
        url: Optional[str] = None,
        frame_chain: Optional[Sequence[str]] = None,
        **context: Any,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.selector = selector
        self.matches = matches
        self.url = url
        self.frame_chain: tuple[str, ...] = tuple(frame_chain) if frame_chain else ()
        self.context: dict[str, Any] = dict(context)

    def as_dict(self) -> dict[str, Any]:
        """返回定位上下文四件套，供 ``**ctx.as_dict()`` 构造子类异常。"""
        return {
            "selector": self.selector,
            "matches": self.matches,
            "url": self.url,
            "frame_chain": self.frame_chain,
        }

    def describe(self) -> str:
        """把消息与上下文拼成一行可读文本（日志与报告用）。"""
        parts: list[str] = []
        if self.selector:
            parts.append(f"selector={self.selector}")
        if self.matches is not None:
            parts.append(f"matches={self.matches}")
        if self.url:
            parts.append(f"url={self.url}")
        if self.frame_chain:
            parts.append("frame_chain=" + " > ".join(self.frame_chain))
        parts.extend(f"{key}={value}" for key, value in self.context.items())
        return f"{self.message}（{'; '.join(parts)}）" if parts else self.message

    def __str__(self) -> str:  # noqa: D105 - 见类文档
        return self.describe()


class ConfigError(FrameworkError):
    """配置或参数装配错误。

    触发场景：配置字段名不在 Playwright API 的白名单内、``route`` 缺失、
    传了框架不认识的参数等。这类错误必须在**装配期**暴露，而不是等到运行时 ``TypeError``。
    """


class EngineError(FrameworkError):
    """引擎级失败。

    触发场景：Playwright 启动失败、浏览器二进制缺失、连接已运行的浏览器失败、
    引擎被关闭后仍被使用等。
    """


class ScopeError(FrameworkError):
    """作用域错误。

    触发场景：当前没有存活页面却访问 ``scope.page``、未配置 ``base_url`` 却导航到相对路由、
    在已被关闭的作用域上继续操作等。
    """


class TargetError(FrameworkError):
    """定位类失败的基类，**必须**携带出错的定位表达式。

    :param selector: 出错的定位表达式（必填）
    """

    def __init__(
        self,
        message: str = "",
        *,
        selector: Optional[str],
        matches: Optional[int] = None,
        url: Optional[str] = None,
        frame_chain: Optional[Sequence[str]] = None,
        **context: Any,
    ) -> None:
        super().__init__(
            message,
            selector=selector,
            matches=matches,
            url=url,
            frame_chain=frame_chain,
            **context,
        )


class TargetNotMatched(TargetError):
    """定位表达式匹配到 **0 个**元素。

    与 :class:`TimeoutExceeded` 的区别：这里已经确定「页面上没有这个元素」，
    而不是「等不到元素可交互」。默认严格模式下 0 个匹配是明确的失败，不是超时。
    """


class TargetAmbiguous(TargetError):
    """定位表达式匹配到 **多个**元素，而单元素视图要求唯一（默认严格模式）。

    这是相对旧框架最重要的语义升级：旧包的 ``.first`` 把「匹配到 N 个」这个信息
    主动丢掉了，于是所有定位器写松的地方都退化成了「超时」，排查成本极高。
    本异常携带 ``matches``，直接把「匹配到几个」告诉调用方。
    """


class ActionError(FrameworkError):
    """动作执行失败。

    触发场景：元素被遮挡、不可点击、被前端重渲染替换、引擎在动作过程中报错等。
    """


class TargetNotActionable(ActionError):
    """元素可见但**不可交互**（被遮挡、动画中、未启用、被其他节点吞掉事件）。

    属于「瞬时失败」白名单：:meth:`Scope.retry` 默认会重试这一类。
    """


class TargetDetached(TargetError, ActionError):
    """元素在动作过程中与 DOM 脱钩（节点被前端重渲染替换）。

    同时继承 :class:`TargetError` 与 :class:`ActionError`：它既是「定位对象已失效」，
    也是「动作无法完成」，调用方 ``except`` 任何一边都能捕获到。
    属于「瞬时失败」白名单：:meth:`Scope.retry` 默认会重试这一类。
    """


class TimeoutExceeded(FrameworkError):
    """等待超时。

    触发场景：动作超时（元素一直不可交互）、导航超时、``settle`` 轮询超时、业务事件等待超时。

    **不会被 ``retry`` 重试**：动作超时已经说明元素真的不可点，重试 5 次只是把 15 秒变成 90 秒。
    """


class ExpectationError(FrameworkError):
    """断言失败（``check(...)``）。

    语义与 Playwright ``expect`` 一致，额外携带 :attr:`evidence`（失败证据包，Phase 4 填充）。
    """

    evidence: Any = None

    def __init__(self, message: str = "", *, evidence: Any = None, **context: Any) -> None:
        super().__init__(message, **context)
        if evidence is not None:
            self.evidence = evidence


class RetryExhausted(FrameworkError):
    """``retry`` 用尽全部尝试后后置条件仍不成立。

    :param desc: 本次重试的人类可读描述（含自动推导结果）
    :param attempts: 允许的最大尝试次数
    :param executed: 实际执行 ``action`` 的次数
    :param trace: 每次尝试的记录（``ui_ops.scope.retry.AttemptRecord`` 元组）
    :param last_error: 最后一次瞬时异常（没有则为 ``None``）
    """

    def __init__(
        self,
        message: str = "",
        *,
        desc: Optional[str] = None,
        attempts: int = 0,
        executed: int = 0,
        trace: Iterable[Any] = (),
        last_error: Optional[BaseException] = None,
        **context: Any,
    ) -> None:
        super().__init__(message, **context)
        self.desc = desc
        self.attempts = attempts
        self.executed = executed
        self.trace: tuple[Any, ...] = tuple(trace)
        self.last_error = last_error


__all__ = [
    "FrameworkError",
    "ConfigError",
    "EngineError",
    "ScopeError",
    "TargetError",
    "TargetNotMatched",
    "TargetAmbiguous",
    "ActionError",
    "TargetNotActionable",
    "TargetDetached",
    "TimeoutExceeded",
    "ExpectationError",
    "RetryExhausted",
]
