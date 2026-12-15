"""页面登记表：本作用域内「谁是当前页」的唯一权威。

设计依据：``doc/architecture/03-core-concepts.md`` 第二节与
``doc/architecture/05-lifecycle-and-scope.md``（「当前页」的归属）。

旧包的探针实测出一个具体缺陷：``pom.ops.switch_to_page(1)`` 之后 ``pom.page`` 仍指向旧页，
同一个门面对象里存在两个「当前页」。根因是「当前页」这份状态被多处各存了一份快照。

新框架把这份状态**只放在登记表里**：``Scope``、``Element``、``View`` 都只读解析，
不缓存任何页面对象。页面被关闭时登记表自动剔除，不留悬垂引用。

两处 Phase 3 补上的语义：

* :meth:`PageRegistry.snapshot` —— **不触发任何引擎调用**的已知页面快照，供「先泵、后读」用
  （同步 API 的事件派发只在引擎调用期间发生，见 :mod:`ui_ops.polling`）；
* :meth:`PageRegistry.current` 在「活动页已被关闭」时**记一条 warning** 再回退——
  回退是合理的兜底，但静默回退会让「谁把当前页关掉了」永远查不出来。
"""

from __future__ import annotations

import importlib
import logging
from typing import Any, Callable, Iterable, Iterator, Optional, Union

from ..engine.page import PageHandle
from ..errors import ConfigError, ScopeError

_LOG = "ui_ops.scope.registry"

__all__ = ["PageRegistry", "ViewRegistry", "scope_for", "to_scope"]
# ── View 注册与解析（任务 4.5） ────────────────────────────────────────────────
class ViewRegistry:
    """把「下一个页面是谁」从**类引用**降级成**名字**，从而打破 View 之间的循环 import。

    为什么需要它：旧包里的 POM 互相引用（``FileSpace`` 要返回 ``MixshareLink``，
    而 ``MixshareLink`` 又要回 ``FileSpace``），只能靠「在函数体里 import」绕开循环。
    新框架的答案是：意图方法可以按**名字**引用下一个 View
    （``self.next("MixshareView")`` 或 ``self.next("business.views:MixshareView")``），
    名字的解析放在这里——**调用时才解析**，因此模块之间不需要互相 import。

    状态归属（架构约束 3）：注册表是**每个作用域一个实例**，
    **没有模块级 dict**、也没有「默认全局注册表」。作用域关闭时随作用域一起消失。

    两个刻意的行为：

    * :meth:`register` 遇到同名不同类时**报错**而不是覆盖——两个 View 抢同一个名字，
      会让「按名字导航」变成随机行为；
    * :meth:`resolve` 接受三种写法：类对象、短名、``"模块:类"`` / ``"模块.类"`` 全路径。
      全路径走 ``importlib``（延迟到调用时），这正是打破循环 import 的那一步。
    """

    def __init__(self) -> None:
        self._classes: dict[str, type] = {}

    # ── 注册 ────────────────────────────────────────────────────────────────
    def register(self, cls: type) -> type:
        """登记一个 View 类；返回它本身（便于链式/直接使用）。

        :raises ScopeError: 传进来的不是 View 子类（作用域不接受非 View 的目标，
            与 ``Scope.view(dict)`` 的既有契约一致）
        :raises ConfigError: 名字已被**另一个**类占用（装配期的命名冲突）
        """
        name = view_name(cls)
        if name is None:
            raise ScopeError(
                f"{cls!r} 不是 View 子类（缺少 __locators__），无法登记到作用域的 View 注册表"
            )
        existing = self._classes.get(name)
        if existing is not None and existing is not cls:
            raise ConfigError(
                f"View 名字冲突：{name!r} 已经指向 {existing.__module__}.{existing.__name__}，"
                f"不能再登记 {cls.__module__}.{cls.__name__}；"
                f"请给其中一个加一个 name = '...' 类属性作为别名"
            )
        self._classes[name] = cls
        return cls

    def names(self) -> tuple[str, ...]:
        """已登记的 View 名字（诊断与失败消息用）。"""
        return tuple(self._classes)

    def classes(self) -> tuple[type, ...]:
        """已登记的 View 类（路由冲突检查用）。"""
        return tuple(self._classes.values())

    def contains(self, name: str) -> bool:
        """某个名字是否已登记。"""
        return name in self._classes

    # ── 解析 ────────────────────────────────────────────────────────────────
    def resolve(self, target: Any) -> type:
        """把「类对象 / 短名 / 全路径名」解析成 View 类并登记。

        :raises ScopeError: 不是 View 子类、名字没登记、或全路径导入失败
            （三种失败都属于「作用域拿不到一个可用的 View」，因此统一是 ``ScopeError``；
            与 ``Scope.view(dict)`` 抛 ``ScopeError`` 的既有契约保持一致）
        """
        if isinstance(target, type):
            return self.register(target)
        if not isinstance(target, str) or not target.strip():
            raise ScopeError(
                f"View 只能是类对象或名字（str），收到 {type(target).__name__}：{target!r}"
            )
        name = target.strip()
        known = self._classes.get(name)
        if known is not None:
            return known
        return self.register(_import_view(name, known_names=self.names()))

    def get(self, target: Any) -> Optional[type]:
        """同 :meth:`resolve`，但解析不出来时返回 ``None``（不做导入）。"""
        if isinstance(target, type):
            return target if view_name(target) else None
        if isinstance(target, str):
            return self._classes.get(target.strip())
        return None

    def route_conflicts(self) -> tuple[str, ...]:
        """路由冲突自检：**两个不同的 View 声明了同一条路由模板**。

        为什么这是冲突而不是「都行」：``scope.goto(ViewCls)`` 靠 ``route`` 导航，
        而 Phase 5 的插件与 Phase 6 的迁移脚本会按路由反查页面——
        两个类抢同一条路由时，「这条路由对应哪个页面契约」就没有答案了。
        """
        groups: dict[str, list[str]] = {}
        for cls in self._classes.values():
            route = getattr(cls, "route", None)
            if route:
                groups.setdefault(str(route), []).append(cls.__name__)
        problems: list[str] = []
        for route, owners in sorted(groups.items()):
            if len(owners) > 1:
                problems.append(f"路由 {route!r} 被多个 View 声明：{sorted(owners)}")
        return tuple(problems)


def view_name(cls: Any) -> Optional[str]:
    """取一个 View 类在注册表里的名字（``name`` 类属性优先，其次类名）。

    不是 View 子类（没有 ``__locators__``）时返回 ``None``。
    """
    if not isinstance(cls, type) or not hasattr(cls, "__locators__"):
        return None
    alias = getattr(cls, "name", None)
    return str(alias) if alias else cls.__name__


def _import_view(spec: str, *, known_names: tuple[str, ...]) -> type:
    """按 ``"模块:类"`` / ``"模块.类"`` 延迟导入一个 View 类。

    这是「打破循环 import」的落点：模块之间不再互相 import，
    而是在**需要导航的那一刻**用名字把类取出来。
    """
    if ":" in spec:
        module_name, _, attr = spec.partition(":")
    else:
        module_name, _, attr = spec.rpartition(".")
    if not module_name or not attr:
        raise ScopeError(
            f"无法把 {spec!r} 解析成 View：已登记的名字是 {list(known_names)}；"
            f"跨模块引用请写成 '模块:类名'（例如 'business.views.file_space:FileListView'）"
        )
    try:
        module = importlib.import_module(module_name)
    except Exception as exc:  # noqa: BLE001 - 导入失败要给出可读原因
        raise ScopeError(
            f"按名字解析 View 时导入模块 {module_name!r} 失败：{type(exc).__name__}: {exc}"
        ) from exc
    obj = getattr(module, attr, None)
    if obj is None:
        raise ScopeError(f"模块 {module_name!r} 里没有 {attr!r}")
    if view_name(obj) is None:
        raise ScopeError(f"{module_name}:{attr} 不是 View 子类（缺少 __locators__）")
    return obj


class PageRegistry:
    """页面登记表（按打开顺序排列，并记住当前活动页）。"""

    def __init__(self) -> None:
        self._pages: list[PageHandle] = []
        self._active: Optional[PageHandle] = None

    # ── 登记 ────────────────────────────────────────────────────────────────
    def add(self, handle: PageHandle, *, activate: bool = True) -> PageHandle:
        """登记一个页面；``activate=True`` 时它成为当前页。

        **当前页已被关闭时这里刻意不自动改选**：那一步交给 :meth:`current`，
        因为只有在那里才能对「是谁把当前页关掉了」留下一条 warning。
        在这里静默换一个当前页，等于把这条线索删掉。
        """
        if not self.contains(handle):
            self._pages.append(handle)
        if activate or self._active is None:
            self._active = handle
        return handle

    def sync(self, handles: Iterable[PageHandle], *, activate_new: bool = False) -> list[PageHandle]:
        """把引擎里「当前存在的页面」全部纳入登记（含浏览器自开的新标签）。

        :param activate_new: 新发现的、且**排在当前页之后**的页面是否成为当前页
            （``Scope`` 的 ``activate_new_pages`` 策略）
        :returns: 本次**新登记且存活**的页面（顺序即引擎给出的顺序）

        两处刻意的细节：

        * 返回值只算**存活**的新页面：引擎的 ``context.pages`` 会连已关闭的页面一起返回
          （过滤是上层的事），把一个刚发现但已经被关掉的页面当成「新标签」去激活，
          会得到「activate 了不在登记表里的页面」这种自相矛盾的错误；
        * 登记表按**引擎给出的顺序**（= 打开顺序）重排：浏览器的新标签追加在末尾，
          因此「新页是否排在当前页之后」可以直接用来判断它是不是刚开出来的。
          否则「一个作用域开始时的旧页被首次发现」也会被当成新标签，
          把当前页从用户选好的那一页上抢走。
        """
        before = list(self._pages)
        ordered = [self.add(handle, activate=False) for handle in handles]
        # 按引擎顺序重排（引擎的 pages 顺序 = 打开顺序；不在本次列表里的保留在末尾）
        moved = [handle for handle in ordered if any(handle is item for item in self._pages)]
        tail = [handle for handle in self._pages if not any(handle is item for item in moved)]
        self._pages = moved + tail
        self._prune()
        added = [
            handle for handle in self._pages if not any(handle is old for old in before)
        ]
        if activate_new and added:
            active_index = self._index_in_pages(self._active)
            candidates = [
                handle for handle in added if self._index_in_pages(handle) > active_index
            ]
            if candidates:
                self._active = candidates[-1]
        return added

    def _index_in_pages(self, handle: Optional[PageHandle]) -> int:
        """页面在当前登记顺序中的下标；不在（或已关闭）时返回 ``-1``。"""
        if handle is None:
            return -1
        for index, existing in enumerate(self._pages):
            if existing is handle:
                return index
        return -1

    def clear(self) -> None:
        """清空登记（**只清状态，不关页面**：关页面由 context 负责）。"""
        self._pages.clear()
        self._active = None

    def _prune(self) -> None:
        """剔除已关闭的页面（保留顺序）。"""
        self._pages = [handle for handle in self._pages if not handle.is_closed()]

    # ── 查询 ────────────────────────────────────────────────────────────────
    def contains(self, handle: PageHandle) -> bool:
        """页面是否已登记。"""
        return any(existing is handle for existing in self._pages)

    def index_of(self, handle: PageHandle) -> int:
        """页面在存活列表中的下标；不存在时抛 :class:`~ui_ops.errors.ScopeError`。"""
        alive = self.alive()
        for index, existing in enumerate(alive):
            if existing is handle:
                return index
        raise ScopeError("该页面不在本作用域内（可能已被关闭）", url=_safe_url(handle))

    def alive(self) -> list[PageHandle]:
        """存活页面（按打开顺序）。"""
        self._prune()
        return list(self._pages)

    def snapshot(self) -> list[PageHandle]:
        """已知页面的**快照**（不剔除已关闭的，也不触发任何引擎调用）。

        用途是「泵」：在读取引擎缓存**之前**，对上一轮已知的页面各做一次廉价引擎往返，
        把积压的事件派发掉（同步 API 的事件派发只在引擎调用期间发生，见
        :mod:`ui_ops.polling` 的模块文档）。这里必须用不碰引擎的快照，
        否则「先泵、后读」的顺序会被 :meth:`alive` 里的 ``is_closed()`` 打乱。
        """
        return list(self._pages)

    def current(self) -> PageHandle:
        """当前活动页；没有任何存活页时抛 :class:`~ui_ops.errors.ScopeError`。

        活动页已被关闭时**回退到最后一个存活页并 warning**：回退本身是必要的兜底
        （否则一个被关掉的标签会让整个作用域不可用），但「是谁把当前页关掉了」必须留下痕迹。
        """
        if self._active is not None and not self._active.is_closed():
            return self._active
        alive = self.alive()
        if not alive:
            raise ScopeError("当前作用域没有存活页面；请先 scope.new_page() 或 scope.goto(...)")
        if self._active is not None:
            logging.getLogger(_LOG).warning(
                "当前活动页已关闭，自动回退到最后一页：%s → %s（存活 %d 页）",
                _safe_url(self._active),
                _safe_url(alive[-1]),
                len(alive),
            )
        self._active = alive[-1]
        return self._active

    def active(self) -> Optional[PageHandle]:
        """当前活动页（**不做回退、不报错**）；没有存活页时返回 ``None``。"""
        if self._active is not None and not self._active.is_closed():
            return self._active
        return None

    def find(self, predicate: Callable[[PageHandle], bool]) -> Optional[PageHandle]:
        """按条件找第一个存活页面（`activate_by_url` / `activate_by_title` 用）。"""
        for handle in self.alive():
            if predicate(handle):
                return handle
        return None

    def activate(self, target: Union[int, PageHandle], *, bring_to_front: bool = True) -> PageHandle:
        """切换当前页：接受下标（含负数）或页面句柄。

        :raises IndexError: 下标越界（这是索引操作的语义，调用方可以直接 ``except`` 它）
        :raises ScopeError: 传进来的页面不属于本作用域，或传了不支持的类型
        """
        alive = self.alive()
        if isinstance(target, bool):  # bool 是 int 的子类：先拦住这个陷阱
            raise ScopeError(f"activate 只接受下标或 PageHandle，收到 {target!r}")
        if isinstance(target, int):
            if not alive:
                raise ScopeError("当前作用域没有存活页面，无法切换")
            try:
                handle = alive[target]
            except IndexError:
                raise IndexError(
                    f"页面下标 {target} 越界：当前存活 {len(alive)} 个页面"
                ) from None
        elif isinstance(target, PageHandle):
            self.index_of(target)  # 校验归属
            handle = target
        else:
            raise ScopeError(f"activate 只接受下标或 PageHandle，收到 {type(target).__name__}")

        self._active = handle
        if bring_to_front:
            handle.bring_to_front()
        return handle

    def activate_last(self, *, bring_to_front: bool = True) -> PageHandle:
        """切换到最后一个存活页面（新标签通常在末尾）。"""
        return self.activate(-1, bring_to_front=bring_to_front)

    def urls(self) -> list[Optional[str]]:
        """所有存活页面的 URL（诊断与证据用）。

        元素是 ``Optional[str]``：读不到 URL 的页面返回 ``None``（见 :func:`_safe_url`），
        **不过滤也不替换成空串**——诊断的价值在于「第几个页面对应哪个 URL」，
        丢掉条目或抹成 ``""`` 会让这条信息失真。列表长度恒等于 :meth:`alive` 的长度。
        """
        return [_safe_url(handle) for handle in self.alive()]

    def titles(self) -> list[Optional[str]]:
        """所有存活页面的标题（读标题是一次真实引擎往返，仅用于诊断与失败消息）。

        元素为 ``None`` 的理由同 :meth:`urls`（见 :func:`_safe_title`），长度恒等于 :meth:`alive`。
        """
        return [_safe_title(handle) for handle in self.alive()]

    # ── 关闭 ────────────────────────────────────────────────────────────────
    def close_current(self) -> int:
        """关闭当前页；返回关闭的页面数（没有存活页时是 0，不报错）。

        与旧包「遍历 ``context.pages`` 手工关」的区别：这里只关**当前页**，
        而且关完立刻剔除登记，绝不留悬垂引用。
        """
        active = self.active()
        if active is None:
            alive = self.alive()
            if not alive:
                return 0
            active = alive[-1]
        active.close()
        self._prune()
        return 1

    def close_others(self) -> int:
        """关闭除当前页以外的全部页面，返回关闭的数量。"""
        current = self.current()
        closed = 0
        for handle in self.alive():
            if handle is not current:
                handle.close()
                closed += 1
        self._prune()
        return closed

    # ── 协议 ────────────────────────────────────────────────────────────────
    def __len__(self) -> int:
        return len(self.alive())

    def __iter__(self) -> Iterator[PageHandle]:
        return iter(self.alive())

    def __repr__(self) -> str:  # noqa: D105 - 诊断用
        return f"<PageRegistry {self.urls()!r} active={_safe_url(self._active)}>"


def _safe_url(handle: Optional[PageHandle]) -> Optional[str]:
    """读 URL；已关闭的页面返回 ``None`` 而不是抛异常（诊断路径不许再出错）。"""
    if handle is None:
        return None
    try:
        return handle.url()
    except Exception:  # noqa: BLE001 - 诊断增强
        return None


def _safe_title(handle: Optional[PageHandle]) -> Optional[str]:
    """读标题；失败返回 ``None``（诊断路径不许再出错）。"""
    if handle is None:
        return None
    try:
        return handle.title()
    except Exception:  # noqa: BLE001 - 诊断增强
        return None


# ── 跨层查找：context → Scope，page/View → Scope ──────────────────────────────
def scope_for(context: Any) -> Any:
    """返回拥有该 context 的作用域（同一个 context 永远返回同一个实例）。

    **实现方式的取舍（任务 3.12 要求先验证弱引用可行性）**：本实现既不用
    ``WeakKeyDictionary`` 也不用 ``id()`` 映射，而是**把作用域绑在 context 对象上**
    （``Context.bind_scope`` / ``Context.scope``）。三条理由：

    1. 全包禁止**模块级可变全局**（``tests/test_architecture.py`` 用 AST + 运行时双重守护），
       而弱引用字典只要放在模块层就正是「模块级可变容器」——这条约束直接否决了
       ``WeakKeyDictionary`` 方案；
    2. 生命周期本来就是绑死的：context 由作用域创建与关闭，``Context.close()`` 会解绑，
       ``Scope.close_own()`` 也会解绑。不需要「靠弱引用自动回收」这层兜底；
    3. 一个 context 只可能有一个作用域（``Engine`` 保证一一对应），
       用 ``id()`` 映射只会引入「id 被复用」这个经典陷阱，没有任何收益。

    弱引用可行性本身在本机实测记录在 ``PHASE3_FINDINGS.md``（结论：可用，但不需要）。
    绑定的代价是 engine 多了一个 opaque 字段，收益是不引入任何共享状态。
    """
    scope = getattr(context, "scope", None)
    if scope is None:
        raise ScopeError(
            "该 context 没有绑定的作用域（可能已被关闭，或它不是 Scope.open() 创建的）"
        )
    return scope


def to_scope(target: Any) -> Any:
    """把「页面 / View / Element / 作用域本身」统一成作用域对象。

    * :class:`Scope` → 它自己；
    * ``PageHandle`` → 它的 ``context`` 所绑定的作用域；
    * ``View`` / ``Element``（任何带 ``.scope`` 的对象）→ ``.scope``。

    :raises ScopeError: 目标类型不受支持，或它的 context 没有绑定作用域
    """
    from .scope import Scope  # 局部导入：避免 registry ↔ scope 的模块级环形依赖

    if isinstance(target, Scope):
        return target
    inner = getattr(target, "scope", None)
    if isinstance(inner, Scope):
        return inner
    context = getattr(target, "context", None)
    if context is not None:
        return scope_for(context)
    raise ScopeError(
        f"to_scope 只接受 Scope / PageHandle / View / Element，收到 {type(target).__name__}"
    )

