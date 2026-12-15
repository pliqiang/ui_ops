"""定位表达式 → 引擎 Locator：解析链组合、frame 链解析、元数据。

设计依据：``doc/architecture/04-engine-layer.md`` 决策 7（frame 是作用域链的一段）。

本模块只处理**纯数据 + 机械解析**：

* :class:`SelectorSpec` —— 定位表达式本身（css / xpath / text / role / placeholder / label / test_id / alt_text / title / or）
* 步骤（:class:`FindStep` / :class:`FilterStep` / :class:`IndexStep` / :class:`FrameStep`）—— resolver 的复合，
  对应 ``el.find()`` / ``el.where()`` / ``el.nth()`` / ``el.frame()``；
* :class:`TargetSpec` —— 完整解析方案（表达式 + frame 链 + 步骤 + 元数据）；
* :func:`resolve` —— 把方案落到某一个页面上，**每次调用都重新构造原生 Locator**。

关于严格模式：Playwright Python 的 ``locator()`` 没有 ``strict`` 参数，
但 Locator 的动作/读取方法**默认就是严格的**（多匹配抛 "strict mode violation"）。
因此本模块不需要额外实现严格模式，只需在 :mod:`ui_ops.adapter.translate` 里把该错误
翻译成 :class:`~ui_ops.errors.TargetAmbiguous`。「集合」语义（``.many()``）则通过
``nth`` / ``all`` 这些非严格入口取得。
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Optional, Union

from ..errors import ConfigError, TargetAmbiguous, TargetNotMatched

if TYPE_CHECKING:  # 仅供静态分析（IDE 跳转）：运行时不需要，避免在 adapter 里硬依赖引擎类型
    from playwright.sync_api import Locator as RawLocator


@dataclass(frozen=True)
class SelectorSpec:
    """一条定位表达式（纯数据，不含任何引擎对象）。"""

    kind: str
    value: str = ""
    #: ``role`` 的可访问名
    name: Optional[str] = None
    #: ``or`` 的备选表达式
    alternatives: tuple["SelectorSpec", ...] = ()

    def describe(self) -> str:
        """人类可读的表达式描述（进日志、异常与证据）。"""
        if self.kind == "or":
            return " 或 ".join(item.describe() for item in self.alternatives)
        if self.kind == "role":
            return f"role={self.value}[name={self.name!r}]" if self.name else f"role={self.value}"
        if self.kind in ("css", "xpath"):
            return f"{self.kind}={self.value}"
        return f"{self.kind}={self.value!r}"


@dataclass(frozen=True)
class FindStep:
    """下钻一步：在当前元素内部继续定位（``el.find(sel)``）。"""

    selector: SelectorSpec


@dataclass(frozen=True)
class FilterStep:
    """收窄一步：按文本或「包含某子元素」过滤（``el.where(...)``）。"""

    has_text: Optional[str] = None
    has_not_text: Optional[str] = None
    has: Optional["TargetSpec"] = None


@dataclass(frozen=True)
class IndexStep:
    """索引一步：取第 i 个（``.first`` / ``.last`` / ``.nth(i)``）。"""

    index: int


@dataclass(frozen=True)
class FrameStep:
    """下钻一层 iframe（``el.frame(sel)``）。"""

    selector: str


Step = Union[FindStep, FilterStep, IndexStep, FrameStep]


@dataclass(frozen=True)
class FrameSpec:
    """**一层 iframe 的选择依据**（纯数据）。

    为什么需要它（而不是继续用 ``tuple[str, ...]``）：旧包 ``page_iframe.py`` 的三个方法
    恰好对应三种真实需求，而字符串表达不了后两种：

    * ``get_iframe(sel)`` → ``selector``；
    * ``get_iframe_by_contain_url(url)`` → ``src_contains``（**按 URL 找 iframe**）；
    * ``get_largest_frame()`` → 靠**面积**猜（而 iframe 可能没有宽高），这里改由 ``has``
      按「里面有没有目标元素」判定——那个依据在有/无宽高的 iframe 上都成立。

    **嵌套**用 :attr:`parent` 表达（``ibm.frame("#editorFrame")``），而不是在 ``Frame`` 上
    堆参数：一层 iframe 一个对象，链式阅读时就是页面的实际层级。

    全部字段可选，但**至少要给一个**选择依据——否则这一层无法定位，
    属于「说不出选哪个」的配置错误，构造期直接拒绝（不留给运行时静默取第一个）。
    """

    #: CSS / 选择器（最常用：``Frame("#IBM-iframe")``）
    selector: Optional[str] = None
    #: iframe 的 ``src`` 是否包含该片段（对应旧包 ``get_iframe_by_contain_url``）
    src_contains: Optional[str] = None
    #: iframe 的 ``title`` 是否包含该片段
    title_contains: Optional[str] = None
    #: iframe 的 ``name`` 属性（精确匹配）
    name: Optional[str] = None
    #: 「这个 iframe 内部必须能找到某元素」（``Frame("iframe").filter(has=...)``）。
    #: 无宽高的 iframe 也能用这个判定——这正是它取代「按面积取最大」的理由。
    has: Optional["TargetSpec"] = None
    #: 父区域（嵌套 iframe；``None`` 表示从页面根开始）
    parent: Optional["FrameSpec"] = None

    def __post_init__(self) -> None:
        """至少给一个选择依据，否则这一层无从定位。"""
        if not any((self.selector, self.src_contains, self.title_contains, self.name, self.has)):
            raise ConfigError(
                "Frame 至少需要一个选择依据（selector / src_contains / title_contains / name / has）；"
                "给不出依据就无法定位这一层 iframe"
            )

    def describe(self) -> str:
        """人类可读的一层描述（进异常、证据与 ``frame_chain``）。

        ``frame_chain`` 的类型保持 ``tuple[str, ...]`` 不变——**证据层不需要认识 FrameSpec**，
        它只消费这份文本。因此帧链的表示方式变化不会传染到 ``errors`` / ``evidence``。

        ``has`` 与其余依据**一起**呈现（不互相覆盖）：``#container has(css=#inner)``。
        只写 ``has(...)`` 会让读者以为这一层没有选择器依据；
        只写选择器又会丢掉「按内容挑」这个关键事实——两者都是排查时要用到的信息。
        """
        parts = []
        if self.selector:
            parts.append(self.selector)
        if self.src_contains:
            parts.append(f"src~{self.src_contains}")
        if self.title_contains:
            parts.append(f"title~{self.title_contains}")
        if self.name:
            parts.append(f"name={self.name}")
        if self.has is not None:
            parts.append(f"has({self.has.describe()})")
        return " ".join(parts) or "<空 frame>"

    def chain(self) -> tuple["FrameSpec", ...]:
        """从**最外层到最内层**展开本层及其全部祖先。

        嵌套用 ``parent`` 表示（内层指向外层），而帧链必须按「从页面根算起」的顺序解析，
        因此这里做一次反转。放在 ``FrameSpec`` 上而不是解析函数里：
        「怎么展开」是这个值对象自己的知识。
        """
        items: list[FrameSpec] = []
        node: Optional[FrameSpec] = self
        while node is not None:
            items.append(node)
            node = node.parent
        items.reverse()
        return tuple(items)


#: 帧链的一层：``FrameSpec``（新写法）或 ``str``（等价于 ``FrameSpec(selector=...)``）。
#:
#: **保留 ``str`` 是为了向后兼容**：``Locator.frame("#x")`` 的既有调用点与既有测试
#: 继续可用，且不为老写法记 warning——那是噪音，不是帮忙。解析时统一走 :func:`frame_spec_of`。
FrameLike = Union[FrameSpec, str]


def frame_spec_of(item: FrameLike) -> FrameSpec:
    """把帧链元素规范化成 :class:`FrameSpec`（``str`` 视为 ``selector``）。"""
    if isinstance(item, FrameSpec):
        return item
    if isinstance(item, str):
        return FrameSpec(selector=item)
    raise ConfigError(
        f"frame 链的元素必须是 FrameSpec 或字符串选择器，收到 {type(item).__name__}"
    )


def flatten_frames(frames: "tuple[FrameLike, ...]") -> tuple[FrameSpec, ...]:
    """把声明期的帧链展开成**从页面根算起**的逐层列表（含嵌套展开）。

    ``Locator`` 每次 ``.frame(...)`` 都会往 ``frames`` 追加一项，而每一项自己还可能有
    ``parent``（``Frame`` 区域带来的嵌套）。两者叠加后必须能还原成一条线性的层级链，
    否则 ``node.frame_locator(...)`` 的循环就落不到正确的层上。
    """
    result: list[FrameSpec] = []
    for item in frames:
        result.extend(frame_spec_of(item).chain())
    return tuple(result)


@dataclass(frozen=True)
class TargetSpec:
    """一个目标的完整解析方案。

    :param selector: 基定位表达式
    :param frames: 从页面根算起的 iframe 链。元素是 :class:`FrameSpec`（新写法）
        或 ``str``（等价于 ``FrameSpec(selector=...)``，向后兼容）。
        每一层自己还可能有 ``parent``（区域嵌套），由 :func:`flatten_frames` 展开。
    :param steps: 基定位器之后的步骤链（下钻 / 收窄 / 索引 / iframe）
    :param many: 是否声明为集合（``.many()``）
    :param desc: 人类可读描述
    :param source: 溯源信息（例如定位器由谁在什么时间确认）
    :param attr: 在 View 上声明的属性名，用于推导描述

    **为什么是 frozen（不可变）**：它描述「要找什么」，是一个**值**——两处代码拿到
    内容相同的 ``TargetSpec``，行为必须完全一致，不存在「改了一半」的中间态。
    而且 :class:`~ui_ops.ui.locator.Locator` 是**类属性**，同一份 spec 被所有实例
    与所有用例共享；可变会让「某处派生一次」污染到类上，即模块级可变全局那类问题
    换了个作用域。

    本包所有描述性数据都是 frozen，它只是其中之一：``SelectorSpec`` / ``FrameSpec`` /
    四个步骤类型 / ``Timeouts`` / ``EngineOptions`` / ``ContextOptions`` / 事件类型。
    它的字段也本来就没有「半个更新」的语义——``steps`` 与 ``frames`` 都是 ``tuple``。
    """

    selector: SelectorSpec
    frames: tuple[FrameLike, ...] = ()
    steps: tuple[Step, ...] = ()
    many: bool = False
    desc: Optional[str] = None
    source: Optional[str] = None
    attr: Optional[str] = None

    def with_(self, **overrides: Any) -> "TargetSpec":
        """派生一份改动过的解析方案——**全包唯一的派生出口**。

        **为什么不原地改**：``frozen=True`` 之下原地改本就不可用
        （``spec.desc = x`` 抛 ``FrozenInstanceError``）；更根本的是
        :class:`~ui_ops.ui.locator.Locator` 是类属性，同一份 spec 被所有实例与
        所有用例共享，原地改会让派生污染到类上。七个修饰器
        （``desc`` / ``source`` / ``many`` / ``nth`` / ``first`` / ``last`` /
        ``frame``）与 ``Frame._inside`` 全都走这里，所以改它等于改整套 DSL 的语义。

        **为什么是独立方法，而不是让调用方直接用** :func:`dataclasses.replace`：
        与 ``ms()``（唯一秒→毫秒换算点）、``poll_until``（唯一轮询实现）同一套做法——
        把这件事收在一个名字下，将来要加校验或规范化只有一处可加。

        **为什么是** ``**overrides`` **而不是显式参数**：``None`` 是合法值
        （例如「清掉描述」），所以 ``def with_(self, *, desc=None, ...)`` 区分不了
        「没传」与「传了 ``None``」，要区分就得给 7 个字段各配一个哨兵。交给
        :func:`dataclasses.replace` 天然正确，且**未知字段会抛** ``TypeError``
        （多余的键被透传给 ``__init__``），不会静默忽略。
        """
        return replace(self, **overrides)

    def without_trailing_index(self) -> "TargetSpec":
        """派生一份「去掉末尾索引步骤」的方案。

        两处用到它，语义一致：``Element.all``（``el.first.all`` 不该只得到一个元素）与
        证据采集（``view.rows.first`` 的**基集合**有几个候选，才是排查定位器写松了没有的关键）。
        """
        steps = list(self.steps)
        if steps and isinstance(steps[-1], IndexStep):
            steps.pop()
        return self.with_(steps=tuple(steps))

    def frame_chain_text(self) -> tuple[str, ...]:
        """帧链的**文本形式**（从页面根算起），供 ``frame_chain`` 上下文使用。

        这是「帧链表示方式变化不外溢」的落点：``FrameSpec`` 是 adapter 的内部词汇，
        而 ``errors`` / ``evidence`` 只认 ``tuple[str, ...]``。在**一个地方**做这次翻译，
        那些层就一行都不用改（含既有的 ``test_skeleton`` / ``test_adapter_primitives`` 断言）。
        """
        return tuple(layer.describe() for layer in flatten_frames(self.frames))

    def selector_text(self) -> str:
        """整条链的可读文本，用于异常与证据（例如 ``css=#dialog``）。"""
        parts = [self.selector.describe()]
        for step in self.steps:
            if isinstance(step, FindStep):
                parts.append(step.selector.describe())
            elif isinstance(step, FilterStep):
                bits = []
                if step.has_text is not None:
                    bits.append(f"text={step.has_text!r}")
                if step.has_not_text is not None:
                    bits.append(f"not_text={step.has_not_text!r}")
                if step.has is not None:
                    bits.append(f"has={step.has.describe()}")
                parts.append("where(" + ", ".join(bits) + ")")
            elif isinstance(step, IndexStep):
                parts.append(f"nth({step.index})")
            elif isinstance(step, FrameStep):
                parts.append(f"frame({step.selector})")
        return " >> ".join(parts)

    def describe(self) -> str:
        """给「人」看的名字：优先显式描述，其次属性名，最后退回选择器文本。"""
        if self.desc:
            return self.desc
        if self.attr:
            return self.attr
        return self.selector_text()


def resolve(root: Any, spec: TargetSpec) -> "RawLocator":
    """把解析方案落到 ``root``（原生 Page 或 Frame）上，返回**原生 Locator**。

    ``root`` 是引擎对象，只在 adapter 内部流转；每次调用都重新构造 Locator，
    因此「切页 / 换 frame 之后自动生效」是天然成立的。
    """
    node: Any = root
    for layer in flatten_frames(spec.frames):
        node = _enter_frame(node, layer, root)
    locator = build(node, spec.selector)
    for step in spec.steps:
        locator = apply_step(locator, step, root)
    return locator


# ── 「当时匹配到几个」：给证据层用的纯数据原语 ──────────────────────────────
# 这两个函数与 ``ui`` 层的 ``ElementList.count`` / ``texts`` 做的是同一件事，
# 但**只返回纯数据**，不需要构造 ``ui`` 对象。存在的理由是**边界**而不是功能：
# 证据层为了记一条排查信息而去认识 ``ui`` 层，会让「证据层只认纯数据」失效
# （``PHASE4_FINDINGS.md`` §三 第 4 条）；而且证据层按纪律不许碰原生对象，
# 所以**拆封 ``page.raw`` 这件事由本层做**——调用方交框架类型进来即可。
#
# **它们确实会发起引擎往返**（各一次），这一点无法消除——要回答「匹配到几个」
# 就必须问引擎。证据层把调用包在自己的 ``_safe`` 里，那是**采集策略**
# （采集失败不许掩盖原始断言）；本层照旧只管发起，不吞异常。


def match_count(page: Any, spec: TargetSpec) -> int:
    """``spec`` 在 ``page`` 上当前匹配到几个元素（**一次引擎往返**）。

    :param page: :class:`~ui_ops.engine.page.PageHandle`（框架类型）。
        原生对象由**本层**拆封（``page.raw``）——上层不必、也不该自己去碰毛细管。
    """
    return int(resolve(page.raw, spec).count())


def match_texts(page: Any, spec: TargetSpec) -> tuple[str, ...]:
    """``spec`` 在 ``page`` 上当前匹配到的元素文本（**一次引擎往返**）。

    返回**全部**匹配项的文本；「取前几条、每条截多长」是证据层的呈现策略，
    不在这里做。
    """
    return tuple(str(item) for item in resolve(page.raw, spec).all_inner_texts())


def _enter_frame(node: Any, layer: FrameSpec, root: Any) -> Any:
    """进入一层 iframe，返回该层的 ``FrameLocator``（或 ``Frame``）。

    两种进入方式：

    * :attr:`FrameSpec.has` —— **按内容挑**（枚举候选 + 逐个检查内容）；
    * 其余字段 —— 合并成一条 **CSS 选择器**交给引擎，一次往返。

    ``_selector_text`` 把 ``src_contains`` / ``title_contains`` / ``name`` 翻译成
    属性包含选择器（这一步**不**自己遍历：引擎的选择器求值一次往返就完成，
    且与 Playwright 的等待语义天然一致）。
    """
    if layer.has is not None:
        return _enter_frame_by_content(node, layer, root)
    return node.frame_locator(_selector_text(layer))


def _selector_text(layer: FrameSpec) -> str:
    """把一层 frame 的声明翻译成 CSS 选择器（不含 ``has``，那条路单独走）。

    属性包含用 ``*=`（与 ``business/`` 里手写的 ``iframe[src*='file_release']`` 一致）——
    这就是把那段手写 CSS 收进声明式 API 的落点。
    """
    bits: list[str] = []
    if layer.selector:
        bits.append(layer.selector)
    if layer.src_contains:
        bits.append(f'[src*="{layer.src_contains}"]')
    if layer.title_contains:
        bits.append(f'[title*="{layer.title_contains}"]')
    if layer.name:
        bits.append(f'[name="{layer.name}"]')
    if not bits:
        raise ConfigError("这一层 Frame 没有可用的选择依据")
    return "".join(bits) if bits[0].startswith(("iframe", "#", ".", "[")) else " ".join(bits)


def _enter_frame_by_content(node: Any, layer: FrameSpec, root: Any) -> Any:
    """按「**内部有没有目标元素**」挑 iframe（``Frame.filter(has=...)``）。

    **为什么不能用 ``:has()``**（实测结论，``PHASE6`` 前的探针验证）：

    ``:has()`` 只在**同一个文档内**匹配子元素，而 iframe 的内容是**独立文档**——
    ``page.locator("iframe:has(#content_marker)").count()`` 返回 **0**，
    即使那个 iframe 里确实有 ``#content_marker``。
    同理 ``frame_locator("iframe:has(...)")`` 直接报「failed to find frame」。

    因此可行的路径是：**枚举候选 frame → 逐个检查内容 → 取命中者**。
    枚举用 :attr:`page.frames`（引擎侧的 frame 树，一次往返拿到全部），
    检查内容对每个候选各一次往返。这是唯一会产生额外往返的进入方式，
    也正是它只在显式写 ``filter(has=...)`` 时才启用的原因。

    **候选顺序**：``page.frames`` 是深度优先的稳定顺序（主 frame 在前）。
    取**第一个命中者**，但命中多个时**不静默取第一个**——那种情况下选择依据本身
    就是模糊的，应当让使用者把条件写清楚（与严格模式的
    :class:`~ui_ops.errors.TargetAmbiguous` 同一纪律）。

    **异常的归类（运行时 ≠ 结构错误）**：

    * **运行时未命中 / 多命中**是「当时页面的事实」，不是「声明写错了」——
      因此分别抛 :class:`~ui_ops.errors.TargetNotMatched` 与
      :class:`~ui_ops.errors.TargetAmbiguous`，不再伪装成 :class:`~ui_ops.errors.ConfigError`。
      ConfigError 只留给**结构错误**（``has`` 带步骤链 / 自带 frame 链 / 非 CSS），
      那才是「怎么重跑都不会对」的问题；
    * 这两类 Target 异常**刻意不进** :meth:`~ui_ops.scope.waits.WaitsMixin.retry` 的
      瞬时白名单（白名单只有 ``TargetDetached`` / ``TargetNotActionable``）：
      ``filter(has=...)`` 的判定是「按当前帧树求值」，重跑它是**廉价的重新求值**，
      调用方在 ``settle``（等页面收敛）之后重新定位即可——「无脑再试 N 次」
      只会把确定性失败放大成 N 倍耗时，这与「0 匹配是明确失败，不是超时」的
      既有纪律一致。

    **「未命中」最常见的原因是 iframe 还没加载完成**（``page.frames`` 是当时的快照），
    异常消息因此显式指向 ``settle`` 后重试，而不是让人先去怀疑声明写错了。
    """
    validate_has_target(layer.has, where="filter(has=...)")
    assert layer.has is not None  # validate 已保证
    target = layer.has.selector.value

    # 从**当前节点所在页面**取 frame 树：node 可能是 FrameLocator，此时以 root 为起点。
    base_frame = _base_frame(node, root)
    candidates = list(base_frame.frames)

    matched = []
    for frame in candidates:
        if frame is base_frame:
            continue
        try:
            if frame.locator(target).count() > 0:
                matched.append(frame)
        except Exception:  # noqa: BLE001 - 单个候选不可访问（跨域）不该中断整体选择
            continue

    if not matched:
        raise TargetNotMatched(
            f"没有 iframe 的内部含 {target!r}（filter(has=...) 未命中任何候选；"
            f"候选 {len(candidates) - 1} 个）。\n"
            "  iframe 可能尚未加载完成，settle 后重试；若确认已加载完，"
            "请检查 has 的判据是否指向了正确的元素。",
            selector=target,
        )
    if len(matched) > 1:
        raise TargetAmbiguous(
            f"有 {len(matched)} 个 iframe 的内部都含 {target!r}，选择依据不够明确；"
            f"请用 selector / src_contains / name 进一步收窄",
            selector=target,
            matches=len(matched),
        )
    return matched[0]


def _base_frame(node: Any, root: Any) -> Any:
    """把 ``node`` 归一成有 :attr:`frames` 的 Frame 对象。

    进入下一层时 ``node`` 是 ``FrameLocator``，它**没有** ``frames`` 属性
    （FrameLocator 只是「将来会进入的 frame」的惰性句柄）。
    因此按内容挑选时以 ``root``（页面级 Frame）为起点——
    这也符合实际语义：``has`` 是在**候选集合**里挑，而候选来自整个页面。
    """
    if hasattr(node, "frames"):
        return node
    return root


def validate_has_target(spec: Optional[TargetSpec], *, where: str) -> None:
    """校验 ``filter(has=...)`` 的目标是否落在「按内容挑 frame」能做到的范围之内。

    只接受**单条 CSS 表达式**：

    * 不能带步骤链（``find`` / ``where`` / ``nth``）—— 判据是
      ``frame.locator(target).count()``，只吃一条选择器；
    * 不能自带 frame 链 —— 本层要挑的是**当前这一层**的候选 iframe，
      内层应由 :meth:`Frame.frame` 显式声明；
    * 必须是 CSS —— 判据按 CSS 求值，且同一条文本要同时进 ``locator()`` 与异常消息。

    与其悄悄丢掉后半段，不如明确拒绝——静默降级正是本包要消除的失效模式。

    放在独立函数里是为了让**调用点校验**（``Frame.filter`` 构造时）与
    **解析期校验**共用同一份判据：两处各写一遍必然会漂移。
    """
    if spec is None:
        raise ConfigError(f"{where} 需要一个定位目标")
    if spec.frames:
        raise ConfigError(
            f"{where} 里的目标不能自己带 frame 链（要挑的是当前这一层的候选 iframe；"
            f"内层请用 Frame.frame(...) 显式声明）"
        )
    if spec.steps:
        raise ConfigError(
            f"{where} 里的目标不能带步骤链（find/where/nth）；筛选判据只接受单条表达式"
        )
    if spec.selector.kind != "css":
        raise ConfigError(
            f"{where} 只支持 CSS 选择器（筛选判据按 CSS 求值）；"
            f"收到 {spec.selector.kind!r}，请改用 L.css(...)"
        )
def build(node: Any, selector: SelectorSpec) -> Any:
    """按表达式类型在 ``node``（Page / Frame / Locator）上构造原生 Locator。

    优先使用 Playwright 的语义定位 API（``get_by_role`` 等），而不是自己拼 CSS：
    语义定位最稳定，且官方文档可直接迁移。
    """
    kind = selector.kind
    if kind == "css":
        return node.locator(selector.value)
    if kind == "xpath":
        return node.locator(f"xpath={selector.value}")
    if kind == "text":
        return node.get_by_text(selector.value)
    if kind == "role":
        if selector.name is None:
            return node.get_by_role(selector.value)
        return node.get_by_role(selector.value, name=selector.name)
    if kind == "placeholder":
        return node.get_by_placeholder(selector.value)
    if kind == "label":
        return node.get_by_label(selector.value)
    if kind == "test_id":
        return node.get_by_test_id(selector.value)
    if kind == "alt_text":
        return node.get_by_alt_text(selector.value)
    if kind == "title":
        return node.get_by_title(selector.value)
    if kind == "or":
        return _build_union(node, selector)
    raise ConfigError(f"未知的定位表达式类型：{kind!r}")


def _build_union(node: Any, selector: SelectorSpec) -> Any:
    """``or_`` 的并集：只有同族表达式才能合并成一条引擎选择器。

    跨族并集（例如 css ∪ role）**明确不支持**：Playwright 没有公开语法，而唯一的做法是
    它的 ``internal:`` 选择器引擎——那是未公开 API，与本包「不 import 第三方私有常量」
    的纪律直接冲突（同型处置见 07 篇 §九对 ``IGNORE_DEFAULT_ARGS`` 的处理）。

    这里报错而不是悄悄取第一个：**静默降级正是本框架要消除的失效模式**。
    真要支持跨族，先得回答「顺序与去重语义怎么定义」，那是一个设计问题，不是改这一行。
    """
    kinds = {item.kind for item in selector.alternatives}
    if not selector.alternatives:
        raise ConfigError("or_ 至少需要一个备选定位表达式")
    if kinds == {"css"}:
        return node.locator(", ".join(item.value for item in selector.alternatives))
    if kinds == {"xpath"}:
        return node.locator("xpath=" + " | ".join(item.value for item in selector.alternatives))
    raise ConfigError(
        f"or_ 只支持同族表达式的并集，收到 {sorted(kinds)}；"
        f"跨族并集（如 css ∪ role）Playwright 没有公开语法，本框架明确不支持，"
        f"也不会静默取第一个——请改用同族写法，或在代码里分别查询后合并"
    )


def apply_step(locator: Any, step: Step, root: Any) -> Any:
    """把一步复合操作作用到当前 Locator 上。"""
    if isinstance(step, FindStep):
        return build(locator, step.selector)
    if isinstance(step, FilterStep):
        kwargs: dict[str, Any] = {}
        if step.has_text is not None:
            kwargs["has_text"] = step.has_text
        if step.has_not_text is not None:
            kwargs["has_not_text"] = step.has_not_text
        if step.has is not None:
            kwargs["has"] = resolve(root, step.has)
        return locator.filter(**kwargs)
    if isinstance(step, IndexStep):
        if step.index >= 0:
            return locator.nth(step.index)
        if step.index == -1:
            return locator.last
        # 更远的负下标：先数一遍匹配数再换算（罕见路径，多一次往返可以接受）
        return locator.nth(int(locator.count()) + step.index)
    if isinstance(step, FrameStep):
        return locator.frame_locator(step.selector)
    raise ConfigError(f"未知的解析步骤：{step!r}")
