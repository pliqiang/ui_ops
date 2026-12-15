"""引擎异常 → 框架异常，以及全包唯一的秒→毫秒换算点。

设计依据：``doc/architecture/04-engine-layer.md`` 决策 4 与决策 5。

三条硬规则：

1. :func:`ms` 是全包**唯一**的秒→毫秒换算点——Phase 2 起它的**实现**搬到了中立叶子
   :mod:`ui_ops.units`（engine 也需要它，而 engine 不允许依赖 adapter），
   本模块只是把它重新导出，保持 ``from ui_ops.adapter.translate import ms`` 这个
   Phase 1 的公共写法继续可用（两者是**同一个函数对象**，不是两份实现）；
2. 翻译一律由调用方写成 ``raise translate(err, ctx) from err``，
   **保留原始异常**与它的子类属性，绝不用 ``type(e)(msg)`` 重建——
   旧包 ``handle_element_error`` 的重建手法会丢掉 Playwright 异常的自有属性，
   导致原始诊断信息不可追溯；
3. **翻译的出口是可枚举的**：:data:`TRANSLATED` 列出了本模块会产出的全部框架异常类型，
   :data:`FRAMEWORK_ORIGIN` 列出了「由框架自身语义直接抛出、本模块原样透传」的类型。
   ``tests/test_adapter_primitives.py`` 用 :mod:`ui_ops.errors` 的 ``__all__`` 反查这两张表，
   保证 ``errors.py`` 里每新增一个异常类时，要么进翻译，要么显式归类——
   不允许出现「定义了但没人抛、也没人说明」的异常。

**关于「匹配到几个」**：翻译时用 :func:`count_matches` 现数一次（``Locator.count()`` 不走
严格模式，多匹配场景也能拿到准确数字），因此 ``TargetAmbiguous`` / ``TargetNotMatched``
一定带上 ``matches``——「匹配到 N 个」是排查定位器最有用的一条信息。

**关于「消息里必须有下一步」**（Phase 6 前的 P2 实测结论）：

一个失败消息如果只描述现象，使用者的下一步动作就是「重跑一遍并加日志」——
那等于框架把排查成本推回给了使用者。因此本模块的每条消息都要求带上
**可执行的下一步**，而不只是复述引擎的话（复述没有价值，原始消息里就有）。

两条具体做法：

1. **超时 ≠ 什么都没发生**。引擎在超时前反复重试过，失败原因就写在它的
   call log 里（``element is not visible`` / ``not enabled`` / ``not stable`` /
   ``intercepts pointer events``）。本模块把它捞出来
   （:func:`_actionability_hint` / :func:`_blocking_node`），
   因此「元素存在但点不动」不再退化成一句无信息量的「等待超时」。

   注意 ``PlaywrightTimeoutError`` 是 ``PlaywrightError`` 的**子类**，
   所以超时分支必须**先**判它，并且要在这一个分支里把遮挡也识别出来——
   否则遮挡永远走不到下面那个 ``_INTERCEPT_MARKERS`` 分支（实测踩过）。

2. **认不出原因时不编造**（:func:`_actionability_hint` 返回 ``None``）。
   给一个错误的原因比不给原因更糟：使用者会照着它去查一个不存在的问题。
   同理，实测确认「自身 ``pointer-events:none``」与「被别的节点盖住」在引擎消息里
   **措辞完全相同**，因此这里刻意不做这个区分。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from ..errors import (
    ActionError,
    ConfigError,
    EngineError,
    ExpectationError,
    FrameworkError,
    RetryExhausted,
    ScopeError,
    TargetAmbiguous,
    TargetDetached,
    TargetError,
    TargetNotActionable,
    TargetNotMatched,
    TimeoutExceeded,
)
from ..units import ms

#: 严格的默认模式检查失败时 Playwright 给出的标志串
_STRICT_MARKERS = ("strict mode violation", "resolved to")
#: 元素与 DOM 脱钩（被前端重渲染替换）
_DETACHED_MARKERS = ("not attached to the DOM", "Element is not attached", "element is not attached")
#: 元素被其他节点遮挡
_INTERCEPT_MARKERS = ("intercepts pointer events", "subtree intercepts pointer events")
#: 生命周期失败（页面 / context / 浏览器在做动作的过程中被关掉）
_CLOSED_MARKERS = ("has been closed", "Target closed", "Target page, context or browser")

#: **可交互性失败的具体原因** —— 引擎在超时消息的 call log 里逐条给出，
#: 而框架此前把这些统统压成一句「等待超时」，等于把最有用的信息丢了。
#:
#: 措辞取自 Playwright 的 call log（实测采集，见下方每条注释里的原始英文）。
#: 顺序有意义：先匹配到的先报（``intercepts`` 已在上面单独处理，不在此表）。
#:
#: 每条映射到「**使用者下一步该做什么**」，而不只是复述引擎的话——
#: 复述没有价值（原始消息里就有），可执行的下一步才是框架该补的东西。
_ACTIONABILITY_REASONS: tuple[tuple[str, str], ...] = (
    (
        # - element is not visible
        "element is not visible",
        "元素不可见（display:none / visibility:hidden / 零尺寸）——"
        "先确认它是否真的该显示（可能需要先展开菜单或切换到对应标签页）",
    ),
    (
        # - element is not enabled
        "element is not enabled",
        "元素被禁用（disabled）——通常要先满足前置条件（例如先勾选、先选择上级项），"
        "或用 wait_until_enabled 等它变为可用",
    ),
    (
        # - element is not stable
        "element is not stable",
        "元素持续移动（动画/过渡未结束）——先 settle 等动画停止，"
        "或确认页面是否卡在渲染循环里",
    ),
    (
        # - element is outside of the viewport
        "outside of the viewport",
        "元素在可视区域之外——先 scroll_into_view，或确认所在容器可以滚动",
    ),
)


def _actionability_hint(message: str) -> Optional[str]:
    """从引擎超时消息里提取**可交互性失败的具体原因**，返回可执行的下一步。

    为什么需要它：引擎把原因写在 call log 的**后续行**里
    （第一行只有 ``Timeout 30000ms exceeded``），而框架此前只取第一行，
    于是「不可见」「被禁用」「不稳定」全都退化成同一句「等待超时」——
    使用者拿到消息后仍然不知道下一步做什么，只能重新跑一遍加日志。

    :returns: 命中的提示文本；无从判断时返回 ``None``（**不编造原因**）
    """
    for marker, hint in _ACTIONABILITY_REASONS:
        if marker in message:
            return hint
    return None


def _blocking_node(message: str) -> Optional[str]:
    """从引擎消息里取出**遮挡者**的标签文本（例如 ``<div id="mask"></div>``）。

    引擎原话形如 ``<div id="mask"></div> intercepts pointer events``，
    但整行带着 call log 的缩进前缀（``  -   ``），因此要先剥掉前缀再判断。
    把这一段单独摘出来，使用者就不必自己去翻 call log 找是哪个节点挡住的。

    :returns: 遮挡者标签；解析不出来时返回 ``None``
    """
    marker = "intercepts pointer events"
    index = message.find(marker)
    if index <= 0:
        return None
    # 遮挡者标签紧挨在 marker 之前，取同一行 marker 左侧的内容
    line_start = message.rfind("\n", 0, index) + 1
    candidate = message[line_start:index].strip()
    # 剥掉 call log 的条目前缀（形如 ``-   ``）；剥不掉就不猜
    if candidate.startswith("-"):
        candidate = candidate[1:].strip()
    # 必须长得像个标签才认（引擎也可能给出别的描述文本，那种就不猜）
    if candidate.startswith("<") and candidate.endswith(">"):
        return candidate[:120]
    return None

#: :func:`translate` 能产出的框架异常（翻译的全部出口）
TRANSLATED: tuple[type, ...] = (
    TargetNotMatched,
    TargetAmbiguous,
    TargetNotActionable,
    TargetDetached,
    TimeoutExceeded,
    ActionError,
    EngineError,
)

#: 由框架自身语义直接抛出、**不经过翻译**的异常（本模块原样透传，不做包装）
FRAMEWORK_ORIGIN: tuple[type, ...] = (
    TargetError,
    ConfigError,
    ScopeError,
    ExpectationError,
    RetryExhausted,
    FrameworkError,
)

__all__ = ["MatchInfo", "OpContext", "TRANSLATED", "FRAMEWORK_ORIGIN", "count_matches", "ms", "translate"]


@dataclass(frozen=True)
class OpContext:
    """一次引擎操作的自述：干什么、在哪个定位器上、匹配到几个、URL 是什么。

    ``locator`` 只在本包内流转（引擎原生 Locator），不上浮到上层。
    """

    action: str = ""
    selector: str = ""
    url: str = ""
    frame_chain: tuple[str, ...] = ()
    matches: Optional[int] = None
    timeout: Optional[float] = None
    locator: Any = field(default=None, repr=False)

    def as_dict(self) -> dict[str, Any]:
        """定位上下文四件套，供 ``TargetError(**ctx.as_dict())`` 使用。"""
        return {
            "selector": self.selector,
            "matches": self.matches,
            "url": self.url,
            "frame_chain": self.frame_chain,
        }

    def with_matches(self, matches: Optional[int]) -> "OpContext":
        """补齐（或覆盖）匹配数。"""
        return OpContext(
            action=self.action,
            selector=self.selector,
            url=self.url,
            frame_chain=self.frame_chain,
            matches=matches,
            timeout=self.timeout,
            locator=self.locator,
        )


def count_matches(ctx: OpContext) -> Optional[int]:
    """尽最大努力数出当前匹配数；数不出来返回 ``None``（不抛异常）。

    ``Locator.count()`` 本身不走严格模式，因此在多匹配场景下也能拿到准确数字。
    """
    if ctx.matches is not None:
        return ctx.matches
    if ctx.locator is None:
        return None
    try:
        return int(ctx.locator.count())
    except Exception:  # noqa: BLE001 - 计数是诊断增强，失败不影响主流程
        return None


@dataclass(frozen=True)
class MatchInfo:
    """一次操作原语的匹配信息（:mod:`ui_ops.adapter.actions` 的返回值）。

    为什么需要它：旧包的 ``do_xxx`` 什么都不返回，于是「这次动作作用在哪个元素上、
    匹配到几个」只能靠日志猜。有了这份信息，``Element``、证据层与将来的报告不必再解析日志。

    ``matches`` 是**惰性**的：访问时才去问引擎（``count()``）。这是刻意的——
    热路径（``el.click()`` 只是要链式继续）**不会**为了这份信息多付一次往返；
    动作本身的耗时由 ``elapsed`` 如实记录。
    """

    action: str
    selector: str
    url: str = ""
    frame_chain: tuple[str, ...] = ()
    #: 动作本身的耗时（秒），不含等待超时
    elapsed: float = 0.0
    #: 原生 Locator（只在适配层内部流转，不进日志与报告）
    locator: Any = field(default=None, repr=False, compare=False)

    @property
    def matches(self) -> Optional[int]:
        """本次动作作用于几个元素（惰性求值：访问时才问引擎）。"""
        return count_matches(
            OpContext(
                action=self.action,
                selector=self.selector,
                url=self.url,
                frame_chain=self.frame_chain,
                locator=self.locator,
            )
        )

    def describe(self) -> str:
        """一行可读描述（进日志与证据）。"""
        return f"{self.action} {self.selector}（{self.elapsed * 1000:.0f}ms）"


def _not_actionable(ctx: "OpContext", text: str) -> TargetNotActionable:
    """构造「元素被遮挡」异常（超时分支与非超时分支共用同一份措辞）。

    只说「被遮挡」不够：使用者下一步要做什么取决于**谁**挡住的。
    引擎的消息里会指出遮挡者的标签（``<div id="mask"></div> intercepts ...``），
    把它捞出来贴到消息里，使用者就能直接去查那个节点。

    **刻意不区分「自身 pointer-events:none」与「被别的节点盖住」**：
    实测两种情况下引擎给出的都是 ``<X></X> intercepts pointer events``，
    措辞完全一样（连遮挡者标签都相同），没有可靠依据可以分辨。
    猜一个区分出来只会让人按错误的方向排查。
    """
    blocker = _blocking_node(text)
    detail = f"，遮挡者：{blocker}" if blocker else ""
    return TargetNotActionable(
        f"元素被遮挡，无法交互：{ctx.selector}{detail}；"
        f"先关掉遮挡物（弹窗/浮层/遮罩），或用 settle 等它消失后再操作",
        **ctx.with_matches(count_matches(ctx)).as_dict(),
    )


def translate(err: BaseException, ctx: OpContext) -> BaseException:
    """把引擎异常翻译成框架异常（返回异常对象，由调用方 ``raise ... from err``）。

    出口见 :data:`TRANSLATED`：超时（0 匹配 → ``TargetNotMatched``，否则 ``TimeoutExceeded``）、
    严格模式（``TargetAmbiguous``）、遮挡（``TargetNotActionable``）、脱钩（``TargetDetached``）、
    生命周期（页面/context 已被关闭 → ``EngineError``）、其余 → ``ActionError``。
    已经是框架异常的一律原样返回（绝不二次包装）。
    """
    if isinstance(err, PlaywrightTimeoutError):
        text = str(err)
        matches = count_matches(ctx)
        if matches == 0:
            return TargetNotMatched(
                f"未匹配到元素：{ctx.selector}",
                **ctx.with_matches(0).as_dict(),
            )
        # ★ 超时**不等于**「什么都没发生」：引擎在超时前反复重试过，
        # 而它失败的原因就写在 call log 里。因此这里要**先分辨原因**，再决定异常类型——
        # 遮挡（``intercepts pointer events``）是 `TargetNotActionable`，
        # 其余（不可见/禁用/不稳定）仍是超时，但消息里要带上具体原因与下一步。
        if any(marker in text for marker in _INTERCEPT_MARKERS):
            return _not_actionable(ctx, text)
        # 元素**确实在**（matches > 0）却仍然超时：一定是「可交互性」没过。
        hint = _actionability_hint(text)
        detail = f"（{hint}）" if hint else ""
        return TimeoutExceeded(
            f"等待超时 {ctx.timeout}s：{ctx.action or '操作'} 作用于 {ctx.selector}；"
            f"元素存在但未能完成操作{detail}",
            **ctx.with_matches(matches).as_dict(),
        )

    if isinstance(err, PlaywrightError):
        text = str(err)
        if any(marker in text for marker in _STRICT_MARKERS):
            matches = count_matches(ctx)
            counted = f"{matches} 个" if matches is not None else "多个"
            return TargetAmbiguous(
                f"定位表达式匹配到{counted}元素，而单元素视图要求唯一（默认严格模式）；"
                f"要第一个请显式写 .first",
                **ctx.with_matches(matches).as_dict(),
            )
        if any(marker in text for marker in _INTERCEPT_MARKERS):
            return _not_actionable(ctx, text)
        if any(marker in text for marker in _DETACHED_MARKERS):
            return TargetDetached(
                f"元素已与 DOM 脱钩（可能被前端重渲染替换）：{ctx.selector}；"
                f"重新取一次元素即可（本框架每次动作都重新解析，因此这正是 retry 的正当用法）——"
                f"若反复脱钩，说明前端在持续重渲染，应当先 settle 等它稳定",
                **ctx.with_matches(count_matches(ctx)).as_dict(),
            )
        if any(marker in text for marker in _CLOSED_MARKERS):
            return EngineError(
                f"{ctx.action or '操作'} 失败：页面（或 context / 浏览器）已被关闭；"
                f"这属于生命周期问题，请先确认是谁把它提前关掉了",
                **ctx.as_dict(),
            )
        return ActionError(
            f"{ctx.action or '操作'} 失败：{text.splitlines()[0] if text else err!r}",
            **ctx.with_matches(count_matches(ctx)).as_dict(),
        )

    if isinstance(err, FrameworkError):
        return err

    return ActionError(f"{ctx.action or '操作'} 失败：{err}", **ctx.with_matches(count_matches(ctx)).as_dict())
