"""View 基类：一个页面/区域的契约。

设计依据：``doc/architecture/03-core-concepts.md`` 第三节。

契约五件套：

* ``route`` —— 路由模板（可含 ``{param}`` 占位符），只声明一次；
* 定位器属性 —— :class:`~ui_ops.ui.locator.Locator` 描述符，类属性，声明式；
* ``scope`` —— 实例属性，由框架注入（**唯一的状态**）；
* ``__locators__`` —— 由 :meth:`View.__init_subclass__` 自动收集，供契约校验与文档生成；
* 意图方法 —— 普通方法，只做业务动作。

本基类在 Phase 4 补上了三件能力（任务 4.4 / 4.6 / 4.7）：

1. :meth:`View.next` —— 按类或**名字**导航到下一个 View
   （名字由 :class:`~ui_ops.scope.registry.ViewRegistry` 在**调用时**解析，
   因此两个 View 可以互相引用而不用互相 import——这是打破 View 之间循环 import 的落点）；
2. **意图方法自动记步骤**：``__init_subclass__`` 把子类自己声明的公开方法包一层，
   进入时 ``scope.begin_step(``\\ ``View.方法名``\\ ``)``、退出时闭合。
   于是「报告里有步骤」与「证据里有步骤栈」天然对齐，
   使用方不再需要手工 ``with step(...)``（那是旧包 387 处 ``attach_allure`` 的来源）；
3. :meth:`View.contract_problems` —— 契约自检：重复定位器 key、未使用定位器。
   （路由冲突是「多个 View 之间」的关系，检查函数是
   :meth:`ui_ops.scope.registry.ViewRegistry.route_conflicts`。）

**反例警告**：不要在 ``__init__`` 里把 Element 或 page 缓存成实例属性。
属性访问本身就每次重新解析，缓存只会把「page 快照过期」这个旧问题搬回来。
"""

from __future__ import annotations

import ast
import functools
import inspect
import textwrap
import types
from typing import Any, Callable, ClassVar, Optional

from .locator import Locator

__all__ = ["View", "contract_problems"]

#: 自动记步骤时跳过的名字（基类自己提供的、明确不是「业务意图」的方法）
_STEP_EXEMPT: frozenset[str] = frozenset({"locator_names", "contract_problems", "next"})


class View:
    """页面契约基类：route + 定位器声明 + 意图方法。"""

    #: 路由模板；为 ``None`` 表示该 View 不做导航（只绑定当前页）
    route: ClassVar[Optional[str]] = None

    #: 本类声明的全部定位器（由 __init_subclass__ 收集，含继承而来的）
    __locators__: ClassVar[dict[str, Locator[Any]]] = {}

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        cls.__locators__ = _collect_locators(cls)
        _wrap_intent_methods(cls)

    def __init__(self, scope: Any) -> None:
        # 只存 scope（页面权威的引用），绝不存 page / element
        self.scope = scope

    # ── 契约观测 ────────────────────────────────────────────────────────────
    @classmethod
    def locator_names(cls) -> tuple[str, ...]:
        """本 View 声明的全部定位器名（文档生成与契约校验用）。"""
        return tuple(cls.__locators__)

    @classmethod
    def contract_problems(cls) -> tuple[str, ...]:
        """契约自检：返回本 View 的全部问题（空元组 = 通过）。

        **只诊断、不抛异常**：它既可以被用例当成断言（``assert not problems``），
        也可以被文档生成脚本当成报告。理由与 ``where`` 一致——
        「能枚举出来的问题」比「在某个时机抛第一个异常」有用得多。
        """
        return contract_problems(cls)

    # ── 导航 ────────────────────────────────────────────────────────────────
    def next(self, view_cls: Any, **params: Any) -> "View":
        """导航到下一个页面并返回它的 View。

        :param view_cls: 目标 View 类，**或它的名字**
            （``"MixshareView"`` / ``"business.views.mixshare:MixshareView"``）。
            名字在**调用时**才解析成类，因此两个 View 之间不需要互相 import——
            这正是旧包「只能在函数体里 import 对方」那套绕法的替代品
            （见 :class:`~ui_ops.scope.registry.ViewRegistry`）。
        :param params: 填进目标 ``route`` 模板的 ``{param}`` 占位符
        :returns: 目标 View 的实例（已绑定本 View 的作用域）
        """
        return self.scope.goto(view_cls, **params)

    def __repr__(self) -> str:  # noqa: D105 - 诊断用
        return f"<{type(self).__name__} route={type(self).route!r}>"


# ══════════════════════════════════════════════════════════════════════════
# 契约自检（任务 4.7）
# ══════════════════════════════════════════════════════════════════════════
def contract_problems(view_cls: type) -> tuple[str, ...]:
    """枚举一个 View 的契约问题（**只诊断，不抛异常**）。

    四项检查：

    1. **重复定位器 key**：同一个名字在 MRO 的多层里都被声明成 ``Locator``。
       Python 的属性查找会让子类**静默**盖掉基类，于是「基类那条定位器还在不在」
       变成一个没人回答得了的问题；两条选择器里总有一条是错的，必须报出来；
    2. **定位器被遮蔽**：``__locators__`` 声称有这个名字，但类上取到的**不是**那个
       ``Locator``——即被同名的方法或普通属性盖住了。判据是**身份**
       （``getattr(cls, name) is locator``），因为正常定位器在类上访问时
       ``__get__(None)`` 返回自身。
       **这一条只覆盖「子类成员遮蔽基类定位器」；同层遮蔽检测不到**——
       那种情况下定位器在类创建时就被丢弃，连 ``__locators__`` 里都不会有它
       （细节与替代方案见 ``doc/architecture/03-core-concepts.md``
       「定位器名与意图方法名」一节）；
    3. **未使用定位器**：声明了但类里没有任何方法引用它（``self.xxx`` / ``cls.xxx``）。
       用得着的定位器应该是意图方法的一部分；用不着的多半是改版后的残留。
       **被遮蔽的名字不再报这一条**——真问题是遮蔽，再报一条「未使用」只会误导。
       **源码取不到时跳过这一项**（例如类是用 ``exec`` 动态造出来的）——
       宁可少报一条，也不要因为拿不到源码就制造假问题；
    4. **不是 View 子类**：给出可读的失败，而不是 ``AttributeError``。

    路由冲突不在这里：它是「多个 View 之间」的关系，
    由 :meth:`ui_ops.scope.registry.ViewRegistry.route_conflicts` 负责
    （那个函数才看得到全部已登记的 View）。
    """
    if not isinstance(view_cls, type) or not hasattr(view_cls, "__locators__"):
        return (f"{view_cls!r} 不是 View 子类（没有 __locators__），无法做契约自检",)

    problems: list[str] = []
    declared = _declared_locators(view_cls)

    # ── 1. 重复 key ──
    for name in sorted(declared):
        owners = declared[name]
        if len(owners) > 1:
            problems.append(
                f"定位器 key 重复：{name!r} 同时由 "
                + " 与 ".join(f"{owner.__module__}.{owner.__name__}" for owner in owners)
                + " 声明；子类会静默盖掉基类，两条选择器里总有一条是错的"
            )

    # ── 1.5 遮蔽：__locators__ 声称有它，但类上取到的不是那个 Locator ──
    # 判据是**身份**而非类型：正常定位器在类上访问时 __get__(None) 返回自身，
    # 因此 `getattr(cls, name) is locator` 必须成立；不成立即该名字被同名
    # 方法 / 属性盖住了（Python 取 MRO 上最先命中的那个）。
    # 覆盖「子类成员遮蔽基类定位器」；**同层遮蔽检测不到**——那时定位器
    # 在类创建时就被丢弃，连 __locators__ 里都不会有它。
    shadowed: set[str] = set()
    for name, locator in sorted(view_cls.__locators__.items()):
        if getattr(view_cls, name, None) is not locator:
            shadowed.add(name)
            problems.append(
                f"定位器被遮蔽：{view_cls.__name__}.{name} 在 __locators__ 里是定位器，"
                f"但类上取到的是同名方法 / 属性——属性访问拿不到定位器"
            )

    # ── 2. 未使用 ──
    referenced = _referenced_attributes(view_cls)
    if referenced is not None:
        for name in sorted(declared):
            if name in shadowed:
                continue  # 真问题是「被遮蔽」，再报一条「未使用」只会误导
            if name not in referenced:
                problems.append(
                    f"定位器未使用：{view_cls.__name__}.{name} 声明了但没有任何方法引用它"
                    f"（若是给用例层直接用的，可以忽略这一条）"
                )

    return tuple(problems)


def _collect_locators(cls: type) -> dict[str, Locator[Any]]:
    """收集本类（含继承链）声明的定位器，顺序：基类在前、子类覆盖。"""
    collected: dict[str, Locator[Any]] = {}
    for base in reversed(cls.__mro__[1:]):
        collected.update(getattr(base, "__locators__", None) or {})
    for name, value in vars(cls).items():
        if isinstance(value, Locator):
            collected[name] = value
    return collected


def _declared_locators(cls: type) -> dict[str, list[type]]:
    """每个定位器名是被**哪几层**声明的（重复 key 判据）。"""
    declared: dict[str, list[type]] = {}
    for klass in cls.__mro__:
        for name, value in vars(klass).items():
            if isinstance(value, Locator):
                declared.setdefault(name, []).append(klass)
    return declared


def _referenced_attributes(cls: type) -> Optional[set[str]]:
    """本类源码里出现过的全部属性名（``self.xxx`` / ``cls.xxx`` / ``a.b``）。

    源码取不到时返回 ``None``：契约自检必须**只报真问题**，
    拿不到源码就跳过「未使用」这一项，而不是把全部定位器都报成未使用。
    """
    try:
        source = textwrap.dedent(inspect.getsource(cls))
    except (OSError, TypeError):  # 动态创建的类 / 拿不到源码
        return None
    try:
        tree = ast.parse(source)
    except SyntaxError:  # pragma: no cover - 正常源码不会走到这里
        return None
    return {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}


# ══════════════════════════════════════════════════════════════════════════
# 意图方法自动记步骤（任务 4.6）
# ══════════════════════════════════════════════════════════════════════════
def _wrap_intent_methods(cls: type) -> None:
    """把子类**自己声明的**公开实例方法包一层报告步骤。

    三个边界，都是为了不打扰不该被打扰的东西：

    * 只包 ``vars(cls)`` 里的方法——继承来的方法由定义它的那一层包，避免重复嵌套；
    * 只包**公开**（不以 ``_`` 开头）的普通函数——``__init__`` / 私有助手 /
      ``classmethod`` / ``staticmethod`` / ``property`` / 描述符都不动；
    * 没有 ``scope``（或作用域没有 ``begin_step``）时**直接调用原方法**——
      报告是附加价值，坏了不该打断业务动作。
    """
    for name, value in list(vars(cls).items()):
        if name in _STEP_EXEMPT or name.startswith("_"):
            continue
        if not isinstance(value, types.FunctionType):
            continue
        setattr(cls, name, _stepped(cls, name, value))


def _stepped(cls: type, name: str, fn: types.FunctionType) -> Callable[..., Any]:
    """生成一个「开步骤 → 调用原方法 → 关步骤」的包装。

    返回标注是 ``Callable[..., Any]`` 而非 ``types.FunctionType``：``functools.wraps``
    的静态返回是 ``_Wrapped``（保留原函数签名的可调用对象），它并不是
    ``FunctionType`` 这个具体类。运行期回来的确实是普通函数，但标注该按协议写，
    否则检查器会在调用点报一个假错误。
    """

    @functools.wraps(fn)
    def wrapper(self: Any, *args: Any, **kwargs: Any) -> Any:
        begin = getattr(getattr(self, "scope", None), "begin_step", None)
        if begin is None:
            return fn(self, *args, **kwargs)
        with begin(f"{type(self).__name__}.{name}"):
            return fn(self, *args, **kwargs)

    return wrapper
