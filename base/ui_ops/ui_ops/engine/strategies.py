"""四种连接策略：本地启动、CDP 连接、WebSocket 连接、持久化用户目录。

设计依据：``doc/architecture/04-engine-layer.md`` 决策 1。

**为什么要显式建模**：四种方式返回的对象结构**不对称**，而旧包只有
``browser_type.launch()`` 一种，于是把「谁开的谁关」这件事完全省略了——
用 CDP 连到用户自己开的浏览器时，旧包的 ``stop()`` 会把用户的浏览器一起关掉。

======================================  ===============  =================  ==================
策略                                     browser          context            owns_browser
======================================  ===============  =================  ==================
``LocalLaunch``（``launch``）            我们启动的        无（由 Engine 建）  ``True``
``CdpConnect``（``cdp``）                别人的（连上去）   无（由 Engine 建）  ``False``
``WsConnect``（``ws``）                  别人的（连上去）   无（由 Engine 建）  ``False``
``PersistentLaunch``（``persistent``）   ``None``（不可达） 我们启动的          ``False``
======================================  ===============  =================  ==================

最后一行需要解释：持久化模式下**拿不到独立的 browser 对象**（引擎的既定行为，
``launch_persistent_context`` 直接返回 context），因此 ``owns_browser=False``
表达的不是「浏览器不是我们起的」，而是「**没有**独立的 browser 可以关」——
所有权由 context 承担，``context.close()`` 会连同浏览器进程一起收掉。
这个不对称必须显式建模，否则 ``Engine.shutdown()`` 会去关一个 ``None``。

**登记规则**：只把**我们拥有**的资源交给资源栈。``cdp`` / ``ws`` 连上的 browser
**不登记**——登记即拥有，而它恰恰不是我们的；这样 ``shutdown()`` 就不可能误关它，
不依赖任何 ``if`` 判断（判据从代码里消失，而不是埋在一处容易被改坏的条件里）。

**注册表**：:class:`Strategies` 的 ``TABLE`` 是 ``MappingProxyType`` **只读视图**，
扩展走 :meth:`Strategies.register`（与 ``Profiles`` / ``Backends`` / ``Screens`` /
``EventBindings`` 四张兄弟表同一约定）。登记后 ``EngineOptions(strategy=...)``
的构造期校验**立即接受**该名字——校验读的是注册表而不是出厂常量。
"""

from __future__ import annotations

from types import MappingProxyType
from typing import Any, ClassVar, NamedTuple, Optional, Protocol, runtime_checkable

from ..errors import ConfigError, EngineError
from .assembly import Assembly
from .options import EngineOptions
from .stack import ResourceStack


class OpenResult(NamedTuple):
    """一次「开启」的统一结果。

    :param browser: 原生 Browser；持久化模式与拿不到时是 ``None``
    :param context: 原生 BrowserContext；只有持久化模式会在这里返回（因为它是唯一
        由「开启动作」直接产出的 context，其余三种都由 ``Engine`` 之后按需创建）
    :param owns_browser: **谁开的谁关**。``False`` 时引擎的释放路径**绝不**关浏览器；
        这是本阶段唯一的判据，也是「连到别人浏览器」场景的红线。

    本对象只在引擎内部流转：``browser`` / ``context`` 是原生对象，
    上层拿到的是 ``Context`` / ``PageHandle`` 这些框架句柄（见 04 篇第五节）。
    """

    browser: Optional[Any]
    context: Optional[Any]
    owns_browser: bool


@runtime_checkable
class LaunchStrategy(Protocol):
    """连接策略的协议：吃配置、吐 :class:`OpenResult`。"""

    #: 策略名（与 :class:`EngineOptions.strategy` 对应）
    name: ClassVar[str]
    #: 是否必须提供 ``EngineOptions.endpoint``
    requires_endpoint: ClassVar[bool]

    def open(
        self,
        playwright: Any,
        options: EngineOptions,
        stack: ResourceStack,
        *,
        owner: str,
    ) -> OpenResult:
        """开启引擎；实现方负责把**自己拥有的**资源登记到 ``stack`` 的 ``owner`` 名下。"""
        ...


class _BrowserStrategy:
    """三种「按浏览器类型开/连」策略的公共部分：解析 ``options.browser``。"""

    name: ClassVar[str] = ""
    requires_endpoint: ClassVar[bool] = False

    @staticmethod
    def _browser_type(playwright: Any, options: EngineOptions) -> Any:
        """取引擎的 ``BrowserType``（``playwright.chromium`` / ``firefox`` / ``webkit``）。"""
        browser_type = getattr(playwright, options.browser, None)
        if browser_type is None:
            raise ConfigError(
                f"未知的浏览器 {options.browser!r}；"
                f"应为引擎库的属性名之一（chromium / firefox / webkit）"
            )
        return browser_type

    @classmethod
    def _require_endpoint(cls, options: EngineOptions) -> str:
        """``endpoint`` 是连接类策略的前置条件，缺失时必须**装配期**报错。"""
        if not options.endpoint:
            raise ConfigError(
                f"{cls.name} 策略需要 endpoint（如 http://127.0.0.1:9222 或 "
                f"ws://127.0.0.1:9222/devtools/browser/<id>）；当前配置里没有"
            )
        return options.endpoint

    @staticmethod
    def _endpoint_origin(options: EngineOptions) -> str:
        """端点来历的可读说明（空串 = 直接用配置值，无需解释）。

        实测动机：`docker` 档位在 `-n 4` 下把 `--po-endpoint=http://127.0.0.1:9222`
        偏移成 `…:9223` / `…:9224`，连接失败时原始报错只有
        ``ECONNREFUSED 127.0.0.1:9223`` —— 使用者会困惑「我配的是 9222」。
        把「这个端口是怎么算出来的」写进报错，是这一整类困惑的解法。
        """
        if not options.endpoint_base:
            return ""
        return (
            f"；注意该端口是 **per-worker 偏移**得来的："
            f"基准 {options.endpoint_base} + worker 序号（每个 worker 应各自有一个端点，"
            f"请确认所有 worker 的浏览器端点都已启动）"
        )


class LocalLaunch(_BrowserStrategy):
    """本地启动：``browser_type.launch``，browser 与 context 由我们创建，我们拥有 browser。"""

    name: ClassVar[str] = "launch"

    def open(
        self,
        playwright: Any,
        options: EngineOptions,
        stack: ResourceStack,
        *,
        owner: str,
    ) -> OpenResult:
        """启动本地浏览器（登记即拥有）。"""
        browser_type = self._browser_type(playwright, options)
        kwargs = Assembly.launch(options, timeout=options.timeouts.launch)
        browser = stack.open(lambda: browser_type.launch(**kwargs), owner=owner)
        return OpenResult(browser=browser, context=None, owns_browser=True)


class CdpConnect(_BrowserStrategy):
    """连到已运行的浏览器（调试 / 复用登录态）：browser 不是我们起的，**不该我们关**。"""

    name: ClassVar[str] = "cdp"
    requires_endpoint: ClassVar[bool] = True

    def open(
        self,
        playwright: Any,
        options: EngineOptions,
        stack: ResourceStack,
        *,
        owner: str,
    ) -> OpenResult:
        """通过 CDP 端点连上去；**不登记** browser（登记即拥有，而它不是我们的）。"""
        endpoint = self._require_endpoint(options)
        kwargs = Assembly.connect(options, timeout=options.timeouts.connect, over_cdp=True)
        try:
            browser = playwright.chromium.connect_over_cdp(endpoint, **kwargs)
        except Exception as err:  # noqa: BLE001 - 统一翻译成框架异常，由 Engine 决定是否重试
            raise EngineError(
                f"CDP 连接失败：{endpoint}（{err}）{self._endpoint_origin(options)}"
            ) from err
        return OpenResult(browser=browser, context=None, owns_browser=False)


class WsConnect(_BrowserStrategy):
    """通过 WebSocket 端点连到远程浏览器（容器 / Selenium Grid / Browserless：同为别人的浏览器）。"""

    name: ClassVar[str] = "ws"
    requires_endpoint: ClassVar[bool] = True

    def open(
        self,
        playwright: Any,
        options: EngineOptions,
        stack: ResourceStack,
        *,
        owner: str,
    ) -> OpenResult:
        """通过 WebSocket 端点连上去；**不登记** browser。"""
        endpoint = self._require_endpoint(options)
        browser_type = self._browser_type(playwright, options)
        kwargs = Assembly.connect(options, timeout=options.timeouts.connect, over_cdp=False)
        try:
            browser = browser_type.connect(endpoint, **kwargs)
        except Exception as err:  # noqa: BLE001 - 统一翻译成框架异常
            raise EngineError(
                f"WebSocket 连接失败：{endpoint}（{err}）{self._endpoint_origin(options)}"
            ) from err
        return OpenResult(browser=browser, context=None, owns_browser=False)


class PersistentLaunch(_BrowserStrategy):
    """持久化用户目录：返回的是 context，**browser 不可达**（引擎既定行为）。"""

    name: ClassVar[str] = "persistent"

    def open(
        self,
        playwright: Any,
        options: EngineOptions,
        stack: ResourceStack,
        *,
        owner: str,
    ) -> OpenResult:
        """用 ``user_data_dir`` 启动持久化上下文；context 登记即拥有（它同时代表浏览器进程）。"""
        if not options.user_data_dir:
            raise ConfigError(
                "persistent 策略需要 user_data_dir（用户目录，登录态与缓存在这里持久化）；"
                "当前配置里没有"
            )
        browser_type = self._browser_type(playwright, options)
        kwargs = Assembly.persistent_context(options, timeout=options.timeouts.launch)
        context = stack.open(
            lambda: browser_type.launch_persistent_context(options.user_data_dir, **kwargs),
            owner=owner,
        )
        return OpenResult(browser=None, context=context, owns_browser=False)


class Strategies:
    """策略注册表（声明式类属性表，与 ``Profiles`` / ``Backends`` / ``Screens`` /
    ``EventBindings`` 同一约定）。

    ``TABLE`` 是**只读视图**（``MappingProxyType``）：查询随意（``names()`` / ``get()`` /
    迭代 / 下标），赋值当场 ``TypeError``。扩展走 :meth:`register`——业务侧自定义连接方式
    （如内网专用隧道）登记后，``EngineOptions(strategy=...)`` 的构造期校验立即接受该名字
    （校验读的是本注册表，不是出厂常量 :data:`~ui_ops.engine.options.STRATEGY_NAMES`）。
    """

    #: 真正的表（可变）。**只有** :meth:`register` 与测试的快照/还原允许碰它。
    _TABLE: dict[str, type] = {
        "launch": LocalLaunch,
        "cdp": CdpConnect,
        "ws": WsConnect,
        "persistent": PersistentLaunch,
    }

    #: 公开面：``_TABLE`` 的只读视图（``MappingProxyType`` 是架构测试
    #: ``_IMMUTABLE`` 白名单里的类型——「可注册、不可改写」由类型保证）。
    TABLE: MappingProxyType[str, type] = MappingProxyType(_TABLE)

    @classmethod
    def register(cls, name: str, strategy_cls: type) -> type:
        """登记一个**自定义连接策略**（``TABLE`` 只读，这是唯一的扩展入口）。

        :param name: 策略名，会出现在 ``EngineOptions(strategy=...)`` 与报错候选清单里
        :param strategy_cls: 策略类——必须**能无参构造**（:meth:`get` 用 ``cls()``
            实例化）且满足 :class:`LaunchStrategy` 协议（``name`` / ``requires_endpoint`` /
            ``open``）
        :raises ConfigError: 名字为空/重复、入参不是类、无法无参构造、不满足协议

        Example（业务侧自定义策略）::

            from ui_ops.engine.strategies import Strategies

            class TunnelConnect:
                name = "tunnel"
                requires_endpoint = True

                def open(self, playwright, options, stack, *, owner):
                    ...

            Strategies.register("tunnel", TunnelConnect)
            # 此后 EngineOptions(strategy="tunnel") 构造通过

        校验在**登记那一刻**完成（含一次试构造），坏策略不会等到 ``Engine.start`` 才炸；
        登记失败时原表原封不动。
        """
        if not isinstance(name, str) or not name:
            raise ConfigError(f"策略名必须是非空字符串，收到 {name!r}")
        if not isinstance(strategy_cls, type):
            raise ConfigError(
                f"Strategies.register 需要一个策略类，收到 {type(strategy_cls).__name__}"
            )
        if name in cls._TABLE:
            raise ConfigError(
                f"策略名 {name!r} 已被占用（现有实现：{cls._TABLE[name].__name__}）；"
                f"重名登记会让同名的两种连接方式无法区分，请换一个名字"
            )
        try:
            probe = strategy_cls()
        except Exception as err:  # noqa: BLE001 - 任何构造失败都是「这个类不能登记」
            raise ConfigError(
                f"策略类 {strategy_cls.__name__} 必须能无参构造"
                f"（Strategies.get 会 cls() 实例化）：{type(err).__name__}: {err}"
            ) from err
        if not isinstance(probe, LaunchStrategy):
            raise ConfigError(
                f"策略类 {strategy_cls.__name__} 不满足 LaunchStrategy 协议"
                f"（需要 name / requires_endpoint 与 open(playwright, options, stack, *, owner)）"
            )
        cls._TABLE[name] = strategy_cls
        return strategy_cls

    @classmethod
    def names(cls) -> tuple[str, ...]:
        """全部策略名（顺序固定：内置四种在前，自定义按登记顺序追加）。"""
        return tuple(cls.TABLE)

    @classmethod
    def get(cls, name: str) -> LaunchStrategy:
        """按名字取策略实例；未知名字抛 :class:`ConfigError`（装配期失败，不是运行时 ``KeyError``）。"""
        strategy_cls = cls.TABLE.get(name)
        if strategy_cls is None:
            raise ConfigError(
                f"未知的连接策略 {name!r}；应为 {list(cls.names())} 之一"
            )
        return strategy_cls()


__all__ = [
    "CdpConnect",
    "LaunchStrategy",
    "LocalLaunch",
    "OpenResult",
    "PersistentLaunch",
    "Strategies",
    "WsConnect",
]
