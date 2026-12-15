"""``Scope`` 的报告与取证职责（mixin）：报告后端、步骤栈、软断言、网络记录、取证入口。

**为什么拆出来**：这一块有一条很容易被破坏的边界——
「**何时**取证」属于 scope，「**怎么采**」属于 :mod:`ui_ops.evidence`。
把它单独放，边界才能在文件级可见；混在 912 行的 ``scope.py`` 里时，
这条边界只能靠读者记住。

**两条关键不变式**：

1. **报告后端不是全局单例**（架构约束 3：无模块级可变全局）。它是实例状态，
   两个作用域可以各用各的后端，多 worker 共存不会互相覆盖；
2. **软断言账本随作用域生命周期**。它在用例正常结束时汇总抛出
   （见 :meth:`Scope.__exit__`），在用例本身失败时**绝不覆盖原始异常**。

**本模块的契约**：宿主类必须提供 :attr:`context`、:meth:`page`。
本模块**不定义** ``__init__``。
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, Optional, TypeVar

from ..engine.page import PageHandle
from ..errors import ConfigError
from ..evidence.reporter import NullReporter, Reporter

if TYPE_CHECKING:  # 仅静态分析可见：这些名字只出现在标注与宿主契约里，运行期不需要
    from ..engine.context import Context
    from ..engine.page import ConsoleMessage, PageError
    from ..evidence.bundle import EvidenceBundle
    from ..verify.check import SoftAssertions

#: 「返回 self」的写法（为什么不用 ``typing.Self`` / ``typing_extensions``：见 :mod:`ui_ops.scope.nav`）。
_M = TypeVar("_M", bound="EvidenceMixin")

_LOG = "ui_ops.scope"


class EvidenceMixin:
    """报告后端、步骤、软断言、网络记录与失败取证。"""

    if TYPE_CHECKING:
        # ── 宿主契约（由 :class:`~ui_ops.scope.scope.Scope` 提供；仅供静态分析） ──
        # 整块在 ``TYPE_CHECKING`` 下：运行期不产生任何属性或方法，纯声明。
        # 宿主侧是 ``property`` 的，这里**必须也声明成 property**（理由见 :mod:`ui_ops.scope.nav`）。
        @property
        def context(self) -> "Context": ...

        #: 宿主提供的普通实例属性
        _reporter: Reporter
        _steps: list[str]
        _soft: Optional["SoftAssertions"]

    # ── 报告后端 ────────────────────────────────────────────────────────────
    @property
    def reporter(self) -> Reporter:
        """本作用域的报告后端（默认 :class:`~ui_ops.evidence.reporter.NullReporter`）。

        **不是全局单例**：报告后端随作用域走，因此多 worker / 多配置共存时不会互相覆盖。
        ``View`` 的意图方法、``check`` 的失败、``capture`` 的取证都往这里写。
        """
        return self._reporter

    def set_reporter(self: _M, reporter: Reporter) -> _M:
        """替换报告后端（返回 ``self`` 以保持链式）。

        典型用法：``scope.set_reporter(create_reporter())`` —— 装了 allure 就用它，
        没装就退回空实现（**降级由适配器负责，调用方不需要 try/except**）。
        """
        if reporter is None:
            raise ConfigError("set_reporter 需要一个实现了 step/attach/fail 的对象（None 请用 NullReporter）")
        for name in ("step", "attach", "fail"):
            if not callable(getattr(reporter, name, None)):
                raise ConfigError(f"报告后端缺少 {name} 方法：{reporter!r}")
        self._reporter = reporter
        return self

    # ── 步骤栈 ──────────────────────────────────────────────────────────────
    @property
    def step_stack(self) -> tuple[str, ...]:
        """当前打开的步骤栈（``View`` 意图方法进出时自动维护）。

        它的用途是**证据**：失败发生在哪个 View 的哪个意图方法里，
        比「第 37 行」更能说明问题（03 篇的「自动记步骤」与 05 篇的「步骤栈」）。
        """
        return tuple(self._steps)

    def begin_step(self, title: str) -> "_StepScope":
        """开一个报告步骤并压入步骤栈；``with`` 块结束时弹出。

        ``View.__init_subclass__`` 用它给每个意图方法自动记步骤，
        因此使用方不再需要手工 ``with step(...)`` + ``attach_allure``。
        """
        return _StepScope(self, title)

    # ── 软断言账本 ──────────────────────────────────────────────────────────
    @property
    def soft(self) -> "SoftAssertions":
        """本作用域的软断言账本（:class:`~ui_ops.verify.check.SoftAssertions`）。

        惰性构造：不用软断言的用例不会多出一个对象。
        """
        if self._soft is None:
            from ..verify.check import SoftAssertions  # 局部导入：scope → verify 只在用到时发生

            self._soft = SoftAssertions(scope=self)
        return self._soft

    def flush_soft(self) -> int:
        """把已发生的软断言失败**封存**，返回封存的条数。

        由 ``goto`` / ``goto_url`` / ``reload`` / ``go_back`` / ``go_forward``
        **自动调用**（使用方不必手写，见 :mod:`ui_ops.scope.nav`）；
        也可以在需要时手工调，例如中途想把「到目前为止的失败」先结掉、不再进结束时的汇总。

        **为什么必须在翻页前做**：软断言的全部意义是「跑完再看」，
        而「跑完」时看到的页面已经不是「失败发生」时的页面了。封存把失败连同
        **失败发生时的 URL / 标题**一起定下来（记录发生在失败当刻），
        报告因此能说清「这条失败属于哪一页」——否则一次跨多页的用例失败后，
        只剩一堆无页别信息的条目，只能靠人工回忆。

        这与 04 篇「失败当场取证」是同一条原则的证据侧延伸：软断言不能中断用例，
        但「失败发生在哪一页」这个事实必须**在离开那一页之前**记下来。

        **不重复上报**：每条软断言失败在发生的那一刻已经带着证据进过报告
        （``check._record_soft``），这里只做封存，不再往报告里写第二条。

        :returns: 本次封存的失败条数（``0`` 表示没有待封存的失败）
        """
        ledger = self._soft
        if ledger is None:
            return 0
        return ledger.flush()

    # ── 网络记录 ────────────────────────────────────────────────────────────
    def record_network(self: _M, *, limit: int = 50) -> _M:
        """开始记录本作用域的网络请求（最近 ``limit`` 条），返回 ``self``。

        **这是一个动作，不是一个策略**：「要不要在失败时看到最近网络」由调用方决定
        （Phase 5 的插件会在需要时打开它）。证据层只读 :attr:`network_log`，
        不负责决定何时开始记录——边界见 ``ui_ops/evidence/collector.py`` 的模块文档。
        """
        self.context.record_network(limit=limit)
        return self

    @property
    def network_log(self) -> tuple[Any, ...]:
        """已记录的网络条目（没有开启记录时是空元组）。"""
        return self.context.network_log

    # ── 页面日志（**读取式**：无需订阅、无需管生命周期） ──────────────────────
    def console_messages(self) -> "tuple[ConsoleMessage, ...]":
        """当前页自导航以来的**全部**控制台消息（``playwright >= 1.56``）。

        与 ``on(...)`` 订阅的分工：订阅只覆盖**订阅之后**的事、且要自己摘监听器；
        这里一次性读整场，因此适合「用例结束前回顾一遍」。
        """
        return self.page.console_messages()

    def page_errors(self) -> "tuple[PageError, ...]":
        """当前页自导航以来**未被捕获的 JS 异常**（``playwright >= 1.56``）。

        要断言「这次操作没有把页面弄崩」用它；要连 ``console.error`` 一起管，
        请自己从 :meth:`console_messages` 里筛 ``type == "error"``（两者不是一回事，
        见 :class:`~ui_ops.engine.page.PageError`）。
        """
        return self.page.page_errors()

    # ── 取证入口 ────────────────────────────────────────────────────────────
    def capture(
        self,
        *,
        reason: str,
        page: Optional[PageHandle] = None,
        target: Any = None,
        message: str = "",
        attach: bool = True,
        screenshot: bool = True,
    ) -> "EvidenceBundle":
        """采集一次失败现场，返回 :class:`~ui_ops.evidence.bundle.EvidenceBundle`。

        **边界**（05 篇第三节与 Phase 4 任务表的共同要求）：本方法是「**何时**取证」的入口，
        而「怎么采」全在 :func:`ui_ops.evidence.collector.collect`。
        ``check`` 失败时自动调用它；pytest 的 ``when == "call"`` 钩子（Phase 5）也调它。

        :param reason: 取证原因（必填，与 ``settle(desc=)`` 同一条纪律）
        :param page: 失败发生的那一页；省略时由采集器退回当前活动页（并记一条 warning）
        :param target: 失败涉及的定位目标（``Element`` / ``ElementList``），用于采集解析结果
        :param message: 失败消息（原样进证据包，报告里一眼可见）
        :param attach: 是否把证据材料的各部分经 :attr:`reporter` 附到报告上
        :param screenshot: 是否截取失败页（Phase 5 的 ``screenshot=off`` 策略用它省掉这次往返）
        """
        from ..evidence.collector import collect  # 局部导入：证据层不在模块层依赖 scope

        bundle = collect(
            self,
            reason=reason,
            page=page,
            target=target,
            steps=self.step_stack,
            message=message,
            screenshot=screenshot,
        )
        if attach:
            from ..evidence.reporter import attach_evidence

            attach_evidence(self._reporter, bundle)
        return bundle


class _StepScope:
    """``begin_step`` 的上下文管理器：压栈 → 开报告步骤 → 退出时反序清理。

    两处清理都**吞掉异常**并记 warning：报告后端坏掉不该让用例失败
    （报告是附加价值，不是断言的一部分）。
    """

    def __init__(self, scope: Any, title: str) -> None:
        self._scope = scope
        self._title = title
        self._cm: Any = None

    def __enter__(self) -> "_StepScope":
        self._scope._steps.append(self._title)
        try:
            self._cm = self._scope.reporter.step(self._title)
            self._cm.__enter__()
        except Exception as exc:  # noqa: BLE001 - 报告是附加价值
            logging.getLogger(_LOG).warning("报告步骤 %r 打开失败（已忽略）：%s", self._title, exc)
            self._cm = None
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        stack = self._scope._steps
        if self._title in stack:
            # 反序移除：嵌套同名步骤时移除最内层的那个（保持栈形状正确）
            for index in range(len(stack) - 1, -1, -1):
                if stack[index] == self._title:
                    del stack[index]
                    break
        cm, self._cm = self._cm, None
        if cm is None:
            return False
        try:
            return bool(cm.__exit__(exc_type, exc, tb))
        except Exception as exc2:  # noqa: BLE001 - 见上
            logging.getLogger(_LOG).warning("报告步骤 %r 闭合失败（已忽略）：%s", self._title, exc2)
            return False
