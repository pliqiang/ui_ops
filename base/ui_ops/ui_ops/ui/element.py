"""Element 与 ElementList：一个 Target，两种视图。

设计依据：``doc/architecture/03-core-concepts.md`` 第四节。

三条规则定死全部语义：

* **R1 默认严格**：单元素视图在多匹配时抛
  :class:`~ui_ops.errors.TargetAmbiguous`（并告知匹配到几个）；要第一个必须显式 ``.first``。
* **R2 显式转换**：``el.all`` → ElementList；``list.first / last / nth(i)`` → Element。
* **R3 下钻即组合 resolver**：``el.find(sel)`` / ``el.frame(sel)`` 都是解析链上的复合步骤。

另外两条刻意设计的约定：

* **属性即取值**（``el.text`` / ``rows.count``，会等待）与**方法即问状态**
  （``el.exists()`` / ``el.is_visible()``，立即返回）分开；
* **ElementList 不提供 click / fill**：批量操作必须用 ``each()`` 显式表达，
  避免「到底点了哪个」的歧义。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Callable, Iterator, Optional, Union, overload

from ..adapter import actions, locator as locator_module, waits
from ..adapter.locator import FilterStep, FindStep, FrameStep, IndexStep, SelectorSpec, TargetSpec
from ..adapter.translate import OpContext
from ..errors import ConfigError

if TYPE_CHECKING:  # 仅供静态分析（IDE 跳转 / 类型推断）：scope 是上层依赖，运行时导入会成环
    from ..scope.scope import Scope
    from .locator import Locator


class _Target:
    """Element 与 ElementList 的共同基类：持有 scope 与解析方案。"""

    def __init__(self, scope: "Scope", spec: TargetSpec) -> None:
        self._scope = scope
        self._spec = spec

    # ── 元数据与观测 ────────────────────────────────────────────────────────
    @property
    def scope(self) -> "Scope":
        """所属作用域（页面权威）。"""
        return self._scope

    @property
    def spec(self) -> TargetSpec:
        """解析方案（纯数据；``retry`` 的 desc 推导与证据采集都读它）。"""
        return self._spec

    @property
    def desc(self) -> str:
        """人类可读描述：显式描述 → 属性名 → 选择器文本。"""
        return self._spec.describe()

    @property
    def selector(self) -> str:
        """整条解析链的可读文本。"""
        return self._spec.selector_text()

    # ── 解析：每次操作都重新解析（绝不缓存 page / locator） ──────────────────
    def _resolve(self, action: str, timeout: Optional[float]) -> tuple[Any, OpContext]:
        # ``raw`` 的类型是原生 Locator。这里只能标注 ``Any``：``ui/`` 层被架构测试禁止
        # 命名 playwright 类型（收口规则：只有 engine/ 与 adapter/ 能接触引擎）。
        # IDE 跳转靠 ``Scope.page``（PageHandle）与 ``PageHandle.raw`` 的类型完成。
        page = self._scope.page
        raw = locator_module.resolve(page.raw, self._spec)
        ctx = OpContext(
            action=action,
            selector=self._spec.selector_text(),
            url=_safe_url(page),
            frame_chain=self._spec.frame_chain_text(),
            timeout=self._default_timeout(timeout),
            locator=raw,
        )
        return raw, ctx

    def _default_timeout(self, timeout: Optional[float]) -> float:
        return self._scope.timeouts.action if timeout is None else timeout

    def _expect_target(self) -> tuple[str, Any, dict[str, Any]]:
        """给 ``verify.check`` 用的鸭子协议：``("locator", 原生 Locator, 元数据)``。

        元数据里带 **``page``（失败发生的那一页）与 ``target``（失败涉及的目标）**：
        ``check`` 失败时的取证依赖这两项——采集器拿到它们才能「取证失败发生的那一页、
        并数出该定位器当时匹配到几个」，而不是退回到「当前活动页」再记一条 warning
        （退回在多标签场景下正是证据最容易取错的地方）。

        ``title`` 只服务于软断言的「这条失败属于哪一页」（翻页后 URL 与标题都取不回来）；
        它需要一次额外协议往返，因此放在**失败路径**上取——本方法只在断言失败时被调用。
        """
        page = self._scope.page
        raw = locator_module.resolve(page.raw, self._spec)
        return (
            "locator",
            raw,
            {
                "selector": self._spec.selector_text(),
                "url": _safe_url(page),
                "title": _safe_title(page),
                "frame_chain": self._spec.frame_chain_text(),
                "page": page,
                "target": self,
            },
        )

    def __repr__(self) -> str:  # noqa: D105 - 诊断用
        return f"<{type(self).__name__} {self.desc}>"


class Element(_Target):
    """单个元素的视图：可交互、可取值、可判定、可收窄、可转换。"""

    # ── 交互类（全部 return self，链式成立） ────────────────────────────────
    def _act(self, name: str, timeout: Optional[float], *args: Any, **kwargs: Any) -> "Element":
        raw, ctx = self._resolve(name, timeout)
        getattr(actions, name)(raw, ctx, *args, **kwargs)
        return self

    def click(self, *, timeout: Optional[float] = None, **kwargs: Any) -> "Element":
        """点击。**本方法绝不重试**——幂等性只有调用方知道，需要重试用 ``scope.retry``。"""
        return self._act("click", timeout, **kwargs)

    def dblclick(self, *, timeout: Optional[float] = None, **kwargs: Any) -> "Element":
        """双击。"""
        return self._act("dblclick", timeout, **kwargs)

    def right_click(self, *, timeout: Optional[float] = None, **kwargs: Any) -> "Element":
        """右键点击。"""
        return self._act("right_click", timeout, **kwargs)

    def hover(self, *, timeout: Optional[float] = None, **kwargs: Any) -> "Element":
        """悬停。"""
        return self._act("hover", timeout, **kwargs)

    def fill(self, value: str, *, timeout: Optional[float] = None, **kwargs: Any) -> "Element":
        """填入文本（先清空）。"""
        return self._act("fill", timeout, value, **kwargs)

    def clear(self, *, timeout: Optional[float] = None, **kwargs: Any) -> "Element":
        """清空输入框。"""
        return self._act("clear", timeout, **kwargs)

    def press(self, key: str, *, timeout: Optional[float] = None, **kwargs: Any) -> "Element":
        """按键（支持 ``"Control+A"`` 这类组合键）。"""
        return self._act("press", timeout, key, **kwargs)

    def press_sequentially(
        self, text: str, *, timeout: Optional[float] = None, **kwargs: Any
    ) -> "Element":
        """逐字输入（真的发出按键事件；``delay=`` 是**毫秒**，与引擎同名参数一致）。

        与 :meth:`fill` 的分工：``fill`` 直接设值（快，但不触发按键事件），
        逐字输入用于监听输入事件的前端（联想搜索、格式化输入框）。
        """
        return self._act("press_sequentially", timeout, text, **kwargs)

    def check(self, *, timeout: Optional[float] = None, **kwargs: Any) -> "Element":
        """勾选。"""
        return self._act("check", timeout, **kwargs)

    def uncheck(self, *, timeout: Optional[float] = None, **kwargs: Any) -> "Element":
        """取消勾选。"""
        return self._act("uncheck", timeout, **kwargs)

    def select_option(self, value: Any, *, timeout: Optional[float] = None, **kwargs: Any) -> "Element":
        """选择下拉项。"""
        return self._act("select_option", timeout, value, **kwargs)

    def focus(self, *, timeout: Optional[float] = None, **kwargs: Any) -> "Element":
        """聚焦。"""
        return self._act("focus", timeout, **kwargs)

    def blur(self, *, timeout: Optional[float] = None, **kwargs: Any) -> "Element":
        """失焦。"""
        return self._act("blur", timeout, **kwargs)

    def scroll_into_view(self, *, timeout: Optional[float] = None, **kwargs: Any) -> "Element":
        """滚动到可视区域。"""
        return self._act("scroll_into_view", timeout, **kwargs)

    def upload(self, files: Any, *, timeout: Optional[float] = None, **kwargs: Any) -> "Element":
        """上传文件（给 ``<input type=file>`` 直接设值）。

        这是**传统文件选择框**的形态。拖放区（``<div>``）与现代上传组件用 :meth:`drop`——
        两者的差别是「有没有一个真的 ``<input type=file>``」，
        而不是「哪个更好」：``set_input_files`` 不触发拖拽事件，
        监听 ``drop`` 的前端组件因此收不到东西。
        """
        return self._act("set_input_files", timeout, files, **kwargs)

    def drop(
        self,
        payload: Optional[dict[str, Any]] = None,
        *,
        files: Any = None,
        data: Optional[dict[str, str]] = None,
        position: Optional[dict[str, float]] = None,
        timeout: Optional[float] = None,
        **kwargs: Any,
    ) -> "Element":
        """把文件 / 数据**拖放**到本元素上（N4）。

        与 :meth:`upload` 是**两种不同的上传形态**：

        ==========  ================================  ==========================
        形态         机制                               适用
        ==========  ================================  ==========================
        ``upload``   给 ``<input type=file>`` 设值      传统文件选择框
        ``drop``     派发原生 ``dragenter/over/drop``   拖放区（``<div>``）、
                     事件 + 合成 ``DataTransfer``       现代上传组件、粘贴图片
        ==========  ================================  ==========================

        **两种调用形态**（都支持，因为引擎收的是一个 payload 字典，
        而使用者通常只想给「文件」或「数据」其中之一）：

        .. code-block:: python

            # 形态 1：直接给引擎的 payload 字典（最贴近引擎，可带 data）
            view.dropzone.drop({"files": ["D:/a.png", "D:/b.png"]})
            view.dropzone.drop({"data": {"text/plain": "hello"}})

            # 形态 2：用关键字（更短，覆盖常见用法）
            view.dropzone.drop(files=["D:/a.png"])
            view.dropzone.drop(data={"text/uri-list": "https://example.com"})

        两者**互斥**：同时给 ``payload`` 与 ``files`` / ``data`` 会抛 :class:`ConfigError`
        ——静默取其中一个正是本框架要消除的失效模式。

        ``files`` 既可以是**路径**（``str`` / ``Path`` / 序列），
        也可以是**内存里的文件**（``{"name": ..., "mimeType": ..., "buffer": bytes}``），
        后者用于「测试时不该落盘」的场景。

        .. warning::
           **目标必须接受投放**。引擎的语义是：若目标元素的 ``dragover`` 监听器
           没有调用 ``preventDefault()``，它就被认为**拒绝**了这次投放——
           引擎派发 ``dragleave`` 并**抛异常**。这不是框架能替你判断的，
           所以框架**不吞异常、不自动重试**（吞掉会变成「以为拖上去了其实没有」）。
        """
        merged = _merge_drop_payload(payload, files=files, data=data)
        return self._act("drop", timeout, merged, position=position, **kwargs)

    def drag_to(self, target: Any, *, timeout: Optional[float] = None, **kwargs: Any) -> "Element":
        """把本元素拖拽到 ``target``（另一个 ``Element`` 或 ``Locator`` 声明）。

        目标在**当前页**上重新解析（与其它操作同一条解析链），因此切页之后拖拽目标
        跟着走到新页——不会出现「源在新页、目标还在旧页」的分叉。
        """
        spec = getattr(target, "spec", None)
        if not isinstance(spec, TargetSpec):
            raise ConfigError(
                f"drag_to 的目标必须是 Element 或 Locator（含解析方案），收到 {type(target).__name__}"
            )
        raw_target = locator_module.resolve(self._scope.page.raw, spec)
        raw, ctx = self._resolve("drag_to", timeout)
        actions.drag_to(raw, ctx, raw_target, **kwargs)
        return self

    # ── 等待类（return self） ───────────────────────────────────────────────
    def _wait(self, name: str, timeout: Optional[float]) -> "Element":
        raw, ctx = self._resolve(name, timeout)
        getattr(waits, name)(raw, ctx)
        return self

    def wait_until_visible(self, *, timeout: Optional[float] = None) -> "Element":
        """等待元素可见。"""
        return self._wait("wait_visible", timeout)

    def wait_until_hidden(self, *, timeout: Optional[float] = None) -> "Element":
        """等待元素隐藏（含元素不存在）。"""
        return self._wait("wait_hidden", timeout)

    def wait_until_attached(self, *, timeout: Optional[float] = None) -> "Element":
        """等待元素出现在 DOM 中。"""
        return self._wait("wait_attached", timeout)

    def wait_until_detached(self, *, timeout: Optional[float] = None) -> "Element":
        """等待元素从 DOM 中移除。"""
        return self._wait("wait_detached", timeout)

    def wait_until_enabled(self, *, timeout: Optional[float] = None) -> "Element":
        """等待元素可用。"""
        return self._wait("wait_enabled", timeout)

    # ── 取值类（属性即取值：会等待） ────────────────────────────────────────
    def _read(self, name: str, timeout: Optional[float] = None, *args: Any, **kwargs: Any) -> Any:
        raw, ctx = self._resolve(name, timeout)
        return getattr(actions, name)(raw, ctx, *args, **kwargs)

    @property
    def text(self) -> str:
        """元素可见文本。"""
        return self._read("text")

    @property
    def value(self) -> str:
        """表单元素的当前值。"""
        return self._read("value")

    @property
    def html(self) -> str:
        """元素内部 HTML。"""
        return self._read("html")

    @property
    def attrs(self) -> dict[str, str]:
        """元素全部属性。"""
        return self._read("attrs")

    @property
    def box(self) -> Optional[dict[str, float]]:
        """元素包围盒。"""
        return self._read("box")

    def attribute(self, name: str, *, timeout: Optional[float] = None) -> Optional[str]:
        """取单个属性值。"""
        return self._read("attribute", timeout, name)

    # ── 判定类（方法即问状态：**不等待**，可以直接做 retry 的 until） ────────
    def _query(self, name: str, timeout: Optional[float] = None) -> bool:
        raw, ctx = self._resolve(name, timeout)
        return bool(getattr(actions, name)(raw, ctx))

    def exists(self) -> bool:
        """是否存在（不等待）。"""
        return self._query("exists")

    def is_visible(self) -> bool:
        """是否可见（不等待）。"""
        return self._query("is_visible")

    def is_hidden(self) -> bool:
        """是否隐藏（不等待；包含「元素不存在」）。"""
        return self._query("is_hidden")

    def is_enabled(self) -> bool:
        """是否可用（不等待）。"""
        return self._query("is_enabled")

    def is_checked(self) -> bool:
        """是否被勾选（不等待）。"""
        return self._query("is_checked")

    # ── 收窄类 ──────────────────────────────────────────────────────────────
    def where(
        self,
        *,
        text: Optional[str] = None,
        not_text: Optional[str] = None,
        has: Optional[Union["Element", "Locator[Any]"]] = None,
        index: Optional[int] = None,
        visible: Optional[bool] = None,
    ) -> "Element":
        """按条件收窄（文本 / 包含子元素 / 下标 / 可见性）。

        ``visible=`` 的实现方式见 :func:`_narrow`：给解析链**末端的选择器**追加
        Playwright 的 ``:visible`` 伪类（``visible=False`` 时是 ``:not(:visible)``）。
        .. note::
           **下面这条「为什么不用 filter」已经过期**（2026-09-14 升级到 1.62 时发现）：
           ``Locator.filter()`` 从 ``playwright 1.51`` 起**有了** ``visible`` 参数
           （1.62 实测签名：``has_text`` / ``has_not_text`` / ``has`` / ``has_not`` / ``visible``）。
           当初走伪类路线是因为 **1.48 没有它**（记录在 ``PHASE3_FINDINGS.md`` /
           ``PHASE4_FINDINGS.md``）。

           因此 :raises: 里那条「``visible=`` 的末端必须是非 CSS 就报错」**不再是引擎限制，
           而是一个取舍**：伪类路线一次查询、但只吃 CSS 末端；``filter`` 多一道过滤、
           但任何末端都能用。**列入待办，本轮不改** —— 改它要连带改那条 :raises 与用例。

        :raises ConfigError: 一个条件都没给；或给了 ``visible=`` 但末端选择器不是 CSS
            （role / text / xpath 无法追加伪类）——**绝不静默忽略该参数**

        ``has=`` 的语义与引擎一致：传给它的 ``Element`` 会**相对当前元素**重新查询
        （Playwright ``filter(has=)`` 的约定）。因此要用「页面级声明」的元素
        （``L.css(".cell")``），传一条已经下钻过的链会得不到匹配——见
        ``PHASE4_FINDINGS.md`` 的实测记录。

        ``has=`` 也接受 :class:`~ui_ops.ui.locator.Locator`（写法与
        :meth:`~ui_ops.ui.locator.Frame.filter` 对齐，例如 ``row.where(has=L.css(".cell"))``）；
        其余类型在**调用点**抛 :class:`~ui_ops.errors.ConfigError`，不会拖到解析或取证时才炸。
        """
        return Element(
            self._scope,
            _narrow(
                self._spec,
                text=text,
                not_text=not_text,
                has=has,
                index=index,
                visible=visible,
                many=False,
            ),
        )

    def find(self, selector: Any) -> "Element":
        """在当前元素内部下钻一步，返回单个元素（默认严格）。"""
        return Element(self._scope, self._with_step(FindStep(_as_selector_spec(selector))))

    def find_all(self, selector: Any) -> "ElementList":
        """在当前元素内部下钻一步，返回集合。"""
        spec = self._with_step(FindStep(_as_selector_spec(selector)))
        return ElementList(self._scope, spec.with_(many=True))

    def frame(self, selector: str) -> "Element":
        """在该元素内部进入 iframe 继续下钻。"""
        return Element(self._scope, self._with_step(FrameStep(selector)))

    def _with_step(self, step: Any) -> TargetSpec:
        return self._spec.with_(steps=self._spec.steps + (step,), many=False)

    # ── 转换类 ──────────────────────────────────────────────────────────────
    @property
    def all(self) -> "ElementList":
        """升级为集合视图。"""
        return ElementList(self._scope, self._spec.with_(many=True, steps=_drop_trailing_index(self._spec)))

    @property
    def first(self) -> "Element":
        """显式取第一个。"""
        return self.nth(0)

    @property
    def last(self) -> "Element":
        """显式取最后一个。"""
        return self.nth(-1)

    def nth(self, index: int) -> "Element":
        """显式取第 ``index`` 个（负数从末尾算）。"""
        return Element(self._scope, self._with_step(IndexStep(index)))


class ElementList(_Target):
    """集合视图：计数、批量取值、遍历、收窄。

    **不提供 click / fill**：集合语义与单元素语义不同，批量操作请用 :meth:`each` 显式表达。
    """

    # ── 计数与批量取值 ──────────────────────────────────────────────────────
    @property
    def count(self) -> int:
        """匹配数（属性语义：不等待）。"""
        raw, ctx = self._resolve("count", None)
        return int(actions.count(raw, ctx))

    @property
    def texts(self) -> list[str]:
        """全部元素的可见文本。"""
        raw, ctx = self._resolve("texts", None)
        return actions.all_texts(raw, ctx)

    @property
    def values(self) -> list[str]:
        """全部元素的值。"""
        raw, ctx = self._resolve("values", None)
        return actions.all_values(raw, ctx)

    def attrs(self, name: str) -> list[Optional[str]]:
        """全部元素的某个属性值。"""
        return [item.attribute(name) for item in self]

    # ── 遍历 ────────────────────────────────────────────────────────────────
    def __iter__(self) -> Iterator[Element]:
        for index in range(self.count):
            yield self.nth(index)

    def __getitem__(self, index: int) -> Element:
        return self.nth(index)

    def __len__(self) -> int:
        return self.count

    def each(self, fn: Callable[[Element], Any]) -> "ElementList":
        """对每个元素执行动作（批量操作的显式写法）。"""
        for index in range(self.count):
            fn(self.nth(index))
        return self

    def map(self, fn: Callable[[Element], Any]) -> list[Any]:
        """对每个元素求值并收集结果。"""
        return [fn(self.nth(index)) for index in range(self.count)]

    # ── 收窄 ────────────────────────────────────────────────────────────────
    # 两种结果由 ``index`` 静态决定（和 ``Locator.__get__`` 同一情形）：
    # 给了 index 就是单个元素，不给就仍是集合。写成 @overload 而不是 ``Any``，
    # 否则 ``rows.where(text="a").count`` 与 ``.click`` 都拿不到类型。
    @overload
    def where(
        self,
        *,
        text: Optional[str] = None,
        not_text: Optional[str] = None,
        has: Optional[Union["Element", "Locator[Any]"]] = None,
        index: int,
        visible: Optional[bool] = None,
    ) -> Element: ...

    @overload
    def where(
        self,
        *,
        text: Optional[str] = None,
        not_text: Optional[str] = None,
        has: Optional[Union["Element", "Locator[Any]"]] = None,
        index: None = None,
        visible: Optional[bool] = None,
    ) -> "ElementList": ...

    def where(
        self,
        *,
        text: Optional[str] = None,
        not_text: Optional[str] = None,
        has: Optional[Union["Element", "Locator[Any]"]] = None,
        index: Optional[int] = None,
        visible: Optional[bool] = None,
    ) -> Any:
        """条件收窄；带 ``index`` 时退化为单个元素（``visible=`` 的说明见 :meth:`Element.where`）。

        **不带 ``index`` 时保持集合语义**：``view.rows.where(text="a")`` 仍然是
        ``ElementList``（集合收窄成集合）。要单个必须显式再写 ``.first`` / ``.nth(i)``
        或在这里传 ``index=``——R2「显式转换」在收窄这条路径上同样成立。

        ``has=`` 的接受范围与 :meth:`Element.where` 一致（``Element`` 或
        :class:`~ui_ops.ui.locator.Locator`），非法类型同样在调用点抛
        :class:`~ui_ops.errors.ConfigError`。
        """
        spec = _narrow(
            self._spec,
            text=text,
            not_text=not_text,
            has=has,
            index=index,
            visible=visible,
            many=index is None,
        )
        return ElementList(self._scope, spec) if index is None else Element(self._scope, spec)

    def nth(self, index: int) -> Element:
        """取第 ``index`` 个元素（负数从末尾算）。"""
        return Element(self._scope, self._spec.with_(many=False, steps=self._spec.steps + (IndexStep(index),)))

    def find(self, selector: Any) -> ElementList:
        """在每个元素内部下钻（集合保持集合）。"""
        step = FindStep(_as_selector_spec(selector))
        return ElementList(self._scope, self._spec.with_(steps=self._spec.steps + (step,)))

    @property
    def first(self) -> Element:
        """第一个元素。"""
        return self.nth(0)

    @property
    def last(self) -> Element:
        """最后一个元素。"""
        return self.nth(-1)


# ── 内部工具 ────────────────────────────────────────────────────────────────
def _narrow(
    spec: TargetSpec,
    *,
    text: Optional[str],
    not_text: Optional[str],
    has: Optional[Any],
    index: Optional[int],
    visible: Optional[bool],
    many: bool,
) -> TargetSpec:
    """收窄的**唯一实现**（``Element.where`` 与 ``ElementList.where`` 共用）。

    两份 ``where`` 各写一遍收窄逻辑的代价在 Phase 4 实测里已经显形：
    两份实现里的 ``visible`` 处理一旦漂移，形状相同、语义不同的两个 API 就再也对不上。
    因此这里把「追加过滤器 + 追加索引 + 可见性收窄」三件事收成一处，
    两个入口只负责决定结果类型（``Element`` 还是 ``ElementList``）。

    ``has`` 的标注是 ``Optional[Any]`` 而不是 ``Optional[Element]``：两个公开入口
    为了可读性标的是 ``Optional[Element]``，但这里必须接受 :class:`~ui_ops.ui.locator.Locator`
    与 :class:`~ui_ops.adapter.locator.TargetSpec`（见 :func:`_has_spec`），
    收窄成 ``Element`` 会让那两种合法写法在实现里变成假错误。
    """
    steps = list(spec.steps)
    selector = spec.selector
    added = False
    if visible is not None:
        selector, steps = _narrow_visible(selector, steps, visible)
        added = True
    if text is not None or not_text is not None or has is not None:
        steps.append(
            FilterStep(
                has_text=text,
                has_not_text=not_text,
                has=_has_spec(has),
            )
        )
        added = True
    if index is not None:
        steps.append(IndexStep(index))
        added = True
    if not added:
        raise ConfigError("where 至少需要一个条件（text / not_text / has / index / visible）")
    return spec.with_(selector=selector, steps=tuple(steps), many=many)


def _has_spec(has: Any) -> Optional[TargetSpec]:
    """把 ``where(has=...)`` 的入参统一成 :class:`TargetSpec`。

    ★ 为什么必须有这个函数（原先这里是 ``has.spec if isinstance(has, Element) else has``）：
    ``else`` 分支把**任何**东西原样塞进 :attr:`~ui_ops.adapter.locator.FilterStep.has`，
    而那个槽位的类型是 ``Optional[TargetSpec]``，消费点直接调 ``spec.describe()`` /
    ``validate_has_target()``。于是 ``row.where(has=L.css(".cell"))`` —— 一个从
    :meth:`~ui_ops.ui.locator.Frame.filter` 的文档示例平移过来的、极自然的写法 ——
    会装进一个裸 ``Locator``，直到**失败取证时**才炸成::

        AttributeError: 'Locator' object has no attribute 'describe'

    这既是「配置错误越早报越省事」的反例，也正好落在最需要诊断信息的那一刻。

    接受的三种入参（与 :func:`_as_selector_spec` 同一套口径）：

    * :class:`~ui_ops.ui.element.Element` —— 取它的 ``spec``（Playwright ``filter(has=)``
      的约定是**相对当前元素**重新查询，因此要用页面级声明的元素）；
    * :class:`~ui_ops.ui.locator.Locator` —— 取 ``.spec``，写法与 ``Frame.filter`` 对齐；
    * :class:`~ui_ops.adapter.locator.TargetSpec` —— 已是解析方案，原样使用。
    """
    if has is None:
        return None
    if isinstance(has, TargetSpec):
        return has
    spec = getattr(has, "spec", None)
    if isinstance(spec, TargetSpec):
        return spec
    raise ConfigError(
        f"where(has=...) 需要元素或定位器（Element / Locator），收到 {type(has).__name__}；"
        f"例如 row.where(has=L.css('.cell'))"
    )


def _narrow_visible(
    selector: SelectorSpec, steps: list[Any], visible: bool
) -> tuple[SelectorSpec, list[Any]]:
    """把 ``:visible`` 追加到**解析链末端的选择器**上。

    ★ 为什么不是「追加到基选择器」：``panel.find(".row").where(visible=True)``
    的基选择器是 ``#panel``。追加到基选择器会得到 ``#panel:visible >> .row``，
    也就是「**面板**可见就全都要」——参数生效了，但作用在错误的那一环上，
    行里隐藏的那些照样被算进来（Phase 4 实测：期望 1 条，实得 2 条）。
    正确做法是把它追加到**刚刚下钻到的那个选择器**上（``#panel >> .row:visible``）。

    ``steps`` 为空时末端就是基选择器，因此 ``L.css(...).where(visible=...)``
    的行为与 Phase 3 一致，没有回归。

    末端的步骤不是 ``find``（例如已经 ``where(index=)`` / ``frame()`` 过）时**直接报错**：
    「先索引再判可见」与「先判可见再索引」是不同的语义，
    与其猜一个，不如要求调用方把 ``visible=`` 写在 ``find()`` 紧跟之后。
    """
    if steps:
        last = steps[-1]
        if not isinstance(last, FindStep):
            raise ConfigError(
                f"where(visible=...) 只能接在 find(...) 之后：当前解析链的末端是 "
                f"{type(last).__name__}，而「先索引/过滤再判可见」与「先判可见再索引/过滤」"
                f"是不同的语义；请把 visible= 写在 find() 之后、其它收窄之前"
            )
        narrowed = list(steps)
        narrowed[-1] = FindStep(_visible_selector(last.selector, visible))
        return selector, narrowed
    return _visible_selector(selector, visible), steps


def _visible_selector(selector: SelectorSpec, visible: bool) -> SelectorSpec:
    """给一个 CSS 基选择器追加 ``:visible`` / ``:not(:visible)``。

    只有 CSS 基选择器能这么做：role / text / xpath 这些引擎不认识伪类。
    与其静默忽略参数（那会让「只要可见的」变成「全都要」），这里直接报错。
    """
    if selector.kind != "css":
        raise ConfigError(
            f"where(visible=...) 目前只支持 CSS 基选择器（收到 {selector.kind}）；"
            f"请改用 L.css(..., ':visible') 或先在 CSS 上收窄"
        )
    suffix = ":visible" if visible else ":not(:visible)"
    return SelectorSpec(kind="css", value=f"{selector.value}{suffix}")


def _as_selector_spec(selector: Any) -> SelectorSpec:
    """把 ``str`` / :class:`~ui_ops.ui.locator.Locator` 统一成 :class:`SelectorSpec`。"""
    from .locator import Locator

    if isinstance(selector, str):
        return SelectorSpec(kind="css", value=selector)
    if isinstance(selector, Locator):
        return selector.spec.selector
    if isinstance(selector, SelectorSpec):
        return selector
    raise ConfigError(f"下钻选择器应为字符串或 Locator，收到 {type(selector).__name__}")


def _drop_trailing_index(spec: TargetSpec) -> tuple[Any, ...]:
    """``el.first.all`` 这类写法应丢掉末尾的索引步骤，否则集合只会有一个元素。

    实现落在 :meth:`~ui_ops.adapter.locator.TargetSpec.without_trailing_index` 上
    （证据层也要用同一份语义，两处不允许各写一遍）。
    """
    return spec.without_trailing_index().steps


def _merge_drop_payload(
    payload: Optional[dict[str, Any]],
    *,
    files: Any,
    data: Optional[dict[str, str]],
) -> dict[str, Any]:
    """把 ``Element.drop`` 的两种调用形态合并成引擎要的一个 payload 字典。

    **为什么两种都支持**：引擎收的是 ``{"files": ..., "data": ...}`` 这样的字典，
    但绝大多数调用只关心其中一项。让使用者每次写 ``{"files": [...]}``
    既啰嗦又容易拼错键名（拼错了引擎才报，且信息不好懂）。

    **为什么同时给就报错**：``drop({"files": [...]}, files=[...])`` 里
    两处的意图可能不同，静默取其中一个正是本框架要消除的失效模式
    （与 ``--po-args`` / ``--po-clear-args`` 互斥、``or_`` 拒绝跨族同一处置）。
    """
    has_keywords = files is not None or data is not None
    if payload is not None and has_keywords:
        raise ConfigError(
            "drop() 的 payload 与 files=/data= 是两种互斥的写法，不能同时给："
            "要么 drop({'files': [...]})，要么 drop(files=[...])"
        )

    if payload is not None:
        if not isinstance(payload, dict):
            raise ConfigError(
                f"drop() 的 payload 必须是字典（如 {{'files': [...]}}），收到 {type(payload).__name__}"
            )
        if not payload:
            raise ConfigError("drop() 的 payload 不能是空字典——那等于什么都不投放")
        return dict(payload)

    merged: dict[str, Any] = {}
    if files is not None:
        merged["files"] = files
    if data is not None:
        merged["data"] = data
    if not merged:
        raise ConfigError(
            "drop() 需要投放内容：给 payload={'files': [...]} 或 files=[...] / data={...}"
        )
    return merged


def _safe_url(page: Any) -> str:
    """尽最大努力取页面 URL（诊断增强，失败返回空串）。"""
    try:
        return page.url()
    except Exception:  # noqa: BLE001
        return ""


def _safe_title(page: Any) -> str:
    """尽最大努力取页面标题（诊断增强，失败返回空串）。

    与 :func:`_safe_url` 分开写而不是合并成一次「取页面信息」：
    ``url()`` 是本地属性读，``title()`` 是一次协议往返，两者的代价不同，
    调用点在**失败路径**上，需要能分别理解（见 ``_expect_target``）。
    """
    try:
        return page.title()
    except Exception:  # noqa: BLE001
        return ""
