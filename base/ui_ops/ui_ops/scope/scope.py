"""Scope：页面与身份的唯一权威。

设计依据：``doc/architecture/03-core-concepts.md`` 第二节、
``doc/architecture/05-lifecycle-and-scope.md`` 第五节，
以及 ``base/ui_ops/PHASE2_FINDINGS.md`` 第零节（同步 API 的派发窗口）。

职责边界：

* 决定「当前页是谁」——唯一权威，其余对象只读解析（:mod:`ui_ops.scope.registry`）；
* 管理页面生命周期：创建、激活（下标 / 对象 / URL / 标题）、关闭；
* 管理身份：``identity`` 读写与 :meth:`Scope.login`；
* 提供导航入口：``goto``（按 View 的 route）/ ``goto_url``（裸路由，迁移期）/
  ``expect_view`` / ``view``，以及浏览器动作 ``reload`` / ``go_back`` / ``go_forward``；
* 提供浏览器存储入口：``local_storage`` / ``session_storage`` / ``clear_storage``；
* 提供五个等待出口：``track`` / ``settle`` / ``pause`` / ``retry`` / ``idle``（外加 ``expect_download``）。
  **选哪个**见 :mod:`ui_ops.scope.waits` 的「等待出口四问」，以及其中「``retry`` 的反例」一节——
  非幂等动作（登录 / 提交 / 删除）禁止重试。

**本文件只放「谁是当前页」与「作用域如何建立 / 释放」**；其余职责按 mixin 拆开：

=================== ==========================================================
mixin               内容
=================== ==========================================================
:class:`NavMixin`   路由解析、导航、浏览器历史动作、``absolute``
:class:`WaitsMixin` 五个等待出口、事件订阅、``retry``、``pause``、下载
:class:`StorageMixin` ``localStorage`` / ``sessionStorage``
:class:`KeyboardMixin` 全局键盘：快捷键、Tab 顺序、按住/松开
:class:`CaptchaMixin` 验证码：截图 → 识别 → 填入（**图像识别，不对抗风控**）
:class:`EvidenceMixin` 报告后端、步骤栈、软断言、网络记录、``capture``
=================== ==========================================================

**为什么是 mixin 而不是组合**：组合会把 ``scope.goto(View)`` 变成 ``scope.nav.goto(View)``，
改变公共 API——而迁移期 432 处旧代码按 ``scope.xxx`` 书写，公共 API 也有测试逐字钉住。
mixin 让**调用点一个字都不用改**，同时把 912 行的单体拆成可单独阅读的职责文件。

**Phase 3 的四条关键决策**（都写在这里，因为它们决定了上层怎么写）:

1. **``alive_pages`` 读取前补一次廉价引擎往返**（任务 3.8 的二选一）。
   同步 API 的事件派发与本地状态刷新只发生在引擎调用期间：一次开新标签的动作之后，
   ``context.pages`` 这份客户端缓存可能还没包含新页。因此 :meth:`Scope.alive_pages` 与
   :attr:`Scope.page` 都先 :meth:`Scope._pump`（对上一轮已知页面各调一次 ``is_closed()``），
   **再**读引擎缓存。局限也写明：一个已知页面都没有时泵不到任何东西，
   那种场景用 :meth:`Scope.expect_view`。
2. **``settle`` 的谓词求值前由框架自己泵一次**（见 :meth:`WaitsMixin.settle`）。
   于是「谓词只读本地缓存」不再会永远看到旧值，而「谓词包含引擎往返」仍是最推荐的写法。
3. **「等一个新页面出现」用 :meth:`Scope.expect_view`，不是 ``settle``**——
   前者是阻塞式等待事件（Phase 2 实测 0.06 秒拿到新页，且是唯一能等到事件的方式）。
4. **``close_own(owner)`` 只释放自己那一层**，``owner`` 是实例唯一标识（``scope#N``）；
   传层名 ``"scope"`` 会被直接拒绝（两个作用域互相关闭是 Phase 1 踩过的坑）。

取证与报告由 :meth:`EvidenceMixin.capture` 作为入口，采集实现全在 :mod:`ui_ops.evidence`
（Phase 4 已完成；「何时取证」在 evidence mixin，「怎么采」在证据层）。
"""

from __future__ import annotations

import itertools
import logging
from typing import TYPE_CHECKING, Any, Callable, ClassVar, Optional, Union

from ..engine.context import Context
from ..engine.page import PageHandle
from ..errors import ConfigError, ScopeError, TimeoutExceeded
from ..evidence.reporter import NullReporter, Reporter
from ..polling import poll_until
from . import retry as retry_lib
from .captcha import CaptchaMixin
from .evidence import EvidenceMixin
from .keyboard import KeyboardMixin
from .nav import NavMixin
from .registry import PageRegistry, ViewRegistry
from .storage import StorageMixin
from .waits import PauseRecord, WaitsMixin

if TYPE_CHECKING:  # 仅静态分析可见：这几个名字只出现在返回标注里，运行期不需要
    from ..engine.engine import Engine
    from ..engine.options import Timeouts
    from ..ui.view import View

_LOG = "ui_ops.scope"

#: 登录契约要求的定位器名（业务侧的 LoginView 必须声明它们）
_LOGIN_FIELDS: tuple[str, ...] = ("username", "password", "submit")

#: 六个 mixin 的 TYPE_CHECKING **宿主契约**汇总（按各 mixin 声明逐条登记：
#: nav / waits / storage / keyboard / captcha / evidence，见各文件 ``if TYPE_CHECKING:`` 块）。
#: ``(名字, 种类)`` 二元组，三种核验方式刻意不同：
#:
#: * ``"property"``——宿主侧的 property（公开名）。查**类**而不查实例：
#:   ``hasattr(实例)`` 会真的执行 property，在没有页面时读 ``page`` 会把
#:   「校验」本身变成一次页面读取事故；
#: * ``"method"``——宿主侧的方法。同样查类（方法本来就在类上）；
#: * ``"attribute"``——``__init__`` 必须就位的普通实例属性（下划线名）。查**实例字典**
#:   （类上不存在，查类恒假）。
#:
#: 这是「散文 + TYPE_CHECKING」软契约的运行期防线：谁往 ``Scope`` 挂新 mixin、
#: 或重构 ``__init__`` 时漏配一个属性，构造当场即报，而不是让调用方在很远的地方
#: 撞 ``AttributeError``。新增 mixin 契约成员时**必须同步更新本清单**（有测试钉住）。
HOST_CONTRACT: tuple[tuple[str, str], ...] = (
    # nav.py：page / timeouts / base_url（property）+ 四个宿主方法
    ("page", "property"),
    ("timeouts", "property"),
    ("base_url", "property"),
    ("_refresh", "method"),
    ("flush_soft", "method"),
    ("resolve_view", "method"),
    ("view", "method"),
    # waits.py：page / timeouts / context（property）+ 三个实例属性 + _pump
    ("context", "property"),
    ("_listeners", "attribute"),
    ("_retry_records", "attribute"),
    ("_pause_records", "attribute"),
    ("_pump", "method"),
    # storage.py / keyboard.py / captcha.py：page（property）
    # evidence.py：context（property）+ 三个实例属性
    ("_reporter", "attribute"),
    ("_steps", "attribute"),
    ("_soft", "attribute"),
)

__all__ = ["Scope", "PauseRecord"]


class Scope(NavMixin, WaitsMixin, StorageMixin, KeyboardMixin, CaptchaMixin, EvidenceMixin):
    """一个 BrowserContext 内的页面与身份上下文。

    能力由六个 mixin 提供（见模块文档的表格）；本类只实现
    **当前页权威**、**页面生命周期**、**身份**、**View 解析**与**释放**。
    """

    #: 本层在资源栈里的**层名**。注意它**不是** owner：owner 必须是实例唯一标识
    #: （``scope#N``），用层名会让两个作用域互相关闭。
    LAYER: ClassVar[str] = "scope"

    #: 实例序号：给「独立构造（没有 Engine、也没有 context owner 可用）」的 Scope 一个唯一 owner。
    #: **类属性**而不是模块级全局，因此不属于架构测试禁止的「模块级可变全局」。
    _instance_seq: ClassVar[itertools.count] = itertools.count(1)

    def __init__(
        self,
        context: Context,
        *,
        engine: Any = None,
        identity: Optional[str] = None,
        base_url: Optional[str] = None,
        owner: Optional[str] = None,
        activate_new_pages: bool = True,
    ) -> None:
        self._context = context
        self._engine = engine
        self._identity = identity
        self._base_url = base_url
        self._owner = owner or context.owner or f"{self.LAYER}#{next(Scope._instance_seq)}"
        self._activate_new_pages = bool(activate_new_pages)
        self._registry = PageRegistry()
        self._retry_records: list[retry_lib.RetryTrace] = []
        self._pause_records: list[PauseRecord] = []
        self._listeners: list[Callable[[], None]] = []
        self._closed = False
        # ── Phase 4：报告、步骤栈、软断言、View 注册表 ──────────────────────────
        # 这些都是**实例状态**：报告后端不是全局单例，两个作用域可以各用各的后端
        # （架构约束 3：没有模块级可变全局）。
        self._reporter: Reporter = NullReporter()
        self._steps: list[str] = []
        self._soft: Any = None
        self._views = ViewRegistry()
        # 把自己绑到 context 上：`scope_for(context)` 因此不需要任何模块级注册表
        # （全包禁止模块级可变全局，弱引用字典也属于其中）。
        context.bind_scope(self)
        # 构造完成的当场，把六个 mixin 的 TYPE_CHECKING 宿主契约核验一遍（一次性，廉价）。
        self._check_host_contract()

    def _check_host_contract(self) -> None:
        """核验 :data:`HOST_CONTRACT` 清单里的宿主成员全部就位，缺失即 :class:`ScopeError`。

        mixin 是「散文 + TYPE_CHECKING」的软契约：声明只在静态检查器里可见，运行期零痕迹。
        谁往 ``Scope`` 挂新 mixin、或重构 ``__init__`` 时漏掉一个属性，静态检查器拦不住
        运行期——这道一次性校验在构造当场把契约过一遍，**缺谁就把谁列出来**，
        而不是让调用方在很远的地方撞 ``AttributeError``。
        三种成员的核验方式见 :data:`HOST_CONTRACT` 的注释（property/method 查类，
        attribute 查实例字典——``hasattr(实例)`` 会执行 property，不能用于校验）。
        """
        cls = type(self)
        missing = [
            name
            for name, kind in HOST_CONTRACT
            if (name not in self.__dict__ if kind == "attribute" else not hasattr(cls, name))
        ]
        if missing:
            raise ScopeError(
                "Scope 宿主契约不完整：以下 mixin（TYPE_CHECKING 块）声明的宿主成员不存在："
                + "、".join(missing)
                + "。请对照 ui_ops/scope/ 各 mixin 的 TYPE_CHECKING 块检查 __init__ 是否漏配，"
                "或同步更新 ui_ops/scope/scope.py 的 HOST_CONTRACT 清单。"
            )

    @classmethod
    def open(
        cls,
        engine: "Engine",
        *,
        identity: Optional[str] = None,
        base_url: Optional[str] = None,
        activate: bool = True,
        activate_new_pages: bool = True,
        **context_overrides: Any,
    ) -> "Scope":
        """建一个新 context 并把它包成一个作用域（**框架的主入口**）。

        :param engine: 提供 context 的引擎
        :param identity: 身份标识（写进证据，便于多身份用例区分）
        :param base_url: 导航基址；``None`` 时取引擎的 ``base_url``
        :param activate: 是否立刻建一个初始页面（``False`` 时由调用方自己开）
        :param activate_new_pages: 新出现的页面是否自动成为当前页（``Scope`` 的策略，默认是）

        为什么是 ``Scope.open(engine)`` 而不是 ``engine.new_scope()``：
        作用域是**用**引擎的东西，引擎不该认识作用域。旧写法把工厂放在 ``Engine`` 上，
        于是 ``engine`` 需要 import ``scope``，而 ``scope`` 顶层就 import ``engine``——
        一个 ``engine → scope → engine`` 的循环，只能靠「把 import 写进函数体」藏起来。
        把 import 写进函数体不消除依赖，只隐藏它（``01-current-state.md`` §2.2 判定旧包
        「依赖方向画错了」用的正是这条判据）。工厂移到这里之后：循环消失，返回类型
        也从 ``Any`` 变成真实的 ``Scope``。架构测试守护这条方向。
        """
        context = engine.new_context(**context_overrides)
        scope = cls(
            context,
            engine=engine,
            identity=identity,
            base_url=base_url if base_url is not None else engine.options.base_url,
            # owner 取 context 的唯一标识（``scope#N``）：作用域的释放守卫与资源栈用的是同一个
            # 名字，避免出现「一个对象两个 id」这种最容易写错的地方。
            owner=context.owner,
            activate_new_pages=activate_new_pages,
        )
        if activate:
            scope.ensure_page()
        return scope

    # ── 观测 ────────────────────────────────────────────────────────────────
    @property
    def context(self) -> Context:
        """底层 context 句柄。"""
        return self._context

    @property
    def engine(self) -> Optional["Engine"]:
        """创建本作用域的引擎（可能为 ``None``，例如测试里直接构造 Context）。"""
        return self._engine

    @property
    def owner(self) -> str:
        """本作用域在资源栈里的唯一归属名（形如 ``scope#1``）。"""
        return self._owner

    @property
    def identity(self) -> Optional[str]:
        """当前身份标识，用于日志与证据标注（可写：多身份用例里需要标注「现在是哪个账号」）。"""
        return self._identity

    @identity.setter
    def identity(self, value: Optional[str]) -> None:
        self._identity = value

    @property
    def base_url(self) -> Optional[str]:
        """导航基址。"""
        return self._base_url

    @property
    def timeouts(self) -> "Timeouts":
        """本作用域的超时配置（唯一时间事实源，单位秒）。"""
        return self._context.timeouts

    @property
    def activate_new_pages(self) -> bool:
        """新出现的页面是否自动成为当前页（默认 ``True``）。

        覆盖两种「新页面」：:meth:`new_page` 显式开的标签，以及浏览器自己开的
        （``target=_blank`` / ``window.open``）被 :meth:`_refresh` 发现的标签。
        关掉它（``activate_new_pages=False``）适用于「后台批量开标签、当前页不许漂移」的场景。
        注意 :meth:`expect_view` 的 ``activate=`` 参数优先于本策略。
        """
        return self._activate_new_pages

    @property
    def closed(self) -> bool:
        """本作用域是否已释放。"""
        return self._closed

    @property
    def page(self) -> PageHandle:
        """当前活动页。

        * 活动页存活 → 返回它；
        * 活动页已关闭 → 回退到最后一个存活页，并记 warning（见 :class:`PageRegistry`）；
        * 没有任何存活页 → 抛 :class:`~ui_ops.errors.ScopeError`。

        读取前会先补一次廉价引擎往返（Phase 3 的决策 1），因此「刚开的新标签」
        不会因为客户端缓存陈旧而看不见。
        """
        self._refresh()
        return self._registry.current()

    @property
    def alive_pages(self) -> list[PageHandle]:
        """存活页面列表（过滤已关闭的）。

        **读取前补一次廉价引擎往返**（Phase 3 决策 1）：同步 API 的事件派发只在引擎调用期间
        发生，所以直接在纯 Python 代码里读客户端缓存可能看不到刚打开的新标签。
        代价是每次访问多一次 ``is_closed()`` 往返（毫秒级），换来的是「不会看到冻结的世界」。
        """
        self._refresh()
        return self._registry.alive()

    @property
    def retry_records(self) -> tuple[retry_lib.RetryTrace, ...]:
        """本作用域内全部 ``retry`` 轨迹（成功也记：让高频重试暴露出来）。"""
        return tuple(self._retry_records)

    @property
    def pauses(self) -> tuple[PauseRecord, ...]:
        """本作用域内全部显式延迟的审计记录。"""
        return tuple(self._pause_records)

    # ── 页面生命周期 ────────────────────────────────────────────────────────
    def ensure_page(self) -> PageHandle:
        """保证至少有一个存活页面，并返回它。"""
        alive = self.alive_pages
        if alive:
            return self._registry.current()
        return self._registry.add(self._context.new_page(), activate=True)

    def new_page(self, *, activate: Optional[bool] = None) -> "Scope":
        """在同一身份下开一个新标签；返回 ``self`` 以保持链式。

        开之前先 :meth:`_refresh` 一次：否则登记表里可能还没有「当前页」这个概念，
        ``activate=False``（不激活新标签）就无从谈起——新标签会顺理成章地成为第一页。

        :param activate: 新标签是否成为当前页；``None`` 表示按 :attr:`activate_new_pages` 策略
        """
        do_activate = self._should_activate(activate)
        self._refresh()
        handle = self._context.new_page()
        self._registry.add(handle, activate=do_activate)
        if do_activate:
            handle.bring_to_front()
        return self

    def new_scope(
        self,
        *,
        identity: Optional[str] = None,
        base_url: Optional[str] = None,
        activate_new_pages: Optional[bool] = None,
        **context_overrides: Any,
    ) -> "Scope":
        """开一个全新的 context（cookies / storage 完全独立的多身份场景）。

        与 :meth:`new_page` 的区别：新标签共享 cookies（多身份会互相影响），
        新 context 才是真隔离。仅当本作用域是由 ``Engine`` 创建时才可用。
        """
        if self._engine is None:
            raise ScopeError(
                "本作用域不是由 Engine 创建的，无法派生新作用域；请用 Scope.open(engine)"
            )
        return Scope.open(
            self._engine,
            identity=identity if identity is not None else self._identity,
            base_url=base_url if base_url is not None else self._base_url,
            activate_new_pages=(
                self._activate_new_pages if activate_new_pages is None else activate_new_pages
            ),
            **context_overrides,
        )

    def activate(self, target: Union[int, PageHandle], *, bring_to_front: bool = True) -> "Scope":
        """切换当前页：接受下标（含负数）或页面句柄。

        :raises IndexError: 下标越界
        :raises ScopeError: 页面不属于本作用域 / 类型不支持 / 没有存活页
        """
        self._refresh()
        self._registry.activate(target, bring_to_front=bring_to_front)
        return self

    def activate_last(self, *, bring_to_front: bool = True) -> "Scope":
        """切换到最后一个存活页面（浏览器开的新标签通常在末尾）。"""
        self._refresh()
        self._registry.activate_last(bring_to_front=bring_to_front)
        return self

    def activate_by_url(self, fragment: str, *, bring_to_front: bool = True) -> "Scope":
        """按 URL 片段切换当前页（``"slice2.html"`` 这类可读片段即可）。

        :raises ScopeError: 没有任何存活页面的 URL 含该片段（消息里列出全部 URL）
        """
        self._refresh()
        if not fragment:
            raise ScopeError("activate_by_url 需要一个非空的 URL 片段")
        handle = self._registry.find(lambda page: fragment in (_handle_url(page) or ""))
        if handle is None:
            raise ScopeError(
                f"没有页面的 URL 含 {fragment!r}；当前存活页面：{self._registry.urls()}"
            )
        self._registry.activate(handle, bring_to_front=bring_to_front)
        return self

    def activate_by_title(self, fragment: str, *, bring_to_front: bool = True) -> "Scope":
        """按标题片段切换当前页（读标题是一次真实引擎往返）。

        :raises ScopeError: 没有任何存活页面的标题含该片段（消息里列出全部标题）
        """
        self._refresh()
        if not fragment:
            raise ScopeError("activate_by_title 需要一个非空的标题片段")
        handle = self._registry.find(lambda page: fragment in (_handle_title(page) or ""))
        if handle is None:
            raise ScopeError(
                f"没有页面的标题含 {fragment!r}；当前存活页面标题：{self._registry.titles()}"
            )
        self._registry.activate(handle, bring_to_front=bring_to_front)
        return self

    def close_current(self) -> "Scope":
        """关闭当前页（没有存活页时什么都不做，不报错）。"""
        self._registry.close_current()
        return self

    def close_others(self) -> int:
        """关闭除当前页以外的全部页面，返回关闭的数量（替代手工遍历 ``context.pages[:-1]``）。"""
        return self._registry.close_others()

    # ── View 解析与页面等待 ─────────────────────────────────────────────────
    @property
    def view_registry(self) -> ViewRegistry:
        """本作用域的 View 注册表（按类 / 按名字解析，**没有模块级注册表**）。"""
        return self._views

    def resolve_view(self, target: Any) -> type:
        """把「View 类 / 名字 / '模块:类名'」解析成 View 类。

        名字走 :class:`~ui_ops.scope.registry.ViewRegistry`：本作用域里用过（或显式登记）
        的类按类名解析；跨模块的全路径**延迟到此刻才 import**。这正是
        ``View.next("business.views:MixshareView")`` 能打破循环 import 的原因。
        """
        return self._views.resolve(target)

    def view(self, view_cls: type) -> "View":
        """在当前页上取一个 View 实例，**不做导航**。"""
        resolved = self.resolve_view(view_cls)
        return resolved(self)

    def expect_view(
        self,
        view_cls: type,
        *,
        action: Optional[Callable[[], Any]] = None,
        activate: Optional[bool] = None,
        timeout: Optional[float] = None,
        route_timeout: Optional[float] = None,
    ) -> "View":
        """等待新页面出现（例如点击后开新标签）并返回它的 View。

        判据是**两步、两个独立超时**（任务表的风险应对）：

        1. ``context.expect_page(action)``——阻塞式等待 ``page`` 事件（这是唯一能等到
           事件的方式，Phase 2 实测 0.06 秒拿到新页）；
        2. 若 ``view_cls.route`` 有**静态前缀**，再等该页 URL 含此前缀——
           避免「页面刚创建、URL 还是 ``about:blank``」时就把 View 交出去。

        :param action: 触发新页面的动作；省略时等待「已经打开的另一个页面」
            （内部走 ``settle``：同步 API 里纯 sleep 轮询永远看不到新页，
            必须由框架补一次引擎往返，见 :meth:`_wait_for_extra_page`）
        :param activate: 新页面是否成为当前页；``None`` 表示按 :attr:`activate_new_pages` 策略
        """
        if action is not None:
            handle = self._context.expect_page(action, timeout=timeout)
        else:
            handle = self._wait_for_extra_page(timeout)
        do_activate = self._should_activate(activate)
        self._registry.add(handle, activate=do_activate)
        if do_activate:
            handle.bring_to_front()
        self._await_route(handle, view_cls, route_timeout)
        return self.view(view_cls)

    # ── 身份 ────────────────────────────────────────────────────────────────
    def login(
        self,
        user: str,
        password: str,
        *,
        view_cls: Optional[type] = None,
        home_view: Optional[type] = None,
        new_page: bool = False,
        new_context: bool = False,
        timeout: Optional[float] = None,
    ) -> Union["View", "Scope"]:
        """登录并把身份记到本作用域（``identity``）。

        **框架不认识任何产品的登录页**（那是业务层的事），因此登录契约由使用方用两个 View 声明：

        * ``view_cls``：登录页 View，必须声明 ``username`` / ``password`` / ``submit``
          三个定位器（缺哪个就报哪个，绝不静默跳过某一步）；
        * ``home_view``：可选，登录成功后要等待并返回的 View（有 ``route`` 时按其静态前缀等 URL）。

        :param new_page: 在**新标签**里登录（同一 context，多身份会共享 cookies）
        :param new_context: 在**全新 context**（真隔离）里登录；与 ``new_page`` 互斥。
            此时返回的仍然是一个 View，但它的 ``.scope`` 是**那个新作用域**——
            因此调用方既拿到了首页，也没有丢掉新的页面权威
            （``home = scope.login(..., new_context=True); home.scope``）。
        :returns: ``home_view`` 的实例（未给 ``home_view`` 时返回登录所在的作用域，便于链式）

        :raises ConfigError: 未给 ``view_cls``、登录 View 缺定位器、``new_page`` 与
            ``new_context`` 同时为真
        """
        from ..adapter import waits as adapter_waits
        from ..adapter.translate import OpContext

        if new_page and new_context:
            raise ConfigError("login 的 new_page 与 new_context 互斥：一个要新标签，一个要新 context")
        if view_cls is None:
            raise ConfigError(
                "login 需要显式给出登录页 View（框架不知道你们的登录页长什么样）；"
                "该 View 必须声明 username / password / submit 三个定位器"
            )
        missing = [name for name in _LOGIN_FIELDS if not hasattr(view_cls, name)]
        if missing:
            raise ConfigError(
                f"{view_cls.__name__} 缺少登录契约要求的定位器 {missing}；"
                f"可用的是 {list(getattr(view_cls, '__locators__', ()))}"
            )

        target = self
        if new_context:
            target = self.new_scope(identity=user)
        elif new_page:
            target.new_page(activate=True)

        # 这里必须是 ``Any``，而且是有理由的 ``Any``：``username`` / ``password`` / ``submit``
        # 三个定位器由**使用方的业务 LoginView 子类**声明，框架的基类 ``View`` 上并不存在它们
        # （框架不认识任何产品的登录页）。上面的 ``_LOGIN_FIELDS`` + hasattr 就是那条契约的
        # **运行期**校验——静态类型在这里确实无从得知，收窄成 ``View`` 只会制造假错误。
        login_view: Any = (
            target.goto(view_cls) if getattr(view_cls, "route", None) else target.view(view_cls)
        )
        login_view.username.fill(user)
        login_view.password.fill(password)
        login_view.submit.click()
        target.identity = user

        if home_view is None:
            return target
        marker = _route_marker(getattr(home_view, "route", None))
        if marker:
            effective = target.timeouts.navigation if timeout is None else timeout
            adapter_waits.wait_for_url(
                target.page,
                OpContext(
                    action="login",
                    selector=f"url~{marker}",
                    url=_safe_url(target) or "",
                    timeout=effective,
                ),
                lambda url: marker in url,
            )
        return target.view(home_view)

    # ── 释放与注销 ──────────────────────────────────────────────────────────
    def close_own(self, owner: str) -> int:
        """只释放属于 ``owner`` 的这一层登记。

        :param owner: 必须是**本实例**的 owner（:attr:`owner`，形如 ``scope#1``）
        :returns: 释放掉的登记条数（事件监听器 + 已登记页面）
        :raises ScopeError: ``owner`` 与本作用域不符（例如传了层名 ``"scope"``）

        为什么必须有这个守卫：Phase 1 用层名字面量 ``"scope"`` 当 owner，
        于是同一个 Engine 下的第二个作用域会把第一个的资源一起关掉。
        owner 的唯一性从结构上消除这件事，而守卫保证「写错了会报错」而不是静默关错对象。
        """
        if owner != self._owner:
            raise ScopeError(
                f"close_own 只允许释放自己的那一层：本作用域 owner={self._owner!r}，"
                f"收到 {owner!r}。用层名（如 {self.LAYER!r}）会让两个作用域互相关闭。"
            )
        if self._closed:
            return 0
        self._closed = True

        released = 0
        for unsubscribe in tuple(self._listeners):
            try:
                unsubscribe()
                released += 1
            except Exception as exc:  # noqa: BLE001 - 释放阶段吞掉一切
                logging.getLogger(_LOG).warning("退订事件监听器失败（已忽略）：%s", exc)
        self._listeners.clear()

        released += len(self._registry.snapshot())
        self._registry.clear()

        self._context.unbind_scope(self)
        self._context.close()
        return released

    def close(self) -> None:
        """关闭本作用域：退订监听器 → 释放 context 及其全部页面（幂等）。"""
        self.close_own(self._owner)

    def __enter__(self) -> "Scope":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        """关闭作用域，并在**用例正常结束时汇总软断言**。

        软断言（``check.soft``）刻意不在失败当场抛：它收集失败、让用例继续跑完，
        再在结束点统一汇报（与 Playwright 的 ``expect.soft`` 同一语义）。
        这个「结束点」有两处，本方法是**不依赖 pytest 的那一处**：

        * 用例正常结束 → 这里抛一条汇总的 ``ExpectationError``（含全部失败消息），
          pytest 会把它报成该用例的 teardown error；
        * 用例本身已经失败（``exc_type is not None``）→ **绝不覆盖原始异常**，
          只把软断言失败记进报告（那种场景下原始失败才是要查的东西）。
        """
        self.close()
        if exc_type is None:
            self.soft.raise_if_any(context=f"作用域 {self._owner} 结束时")
        else:
            self.soft.report(self.reporter)
        return False

    # ── 内部 ────────────────────────────────────────────────────────────────
    def _should_activate(self, activate: Optional[bool]) -> bool:
        """``activate=None`` 时按策略决定；显式传入的值优先。"""
        return self._activate_new_pages if activate is None else bool(activate)

    def _refresh(self) -> None:
        """① 先泵一次引擎往返 → ② 再读引擎的页面缓存 → ③ 登记新页、剔除已关闭的页。

        顺序不能颠倒：读缓存（``context.pages``）本身不是引擎往返（它是客户端侧由事件维护的
        列表），先读就会读到冻结的世界。新发现的、**排在当前页之后**的页面按
        :attr:`activate_new_pages` 策略激活——「点多标签之后动作落在旧页上」正是旧包多标签
        分叉的根因；而排在当前页之前的（例如作用域刚建立时首次发现的初始页）不许抢走当前页。
        """
        self._pump()
        self._registry.sync(self._context.pages, activate_new=self._activate_new_pages)

    def _pump(self) -> bool:
        """一次真实引擎往返（**由引擎层提供**，因为「什么算往返」是一个引擎事实）。

        本地属性读（``page.url`` / ``page.is_closed()`` / ``context.pages``）在
        Playwright Python 里**不会**驱动事件派发——Phase 3 实测：拿它们轮询 5 秒，
        刚打开的 ``target=_blank`` 标签始终不进入 ``context.pages``。
        因此泵的实现收在 :meth:`ui_ops.engine.context.Context.pump` 里（协议调用 + 无页面时兜底）。

        已知边界：本作用域一个页面都没有、且引擎侧也无法发起 context 级往返时返回 ``False``，
        此时谓词只读本地缓存仍然是陈旧的——那种场景用 :meth:`expect_view`。
        """
        return bool(self._context.pump())

    def _wait_for_extra_page(self, timeout: Optional[float]) -> PageHandle:
        """等待「本作用域之外的另一个页面」（新标签已经打开、但还没被登记时用它）。

        走 ``settle``（唯一轮询出口），因此每次判定之前都会先泵一次引擎往返——
        这正是修复点：**原来的实现是纯 ``time.sleep`` 轮询客户端缓存，
        在同步 API 下永远看不到新页面**（Phase 2 实测，见 ``PHASE2_FINDINGS.md`` 第零节）。
        """
        effective = self.timeouts.navigation if timeout is None else timeout
        found: list[PageHandle] = []
        if not self._registry.snapshot():
            # 登记表还是空的：先把「调用之前就已经存在」的页面认下来，
            # 否则本作用域的初始页也会被当成「本作用域之外的新页面」交出去。
            # （Scope.open 会先 ensure_page，因此常规路径下不会走到这里。）
            self._refresh()
        known = tuple(self._registry.snapshot())

        def predicate() -> bool:
            for handle in self._context.pages:
                if not any(handle is item for item in known):
                    found.append(handle)
                    return True
            return False

        self.settle(
            predicate,
            desc="等待本作用域之外的新页面出现（若已知会开新标签，请用 expect_view(action=...)）",
            timeout=effective,
        )
        return found[0]

    def _await_route(self, handle: PageHandle, view_cls: type, timeout: Optional[float]) -> None:
        """等新页面到达 ``view_cls.route`` 的静态前缀（没有静态前缀就跳过）。

        第二个独立超时：``expect_page`` 管「页面有没有被创建」，这里管「它有没有到对的地址」。
        两者失败原因完全不同，合成一个超时会让人分不清是点击没生效还是路由不对。
        """
        marker = _route_marker(getattr(view_cls, "route", None))
        if not marker:
            return
        effective = self.timeouts.navigation if timeout is None else timeout
        poll_until(
            lambda: marker in (_handle_url(handle) or ""),
            desc=f"等待新页面到达 {view_cls.__name__}.route（含 {marker!r}）",
            timeout=float(effective),
            interval=self.timeouts.poll,
            pump=lambda: handle.is_closed(),
            raise_timeout=lambda waited: TimeoutExceeded(
                f"等待新页面到达路由 {marker!r} 超时 {waited}s（当前 URL：{_handle_url(handle)!r}）",
                url=_handle_url(handle),
            ),
        )

    def __repr__(self) -> str:  # noqa: D105 - 诊断用
        return (
            f"<Scope owner={self._owner} identity={self._identity!r} "
            f"pages={len(self._registry)} closed={self._closed}>"
        )


def _route_marker(route: Optional[str]) -> str:
    """取路由模板的**静态前缀**（``/v/list/{space}`` → ``v/list``；纯动态路由返回空串）。

    判据是「URL 里含这段文本」：路由模板里 ``{param}`` 之后的部分不可预知，
    而前缀足以区分「已经到目标页」与「还停在 about:blank」。
    """
    if not route:
        return ""
    head = route.split("{", 1)[0]
    return head.strip("/")


def _handle_url(handle: Optional[PageHandle]) -> Optional[str]:
    """读页面句柄的 URL；已关闭/失败返回 ``None``（诊断路径不许再出错）。"""
    if handle is None:
        return None
    try:
        return handle.url()
    except Exception:  # noqa: BLE001 - 诊断增强
        return None


def _handle_title(handle: Optional[PageHandle]) -> Optional[str]:
    """读页面句柄的标题；失败返回 ``None``。"""
    if handle is None:
        return None
    try:
        return handle.title()
    except Exception:  # noqa: BLE001 - 诊断增强
        return None


def _safe_url(scope: "Scope") -> Optional[str]:
    """尽最大努力取本作用域当前页的 URL，供异常上下文使用（失败返回 ``None``）。"""
    try:
        return _handle_url(scope._registry.active()) if scope._registry.active() is not None else None
    except Exception:  # noqa: BLE001 - 诊断增强
        return None
