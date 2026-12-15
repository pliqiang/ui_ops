"""``Scope`` 的导航职责（mixin）。

**为什么拆出来**：``Scope`` 曾经是 912 行的单体，承担 7 类职责。导航是其中边界最清晰的一块——
它只做三件事：解析路由、调用引擎、刷新页面缓存。拆出来后 ``Scope`` 的核心回到「谁是当前页」
（唯一权威），而「怎么去那一页」在这里。

**为什么用 mixin 而不是组合（``scope.nav.goto(...)``）**：组合会改变公共 API
（``scope.goto(View)`` 变成 ``scope.nav.goto(View)``），而本包的公共 API 有测试逐字钉住，
迁移期的 432 处旧代码也按 ``scope.goto`` 的形态书写。mixin 让**调用点一个字都不用改**。

**本模块的契约**（mixin 之间靠它协作，不靠互相调用私有成员）：

* 宿主类必须提供 :attr:`page`（当前页句柄）、:attr:`timeouts`、:attr:`base_url`；
* 宿主类必须提供 :meth:`_refresh`、:meth:`flush_soft`、:meth:`resolve_view`、:meth:`view`；
* 本模块**不定义** ``__init__``，也不持有任何实例状态。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Optional, TypeVar

from ..errors import ScopeError

if TYPE_CHECKING:  # 仅静态分析可见：只出现在标注里，运行期不需要
    from ..engine.options import Timeouts
    from ..engine.page import PageHandle
    from ..ui.view import View

#: 「返回 self」的写法。不用 ``typing.Self``：本包声明支持 3.10，而 ``Self`` 是 3.11+ 才有；
#: 也不用 ``typing_extensions``：它只是传递依赖，不是声明的依赖，不该直接 import。
_M = TypeVar("_M", bound="NavMixin")

#: 绝对 URL 的协议前缀（命中则不再拼 base_url）
#:
#: 放在本模块而不是 ``scope.py``：:meth:`absolute` 是它唯一的消费者，
#: 常量跟着消费者走，读代码时不必跳文件。
ABSOLUTE_PREFIXES: tuple[str, ...] = (
    "http://",
    "https://",
    "file://",
    "about:",
    "data:",
    "blob:",
)


class NavMixin:
    """导航能力：View 路由、裸 URL、浏览器历史动作，以及地址解析。"""

    if TYPE_CHECKING:
        # ── 宿主契约（由 :class:`~ui_ops.scope.scope.Scope` 提供；仅供静态分析） ──
        # 模块 docstring 用自然语言写了这份契约，这里把它变成检查器看得见的东西。
        # 整块在 ``TYPE_CHECKING`` 下：运行期不产生任何属性或方法，纯声明。
        #
        # 宿主侧是 ``property`` 的，这里**必须也声明成 property**——声明成普通变量会
        # 让 Scope 的 property 变成「非法覆盖」（实测 pyright：property is not assignable to ...）。
        @property
        def page(self) -> PageHandle: ...
        @property
        def timeouts(self) -> Timeouts: ...
        @property
        def base_url(self) -> Optional[str]: ...

        def _refresh(self) -> None: ...
        def flush_soft(self) -> int: ...
        def resolve_view(self, target: Any) -> type: ...
        def view(self, view_cls: type) -> "View": ...

    # ── 地址解析 ────────────────────────────────────────────────────────────
    def absolute(self, url: str) -> str:
        """把 ``View.route`` 拼成绝对地址；未配置 ``base_url`` 时拒绝相对路由。"""
        if url.startswith(ABSOLUTE_PREFIXES):
            return url
        if not self.base_url:
            raise ScopeError(
                f"未配置 base_url，无法解析相对路由 {url!r}；"
                f"请在 EngineOptions(base_url=...) 或 Scope.open(engine, base_url=...) 里指定"
            )
        return self.base_url.rstrip("/") + "/" + url.lstrip("/")

    # ── 按 View 导航 ────────────────────────────────────────────────────────
    def goto(self, view_cls: Any, **params: Any) -> "View":
        """按 ``view_cls.route`` 格式化后导航，返回绑定好的 View。

        ``view_cls`` 可以是类，也可以是名字（``scope.goto("SliceView", ...)``）——
        后者同样是为了避免 View 之间互相 import。

        **需要裸 URL / 路由（目标页还没有 View）时用 :meth:`goto_url`**，
        不要为此临时造一个只有 ``route`` 的假 View。
        """
        resolved = self.resolve_view(view_cls)
        route = getattr(resolved, "route", None)
        if not route:
            raise ScopeError(
                f"{resolved.__name__} 未声明 route，无法导航；"
                f"只想绑定当前页请用 scope.view(...)"
            )
        url = route.format(**params) if params else route
        self.flush_soft()  # 离开这一页前封存已发生的软断言失败（理由见 flush_soft）
        self.page.goto(self.absolute(url), timeout=self.timeouts.navigation)
        self._refresh()
        return self.view(resolved)

    # ── 裸 URL 与浏览器动作（迁移期设施） ────────────────────────────────────
    def goto_url(self: _M, url: str, *, wait_until: Optional[str] = None) -> _M:
        """按 **URL / 路由** 导航（不要求有 View）。

        与 :meth:`goto` 的分工是本方法存在的唯一理由：

        ==================== ==========================================
        场景                 用哪个
        ==================== ==========================================
        目标页已迁移成 View  :meth:`goto` —— route 是契约，改版只改一处
        迁移期的裸路径       本方法 —— 该页还没有 View，先按 URL 走
        站外 / 动态拼接地址  本方法 —— 地址无法表达成 ``route`` 模板
        ==================== ==========================================

        **它是迁移期设施，不是长期写法**：``route`` 声明在 View 上，才是「改版适配改数据」的
        落点（设计原则「数据与代码分离」）。裸 URL 把这个落点丢了，因此迁移完成后
        业务层的 ``goto_url`` 应当清零。旧包的 ``ops.goto_route(...)``（实测约 20 处）
        对应到这里，而不是 ``goto``——后者要求先有 View。

        :param url: 路由（``/v/list/ent``）或绝对地址；相对路由由 :meth:`absolute` 拼 base_url
        :param wait_until: 引擎的加载态（``"load"`` / ``"domcontentloaded"`` / ``"networkidle"`` / ``"commit"``）
        :raises ScopeError: 传了相对路由但未配置 ``base_url``（与 :meth:`absolute` 同一条纪律，
            绝不猜域名）
        """
        self.flush_soft()  # 离开这一页前封存已发生的软断言失败（理由见 flush_soft）
        self.page.goto(self.absolute(url), timeout=self.timeouts.navigation, wait_until=wait_until)
        self._refresh()
        return self

    def reload(self: _M, *, wait_until: Optional[str] = None) -> _M:
        """刷新当前页（``self.ops.reload()`` 的对应原语）。"""
        self.flush_soft()  # 刷新会丢弃当前页面状态，先封存（理由见 flush_soft）
        self.page.reload(timeout=self.timeouts.navigation, wait_until=wait_until)
        self._refresh()
        return self

    def go_back(self: _M, *, wait_until: Optional[str] = None) -> _M:
        """浏览器后退。

        **无历史可退不是失败**：引擎返回 ``None``，本方法照常返回 ``self``。
        「退回去了没有」要用 ``check(scope.page).to_have_url(...)`` 或 ``settle`` 表达，
        不由导航动作本身判定（等待与断言分开，见 03 篇）。
        """
        self.flush_soft()  # 理由同 goto_url
        self.page.go_back(timeout=self.timeouts.navigation, wait_until=wait_until)
        self._refresh()
        return self

    def go_forward(self: _M, *, wait_until: Optional[str] = None) -> _M:
        """浏览器前进（语义与 :meth:`go_back` 对称）。"""
        self.flush_soft()  # 理由同 goto_url
        self.page.go_forward(timeout=self.timeouts.navigation, wait_until=wait_until)
        self._refresh()
        return self
