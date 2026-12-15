"""``Scope`` 的浏览器存储职责（mixin）：``localStorage`` / ``sessionStorage``。

**为什么单独一块**：它是「迁移缺口」的直接产物——旧包有 ``set_local_storage`` /
``get_local_storage``，而新包早期没有对应原语，业务代码只能走
``scope.page.raw.evaluate(...)``。``raw`` 是文档写明「仅供适配层」的毛细管，
碰它就破坏了分层（缺口记录见 ``web_ops/login_view.py``）。

把这段单独放，是为了让那个缺口在代码结构上可见：**存储是框架的一等能力，
不是需要靠 ``raw`` 绕过去的例外**。

**本模块的契约**：宿主类必须提供 :attr:`page`。本模块**不定义** ``__init__``。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Optional, TypeVar, overload

from ..errors import ScopeError

if TYPE_CHECKING:  # 仅静态分析可见：只出现在宿主契约声明里，运行期不需要
    from ..engine.page import PageHandle

#: 「返回 self」的写法（为什么不用 ``typing.Self`` / ``typing_extensions``：见 :mod:`ui_ops.scope.nav`）。
_M = TypeVar("_M", bound="StorageMixin")


class StorageMixin:
    """浏览器存储读写（仅当前页；跨页共享的登录态请用 ``storage_state``）。"""

    if TYPE_CHECKING:
        # ── 宿主契约（由 :class:`~ui_ops.scope.scope.Scope` 提供；仅供静态分析） ──
        # 整块在 ``TYPE_CHECKING`` 下：运行期不产生任何属性或方法，纯声明。
        @property
        def page(self) -> PageHandle: ...

    # ── 读 / 写 ─────────────────────────────────────────────────────────────
    # 三态由引擎实现定死（``engine/page.py`` 的 ``PageHandle.storage``）：
    # 不给 key → 整个存储的字典；给 key 不给 value → 值（不存在则 None）；给 value → 写入并返回 None。
    # 写成 @overload 而不是 ``Any``：业务最常用的就是第三种（预置前端状态），
    # 那时「返回 None」是确定的事实，不该让整条链退化成 ``Any``。
    @overload
    def local_storage(self, key: str, value: None = None) -> Optional[str]: ...

    @overload
    def local_storage(self, key: None = None, value: None = None) -> dict[str, str]: ...

    @overload
    def local_storage(self, key: str, value: str) -> None: ...

    def local_storage(self, key: Optional[str] = None, value: Optional[str] = None) -> Any:
        """读写当前页的 ``localStorage``。

        这是旧包 ``ops.set_local_storage`` / ``get_local_storage`` 的对应原语
        （业务层实测调用点 ``web_ops/login_page.py:336``，用 ``floatingBallState``
        预置前端悬浮球状态）。**它在框架侧的必要性**：不给这个口子，业务代码只能
        ``scope.page.raw.evaluate(...)``——``raw`` 是文档写明「仅供适配层」的毛细管，
        碰它就破坏了分层（缺口记录见 ``web_ops/login_view.py``）。

        :param key: ``None`` 表示读出**整个** localStorage（字典）
        :param value: ``None`` 表示读，有值表示写
        :returns: 读时返回值或整个字典；写时返回 ``None``
        :raises ScopeError: 页面尚未导航到真实地址（``about:blank`` 没有 storage）——
            **不静默返回 None**：把「没有存储」和「键不存在」混为一谈会让用例假绿
        """
        return self._storage("local", key, value)

    @overload
    def session_storage(self, key: str, value: None = None) -> Optional[str]: ...

    @overload
    def session_storage(self, key: None = None, value: None = None) -> dict[str, str]: ...

    @overload
    def session_storage(self, key: str, value: str) -> None: ...

    def session_storage(self, key: Optional[str] = None, value: Optional[str] = None) -> Any:
        """读写当前页的 ``sessionStorage``（语义与 :meth:`local_storage` 完全一致）。"""
        return self._storage("session", key, value)

    # ── 清空 ────────────────────────────────────────────────────────────────
    def clear_storage(self: _M, kind: str = "local") -> _M:
        """清空当前页的 ``localStorage``（``kind="local"``，默认）或 ``sessionStorage``。"""
        self._require_storage_page()
        self.page.clear_storage(kind)
        return self

    # ── 内部 ────────────────────────────────────────────────────────────────
    def _storage(self, kind: str, key: Optional[str], value: Optional[str]) -> Any:
        """存储读写共用的守卫（两种存储只有种别不同，语义必须一致）。"""
        self._require_storage_page()
        return self.page.storage(kind, key, value)

    def _require_storage_page(self) -> None:
        """存储操作的前置守卫：页面必须已导航到真实地址。

        ``about:blank`` 之类的内置页没有 ``localStorage``，直接调引擎会得到一句
        引擎的报错（信息量低且与业务无关）。这里提前给出「请先导航」的框架语义，
        并且**明确拒绝**而不是退化成返回 ``None``。
        """
        try:
            url = self.page.url() or ""
        except Exception:  # noqa: BLE001 - 页面不可用时按「没有存储」处理
            url = ""
        if not url or url in ("about:blank", "about:srcdoc"):
            raise ScopeError(
                f"当前页（{url or '无 URL'}）没有浏览器存储；请先导航到真实地址再读写 storage"
            )
