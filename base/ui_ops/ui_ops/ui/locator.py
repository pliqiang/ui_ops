"""Locator 描述符：定位器是数据，方法是意图。

设计依据：``doc/architecture/03-core-concepts.md`` 第三节。

``L.css(...)`` 返回的是**描述符对象**，类的 ``__init_subclass__`` 在创建 View 时把它收集进
``__locators__``。于是每个定位器都是真实的类属性：

* IDE 补全与静态类型推断可用（``__getattr__`` 动态解析做不到）；
* 枚举校验、文档生成直接读 ``__locators__`` 即可。

**关键机制：每次访问重新解析。** :meth:`Locator.__get__` 每次都重新构造 Element，
Element 只在操作时重新解析「scope 的当前页」。因此切换标签页之后链式访问自动落在新页上。

> 硬性禁令：绝不能在 ``View.__init__`` 里把 Element 缓存成实例属性——那等于把
> 「page 快照」问题原样搬进来。缓存 locator 是安全的，缓存 page 才是致命的。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Generic, Optional, TypeVar, cast, overload

from ..adapter.locator import FrameSpec, IndexStep, SelectorSpec, TargetSpec
from ..errors import ConfigError

if TYPE_CHECKING:  # 仅静态分析可见：运行时不需要（__get__ 里另有局部导入），不产生任何运行期依赖
    from .element import Element, ElementList, _Target

#: 描述符在**实例访问**时解析成什么：单元素是 ``Element``，``.many()`` 是 ``ElementList``。
#: 这个参数是「IDE 补全与静态类型推断可用」那句承诺的落点——没有它，
#: ``__get__`` 只能承诺一个 ``Any``，等于把类型信息在描述符边界上丢掉。
_T = TypeVar("_T", bound="_Target")


# ── Spec → Locator：全包唯一的构造点 ──────────────────────────
def _to_locator(spec: TargetSpec) -> "Locator[Element]":
    """把解析方案包装成描述符（全包唯一的 ``Locator`` 构造点）。

    **为什么是模块级函数而不是** ``Locator`` **的类方法**：``Locator`` 只负责
    「持有一个 ``TargetSpec`` 并把它变成 Element」，它不该同时是 ``TargetSpec`` 的构造者。
    构造收在这里，等于把「Spec → Locator」变成一个有名字、可被静态检查钉住的边界
    （与 ``ms()`` 是唯一换算点、``settle`` 是唯一轮询出口同一套做法）。

    ``cast`` 不是掩盖错误：``_T`` 由访问时 ``spec.many`` 决定，是运行期数据，静态
    类型系统看不见它。这里构造出来的必然是单元素定位器，所以显式收窄一次；
    ``.many()`` 会自行把类型改成 ``ElementList``。
    """
    return cast("Locator[Element]", Locator(spec))


class Locator(Generic[_T]):
    """声明式定位器（描述符）。

    **类型参数只服务静态分析**：运行时 ``Locator`` 不知道自己会变成什么，
    是 :meth:`__get__` 按 ``spec.many`` 现算的。类体里写 ``guide_close = L.xpath(...)``
    时分析器看到的是 ``Locator[Element]``，实例访问 ``self.guide_close`` 才是 ``Element``。

    **本类不构造** ``TargetSpec``：它只持有一份已有的解析方案并派生它。「从字符串/关键字造出方案」在
    :class:`_TargetBuilder`，「把方案包成描述符」在 :func:`_to_locator`。
    """

    def __init__(self, spec: TargetSpec) -> None:
        self._spec = spec

    # ── 观测 ────────────────────────────────────────────────────────────────
    @property
    def spec(self) -> TargetSpec:
        """本定位器的解析方案（纯数据）。"""
        return self._spec

    @property
    def attr(self) -> Optional[str]:
        """在 View 上声明的属性名。

        **单一来源是** ``spec.attr``（由 :meth:`__set_name__` 写入）。
        本类**不再**维护第二份 ``_attr``：两份状态就有「不同步」的可能，
        而这个值恰好要进异常消息与证据包——不一致会很贵。
        """
        return self._spec.attr

    # ── 修饰器（全部返回新的 Locator，不改动原对象） ─────────────────────────
    def _derive(self, spec: TargetSpec) -> "Locator[_T]":
        """从一份**已派生好的方案**造新描述符。

        与重构前的差别：这里**不再搬运任何状态**。``attr`` 等元数据由
        :meth:`~ui_ops.adapter.locator.TargetSpec.with_` 随 ``spec`` 一起带走
        （调用方传来的 ``spec`` 都是 ``self._spec.with_(...)`` 的产物），
        所以不需要构造完再手工补字段。
        """
        return _to_locator(spec)

    def many(self) -> "Locator[ElementList]":
        """声明为集合（解析成 :class:`~ui_ops.ui.element.ElementList`）。

        ``cast`` 不是掩盖类型错误：目标类型由 ``spec.many`` 这个**运行期数据**决定，
        静态类型系统看不见它。此处是唯一一处「声明目标类型发生改变」的地方，
        因此显式断言一次，好过让 ``_derive`` 去猜一个它猜不到的类型参数。
        """
        return cast("Locator[ElementList]", self._derive(self._spec.with_(many=True)))

    def desc(self, text: str) -> "Locator[_T]":
        """人类可读描述（进日志、异常与报告）。"""
        return self._derive(self._spec.with_(desc=text))

    def source(self, text: str) -> "Locator[_T]":
        """溯源信息（这个定位器是怎么确认下来的）。"""
        return self._derive(self._spec.with_(source=text))

    def first(self) -> "Locator[_T]":
        """声明式收窄：只取第一个（显式表达「我要第一个」，而不是靠引擎兜底）。"""
        return self.nth(0)

    def last(self) -> "Locator[_T]":
        """声明式收窄：只取最后一个。"""
        return self.nth(-1)

    def nth(self, index: int) -> "Locator[_T]":
        """声明式收窄：只取第 ``index`` 个（负数从末尾算）。"""
        return self._derive(self._spec.with_(steps=self._spec.steps + (IndexStep(index),)))

    def frame(self, selector: Any = None, **by: Any) -> "Locator[_T]":
        """声明该定位器位于 iframe 内（frame 链，从页面根算起）。

        两种写法都可用：

        * ``.frame("#IBM-iframe")`` —— 传字符串（等价于 ``selector``），既有写法不变；
        * ``.frame(src_contains="/file_release")`` —— 按 ``src`` 片段找 iframe
          （对应旧包 ``get_iframe_by_contain_url``，也是
          ``business/.../file_release_page.py:27`` 手写 ``iframe[src*='file_release']`` 的替代）。

        更推荐用 :class:`Frame` **区域对象**：它能把「哪个元素在哪个 iframe 里」
        变成声明处一眼可见的信息，而不必在每个元素上重复写 ``.frame(...)``。
        """
        spec = _frame_spec_arg(selector, by)
        return self._derive(self._spec.with_(frames=self._spec.frames + (spec,)))

    # ── 描述符协议 ──────────────────────────────────────────────────────────
    def __set_name__(self, owner: type, name: str) -> None:
        """记下属性名——**只写一处**（``spec.attr``）。

        ``with_`` 会保留它，因此后续派生（``desc`` / ``many`` / ``nth`` …）
        自动带上这个名字，异常消息与证据里才有可读定位。
        """
        self._spec = self._spec.with_(attr=name)

    # 描述符协议：类访问拿到 Locator 自己，实例访问拿到解析目标（Element / ElementList）。
    # 这两个 @overload 是**给静态分析器看的唯一出口**——没有它们，返回类型只能写成 Any，
    # 「IDE 补全与静态类型推断可用」就落不了地（见模块 docstring）。
    @overload
    def __get__(self, view: None, owner: Optional[type] = None) -> "Locator[_T]": ...

    @overload
    def __get__(self, view: Any, owner: Optional[type] = None) -> "_T": ...

    def __get__(self, view: Any, owner: Optional[type] = None) -> Any:
        """每次访问都重新解析——这是「切页自动生效」的实现基础。"""
        if view is None:
            return self
        # 局部导入：element 与本模块在语义上互相引用。**今天两边都是惰性的，模块级并不成环**
        # （element 那侧的对应惰性导入见 element._as_selector_spec）；留在这里是防御性的——
        # 将来 element 侧若改成模块级，这里不会跟着炸。
        from .element import Element, ElementList

        if self._spec.many:
            return ElementList(view.scope, self._spec)
        return Element(view.scope, self._spec)

    def __repr__(self) -> str:  # noqa: D105 - 诊断用
        kind = "ElementList" if self._spec.many else "Element"
        return f"<Locator {self._spec.describe()} → {kind}>"


# ── 定位 DSL：全包唯一知道「字符串/关键字 → TargetSpec」怎么拼的地方 ────────────────
class _TargetBuilder:
    """定位 DSL（用户看到的是 :data:`L`）。

    **为什么构造器不留在** :class:`Locator` **里**：这 8 个方法知道的是
    :class:`~ui_ops.adapter.locator.SelectorSpec` 与 ``kind="css"`` 这整套「定位表达式词汇表」，
    属于 *spec 的 schema*，而不是「描述符怎么工作」。留在一个类里等于让 ``Locator``
    同时承担「造 spec」与「用 spec」两件事；加一种新定位方式要去改描述符类。

    拆出来之后：**加第 9 种定位方式只改这里，``Locator`` 一行不动**；
    且「框架支持哪些定位方式」有了唯一可枚举的位置。
    """

    @staticmethod
    def css(selector: str) -> "Locator[Element]":
        """CSS 选择器。"""
        return _to_locator(TargetSpec(selector=SelectorSpec(kind="css", value=selector)))

    @staticmethod
    def xpath(expr: str) -> "Locator[Element]":
        """XPath 表达式。"""
        return _to_locator(TargetSpec(selector=SelectorSpec(kind="xpath", value=expr)))

    @staticmethod
    def text(value: str) -> "Locator[Element]":
        """按文本定位。"""
        return _to_locator(TargetSpec(selector=SelectorSpec(kind="text", value=value)))

    @staticmethod
    def role(role: str, *, name: Optional[str] = None) -> "Locator[Element]":
        """按 ARIA 角色定位（推荐）。"""
        return _to_locator(TargetSpec(selector=SelectorSpec(kind="role", value=role, name=name)))

    @staticmethod
    def placeholder(value: str) -> "Locator[Element]":
        """按占位符文本定位。"""
        return _to_locator(TargetSpec(selector=SelectorSpec(kind="placeholder", value=value)))

    @staticmethod
    def label(value: str) -> "Locator[Element]":
        """按关联标签文本定位。"""
        return _to_locator(TargetSpec(selector=SelectorSpec(kind="label", value=value)))

    @staticmethod
    def test_id(value: str) -> "Locator[Element]":
        """按 ``data-testid`` 定位。"""
        return _to_locator(TargetSpec(selector=SelectorSpec(kind="test_id", value=value)))

    @staticmethod
    def alt_text(value: str) -> "Locator[Element]":
        """按图片的 ``alt`` 文本定位。

        **补这个的理由**：图片按钮（``<img alt="上传">``）此前只能退化成
        ``L.css('[alt="上传"]')`` —— 丢了语义定位的可读性与稳定性
        （与 ``L.role()`` 同一条理由：优先用引擎的语义 API，而不是自己拼 CSS）。
        实测 Playwright 提供 ``get_by_alt_text``，故与 ``L.title()`` 一并补齐。
        """
        return _to_locator(TargetSpec(selector=SelectorSpec(kind="alt_text", value=value)))

    @staticmethod
    def title(value: str) -> "Locator[Element]":
        """按 ``title`` 属性定位（tooltip 图标按钮的常用形态）。"""
        return _to_locator(TargetSpec(selector=SelectorSpec(kind="title", value=value)))

    @staticmethod
    def or_(*candidates: "Locator[Any]") -> "Locator[Element]":
        """多选择器取并集（任一命中即可）。

        只支持**同族**表达式（全部 css 或全部 xpath）。跨族并集（如 css ∪ role）
        Playwright 没有公开语法，本框架**明确不支持**，且绝不静默取第一个——
        那正是本框架存在要消除的失效模式。理由见
        :func:`~ui_ops.adapter.locator._build_union`。
        """
        if len(candidates) < 2:
            raise ConfigError("or_ 至少需要两个备选定位表达式")
        specs = tuple(
            item.spec.selector if isinstance(item, Locator) else item for item in candidates
        )
        return _to_locator(TargetSpec(selector=SelectorSpec(kind="or", alternatives=specs)))


#: 定位 DSL 入口。文档里写作 :data:`L`，``from ui_ops import L``。
#:
#: 绑定**类本身**而不是实例：8 个构造器全是 ``@staticmethod``，实例没有任何状态可存；
#: 而且「禁止模块级可变全局」的架构测试会拒绝模块级**实例**（它是可变对象）。
#: 绑类同时保持了与之前 ``L = Locator`` 完全相同的形态，守卫强度不降。
L = _TargetBuilder

def _frame_spec_arg(selector: Any, by: dict[str, Any]) -> FrameSpec:
    """把 ``frame(...)`` 的两种写法规范化成 :class:`FrameSpec`。

    ``by`` 里允许的关键字就是 ``FrameSpec`` 的字段（去掉 ``parent``——嵌套用 :class:`Frame` 表达，
    在 ``Locator.frame`` 上用 ``parent=`` 会让「这层从哪算起」变得难以阅读）。
    """
    if selector is not None and by:
        raise ConfigError("frame 的位置参数与关键字参数不能同时使用")
    if isinstance(selector, FrameSpec):
        if by:
            raise ConfigError("frame 收到 FrameSpec 时不能再给关键字参数")
        return selector
    if isinstance(selector, str):
        return FrameSpec(selector=selector)
    if selector is not None:
        raise ConfigError(f"frame 的第一个参数应是字符串或 FrameSpec，收到 {type(selector).__name__}")
    if not by:
        raise ConfigError("frame 需要选择依据（位置参数选择器，或 src_contains / title_contains / name）")
    return FrameSpec(**by)


class Frame:
    """**iframe 区域**：一个可以在里面声明定位器的作用域。

    它解决的是一类具体的混乱（同时出现在一个 page 封装里）：

    .. code-block:: python

        # 之前：每个元素都要记得传哪个 iframe，29 处重复，写错只有运行时才知道
        def _ibm_frame(self):    return self.iframe.get_iframe("#IBM-iframe")
        def _editor_frame(self): return self._ibm_frame().frame_locator("#editorFrame")

        def _btn_xxx(self):
            return self.element(locator="//span[...]", iframe=self._ibm_frame())   # ← 又写一遍

        # 之后：区域声明一次，「在哪个 iframe 里」在元素定义处一眼可见
        class ZofficeEditPage(View):
            ibm    = Frame("#IBM-iframe")
            editor = ibm.frame("#editorFrame")          # 嵌套

            toolbar = L.css("#toolbar")                 # 页面根，什么都不写
            save    = editor.css("#save").desc("保存")   # 在 iframe 里
            no_more = ibm.css("//span[contains(text(),'不再显示')]").desc("不再显示")

    **为什么不是 `class Frame(Locator)`**：``Locator`` 是**描述符**——它作为类属性存在，
    被访问时 ``__get__`` 会把它变成 ``Element``（见 :meth:`Locator.__get__`）。
    若 ``Frame`` 继承它，``editor`` 一被访问就会变成 ``Element``，
    ``editor.css(...)`` 直接 ``AttributeError``。所以这里用**组合**：
    ``Frame`` 与 ``Locator`` 共享同一套定位方法名与同一个 :class:`TargetSpec`，
    但 ``Frame.__get__`` 返回**自己**（区域不"变身"）。

    这样使用手感是统一的——写 ``editor.css(...)`` 与写 ``L.css(...)`` 完全一样，
    只是前者多声明了一件事：**这个元素在 editor 这个 iframe 里**。

    **不做自动递归查找嵌套 iframe**（刻意的）：跨域 iframe 根本进不去
    （连 ``contentWindow.addEventListener`` 都会 ``SecurityError``），
    自动递归只会在某一层**静默停住**，而「停在哪一层」对使用者不可见；
    同时它把「多个候选先找到谁算谁」变成默认行为，正是本包严格模式要消灭的失效模式。
    因此**层级必须显式写出**，代价是一次性的几行声明，换来的是可读与可诊断。
    """

    def __init__(self, selector: Any = None, **by: Any) -> None:
        self._spec = _frame_spec_arg(selector, by)
        self._attr: Optional[str] = None

    # ── 观测 ────────────────────────────────────────────────────────────────
    @property
    def spec(self) -> FrameSpec:
        """本区域的选择依据（纯数据）。"""
        return self._spec

    @property
    def attr(self) -> Optional[str]:
        """在 View 上声明的属性名。"""
        return self._attr

    def describe(self) -> str:
        """人类可读描述（进异常与证据的 ``frame_chain``）。"""
        return self._spec.describe()

    # ── 嵌套 ────────────────────────────────────────────────────────────────
    def frame(self, selector: Any = None, **by: Any) -> "Frame":
        """在本区域内再进一层 iframe（返回新的 :class:`Frame`，不改动自身）。

        嵌套是**链式**的：``ibm.frame("#editorFrame")`` 表示「先进入 IBM-iframe，
        再进入它里面的 editorFrame」——与页面的实际层级一一对应。
        """
        inner = _frame_spec_arg(selector, by)
        return Frame(_replace_parent(inner, self._spec))

    # ── 区域内的定位器（方法名与 Locator 的构造器一一对应） ──────────────────
    def css(self, selector: str) -> "Locator[Element]":
        """本区域内的 CSS 定位器。"""
        return self._inside(L.css(selector))

    def xpath(self, expr: str) -> "Locator[Element]":
        """本区域内的 XPath 定位器。"""
        return self._inside(L.xpath(expr))

    def text(self, value: str) -> "Locator[Element]":
        """本区域内按文本定位。"""
        return self._inside(L.text(value))

    def role(self, role: str, *, name: Optional[str] = None) -> "Locator[Element]":
        """本区域内按 ARIA role 定位（最稳定的一种）。"""
        return self._inside(L.role(role, name=name))

    def test_id(self, value: str) -> "Locator[Element]":
        """本区域内按 ``data-testid`` 定位。"""
        return self._inside(L.test_id(value))

    def alt_text(self, value: str) -> "Locator[Element]":
        """本区域内按图片 ``alt`` 文本定位。"""
        return self._inside(L.alt_text(value))

    def title(self, value: str) -> "Locator[Element]":
        """本区域内按 ``title`` 属性定位。"""
        return self._inside(L.title(value))

    def placeholder(self, value: str) -> "Locator[Element]":
        """本区域内按占位符定位。"""
        return self._inside(L.placeholder(value))

    def label(self, value: str) -> "Locator[Element]":
        """本区域内按 label 文本定位。"""
        return self._inside(L.label(value))

    def filter(self, *, has: "Locator[Any]") -> "Frame":
        """按「**里面有没有某个元素**」挑这一层的 iframe（冗余能力，显式启用）。

        用途是取代旧包 ``get_largest_frame()`` 那种**靠面积猜**的做法——
        按宽高取最大在有 iframe 无宽高时必然选错，而「里面有没有目标元素」
        这个依据在有/无宽高时都成立。

        .. code-block:: python

            preview = Frame("iframe").filter(has=L.css("#editor .paging"))

        **这是唯一会产生额外协议往返的进入方式**（要拿候选去试），
        因此只在显式写 ``filter`` 时才付出这个成本；普通写法一次往返。

        :raises ConfigError: ``has`` 的目标带了步骤链或自己的 frame 链——
            ``:has()`` 是**引擎的选择器语法**，跨不了 iframe、也表达不了下钻。
            **在调用点就拒绝**（而不是拖到解析时）：配置错误越早报越省事。
        """
        from ..adapter.locator import validate_has_target

        validate_has_target(has.spec, where="Frame.filter(has=...)")
        return Frame(_replace_has(self._spec, has.spec))

    # ── 内部 ────────────────────────────────────────────────────────────────
    def _inside(self, locator: "Locator[_T]") -> "Locator[_T]":
        """把「本区域」加进给定定位器的帧链。"""
        return locator._derive(
            locator.spec.with_(frames=locator.spec.frames + (self._spec,))
        )

    def __set_name__(self, owner: type, name: str) -> None:
        self._attr = name

    def __get__(self, view: Any, owner: Optional[type] = None) -> "Frame":
        """访问时返回**自己**（区域不变身成 Element）。

        这是与 :class:`Locator` 的关键区别，也是「组合而非继承」的原因。
        """
        return self

    def __repr__(self) -> str:  # noqa: D105 - 诊断用
        attr = f" {self._attr}=" if self._attr else " "
        return f"<Frame{attr}{self._spec.describe()}>"


def _replace_parent(spec: FrameSpec, parent: FrameSpec) -> FrameSpec:
    """给一层 frame 接上父区域（用于 ``Frame.frame(...)`` 的嵌套）。"""
    return FrameSpec(
        selector=spec.selector,
        src_contains=spec.src_contains,
        title_contains=spec.title_contains,
        name=spec.name,
        has=spec.has,
        parent=parent,
    )


def _replace_has(spec: FrameSpec, has: Any) -> FrameSpec:
    """给一层 frame 换上 ``has`` 条件（用于 ``Frame.filter``）。"""
    return FrameSpec(
        selector=spec.selector,
        src_contains=spec.src_contains,
        title_contains=spec.title_contains,
        name=spec.name,
        has=has,
        parent=spec.parent,
    )


