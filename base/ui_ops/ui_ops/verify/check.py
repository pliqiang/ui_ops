"""Check：断言，以及与 Playwright ``expect`` 完全一致的方法词汇。

设计依据：``doc/architecture/03-core-concepts.md`` 第六节。

**不发明新词汇**：``check(el).to_be_visible()`` 与 ``expect(locator).to_be_visible()``
一一对应，官方文档可直接迁移，学习成本为零。增量价值在三处：

1. **失败自动取证**（本阶段落地）：失败时采集
   :class:`~ui_ops.evidence.bundle.EvidenceBundle`（截图 + DOM + 定位器解析结果 +
   活动页 + 最近网络尾部 + 步骤栈），挂到 :class:`~ui_ops.errors.ExpectationError` 上，
   并经 :class:`~ui_ops.evidence.reporter.Reporter` 附到报告里；
2. 业务描述进报告：``check(el, desc="上传按钮可见").to_be_visible()``（desc 同时成为一个报告步骤）；
3. 「不写断言就真的没有断言」——不会像 ``wait_for_visible()`` 那样把超时伪装成验证通过。

**软断言**：``check.soft(el).to_be_visible()`` 失败**不中断**，把失败记进
:class:`SoftAssertions` 账本（挂在 ``Scope`` 上，**不是模块级全局**），
在作用域结束时统一汇总（见 :meth:`Scope.__exit__`）——与 ``expect.soft`` 同一语义。

**目标协议**（鸭子类型，避免 ``verify`` 反向依赖 ``ui`` / ``engine``）：
任何提供 ``_expect_target() -> (kind, 原生对象, 元数据字典)`` 的对象都可以被 ``check``，
``kind`` 为 ``"locator"`` 或 ``"page"``。元数据里的 ``page`` 是**失败发生的那一页**，
取证就用它（多标签场景下这正是「证据取自失败页」的实现方式）。
"""

from __future__ import annotations

import logging
from typing import Any, Callable, List, Optional, Sequence, Tuple

from ..adapter import expectations
from ..adapter.translate import OpContext
from ..errors import ConfigError, ExpectationError
from ..evidence.reporter import NullReporter, Reporter
from ..polling import condition as _condition
from ..polling import poll_until

#: 无作用域可查时的兜底等待秒数（用于 :meth:`Check.eventually`）。
#:
#: **刻意不 import ``engine.options.Timeouts`` 取这个默认值**：本模块的职责是断言，
#: 不该依赖引擎层（见模块 docstring 的「避免 verify 反向依赖 ui / engine」）。
#: 为一个数字引入一条跨层依赖、并让 ``verify → engine`` 成为架构上的既成事实，
#: 代价大于收益。数值与 ``Timeouts.expectation`` 的默认值保持同源（改动时两处一起改），
#: 架构测试 ``test_architecture.py::test_layers_only_depend_on_allowed_packages`` 守护这条边界。
_DEFAULT_EXPECTATION_SECONDS = 15.0

_LOG = "ui_ops.verify.check"

#: 只能在页面目标上使用的方法（元素目标上用它没有意义）
_PAGE_ONLY: Tuple[str, ...] = (
    "to_have_url",
    "to_have_title",
    "not_to_have_url",
    "not_to_have_title",
)


class SoftAssertions:
    """软断言的**账本**。

    为什么是账本而不是全局列表：全包禁止模块级可变全局（架构约束 3），
    而软断言的状态天然属于「一次作用域的生命周期」。因此账本挂在 :class:`~ui_ops.scope.scope.Scope`
    上（``scope.soft``），作用域关闭时随作用域一起消失，多 worker / 多配置互不影响。

    两个出口：

    * :meth:`raise_if_any` —— **汇总**成一条 ``ExpectationError`` 抛出
      （``Scope.__exit__`` 在用例正常结束时调用它；pytest 会把它报成 teardown error）；
    * :meth:`report` —— 只把失败记进报告、不抛（用例本身已经失败时用它，
      **绝不覆盖原始异常**）。

    **每条失败都绑定它发生时的页面**（``_SoftFailure`` 的 ``url``）+ :meth:`flush`：
    软断言的全部意义是「跑完再看」，而用例一旦翻页，「跑完」时看到的页面已经不是
    「失败发生」时的页面了。若不在翻页前把已发生的失败**上报并封存**，
    汇总信息里的失败就只剩「第 N 条」，看不出它属于哪一页——
    证据图与失败对不上（截的是最后一页）。这与 04 篇「失败当场取证」是同一条原则：
    **证据必须在失败发生的那一刻、那一页上取**。
    """

    def __init__(self, *, scope: Any = None) -> None:
        self._scope = scope
        self._failures: List[_SoftFailure] = []
        #: 已封存（flush / clear）的失败：不再参与汇总与上报，但仍是本次执行的事实
        self._flushed_items: List[_SoftFailure] = []
        #: 已封存的条数（诊断用，等于 ``len(_flushed_items)``）
        self._flushed = 0

    # ── 记账 ────────────────────────────────────────────────────────────────
    @property
    def failures(self) -> Tuple[ExpectationError, ...]:
        """已收集的软断言失败（按发生顺序，**不含已封存的**）。"""
        return tuple(item.error for item in self._failures)

    @property
    def all_failures(self) -> Tuple[_SoftFailure, ...]:
        """全部失败记录（含已封存的，按发生顺序）。

        ``failures`` 给「还要不要抛」用，本属性给「报告 / 诊断」用——
        已封存的失败不再重复上报，但仍然是本次执行的事实。
        """
        return tuple(self._flushed_items) + tuple(self._failures)

    def add(self, error: ExpectationError, *, url: str = "", title: str = "") -> None:
        """记一次软断言失败，并绑定**失败发生时**的页面信息。"""
        self._failures.append(_SoftFailure(error=error, url=url, title=title))

    def clear(self) -> None:
        """清空账本（放进 ``with`` 块里做局部软断言时用）。"""
        self._flushed_items.extend(self._failures)
        self._flushed += len(self._failures)
        self._failures.clear()

    def __len__(self) -> int:
        return len(self._failures)

    def __bool__(self) -> bool:
        return bool(self._failures)

    # ── 翻页前封存 ──────────────────────────────────────────────────────────
    def flush(self, reporter: Optional[Reporter] = None) -> int:
        """把当前已记录的失败**封存**，返回封存的条数。

        调用时机是**导航之前**（``Scope`` 的导航方法自己调，使用方不必手写）。
        封存后这些失败不再参与 :meth:`raise_if_any` 的汇总（它们在翻页时已经如实上报过，
        重复上报会让同一处失败在报告里出现两次），但仍然保留在 :attr:`all_failures` 里。

        **关于 ``reporter`` 参数**：软断言失败在**发生的那一刻**就已经带着证据
        上报过了（``check._record_soft`` → ``_attach_evidence`` → ``reporter.fail``），
        因此这里**默认不再重复上报**——报告里出现两条一样的失败是噪音，不是严谨。
        传 ``reporter`` 只用于一种场景：**调用方明确要补一条带页别的记录**
        （例如把「这条失败发生在 A 页」单独写进报告段落），此时才会上报。
        """
        if not self._failures:
            return 0
        pending, self._failures = self._failures, []
        self._flushed_items.extend(pending)
        self._flushed += len(pending)
        if reporter is not None:
            for item in pending:
                try:
                    reporter.fail(
                        f"软断言失败（{item.describe()}）：{item.error}", evidence=item.error.evidence
                    )
                except Exception as exc:  # noqa: BLE001 - 报告是附加价值
                    logging.getLogger(_LOG).warning("封存软断言失败时出错（已忽略）：%s", exc)
        return len(pending)

    # ── 汇总出口 ────────────────────────────────────────────────────────────
    def summary(self) -> str:
        """把全部**未封存**的失败拼成一段可读文本（每条占一行，带序号与页面）。"""
        lines = [f"软断言失败 {len(self._failures)} 处："]
        for index, item in enumerate(self._failures, 1):
            lines.append(f"  {index}. {item.describe()}：{item.error}")
        return "\n".join(lines)

    def raise_if_any(self, *, context: str = "") -> None:
        """有任何**未封存**的失败就抛一条**汇总**的 :class:`~ui_ops.errors.ExpectationError`。

        :param context: 汇总消息的前缀（``"作用域 scope#1 结束时"`` 之类）
        """
        if not self._failures:
            return
        prefix = f"{context}，" if context else ""
        bundles = tuple(
            item.error.evidence for item in self._failures if item.error.evidence is not None
        )
        raise ExpectationError(
            f"{prefix}发现 {len(self._failures)} 处软断言失败（用例已继续执行完，且这些失败没有被吞掉）：\n"
            + "\n".join(
                f"  {index}. {item.describe()}：{item.error}"
                for index, item in enumerate(self._failures, 1)
            ),
            expectation="soft",
            soft_failures=len(self._failures),
            evidence=bundles or None,
        )

    def report(self, reporter: Reporter) -> None:
        """把每一条**未封存**的失败经 ``reporter`` 报告出来（**不抛异常**）。"""
        for item in self._failures:
            try:
                reporter.fail(f"软断言失败（{item.describe()}）：{item.error}", evidence=item.error.evidence)
            except Exception as exc:  # noqa: BLE001 - 报告是附加价值
                logging.getLogger(_LOG).warning("报告软断言失败时出错（已忽略）：%s", exc)

    def __repr__(self) -> str:  # noqa: D105 - 诊断用
        # ``flushed`` 只在非零时出现：没有翻过页的诊断信息保持原样（既有测试与
        # 阅读习惯都不受影响），翻过页时它才是需要被看见的那一项。
        extra = f" flushed={self._flushed}" if self._flushed else ""
        return f"<SoftAssertions failures={len(self._failures)}{extra}>"


class _SoftFailure:
    """一条软断言失败：**异常 + 它发生时的页面**。

    为什么要单独一个类型而不是直接存异常：异常本身不携带「在哪一页失败的」，
    而翻页之后这个信息**再也取不回来**（``scope.page`` 已经指向新页）。
    这与 ``EvidenceBundle`` 记录 ``page.url`` 是同一个理由——
    「失败发生时的事实」必须在失败发生时记下来。
    """

    __slots__ = ("error", "url", "title")

    def __init__(self, *, error: ExpectationError, url: str = "", title: str = "") -> None:
        self.error = error
        self.url = url
        self.title = title

    def describe(self) -> str:
        """人类可读的「在哪一页失败」（没有 URL 时如实说明，不编造）。"""
        if not self.url:
            return "页面未知"
        return f"发生在 {self.url}" + (f"（{self.title}）" if self.title else "")

    def __repr__(self) -> str:  # noqa: D105 - 诊断用
        return f"<_SoftFailure url={self.url!r} error={self.error!r}>"


class Check:
    """断言句柄。每个断言方法返回 ``self``，可链式。"""

    def __init__(
        self,
        target: Any,
        *,
        desc: Optional[str] = None,
        timeout: Optional[float] = None,
        capture: bool = True,
        soft: bool = False,
    ) -> None:
        self._target = target
        self._desc = desc
        self._timeout = timeout
        self._capture = bool(capture)
        self._soft = bool(soft)

    # ── 存在与可见性 ────────────────────────────────────────────────────────
    def to_be_visible(self, *, timeout: Optional[float] = None) -> "Check":
        """断言可见。"""
        return self._assert("to_be_visible", timeout=timeout)

    def not_to_be_visible(self, *, timeout: Optional[float] = None) -> "Check":
        """断言**不可见**（元素可以存在，只是看不见）。"""
        return self._assert("not_to_be_visible", timeout=timeout)

    def to_be_hidden(self, *, timeout: Optional[float] = None) -> "Check":
        """断言隐藏（含不存在）。"""
        return self._assert("to_be_hidden", timeout=timeout)

    def not_to_be_hidden(self, *, timeout: Optional[float] = None) -> "Check":
        """断言**不隐藏**（等价于可见，但语义方向相反，保留以备对称使用）。"""
        return self._assert("not_to_be_hidden", timeout=timeout)

    def to_be_attached(self, *, timeout: Optional[float] = None) -> "Check":
        """断言已挂载到 DOM。"""
        return self._assert("to_be_attached", timeout=timeout)

    def not_to_be_attached(self, *, timeout: Optional[float] = None) -> "Check":
        """断言**已从 DOM 移除**（Playwright 的 ``expect`` 只有这个否定式，
        没有 ``to_be_detached``——方法名严格对齐，不自造词汇）。"""
        return self._assert("not_to_be_attached", timeout=timeout)

    def to_be_focused(self, *, timeout: Optional[float] = None) -> "Check":
        """断言已获得焦点。"""
        return self._assert("to_be_focused", timeout=timeout)

    def not_to_be_focused(self, *, timeout: Optional[float] = None) -> "Check":
        """断言**未获得焦点**。"""
        return self._assert("not_to_be_focused", timeout=timeout)

    def to_be_in_viewport(self, *, timeout: Optional[float] = None) -> "Check":
        """断言元素在视口内（可指定 ``ratio=`` 比例）。"""
        return self._assert("to_be_in_viewport", timeout=timeout)

    def not_to_be_in_viewport(self, *, timeout: Optional[float] = None) -> "Check":
        """断言元素**不在视口内**。"""
        return self._assert("not_to_be_in_viewport", timeout=timeout)

    def to_be_empty(self, *, timeout: Optional[float] = None) -> "Check":
        """断言元素（或集合）为空。"""
        return self._assert("to_be_empty", timeout=timeout)

    def not_to_be_empty(self, *, timeout: Optional[float] = None) -> "Check":
        """断言元素（或集合）**不为空**。"""
        return self._assert("not_to_be_empty", timeout=timeout)

    # ── 文本与值 ────────────────────────────────────────────────────────────
    def to_have_text(self, expected: Any, *, timeout: Optional[float] = None) -> "Check":
        """断言文本完全相等（字符串或正则）。"""
        return self._assert("to_have_text", expected, timeout=timeout)

    def not_to_have_text(self, expected: Any, *, timeout: Optional[float] = None) -> "Check":
        """断言文本**不完全等于**给定值。"""
        return self._assert("not_to_have_text", expected, timeout=timeout)

    def to_contain_text(self, expected: Any, *, timeout: Optional[float] = None) -> "Check":
        """断言文本包含。"""
        return self._assert("to_contain_text", expected, timeout=timeout)

    def not_to_contain_text(self, expected: Any, *, timeout: Optional[float] = None) -> "Check":
        """断言文本**不包含**给定值——「不该出现的东西没出现」的常用写法。"""
        return self._assert("not_to_contain_text", expected, timeout=timeout)

    def to_have_value(self, expected: Any, *, timeout: Optional[float] = None) -> "Check":
        """断言表单值。"""
        return self._assert("to_have_value", expected, timeout=timeout)

    def not_to_have_value(self, expected: Any, *, timeout: Optional[float] = None) -> "Check":
        """断言表单值**不等于**给定值。"""
        return self._assert("not_to_have_value", expected, timeout=timeout)

    def to_have_values(self, expected: Any, *, timeout: Optional[float] = None) -> "Check":
        """断言多选控件的**全部值**（对 ``ElementList`` 用）。"""
        return self._assert("to_have_values", expected, timeout=timeout)

    def not_to_have_values(self, expected: Any, *, timeout: Optional[float] = None) -> "Check":
        """断言多选控件的值**不是**给定集合。"""
        return self._assert("not_to_have_values", expected, timeout=timeout)

    def to_have_count(self, expected: int, *, timeout: Optional[float] = None) -> "Check":
        """断言集合数量。"""
        return self._assert("to_have_count", expected, timeout=timeout)

    def not_to_have_count(self, expected: int, *, timeout: Optional[float] = None) -> "Check":
        """断言集合数量**不等于**给定值。"""
        return self._assert("not_to_have_count", expected, timeout=timeout)

    # ── 属性与状态 ──────────────────────────────────────────────────────────
    def to_have_attribute(self, name: str, value: Any, *, timeout: Optional[float] = None) -> "Check":
        """断言属性值。"""
        return self._assert("to_have_attribute", name, value, timeout=timeout)

    def not_to_have_attribute(self, name: str, value: Any, *, timeout: Optional[float] = None) -> "Check":
        """断言属性值**不等于**给定值。"""
        return self._assert("not_to_have_attribute", name, value, timeout=timeout)

    def to_have_js_property(self, name: str, value: Any, *, timeout: Optional[float] = None) -> "Check":
        """断言 JS 属性值（DOM property，不是 HTML attribute——两者常不同）。"""
        return self._assert("to_have_js_property", name, value, timeout=timeout)

    def not_to_have_js_property(self, name: str, value: Any, *, timeout: Optional[float] = None) -> "Check":
        """断言 JS 属性值**不等于**给定值。"""
        return self._assert("not_to_have_js_property", name, value, timeout=timeout)

    def to_have_class(self, expected: Any, *, timeout: Optional[float] = None) -> "Check":
        """断言 class。"""
        return self._assert("to_have_class", expected, timeout=timeout)

    def not_to_have_class(self, expected: Any, *, timeout: Optional[float] = None) -> "Check":
        """断言 class **不匹配**。"""
        return self._assert("not_to_have_class", expected, timeout=timeout)

    def to_contain_class(self, expected: str, *, timeout: Optional[float] = None) -> "Check":
        """断言 class 里**含**某个类名（``to_have_class`` 是全等，这个不是）。"""
        return self._assert("to_contain_class", expected, timeout=timeout)

    def not_to_contain_class(self, expected: str, *, timeout: Optional[float] = None) -> "Check":
        """断言 class 里**不含**某个类名。"""
        return self._assert("not_to_contain_class", expected, timeout=timeout)

    def to_have_css(self, name: str, value: str, *, timeout: Optional[float] = None) -> "Check":
        """断言计算样式。"""
        return self._assert("to_have_css", name, value, timeout=timeout)

    def not_to_have_css(self, name: str, value: str, *, timeout: Optional[float] = None) -> "Check":
        """断言计算样式**不等于**给定值。"""
        return self._assert("not_to_have_css", name, value, timeout=timeout)

    def to_have_id(self, expected: Any, *, timeout: Optional[float] = None) -> "Check":
        """断言 id。"""
        return self._assert("to_have_id", expected, timeout=timeout)

    def not_to_have_id(self, expected: Any, *, timeout: Optional[float] = None) -> "Check":
        """断言 id **不等于**给定值。"""
        return self._assert("not_to_have_id", expected, timeout=timeout)

    def to_have_role(self, expected: str, *, timeout: Optional[float] = None) -> "Check":
        """断言 ARIA 角色。"""
        return self._assert("to_have_role", expected, timeout=timeout)

    def not_to_have_role(self, expected: str, *, timeout: Optional[float] = None) -> "Check":
        """断言 ARIA 角色**不是**给定值。"""
        return self._assert("not_to_have_role", expected, timeout=timeout)

    def to_be_enabled(self, *, timeout: Optional[float] = None) -> "Check":
        """断言可用。"""
        return self._assert("to_be_enabled", timeout=timeout)

    def not_to_be_enabled(self, *, timeout: Optional[float] = None) -> "Check":
        """断言**不可用**。"""
        return self._assert("not_to_be_enabled", timeout=timeout)

    def to_be_disabled(self, *, timeout: Optional[float] = None) -> "Check":
        """断言禁用。"""
        return self._assert("to_be_disabled", timeout=timeout)

    def not_to_be_disabled(self, *, timeout: Optional[float] = None) -> "Check":
        """断言**未禁用**。"""
        return self._assert("not_to_be_disabled", timeout=timeout)

    def to_be_checked(self, *, timeout: Optional[float] = None) -> "Check":
        """断言已勾选。"""
        return self._assert("to_be_checked", timeout=timeout)

    def not_to_be_checked(self, *, timeout: Optional[float] = None) -> "Check":
        """断言**未勾选**。"""
        return self._assert("not_to_be_checked", timeout=timeout)

    def to_be_editable(self, *, timeout: Optional[float] = None) -> "Check":
        """断言可编辑。"""
        return self._assert("to_be_editable", timeout=timeout)

    def not_to_be_editable(self, *, timeout: Optional[float] = None) -> "Check":
        """断言**不可编辑**。"""
        return self._assert("not_to_be_editable", timeout=timeout)

    # ── 无障碍 ──────────────────────────────────────────────────────────────
    def to_have_accessible_name(self, expected: Any, *, timeout: Optional[float] = None) -> "Check":
        """断言无障碍名称（读屏软件念出来的名字）。"""
        return self._assert("to_have_accessible_name", expected, timeout=timeout)

    def not_to_have_accessible_name(self, expected: Any, *, timeout: Optional[float] = None) -> "Check":
        """断言无障碍名称**不匹配**。"""
        return self._assert("not_to_have_accessible_name", expected, timeout=timeout)

    def to_have_accessible_description(self, expected: Any, *, timeout: Optional[float] = None) -> "Check":
        """断言无障碍描述。"""
        return self._assert("to_have_accessible_description", expected, timeout=timeout)

    def not_to_have_accessible_description(self, expected: Any, *, timeout: Optional[float] = None) -> "Check":
        """断言无障碍描述**不匹配**。"""
        return self._assert("not_to_have_accessible_description", expected, timeout=timeout)

    def to_have_accessible_error_message(self, expected: Any, *, timeout: Optional[float] = None) -> "Check":
        """断言无障碍错误消息（表单校验提示的规范位置）。"""
        return self._assert("to_have_accessible_error_message", expected, timeout=timeout)

    def not_to_have_accessible_error_message(self, expected: Any, *, timeout: Optional[float] = None) -> "Check":
        """断言无障碍错误消息**不匹配**。"""
        return self._assert("not_to_have_accessible_error_message", expected, timeout=timeout)

    # ── 页面级 ──────────────────────────────────────────────────────────────
    def to_have_url(self, expected: Any, *, timeout: Optional[float] = None) -> "Check":
        """断言当前页 URL（目标必须是 ``scope.page`` 这类页面句柄）。"""
        return self._assert("to_have_url", expected, timeout=timeout)

    def to_have_title(self, expected: Any, *, timeout: Optional[float] = None) -> "Check":
        """断言当前页标题。"""
        return self._assert("to_have_title", expected, timeout=timeout)

    def not_to_have_url(self, expected: Any, *, timeout: Optional[float] = None) -> "Check":
        """断言当前页 URL **不**匹配。"""
        return self._assert("not_to_have_url", expected, timeout=timeout)

    def not_to_have_title(self, expected: Any, *, timeout: Optional[float] = None) -> "Check":
        """断言当前页标题**不**匹配。"""
        return self._assert("not_to_have_title", expected, timeout=timeout)

    # ── 轮询式断言 ──────────────────────────────────────────────────────────
    def eventually(
        self,
        predicate: Callable[[], Any],
        *,
        desc: Optional[str] = None,
        timeout: Optional[float] = None,
        interval: float = 0.25,
    ) -> "Check":
        """对最终一致的业务状态做轮询断言。

        与 ``scope.settle`` 的区别：``settle`` 只等，``eventually`` 失败时给出的是
        **断言失败**（带期望描述），因此适合写在用例里表达「最终应该是什么」。

        轮询本身走全包唯一的实现 :func:`ui_ops.polling.poll_until`（``settle`` 与
        ``eventually`` 不再各写一份循环）；**失败信息是丰富的**：
        报告轮询次数、最后一次看到的值、最后一次断言异常——「等不到」与「一直不是期望值」
        是完全不同的两件事，消息里必须能分清。

        **与 ``settle`` 一样自带泵**：每次求值前补一次真实引擎往返（Phase 4 对齐）。
        不对齐的代价很具体——同一个「只读本地缓存」的谓词在 ``settle`` 里能收敛、
        在 ``eventually`` 里永远看到旧值，而使用者根本分不出这两者的差别。

        **多个条件**：与 ``settle`` 用法一致，用 :class:`~ui_ops.polling.Predicate`
        组合（``desc`` 自动拼出来）；裸 lambda 仍然要求显式 ``desc``。
        """
        condition = _condition(predicate, desc, where="eventually")
        effective = self._timeout if timeout is None else timeout
        if effective is None:
            # 与 ``Scope.settle`` 同一条口径：没给超时就取作用域的 ``expectation``。
            #
            # **这里不能把 ``None`` 透传下去**（``_assert`` 可以，因为下游 ``ms(None)``
            # 的含义是「交给引擎默认」）：``poll_until`` 是 Python 侧的轮询循环，
            # 没有「引擎默认超时」可退。旧写法 ``float(None)`` 会直接抛
            # ``TypeError: float() argument must be ... not 'NoneType'``——
            # 即 ``check(el).eventually(...)`` 不显式给超时时必然崩，且当时无测试覆盖。
            scope = _scope_of(self._target)
            effective = (
                scope.timeouts.expectation
                if scope is not None
                else _DEFAULT_EXPECTATION_SECONDS
            )
        seen: dict[str, Any] = {"rounds": 0, "value": None, "error": None}

        def probe() -> Any:
            seen["rounds"] = int(seen["rounds"]) + 1
            try:
                value = condition()
            except AssertionError as err:  # 谓词自己断言失败 = 「条件不成立」，继续等
                seen["error"] = err
                seen["value"] = None
                raise
            seen["error"] = None
            seen["value"] = value
            return value

        def timeout_error(waited: float) -> ExpectationError:
            detail = (
                f"最后一次判定异常：{seen['error']}"
                if seen["error"] is not None
                else f"最后一次判定值：{seen['value']!r}"
            )
            return ExpectationError(
                f"轮询断言超时 {waited}s：{condition.desc}"
                f"（共判定 {seen['rounds']} 次；{detail}）",
                expectation="eventually",
                desc=condition.desc,
                rounds=seen["rounds"],
            )

        poll_until(
            probe,
            desc=condition.desc,
            timeout=float(effective),
            interval=interval,
            pump=_pump_of(self._target),
            swallow=(AssertionError,),
            raise_timeout=timeout_error,
        )
        return self

    # ── 内部 ────────────────────────────────────────────────────────────────
    def _assert(self, method: str, *args: Any, timeout: Optional[float] = None, **kwargs: Any) -> "Check":
        """执行一次断言：失败 → 取证 → （软断言记账 | 抛出）。"""
        kind, raw, meta = _target_of(self._target)
        if method in _PAGE_ONLY and kind != "page":
            raise ConfigError(f"{method} 需要页面目标（如 scope.page），收到 {kind}")
        if method not in _PAGE_ONLY and kind != "locator":
            raise ConfigError(f"{method} 需要元素目标（Element / ElementList），收到 {kind}")

        effective = self._timeout if timeout is None else timeout
        scope = _scope_of(self._target)
        reporter = _reporter_of(scope)
        ctx = OpContext(
            action=f"check.{method}",
            selector=str(meta.get("selector") or ""),
            url=str(meta.get("url") or ""),
            frame_chain=tuple(meta.get("frame_chain") or ()),
            timeout=effective,
        )

        with _step(reporter, self._desc, method):
            try:
                expectations.apply(
                    raw, method, *args, ctx=ctx, timeout=effective, desc=self._desc, **kwargs
                )
            except ExpectationError as err:
                if self._soft:
                    self._record_soft(err, scope, meta, reporter)
                else:
                    _raise_with_evidence(err, scope, meta, reporter, capture=self._capture)
        return self

    def _record_soft(self, err: ExpectationError, scope: Any, meta: dict, reporter: Reporter) -> None:
        """软断言路径：取证、记账，然后**继续**（不抛）。"""
        ledger = getattr(scope, "soft", None)
        if ledger is None:
            raise ConfigError(
                "check.soft 需要目标能反查到作用域（软断言账本挂在作用域上，"
                "没有作用域就无法在结束时汇总）；请改用普通 check()"
            )
        _attach_evidence(err, scope, meta, reporter, capture=self._capture)
        # 绑定**失败发生时**的页面：翻页之后这个信息再也取不回来，
        # 而它正是「这条失败属于哪一页」的唯一线索（见 SoftAssertions 的类文档）。
        ledger.add(err, url=str(meta.get("url") or ""), title=str(meta.get("title") or ""))

    def __repr__(self) -> str:  # noqa: D105 - 诊断用
        kind = "soft" if self._soft else "check"
        return f"<{kind} {self._desc or self._target!r}>"


def check(
    target: Any,
    *,
    desc: Optional[str] = None,
    timeout: Optional[float] = None,
    capture: bool = True,
) -> Check:
    """构造一个断言句柄；语义与 Playwright ``expect`` 一致。

    :param target: ``Element`` / ``ElementList`` / 页面句柄
    :param desc: 业务描述，失败时进报告（``check(el, desc="上传按钮可见")``）
    :param capture: 失败时是否采集证据包（默认是；``capture=False`` 用于「失败可预期、
        不需要截图」的高频探询场景）
    """
    return Check(target, desc=desc, timeout=timeout, capture=capture)


def soft_check(
    target: Any,
    *,
    desc: Optional[str] = None,
    timeout: Optional[float] = None,
    capture: bool = True,
) -> Check:
    """软断言入口：``check.soft(el, desc="...").to_be_visible()``。

    失败不中断用例，失败（连同证据）记进作用域的账本，在**作用域结束时统一汇总**
    （``Scope.__exit__`` → :meth:`SoftAssertions.raise_if_any`）。
    这与 Playwright 的 ``expect.soft`` 同一语义，也是「一次跑出全部失败而不是修一个跑一次」的手段。
    """
    return Check(target, desc=desc, timeout=timeout, capture=capture, soft=True)


#: 软断言入口（与 ``check`` 同一形状，因此迁移时只多写 ``.soft``）
check.soft = soft_check  # type: ignore[attr-defined]


def check_no_page_errors(
    target: Any,
    *,
    desc: Optional[str] = None,
    allow: "Sequence[str]" = (),
    capture: bool = True,
    soft: bool = False,
) -> None:
    """**页面级**断言：到此刻为止没有**未被捕获的 JS 异常**（``playwright >= 1.56``）。

    为什么它**不挂在 ``Check`` 上**：``Check`` 的 21 个方法全是**元素级**的
    （``to_be_visible`` …），而这是页面级信号 —— 硬塞进去会让
    ``check(el, ...).to_have_no_page_errors()`` 在语义上说不通
    （元素跟页面异常之间没有关系）。所以它是一个独立入口，但**共用同一套反查**，
    因此传元素也成立。

    :param target: 作用域，或任何能反查到作用域的对象（``Element`` / ``View`` / ``PageHandle``）
    :param desc: 业务描述（进报告与失败消息）
    :param allow: **容许的子串清单** —— 放过已知的第三方噪声。它必须写在**用例里**
        （而不是某个全局忽略表），因为「哪些报错可以不管」是个业务判断，
        写下来才有机会被 review；全局忽略表只会让缺口重新隐形
    :param capture: 失败时是否采集证据包
    :param soft: 走软断言账本（与 ``soft_check`` 同一语义，在作用域结束时汇总）

    ⚠️ **它读的是「到目前为止」**：JS 异常是**异步**到达的，所以先让页面收敛
    （``settle`` / 某个会等待的 ``check``）再断言。它的定位是
    「这个动作走完之后回顾一遍」，**不是**「盯着看直到出错」——
    后者需要一个超时窗口，而「在多长时间内没出错算通过」是个无法诚实回答的问题。
    """
    scope = _scope_of(target)
    if scope is None:
        raise ConfigError(
            "check_no_page_errors 需要能反查到作用域的目标（Scope / Element / View / PageHandle）；"
            "它要拿作用域的当前页，并且失败取证与软断言账本都挂在作用域上"
        )

    errors = tuple(scope.page_errors())
    if allow:
        errors = tuple(e for e in errors if not any(token in e.describe() for token in allow))
    if not errors:
        return

    reporter = _reporter_of(scope)
    page = getattr(scope, "page", None)
    listing = "\n".join(f"  - {item.describe()}" for item in errors)
    suffix = f"（已容许 {list(allow)}）" if allow else ""
    err = ExpectationError(
        f"{desc or '页面无 JS 异常'} 失败：出现 {len(errors)} 个未捕获的 JS 异常{suffix}\n{listing}"
    )
    meta = {
        "page": page,
        "target": None,
        "url": _safe_text(lambda: page.url()) if page is not None else "",
        "title": _safe_text(lambda: page.title()) if page is not None else "",
    }

    with _step(reporter, desc, "no_page_errors"):
        if not soft:
            _raise_with_evidence(err, scope, meta, reporter, capture=capture)
            return
        ledger = getattr(scope, "soft", None)
        if ledger is None:
            raise ConfigError(
                "check_no_page_errors(soft=True) 需要作用域上的软断言账本；"
                "没有账本就无法在结束时汇总，请改用 soft=False"
            )
        _attach_evidence(err, scope, meta, reporter, capture=capture)
        ledger.add(err, url=meta["url"], title=meta["title"])


def _safe_text(read: Callable[[], Any]) -> str:
    """读一个诊断字符串；取不到就空串（**失败取证不该因为读标题而变成另一个失败**）。"""
    try:
        return str(read())
    except Exception:  # noqa: BLE001 - 见函数文档
        return ""


# ── 内部工具 ────────────────────────────────────────────────────────────────
class _NullStep:
    """不使用报告后端时的空步骤。"""

    def __enter__(self) -> "_NullStep":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        return False


def _step(reporter: Reporter, desc: Optional[str], method: str) -> Any:
    """给「带业务描述」的断言开一个报告步骤。

    **只有给了 ``desc`` 才开步骤**：断言在报告里以步骤形式出现是有价值的，
    但把每一处断言都当一个步骤会让报告噪音过大——描述本身就是「这处断言在验证什么」，
    没有描述时报告里也说不清楚。
    """
    if not desc:
        return _NullStep()
    try:
        return reporter.step(f"断言：{desc}")
    except Exception as exc:  # noqa: BLE001 - 报告是附加价值，坏了不该打断断言
        logging.getLogger(_LOG).warning("开启断言步骤失败（已忽略）：%s", exc)
        return _NullStep()


def _raise_with_evidence(
    err: ExpectationError,
    scope: Any,
    meta: dict,
    reporter: Reporter,
    *,
    capture: bool,
) -> None:
    """硬断言路径：取证 → 挂到异常上 → 重新抛出（``raise ... from err`` 由调用方负责）。"""
    _attach_evidence(err, scope, meta, reporter, capture=capture)
    raise err


def _attach_evidence(
    err: ExpectationError,
    scope: Any,
    meta: dict,
    reporter: Reporter,
    *,
    capture: bool,
) -> None:
    """采集证据包并附加到异常与报告。

    **取证失败绝不允许掩盖断言失败**（任务 4.10 的硬要求）：这里对整条取证链做兜底，
    失败只记一条 warning，原始 ``ExpectationError`` 照常抛出。
    """
    bundle = None
    if capture and scope is not None:
        try:
            bundle = scope.capture(
                reason="check 失败",
                page=meta.get("page"),
                target=meta.get("target"),
                message=str(err),
            )
        except Exception as exc:  # noqa: BLE001 - 见函数文档
            logging.getLogger(_LOG).warning("断言失败后取证出错（已忽略，不影响断言结果）：%s", exc)
            bundle = None
    if bundle is not None:
        err.evidence = bundle
        try:
            reporter.fail(str(err), evidence=bundle)
        except Exception as exc:  # noqa: BLE001 - 见上
            logging.getLogger(_LOG).warning("把失败写进报告时出错（已忽略）：%s", exc)


def _scope_of(target: Any) -> Any:
    """从断言目标反查作用域（``Element`` 直接有 ``.scope``；页面句柄走 ``.context``）。"""
    scope = getattr(target, "scope", None)
    if scope is not None:
        return scope
    try:
        from ..scope.registry import to_scope  # 局部导入：避免 verify ↔ scope 的模块级耦合

        return to_scope(target)
    except Exception:  # noqa: BLE001 - 反查不到作用域不是错误（只是拿不到证据与账本）
        return None


def _reporter_of(scope: Any) -> Reporter:
    """取作用域的报告后端；没有作用域时用空实现（**报告永远不阻塞断言**）。"""
    reporter = getattr(scope, "reporter", None)
    return reporter if isinstance(reporter, Reporter) or reporter is not None else NullReporter()


def _pump_of(target: Any) -> Optional[Callable[[], Any]]:
    """取断言目标的「引擎往返」入口（有则用；没有就退化为纯轮询）。

    ``Scope.settle`` 每次求值前都会泵一次（Phase 3 决策 1：同步 API 只在引擎调用期间
    刷新世界）。``Check.eventually`` 是另一个轮询出口，**必须表现出同样的行为**——
    否则同一个「只读本地缓存」的谓词（``lambda: len(scope.alive_pages) == 2``）
    在 ``settle`` 里能收敛、在 ``eventually`` 里永远看不到新值，
    而使用者没有任何线索能看出两者的差别。

    只用公开 API：``Scope.context`` → ``Context.pump()``。
    """
    scope = _scope_of(target)
    pump = getattr(getattr(scope, "context", None), "pump", None)
    return pump if callable(pump) else None


def _target_of(target: Any) -> Tuple[str, Any, dict]:
    """读取目标的鸭式协议。"""
    provider = getattr(target, "_expect_target", None)
    if provider is None:
        raise ConfigError(
            f"check() 的目标必须是 Element / ElementList / 页面句柄，"
            f"收到 {type(target).__name__}（缺少 _expect_target 协议）"
        )
    kind, raw, meta = provider()
    if kind not in ("locator", "page"):
        raise ConfigError(f"未知的断言目标类型：{kind!r}")
    return kind, raw, dict(meta or {})
