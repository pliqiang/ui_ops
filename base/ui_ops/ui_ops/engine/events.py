"""框架事件类型：引擎事件归一化的产物。

设计依据：``doc/architecture/04-engine-layer.md`` 决策 6。

**归一化的边界**（决策 6 原文）：事件**类型**归一化，事件的**策略**不归一化。
「新标签出现后是否自动成为当前页」是 ``scope`` 的策略，engine 只负责把
:class:`PageOpened` 交付出去。

四条硬规则：

1. 四个事件全是 ``frozen=True`` 的 dataclass——事件是**事实**，不是可变状态；
2. 字段**不含任何 Playwright 类型**：页面是 :class:`~ui_ops.engine.page.PageHandle`，
   下载是 :class:`~ui_ops.engine.handles.DownloadHandle`，对话框是
   :class:`~ui_ops.engine.handles.DialogHandle`，网络失败只有字符串。
   这条由 ``test_events_use_framework_types_only`` 用 ``dataclasses.fields`` 静态守护；
3. 事件的构造只发生在 :class:`EventBindings` 声明的工厂里，别处不许 ``new`` 事件对象；
4. 绑定表是**声明式数据**（类属性），因此「哪个事件来自哪个引擎事件源」是查表得到的，
   而不是散落在 ``if isinstance(...)`` 里。
"""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Callable, NamedTuple, Optional

from .handles import DialogHandle, DownloadHandle
from .page import PageHandle


# ── 事件类型（frozen，字段不含引擎类型） ────────────────────────────────────
@dataclass(frozen=True)
class PageOpened:
    """新页面（新标签 / 弹窗）出现。

    来源是 ``context.on("page")``：既覆盖 ``target=_blank``，也覆盖
    ``window.open``；页面**已经被本作用域收养**（登记即拥有），
    ``page`` 因此可以直接交互。
    """

    page: PageHandle


@dataclass(frozen=True)
class DownloadStarted:
    """下载开始（来源 ``page.on("download")``）。

    注意事件只说明「开始了」：要拿到文件得调 :meth:`DownloadHandle.path`
    或 :meth:`DownloadHandle.save_as`（它们会等下载结束）。
    """

    download: DownloadHandle
    #: 触发下载的页面；诊断用（引擎拿不到时是 ``None``）
    page: Optional[PageHandle] = None


@dataclass(frozen=True)
class DialogOpened:
    """模态对话框出现（来源 ``page.on("dialog")``）。

    ⚠️ 一旦有人订阅本事件，引擎库的「无人监听则自动关闭」就不再生效，
    处理器必须 ``accept`` / ``dismiss``（见 :class:`DialogHandle` 的文档）。
    """

    dialog: DialogHandle
    #: 弹出对话框的页面；诊断用
    page: Optional[PageHandle] = None


@dataclass(frozen=True)
class RequestFailed:
    """请求失败（来源 ``page.on("requestfailed")``）。

    只保留三个字符串字段：URL、方法、失败原因。**不携带原生 Request 对象**——
    上层的用法是「记下来 / 断言 / 报告」，需要请求细节时它自己会去取。
    """

    url: str
    method: str
    failure: str
    #: 发起请求的页面；诊断用
    page: Optional[PageHandle] = None
    #: 资源类型（``document`` / ``xhr`` / ``image`` …），排查用
    resource_type: str = ""


# ── 事件与引擎事件源的绑定（声明式） ────────────────────────────────────────
class EventBinding(NamedTuple):
    """一条绑定：框架事件类型 ← 引擎的哪个事件源 + 怎么构造。"""

    #: ``"context"`` 或 ``"page"``：监听挂在哪个对象上
    source: str
    #: 引擎的事件名
    raw: str
    #: ``(原生事件对象, 页面句柄) -> 框架事件``
    build: Callable[[Any, Optional[PageHandle]], Any]
    #: 该事件的载体是否是一个**新页面**（需要先收养再构造事件）
    adopts_page: bool = False


def _build_page_opened(raw: Any, handle: Optional[PageHandle]) -> PageOpened:
    """``context.on("page")`` → :class:`PageOpened`（句柄由调用方预先收养）。"""
    if handle is None:
        from ..errors import EngineError

        raise EngineError("PageOpened 事件必须先收养页面再交付：缺少页面句柄")
    return PageOpened(page=handle)


def _build_download_started(raw: Any, handle: Optional[PageHandle]) -> DownloadStarted:
    """``page.on("download")`` → :class:`DownloadStarted`。"""
    return DownloadStarted(download=DownloadHandle(raw), page=handle)


def _build_dialog_opened(raw: Any, handle: Optional[PageHandle]) -> DialogOpened:
    """``page.on("dialog")`` → :class:`DialogOpened`。"""
    return DialogOpened(dialog=DialogHandle(raw), page=handle)


def _build_request_failed(raw: Any, handle: Optional[PageHandle]) -> RequestFailed:
    """``page.on("requestfailed")`` → :class:`RequestFailed`（只保留字符串事实）。"""
    resource_type = ""
    try:
        resource_type = str(raw.resource_type)
    except Exception:  # noqa: BLE001 - 诊断字段，取不到就算了
        resource_type = ""
    return RequestFailed(
        url=str(getattr(raw, "url", "")),
        method=str(getattr(raw, "method", "")),
        failure=str(getattr(raw, "failure", "") or ""),
        page=handle,
        resource_type=resource_type,
    )


class EventBindings:
    """框架事件类型 → 引擎事件源 的声明式绑定表。

    表放在类属性里（与 :class:`~ui_ops.engine.assembly.Assembly` 的映射表同一约定）：
    全包不许有模块级可变全局，而类属性是类命名空间里的声明式数据。

    ``TABLE`` 是**只读视图**（``MappingProxyType``）；扩展走 :meth:`register`——
    业务侧为自有事件源补一条绑定后，``Context.on(...)`` / :class:`EventHub`
    的派发路径即自动收录（绑定表是它们唯一的事件源出处）。
    """

    #: 真正的表（可变）。**只有** :meth:`register` 允许写；其余代码走 ``TABLE`` 视图。
    _TABLE: dict[type, EventBinding] = {
        PageOpened: EventBinding(
            source="context", raw="page", build=_build_page_opened, adopts_page=True
        ),
        DownloadStarted: EventBinding(source="page", raw="download", build=_build_download_started),
        DialogOpened: EventBinding(source="page", raw="dialog", build=_build_dialog_opened),
        RequestFailed: EventBinding(source="page", raw="requestfailed", build=_build_request_failed),
    }

    #: 公开面：``_TABLE`` 的只读视图（架构测试 ``_IMMUTABLE`` 白名单类型）。
    TABLE: MappingProxyType[type, EventBinding] = MappingProxyType(_TABLE)

    @classmethod
    def register(cls, event_type: type, binding: EventBinding) -> EventBinding:
        """登记一条业务侧事件绑定（``TABLE`` 视图只读，这是唯一的扩展入口）。

        :param event_type: 框架事件类型（注册键；通常是业务自定义的 ``frozen``
            dataclass，字段同样**不得携带引擎类型**——决策 6 的边界对自定义事件同样适用）
        :param binding: 完整构造好的 :class:`EventBinding`
            （``source`` / ``raw`` / ``build``；``build`` 的返回值应当是 ``event_type`` 的实例）
        :raises ConfigError: 事件类型已登记（重名会让「这个类型从哪个引擎事件源来」
            变得两可，绝不静默覆盖）
        :returns: 传入的 ``binding``
        """
        from ..errors import ConfigError

        if not isinstance(event_type, type):
            raise ConfigError(
                f"EventBindings.register 的事件键必须是一个类型，收到 {event_type!r}"
            )
        if not isinstance(binding, EventBinding):
            raise ConfigError(
                f"EventBindings.register 需要一个 EventBinding 实例，收到 {type(binding).__name__}"
            )
        if event_type in cls._TABLE:
            raise ConfigError(
                f"事件类型 {event_type.__name__} 已登记绑定（现有事件源："
                f"{cls._TABLE[event_type].source}.on({cls._TABLE[event_type].raw!r})）；"
                f"重名登记会让同一类型有两种来源，请换一个事件类型"
            )
        cls._TABLE[event_type] = binding
        return binding

    @classmethod
    def names(cls) -> tuple[str, ...]:
        """全部受支持的框架事件类型名（诊断与测试用）。"""
        return tuple(event_type.__name__ for event_type in cls.TABLE)

    @classmethod
    def get(cls, event_type: type) -> EventBinding:
        """取一条绑定；类型不受支持时给出可读的失败（而不是 ``KeyError: <class ...>``）。"""
        from ..errors import ConfigError

        binding = cls.TABLE.get(event_type)
        if binding is None:
            raise ConfigError(
                f"{getattr(event_type, '__name__', event_type)!r} 不是框架事件类型；"
                f"受支持的是 {list(cls.names())}"
            )
        return binding


__all__ = [
    "PageOpened",
    "DownloadStarted",
    "DialogOpened",
    "RequestFailed",
    "EventBinding",
    "EventBindings",
]
