"""Context 句柄：页面创建/收养、关闭、能力挂载、事件源与视频产物。

设计依据：``doc/architecture/04-engine-layer.md`` 决策 2（所有权）、决策 6（事件归一化）
与决策 8（录制三件套的归属）。

四处与文档伪代码不同的实现细节，都是被真实约束逼出来的：

1. **owner 必须唯一**。文档写 ``owner="scope"``，但一个 Engine 下可以有多个 Scope
   （多身份 / 多 context），同名 owner 会让后开的 scope 关掉先开的 scope 的资源。
   因此每个 Context 拿到 ``owner=f"scope#{n}"``，``close_own`` 只释放自己那一段。
2. **事件等待器归一到框架类型**。``track`` 拿到的是 :class:`ResponseHandle`，
   上层永远不需要认识引擎的 ``Response``；事件源交给上层的是
   :class:`~ui_ops.engine.events.PageOpened` 这类框架事件（决策 6）。
3. **引擎不引入「当前页」概念**（决策「这一层明确不做什么」第 6 条）。
   因此面向单个页面的原语（``cdp_session(page=...)`` / ``expect(..., page=...)``）
   在**只有一个页面**时才允许省略 ``page``；多页面时必须显式点名，绝不猜。
4. **能力对象不代管**（决策 2 的 owner 表把 capability 层划给各自的 ``with`` 块）。
   ``close()`` 只对遗留的 CDP 会话做**兜底 detach 并告警**，不是代管。
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Optional, Sequence

from playwright.sync_api import Error as PlaywrightError

from ..errors import EngineError, TimeoutExceeded
from ..units import ms
from .capabilities import CdpSession, Clock, Tracing
from .event_hub import EventHub, remove_listener_quietly
from .events import EventBindings, PageOpened
from .network_ring import NetworkRecord, NetworkRing
from .options import Timeouts

if TYPE_CHECKING:  # 仅供静态分析：page 模块不反向依赖本模块，因此静态导入不成环
    from .page import PageHandle

_LOG = "ui_ops.engine.context"

#: 网络记录默认保留多少条（证据的「最近请求尾部」只需要尾部）
DEFAULT_NETWORK_LIMIT = 50

#: 事件等待路径的「页面已关闭/崩溃」标记（**引擎内自有常量**，刻意不 import adapter.translate
#: ——engine 不依赖 adapter 是硬边界，元素级错误翻译是上层适配层的职责）。
#: 命中标记意味着等待对象已经不存在、等待**不可能再成功**：错误保真要求当场报
#: :class:`EngineError` 说出真实原因，而不是伪装成一次普通的超时（那会把排查引向
#: 「事件为什么没发」这条死路）。标记与 Playwright 实测错误文本对齐：
#: ``Target page, context or browser has been closed`` / ``Target closed`` /
#: ``Target ... has been crashed``。
PAGE_GONE_MARKERS: tuple[str, ...] = ("has been closed", "target closed", "crashed")


def _page_gone(err: BaseException) -> bool:
    """判断引擎异常是否为「页面/context 已关闭或崩溃」（见 :data:`PAGE_GONE_MARKERS`）。"""
    text = str(err).lower()
    return any(marker in text for marker in PAGE_GONE_MARKERS)


#: ``NetworkRecord`` 自阶段3.2 起住在 :mod:`ui_ops.engine.network_ring`（随环形记录器一起搬走）；
#: 这里**按原名再导出**，既有的 ``from ui_ops.engine.context import NetworkRecord``
#: 与 ``ui_ops.engine`` 的包导出都不受拆分影响。
__all__ = ["Context", "NetworkRecord", "ResponseHandle", "ResponseWaiter"]


class ResponseHandle:
    """一次业务响应的框架视图（``scope.track(...)`` 的产出）。"""

    def __init__(self, raw: Any) -> None:
        self._raw = raw

    @property
    def raw(self) -> Any:
        """原生 Response（**仅供上层适配层使用**，上层不得触碰）。"""
        return self._raw

    @property
    def url(self) -> str:
        """响应 URL。"""
        return str(self._raw.url)

    @property
    def status(self) -> int:
        """HTTP 状态码。"""
        return int(self._raw.status)

    @property
    def ok(self) -> bool:
        """状态码是否表示成功。"""
        return bool(self._raw.ok)

    @property
    def method(self) -> str:
        """请求方法。"""
        return str(self._raw.request.method)

    def header_value(self, name: str) -> Optional[str]:
        """取单个响应头。"""
        return self._raw.header_value(name)

    def json(self) -> Any:
        """把响应体解析为 JSON。"""
        try:
            return self._raw.json()
        except PlaywrightError as err:
            raise EngineError(f"响应体不是合法 JSON：{self.url}（{err}）", url=self.url) from err

    def text(self) -> str:
        """响应体文本。"""
        return str(self._raw.text())


class ResponseWaiter:
    """响应等待器：``with`` 进入后开始监听，退出时阻塞等待结果。

    用法（``Scope.track`` 的实现基础）::

        with scope.track("POST", "/api/files/upload") as resp:
            upload_btn.click()
        assert resp.json()["code"] == 0

    ``resp`` 在 ``with`` 块内是**占位**，块结束后才有值；这样调用方不必把断言缩进进块里，
    也不必手工「先挂钩子再 sleep」。
    """

    def __init__(self, context: "Context", predicate: Callable[[Any], bool], *, timeout: Optional[float], desc: str) -> None:
        self._context = context
        self._predicate = predicate
        self._timeout = timeout
        self._desc = desc
        self._cm: Any = None
        self._info: Any = None
        self._response: Optional[ResponseHandle] = None

    def __enter__(self) -> "ResponseWaiter":
        # 注意：引擎的 ``BrowserContext`` 没有 ``expect_response``（那是 Page 上的方法），
        # context 级只有通用的 ``expect_event``。用它在**作用域级别**捕获请求，
        # 这样新标签里发出的请求也一样能等到（track 的语义就是「本作用域内的这次业务请求」）。
        self._cm = self._context.raw.expect_event("response", self._predicate, timeout=ms(self._timeout))
        self._info = self._cm.__enter__()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        if exc_type is not None:
            # 块内已经出错：取消监听，不掩盖原始异常
            self._cm.__exit__(exc_type, exc, tb)
            return False
        try:
            self._cm.__exit__(None, None, None)
        except PlaywrightError as err:
            # 引擎层不做元素级翻译（那是上层适配层 translator 的职责，engine 不依赖它）。
            # 但「页面已关闭/崩溃」与「等不到事件」是两种完全不同的失败：
            # 前者等待已不可能成功，错误保真要求当场报 EngineError 说出真实原因；
            # 后者维持既有语义 TimeoutExceeded。
            if _page_gone(err):
                raise EngineError(
                    f"等待业务响应失败：页面已关闭或崩溃（{self._desc}）：{err}",
                    timeout=self._timeout,
                ) from err
            raise TimeoutExceeded(
                f"等待业务响应超时 {self._timeout}s：{self._desc}",
                desc=self._desc,
                timeout=self._timeout,
            ) from err
        self._response = ResponseHandle(self._info.value)
        return False

    @property
    def response(self) -> ResponseHandle:
        """等待到的响应；在 ``with`` 块结束前访问会报错（这是刻意的，避免读到空值）。"""
        if self._response is None:
            raise EngineError(f"响应尚未就绪：{self._desc} 的 with 块尚未结束")
        return self._response

    def __getattr__(self, name: str) -> Any:
        # 让 ``resp.json()`` / ``resp.status`` 这类写法在 with 块之后直接可用。
        # 下划线开头的名字一律不代理：否则 __init__ 期间的属性缺失会变成无限递归。
        if name.startswith("_"):
            raise AttributeError(name)
        return getattr(self.response, name)

    def __repr__(self) -> str:  # noqa: D105 - 诊断用
        ready = "已就绪" if self._response is not None else "等待中"
        return f"<ResponseWaiter {ready} {self._desc}>"


class Context:
    """BrowserContext 句柄。

    :param owner: 本 context 在资源栈里的唯一归属名（形如 ``scope#1``）
    :param borrowed: **借来的** context（``attached`` 档位，``Mutability.READ_ONLY``）。
        为真时本句柄**什么都不登记**，因此退出时既不关这个 context，
        也不关它里面的页面——见 :attr:`borrowed` 的说明。
    """

    def __init__(
        self,
        raw: Any,
        *,
        stack: Any,
        owner: str,
        timeouts: Optional[Timeouts] = None,
        borrowed: bool = False,
        backend: str = "",
        allow_clock: bool = True,
    ) -> None:
        self._raw = raw
        self._stack = stack
        self._owner = owner
        #: 这个 context 用的是哪个**后端**（``"playwright"`` / ``"cloakbrowser"``）。
        #:
        #: 阶段4.4 起它是**纯诊断信息**：反检测守卫（:attr:`clock` 的拒绝判定）
        #: 改由 :attr:`_allow_clock` 持有——「允不允许用 Clock」是档位语义，
        #: 不再按后端名字判断（魔法字符串会让自定义反检测后端静默绕过守卫）。
        self._backend = backend
        #: 反检测守卫的**判定**（阶段4.4 起由 Policy 持有）：``False`` 时 :attr:`clock`
        #: 直接 ``ConfigError``。判定来源是 ``ProfilePolicy.clock_allowed``
        #: （``Engine`` 建它自己的 Context 时传入；无档位/未展开 → ``True``）。
        self._allow_clock = allow_clock
        #: **借来的** context：退出时既不关它，也不关它里面的页面。
        #:
        #: 实现方式是**什么都不登记**——与 ``owns_browser=False`` 的 browser 是
        #: 同一条纪律：「登记即拥有」，不登记就**在类型层面**不可能误关，
        #: 不依赖任何「关之前先判断一下」的运行时条件。
        #:
        #: 这与 ``Mutability`` 的三档一一对应：``FULL`` / ``CONTEXT_ONLY`` 都登记
        #: （差别在关谁），``READ_ONLY`` 不登记。
        self._borrowed = borrowed
        self._timeouts = timeouts or Timeouts()
        self._handles: list[tuple[Any, Any]] = []
        #: 订阅/派发协作对象（阶段3.2 抽出）：处理器表、原生监听登记、投递与摘除。
        #: ``adopt`` 回调让 ``PageOpened`` 派发前先收养页面（收养是本层的职责）。
        self._hub = EventHub(raw_context=raw, adopt=self.adopt)
        #: 网络环形记录协作对象（阶段3.2 抽出）：环形缓冲 + response/requestfailed 监听。
        self._ring = NetworkRing()
        #: 挂到原生对象上的监听器（**本层自有**的页面 close 监听）：
        #: (目标对象, 引擎事件名, 派发函数)，关闭时逐个摘掉。
        #: 事件与网络的监听登记分别在 hub / ring 私有登记表里，close 时由各自 detach_all 摘除。
        self._raw_bindings: list[tuple[Any, str, Callable[[Any], None]]] = []
        self._sessions: list[CdpSession] = []
        self._tracing: Optional[Tracing] = None
        self._clock: Optional[Clock] = None
        self._closed = False
        #: 拥有本 context 的作用域句柄（**由上层在构造时绑定**）。
        #: 引擎不认识 Scope 的类型，只持有它，因此这里没有 engine → scope 的依赖；
        #: 好处是 `scope_for(context)` 不需要任何模块级注册表（全包禁止模块级可变全局）。
        self._scope: Any = None

    # ── 身份与观测 ──────────────────────────────────────────────────────────
    @property
    def raw(self) -> Any:
        """原生 BrowserContext（**仅供上层适配层使用**，上层不得触碰）。"""
        return self._raw

    @property
    def owner(self) -> str:
        """资源栈里的归属名。"""
        return self._owner

    @property
    def borrowed(self) -> bool:
        """本 context 是**借来的**吗（``attached`` 档位）。借来的绝不关闭。

        与 :attr:`~ui_ops.engine.policy.ProfilePolicy.owns_browser` 同型：都是
        「谁负责调 ``close()``」这个问题的答案，都**派生**自 Policy，都不重复存储判断。
        """
        return self._borrowed

    @property
    def timeouts(self) -> Timeouts:
        """本 context 使用的超时配置。"""
        return self._timeouts

    @property
    def is_closed(self) -> bool:
        """context 是否已关闭。"""
        return self._closed

    @property
    def scope(self) -> Any:
        """绑定在本 context 上的作用域句柄（没有则 ``None``）。

        直接返回**opaque 对象**：引擎不 import ``Scope``（否则 engine → scope 的方向就反转了），
        它只是这份绑定的存放处。上层用 ``ui_ops.scope.registry.scope_for(context)`` 读取。
        """
        return self._scope

    def bind_scope(self, scope: Any) -> None:
        """把作用域句柄绑到本 context 上（构造 ``Scope`` 时调用一次）。"""
        self._scope = scope

    def unbind_scope(self, scope: Any = None) -> None:
        """解绑（只在句柄确实是本 context 绑定的那一个时才生效，避免误摘别人的）。"""
        if scope is not None and self._scope is not scope:
            return
        self._scope = None

    @property
    def listener_count(self) -> int:
        """当前挂在本 context 上的框架事件处理器数量（泄漏诊断与回归断言用）。"""
        return self._hub.listener_count

    # ── 页面 ────────────────────────────────────────────────────────────────
    def new_page(self) -> "PageHandle":
        """新建一个页面（新标签），并登记到本层资源栈。"""
        self._require_open("创建页面")
        try:
            raw = self._raw.new_page()
        except PlaywrightError as err:
            raise EngineError(f"创建页面失败：{err}") from err
        return self.adopt(raw)

    def adopt(self, raw_page: Any) -> "PageHandle":
        """把原生页面「收养」成 :class:`~ui_ops.engine.page.PageHandle`（登记即拥有）。

        浏览器自己开的新标签（``target=_blank``）不是我们调 ``new_page()`` 建的，
        但同属本作用域的资源，必须由本层统一释放。

        收养时顺带挂上本 context 已经订阅的**页面级事件监听**——
        否则「先订阅、后开新标签」的写法会漏掉新标签上的事件。
        """
        from .page import PageHandle

        for existing, handle in self._handles:
            if existing is raw_page:
                return handle
        handle = PageHandle(raw_page, context=self, stack=self._stack)
        self._handles.append((raw_page, handle))
        if not self._borrowed and not handle.is_closed():
            # 借来的 context 里的页面是**用户的标签页**：不登记 → ``close()`` 关不到它们。
            # 已关闭的页面同样不登记：登记一个死对象只会让「登记即拥有」失真
            # （典型时序：context 关闭后 ``pages`` 被再次读取——引擎缓存里还列着那页，
            # 重复收养不该把死页重新记回资源栈）。
            # 注意 ``_handles`` 仍然记录（那是「同一个原生页面只收养一次」的查找表，
            # 不是所有权登记），所以重复收养的语义不受影响。
            self._stack.register(handle, owner=self._owner)
        self._hub.attach_subscribed_page_events(raw_page, handle)
        if self._ring.recording:
            # 已经开了网络记录：新收养的页面（包括浏览器自开的新标签）也要挂上
            self._ring.attach(raw_page, handle)
        self._attach_page_closed(raw_page, handle)
        return handle

    @property
    def pages(self) -> list[Any]:
        """全部页面（含浏览器自开的标签；每个页面只在第一次出现时被收养一次）。

        ⚠️ **读取是有副作用的**：每次访问都会读引擎的页面缓存（``context.pages``——
        上层先 pump 一次才看得到刚开的新标签），并把新出现的页面**收养**进本层
        （登记 + 挂载已订阅的页面级监听）。只想看「本层当前收养了哪些页」时
        请用 :attr:`known_pages`——它不触发任何引擎往返，也不改变世界。
        """
        try:
            raw_pages: Sequence[Any] = list(self._raw.pages)
        except PlaywrightError:
            return []
        return [self.adopt(raw) for raw in raw_pages]

    @property
    def known_pages(self) -> list[Any]:
        """已收养页面的**只读快照**（不收养新页、不触发任何引擎往返）。

        与 :attr:`pages` 的分工：``pages`` 回答「引擎现在有哪些页」（读取会收养并挂监听，
        有副作用）；``known_pages`` 回答「本层目前登记了哪些页」（纯登记表读取，
        在不便触发引擎往返的场合——例如纯谓词轮询里——用它不会把世界变样）。
        含已关闭但尚未剪除的页：剪除发生在 pump 与页面 ``close`` 事件两条路径上。
        """
        return [handle for _, handle in self._handles]

    def alive_pages(self) -> list[Any]:
        """存活页面（过滤已关闭的）。"""
        return [handle for handle in self.pages if not handle.is_closed()]

    def pump(self) -> bool:
        """做一次**真实引擎往返**，让积压的引擎事件派发出来；返回是否真的往返过。

        为什么这个能力必须由引擎显式提供，而不是让上层「随便调个方法」：

        同步 API 的事件派发只在**协议调用**期间发生，而 ``page.url``、``page.is_closed()``、
        ``context.pages`` 这些看起来像查询的东西在 Playwright Python 里都是**本地属性读**
        （实测：拿它们轮询 5 秒也看不到刚打开的新标签）。Phase 3 之前
        ``Scope._pump`` 用的是 ``is_closed()``，因此在真实浏览器上**完全没有作用**，
        而替身把它建模成了往返，于是单测是绿的、真实场景是坏的
        （``PHASE2_FINDINGS.md`` 第一条教训的复现：替身保真度决定单测能发现什么）。

        因此这里把「什么算一次往返」收进引擎层：
        ``page.title()`` 是真实的协议调用（实测 1 次调用即可让新标签进入 ``context.pages``），
        没有任何页面可用时退化为 context 级往返（``cookies()``）。

        剪除发生在**每次泵的入口**：浏览器侧关掉的页面（网站自己关掉 ``target=_blank``、
        被浏览器回收）不会经过 :meth:`~ui_ops.engine.page.PageHandle.close`，
        句柄会一直留在登记表与资源栈里——长会话无界增长，且泵每次都要扫过全部死页。
        见 :meth:`_prune_dead_pages`。已关闭的 context 泵不出任何新事实，**直接返回
        ``False`` 且不做任何状态变更**（含剪除）——关闭后上层再读 ``alive_pages`` 之类
        的路径不该让死页被剪掉又被 ``pages`` 重新收养回登记表。
        """
        if self._closed:
            return False
        self._prune_dead_pages()
        for raw_page, handle in list(self._handles):
            if handle.is_closed():
                continue
            try:
                raw_page.title()
                return True
            except Exception:  # noqa: BLE001 - 泵是尽力而为：页面可能刚好在这一刻被关掉
                continue
        try:
            self._raw.cookies()
            return True
        except Exception:  # noqa: BLE001 - 见上
            return False

    # ── 网络记录（证据的「最近请求尾部」来源） ───────────────────────────────
    def record_network(self, *, limit: int = DEFAULT_NETWORK_LIMIT) -> int:
        """开始记录网络请求（环形缓冲，保留最近 ``limit`` 条）；返回挂上监听的页面数。

        **这是一个动作，不是策略**：调用它才记，不调用一点开销都没有。
        侦听挂在 ``response`` 与 ``requestfailed`` 两个引擎事件上，
        且**已经存在的页面与之后收养的页面都覆盖**（见 :meth:`Context.adopt`）。

        记录的时机是事件到达的**当场**：原生 ``Response`` 在页面关闭后就不可读了，
        而失败取证往往发生在页面刚被关掉的边界上（05 篇第三节的时序）。

        （机械实现住在 :class:`~ui_ops.engine.network_ring.NetworkRing`，本方法只是入口。）
        """
        self._ring.start(limit=limit)
        return self._ring.attach_to_all(list(self._handles))

    @property
    def network_log(self) -> tuple[NetworkRecord, ...]:
        """已记录的网络条目（没有开启记录时是空元组）。"""
        return self._ring.records

    @property
    def recording_network(self) -> bool:
        """是否已经开启网络记录。"""
        return self._ring.recording

    # ── 能力挂载点（决策 8；只提供能力，不决定何时用） ───────────────────────
    @property
    def clock(self) -> Clock:
        """页面时间控制能力。

        **守卫在这里而不是在 ``Scope``**：判定（:attr:`_allow_clock`，源自
        ``ProfilePolicy.clock_allowed``）在引擎建 Context 的那一刻就已就位，
        因此「反检测档位禁用 clock」这条规则**在引擎层就生效**，
        绕不过去（``page.raw.clock`` 是文档写明的越界用法）。

        :raises ConfigError: 本 context 的 Policy 禁用 clock（反检测档位 stealth；
            实测理由见 :class:`~ui_ops.engine.capabilities.Clock` 的类文档）
        """
        if self._clock is None:
            raw = getattr(self._raw, "clock", None)
            if raw is None:
                raise EngineError("本 context 不支持 clock（引擎对象没有该能力，需 playwright>=1.45）")
            self._clock = Clock(raw, owner=self._owner, allow_clock=self._allow_clock)
        return self._clock

    @property
    def tracing(self) -> Tracing:
        """tracing 能力包装；**何时开始录由证据层决定**。"""
        if self._tracing is None:
            raw = getattr(self._raw, "tracing", None)
            if raw is None:
                raise EngineError("本 context 不支持 tracing（引擎对象没有 tracing 能力）")
            self._tracing = Tracing(raw, owner=self._owner)
        return self._tracing

    def cdp_session(self, page: Any = None) -> CdpSession:
        """新建一个 CDP 会话（临时诊断对象，**由调用方负责关闭**）。

        :param page: 会话附着在哪一页；只有一个页面时可以省略
        """
        target = self._target_page(page, action="cdp_session")
        self._require_open("创建 CDP 会话")
        try:
            raw = self._raw.new_cdp_session(target.raw)
        except Exception as err:  # noqa: BLE001 - 统一翻译
            raise EngineError(f"创建 CDP 会话失败：{err}") from err
        session = CdpSession(raw, page=target, owner=self._owner)
        self._sessions.append(session)
        return session

    def video_artifacts(self) -> tuple[str, ...]:
        """视频产物路径（决策 8：video 是 context 的创建选项 + **关闭后可读**的产物）。

        **为什么关闭后才读得到**：引擎保证「视频在 context 关闭时写完」，
        因此关闭前调用只能拿到预期路径、拿不到文件。本方法只返回**真实存在**的文件，
        不存在（没开录制 / 还没写完）就不返回——把「有没有录到」这件事留给调用方判断，
        框架不替它猜。
        """
        found: list[str] = []
        for raw_page, _ in self._handles:
            video = getattr(raw_page, "video", None)
            if video is None:
                continue
            try:
                path = video.path()
            except Exception as exc:  # noqa: BLE001 - 单页取不到不影响其余页面
                logging.getLogger(_LOG).debug("读取视频路径失败（已忽略）：%s", exc)
                continue
            if path and Path(path).exists():
                found.append(str(path))
        return tuple(found)

    # ── 事件源（决策 6：类型归一化，策略不归一化） ──────────────────────────
    def on(self, event_type: type, handler: Callable[[Any], None]) -> Callable[[], None]:
        """订阅一个框架事件；返回取消订阅的可调用对象。

        :param event_type: :class:`~ui_ops.engine.events.PageOpened` /
            :class:`~ui_ops.engine.events.DownloadStarted` /
            :class:`~ui_ops.engine.events.DialogOpened` /
            :class:`~ui_ops.engine.events.RequestFailed`
        :param handler: 接收**框架事件对象**的处理器（拿不到任何引擎类型）

        ⚠️ 订阅 ``DialogOpened`` 之后，引擎「无人监听则自动关闭对话框」的语义失效，
        处理器必须 ``accept`` / ``dismiss``（见 :class:`~ui_ops.engine.handles.DialogHandle`）。

        （登记与派发住在 :class:`~ui_ops.engine.event_hub.EventHub`；本方法保留
        「订阅当刻把页面级监听挂到**已收养**的每一页」这一步——收养表在本层。）
        """
        unsubscribe = self._hub.on(event_type, handler)
        binding = EventBindings.get(event_type)
        if binding.source == "page":
            for raw_page, handle in self._handles:
                self._hub.attach_page_event(raw_page, handle, event_type)
        return unsubscribe

    def expect(self, event_type: type, *, action: Callable[[], Any], page: Any = None, timeout: Optional[float] = None) -> Any:
        """执行 ``action`` 并等待它触发的框架事件。

        ``PageOpened`` 走 context 级等待（覆盖 ````target=_blank`` / ``window.open``）；
        页面级事件（下载 / 对话框 / 请求失败）需要一页作为监听对象：
        **只有一个页面时可以省略 ``page``，多页面时必须显式指定**
        （引擎不维护「当前页」，那是 scope 的语义）。
        """
        binding = EventBindings.get(event_type)
        effective = self._event_timeout(event_type, timeout)
        if binding.source == "context":
            try:
                with self._raw.expect_page(timeout=ms(effective)) as info:
                    action()
            except PlaywrightError as err:
                if _page_gone(err):
                    raise EngineError(f"等待新页面失败：context 已关闭或崩溃：{err}") from err
                raise TimeoutExceeded(f"等待新页面超时 {effective}s", timeout=effective) from err
            handle = self.adopt(info.value)
            return binding.build(info.value, handle)

        target = self._target_page(page, action=EventBindings.get(event_type).raw)
        try:
            with target.raw.expect_event(binding.raw, timeout=ms(effective)) as info:
                action()
        except PlaywrightError as err:
            if _page_gone(err):
                raise EngineError(
                    f"等待 {event_type.__name__} 事件失败：页面已关闭或崩溃：{err}"
                ) from err
            raise TimeoutExceeded(
                f"等待 {event_type.__name__} 事件超时 {effective}s",
                timeout=effective,
            ) from err
        return binding.build(info.value, target)

    def expect_page(self, action: Callable[[], Any], *, timeout: Optional[float] = None) -> Any:
        """执行 ``action`` 并等待它打开的新页面（返回 :class:`PageHandle`）。

        替代旧包 7 处「``with context.expect_page()`` + 手工 new 一个 POM」的写法。
        """
        event = self.expect(PageOpened, action=action, timeout=timeout)
        return event.page

    def response_waiter(
        self,
        predicate: Callable[[Any], bool],
        *,
        timeout: Optional[float] = None,
        desc: str = "业务请求",
    ) -> ResponseWaiter:
        """构造一个响应等待器（由 ``Scope.track`` 使用）。"""
        effective = self._timeouts.event if timeout is None else timeout
        return ResponseWaiter(self, predicate, timeout=effective, desc=desc)

    # ── 释放 ────────────────────────────────────────────────────────────────
    def close(self) -> None:
        """关闭本 context：摘监听器 → 遗留会话 → 本层页面 → context 本身（幂等）。

        最后把**自己**从资源栈里摘掉：句柄登记在引擎层（供 ``Engine.shutdown()`` 兜底），
        不摘掉的话它会一直留在栈里，直到引擎关闭——诊断视图会失真，长会话还会无界增长。

        Phase 3 起还会**逐个摘掉挂在原生对象上的事件监听器**（``remove_listener``）：
        只清框架侧的处理器表是不够的——原生对象上的派发函数仍然会被调用，
        每次事件都白跑一趟，而且「谁还在监听」这件事变得不可回答。
        """
        if self._closed:
            return
        self._closed = True
        self._detach_raw_listeners()
        leftover = [session for session in self._sessions if not session.detached]
        if leftover:
            logging.getLogger(_LOG).warning(
                "%d 个 CDP 会话没有由调用方关闭，context 关闭时兜底 detach（能力对象本应由各自的 with 块释放）",
                len(leftover),
            )
            for session in leftover:
                session.detach()
        self._sessions.clear()
        if self._borrowed:
            # 借来的 context（``attached`` 档位，``Mutability.READ_ONLY``）：**绝不关**它，
            # 也**绝不关**它里面的页面。上面已经把我们**自己**挂上去的东西摘干净了
            # （原生监听器、CDP 会话），所以这里既不留痕迹也不越界。
            #
            # ``close_own(self._owner)`` 也一并跳过：借来的 context 里**不登记任何资源**
            # （见 ``adopt``），所以它本会是空操作——跳过是为了让「不动别人的东西」在这
            # 一处可见，而不是靠「恰好没登记」。
            self._finalize()
            return
        self._stack.close_own(self._owner)
        try:
            self._raw.close()
        except Exception as exc:  # noqa: BLE001 - 释放阶段吞掉一切
            logging.getLogger(_LOG).warning("关闭 context 失败（已忽略）：%s", exc)
        finally:
            self._finalize()

    def _finalize(self) -> None:
        """清掉框架侧的引用（拥有与借用两种模式共用）。

        只动**我们自己**的东西：事件枢纽的处理器表、已订阅的事件类型、作用域绑定、栈登记。
        不碰原生对象——那也是 ``READ_ONLY`` 唯一允许做的清理。
        """
        self._hub.clear()
        self._scope = None
        self._stack.release(self)

    # ── 内部 ────────────────────────────────────────────────────────────────
    def _detach_raw_listeners(self) -> None:
        """把挂在原生对象上的监听器逐个摘掉（引擎没有这个 API 时静默跳过并记 debug）。

        三处登记各归其主：本层的页面 close 监听在这里摘；
        事件派发与网络记录的监听分别在 hub / ring 的私有登记表里，由它们自己全量摘除。
        """
        for target, event, dispatch in self._raw_bindings:
            remove_listener_quietly(target, event, dispatch)
        self._raw_bindings.clear()
        self._hub.detach_all()
        self._ring.detach_all()

    def _require_open(self, what: str) -> None:
        """已经关闭的 context 上做任何事都要明确报错，而不是让引擎抛难懂的错误。"""
        if self._closed:
            raise EngineError(f"context 已关闭，无法{what}")

    def _target_page(self, page: Any, *, action: str) -> Any:
        """确定「对哪一页操作」——**绝不猜**多页面场景。

        * 显式给了页面句柄 → 用它；
        * 显式给了原生页面 → 先收养再用；
        * 没给且恰好只有一个存活页面 → 用它；
        * 没给而有多个 → 报错（引擎不维护「当前页」概念，决策 6 的反面）。
        """
        if page is not None:
            if hasattr(page, "raw") and not isinstance(page, (str, bytes)):
                return page
            return self.adopt(page)
        alive = self.alive_pages()
        if len(alive) == 1:
            return alive[0]
        if not alive:
            raise EngineError(f"{action} 需要一页作为目标，但当前没有存活页面")
        raise EngineError(
            f"{action} 需要显式指定 page：当前有 {len(alive)} 个存活页面，"
            f"而引擎不维护「当前页」概念（那是 scope 的语义）"
        )

    def _event_timeout(self, event_type: type, timeout: Optional[float]) -> float:
        """事件等待的默认超时（按事件语义取 :class:`Timeouts` 里对应的一项）。"""
        if timeout is not None:
            return timeout
        from .events import DownloadStarted

        if event_type is PageOpened:
            return self._timeouts.navigation
        if event_type is DownloadStarted:
            return self._timeouts.download
        return self._timeouts.event

    def _attach_page_closed(self, raw_page: Any, handle: Any) -> None:
        """给收养的页面挂原生 ``close`` 监听：浏览器侧关页时**当场**剪除并同步记账。

        与 :meth:`_prune_dead_pages`（pump 入口的惰性剪除）互为补充：
        事件路径让「登记表/资源栈」在页面关闭的当下就恢复真实，pump 兜住事件没来得及
        派发的窗口。两边都幂等（``stack.release`` 按身份摘、重复调用返回 False）。
        """

        def on_close(_raw: Any = None) -> None:
            try:
                self._forget_dead_page(raw_page, handle)
            except Exception as exc:  # noqa: BLE001 - 事件路径上的清理不许打断引擎派发
                logging.getLogger(_LOG).debug("处理页面 close 事件失败（已忽略）：%s", exc)

        try:
            raw_page.on("close", on_close)
        except Exception as exc:  # noqa: BLE001 - 挂不上就退化为 pump 的惰性剪除
            logging.getLogger(_LOG).debug("挂载页面 close 监听失败（已忽略）：%s", exc)
            return
        self._raw_bindings.append((raw_page, "close", on_close))

    def _forget_dead_page(self, raw_page: Any, handle: Any) -> None:
        """从登记表剪除一页并同步资源栈记账（幂等；close 事件与 pump 剪除共用）。

        「已收养 = 登记即拥有」的另一半是「已关闭 = 剪除即还账」：浏览器侧关掉的页面
        不经过 :meth:`~ui_ops.engine.page.PageHandle.close`（那里会自己 release），
        若不在这里同步，句柄会一直留在 ``_handles`` 与资源栈里直到引擎关闭——
        长会话无界增长，诊断视图也失真。随页面一起失效的原生监听登记一并清掉。
        """
        self._handles = [(raw, item) for raw, item in self._handles if item is not handle]
        self._stack.release(handle)
        self._raw_bindings = [entry for entry in self._raw_bindings if entry[0] is not raw_page]
        self._hub.forget_page(raw_page)
        self._ring.forget_page(raw_page)

    def _prune_dead_pages(self) -> None:
        """扫描收养表，把已关闭的页面交给 :meth:`_forget_dead_page` 逐页剪除。

        ``is_closed()`` 是本地属性读（真实引擎毫秒级），扫描本身足够廉价；
        剪除之后泵的循环只面对存活页——耗时不随死页数增长。
        """
        if not self._handles:
            return
        dead = [(raw_page, handle) for raw_page, handle in self._handles if handle.is_closed()]
        for raw_page, handle in dead:
            self._forget_dead_page(raw_page, handle)

    def __repr__(self) -> str:  # noqa: D105 - 诊断用
        state = "已关闭" if self._closed else "存活"
        return f"<Context {state} owner={self._owner} pages={len(self._handles)}>"
