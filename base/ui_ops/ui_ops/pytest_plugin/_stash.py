"""会话级状态的**挂载点**：item.stash 的键与读写族（没有模块级可变全局）。

为什么用**类属性**而不是模块级全局：全包禁止模块级可变全局（多 worker 会互相覆盖），
而类属性天生只在本模块内可见、且不属于架构测试守护的模块命名空间。
键在第一次用到时才创建（``pytest.StashKey`` 需要 pytest 在场，
而本包必须能在没有 pytest 的环境里被导入）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Optional

from ._settings import _pytest

if TYPE_CHECKING:  # 仅静态分析可见：运行期不需要（纯标注），不产生任何运行期依赖
    from ._settings import PluginOptions

__all__ = [
    "_Keys",
    "_keys",
    "_ScopeHandles",
    "_put",
    "_get",
    "_mark_failed",
    "_is_failed",
    "_put_evidence",
    "get_evidence",
]


class _Keys:
    """``item.stash`` 用的键。"""

    handles: Any = None
    failed: Any = None
    evidence: Any = None


def _keys() -> type:
    """惰性创建 stash 键（没有 pytest 时本函数不会被调用）。"""
    if _Keys.handles is None:  # pragma: no cover - 只在首次调用时进入
        _Keys.handles = _pytest.StashKey()  # type: ignore[union-attr]
        _Keys.failed = _pytest.StashKey()  # type: ignore[union-attr]
        _Keys.evidence = _pytest.StashKey()  # type: ignore[union-attr]
    return _Keys


@dataclass(frozen=True)
class _ScopeHandles:
    """一个用例的作用域句柄一揽子对象（由 ``scope`` 夹具写入 item.stash）。"""

    scope: Any
    recording: Any
    options: "PluginOptions"


def _put(item: Any, handles: _ScopeHandles) -> None:
    """把句柄挂到 item 上（报告钩子据此找到「失败现场」）。"""
    item.stash[_keys().handles] = handles


def _get(item: Any) -> Optional[_ScopeHandles]:
    """取本用例的作用域句柄；测试没有请求 ``scope`` 时返回 ``None``。"""
    try:
        return item.stash[_keys().handles]
    except KeyError:
        return None


def _mark_failed(item: Any, failed: bool) -> None:
    """记录用例的 call 阶段成败（夹具 teardown 读它决定软断言与产物去留）。"""
    item.stash[_keys().failed] = bool(failed)


def _is_failed(item: Any) -> bool:
    """读 call 阶段成败；还没跑到 call（setup 就炸了）时返回 ``False``。"""
    try:
        return bool(item.stash[_keys().failed])
    except KeyError:
        return False


def _put_evidence(item: Any, bundle: Any) -> None:
    """把证据包也挂到 item 上（``pytest_runtest_logreport`` / 自定义插件可读）。"""
    item.stash[_keys().evidence] = bundle


def get_evidence(item: Any) -> Any:
    """读本用例采集到的证据包（没采到时返回 ``None``）。

    这是**公开**入口：项目侧的自定义报告插件（例如把证据写进企业测试平台）
    不需要认识本模块的内部状态，只要 ``item`` 就能拿到证据。
    """
    try:
        return item.stash[_keys().evidence]
    except KeyError:
        return None
