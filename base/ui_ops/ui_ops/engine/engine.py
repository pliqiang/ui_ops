"""Engine 门面：Playwright、Browser 与连接策略的生命周期。

设计依据：``doc/architecture/04-engine-layer.md`` 决策 1（连接策略）、决策 2（所有权分层）
与决策 4（超时与单位）。

四件事在这里汇合：

1. **策略选择**：``EngineOptions.strategy`` 查 :class:`~ui_ops.engine.strategies.Strategies`
   注册表——未知策略在**装配期**抛 :class:`~ui_ops.errors.ConfigError`，
   绝不静默按 ``launch`` 处理（静默降级正是要消除的失效模式）；
2. **启动重试**：沿用旧包的语义（默认 3 次 + 递增退避），但**只包住策略的开启动作**，
   不包住 ``sync_playwright().start()``——理由见 :meth:`Engine._start_playwright`
   （同进程重复失败启动会踩事件循环陷阱，那是 Phase 1 实测到的进程级事实）；
3. **所有权**：``owns_browser=False`` 时浏览器**从不出现在资源栈里**，
   因此 ``shutdown()`` 不可能误关别人的浏览器——判据消失，而不是埋在一处容易改坏的条件里；
4. **版本检查**：启动前过 :mod:`ui_ops.engine.compat`（过低硬失败、过高发 warning）。

关于「作用域工厂」：``Engine.new_scope`` 曾靠函数体内 import ``Scope`` 来避开
``engine → scope → engine`` 的模块级循环。**把 import 写进函数体不消除依赖，只隐藏它**，
所以那不是「依赖方向没有反转」，而是循环被藏起来了。该工厂已移到
:meth:`ui_ops.scope.scope.Scope.open`——作用域是用引擎的东西，引擎不认识作用域，
依赖方向才是真的单向（``scope → engine``）。架构测试守护这条边界。
"""

from __future__ import annotations

import itertools
import logging
import time
from typing import Any, ClassVar, Optional

from playwright.sync_api import sync_playwright

from ..errors import ConfigError, EngineError
from . import compat
from .assembly import Assembly
from .context import Context
from .options import EngineOptions, Timeouts
from .profile import Profiles
from .screen import Screens
from .stack import ResourceStack
from .strategies import LaunchStrategy, OpenResult, Strategies

#: 受支持的连接策略名（与 :class:`Strategies` 的注册表同源，测试会守护两者一致）
SUPPORTED_STRATEGIES: tuple[str, ...] = Strategies.names()

_LOG = "ui_ops.engine"


def prepare(options: EngineOptions) -> EngineOptions:
    """装配期展开的**唯一入口**：先档位（``Profiles.expand``）后屏幕（``Screens.expand``）。

    阶段4.2 起**编排收进引擎**：任何调用方（pytest 插件 / 桌面壳 / 脚本）只需把配置交给
    :meth:`Engine.start`，展开与全部装配期校验（未知档位/预设、策略矛盾、缺必需字段、
    二进制不可用、窗口参数冲突）都发生在**同一条路径**上——此前由调用方自己拼 expand 链，
    拼接顺序错了（先屏幕后档位）会静默跳过冲突检测；现在结构上不再存在这种自由度。

    幂等：``policy`` 已解析（配置已展开过）时**原样返回**，绝不二次合并
    （双重展开会把档位参数合并两遍——守卫本身在 ``Profiles.expand`` 里）；
    无档位/无预设时两级都是恒等函数。
    """
    return Screens.expand(Profiles.expand(options))


class Driver:
    """引擎驱动的**资源适配器**：把 ``stop()`` 适配成资源栈认识的 ``close()``。

    为什么必须有这一层：资源栈的释放约定是 ``close()``，而引擎驱动的释放方法叫 ``stop()``，
    它**没有** ``close()``。Phase 1 直接把驱动对象登记进栈，于是栈的
    ``getattr(obj, "close", None)`` 拿到 ``None`` 就静默跳过了——「登记即拥有」
    成了一句空话，``shutdown()`` 并不会停掉驱动进程（真实浏览器进程也因此不受影响地留着）。

    这个 bug 在 Phase 1 的测试里看不出来（替身同样没有 ``close()``），
    是 Phase 2 加「必须真的调用释放」的断言时才暴露的，细节见 ``PHASE2_FINDINGS.md``。
    现在栈遇到没有 ``close()`` 的资源会记 warning，同类问题不会再静默。
    """

    __slots__ = ("_playwright",)

    def __init__(self, playwright: Any) -> None:
        self._playwright = playwright

    @property
    def raw(self) -> Any:
        """原生 Playwright 对象（引擎内部流转用）。"""
        return self._playwright

    def close(self) -> None:
        """停止驱动（资源栈按 ``close()`` 调用它）。"""
        self._playwright.stop()

    def __repr__(self) -> str:  # noqa: D105 - 诊断用
        return f"<Driver {self._playwright!r}>"


class Engine:
    """引擎门面：起停 Playwright 与 Browser，并派生 Context / Scope。"""

    #: 本层在资源栈里的**层名**。注意它不是 owner——
    #: owner 必须是实例唯一标识（``engine#1``），否则两个引擎共用一个栈时会互相关闭
    #: （Phase 1 在 ``close_own("scope")`` 上踩过同一个坑）。
    LAYER: ClassVar[str] = "engine"

    #: 实例序号：给每个 Engine 一个唯一 owner。**类属性**而不是模块级全局，
    #: 因此它不属于「模块级可变全局」（架构测试守护的那条规则针对模块命名空间）。
    _instance_seq: ClassVar[itertools.count] = itertools.count(1)

    def __init__(self, options: Optional[EngineOptions] = None) -> None:
        self._options = options or EngineOptions()
        self._stack = ResourceStack()
        self._owner = f"{self.LAYER}#{next(Engine._instance_seq)}"
        self._playwright: Any = None
        self._driver: Optional[Driver] = None
        self._browser: Any = None
        self._owns_browser = False
        #: 首次 `bind_for_takeover` 得到的端点（引擎只允许 bind 一次，见该方法说明）
        self._takeover_endpoint: str = ""
        #: 首次 bind 时用的参数 `(host, port, workspace_dir)` —— 重复调用时用于**比对**：
        #: 参数不同必须报错，绝不能静默返回旧端点（那会让调用方以为拿到了想要的形态）
        self._takeover_params: tuple[Any, Any, Any] = (None, None, None)
        self._launched_process = False
        self._persistent: Optional[Context] = None
        self._persistent_claimed = False
        self._contexts: list[Context] = []
        self._started = False
        self._scope_seq = 0

    # ── 配置与观测 ──────────────────────────────────────────────────────────
    @property
    def options(self) -> EngineOptions:
        """当前配置（不可变）。"""
        return self._options

    @property
    def stack(self) -> ResourceStack:
        """资源栈（测试与诊断用）。"""
        return self._stack

    @property
    def owner(self) -> str:
        """本实例在资源栈里的唯一归属名（形如 ``engine#1``）。"""
        return self._owner

    @property
    def started(self) -> bool:
        """引擎是否已启动。"""
        return self._started

    @property
    def owns_browser(self) -> bool:
        """浏览器是否由我们启动（``False`` = 连上去的，释放时绝不关它）。"""
        return self._owns_browser

    @property
    def strategy_name(self) -> str:
        """当前连接策略名（**解析值**：未显式指定即 ``"launch"``，见 ``resolved_strategy``）。"""
        return self._options.resolved_strategy

    @property
    def backend_name(self) -> str:
        """本引擎用的**后端**名（``"playwright"`` / ``"cloakbrowser"``；没走档位时是空串）。

        来源是档位注册表的 ``Profile.backend``（**声明的事实**，不是从路径猜的）。
        阶段4.4 起它是**纯诊断信息**——反检测守卫改由 :attr:`_allow_clock`
        （``ProfilePolicy.clock_allowed``）持有，不再按后端名字判断。
        """
        if not self._options.profile:
            return ""
        try:
            return Profiles.get(self._options.profile).backend
        except Exception:  # noqa: BLE001 - 解析不出来就返回空：**不据此拒绝任何东西**
            return ""

    @property
    def _allow_clock(self) -> bool:
        """反检测守卫的**判定**（阶段4.4 起由 Policy 持有）：无档位/未展开 → ``True``。

        传给引擎创建的每个 :class:`~ui_ops.engine.context.Context`，
        ``Context.clock`` 据此拒绝或放行——「允不允许用 Clock」读档位语义
        （``ProfilePolicy.clock_allowed``），不再按后端名字分支。
        """
        policy = self._options.policy
        return True if policy is None else policy.clock_allowed

    @property
    def browser_version(self) -> str:
        """**实际启动的浏览器构建版本**（未启动时为空串）。

        这是全包里唯一「**实际生效的是什么**」的直接事实 —— 它一个字符串同时回答
        「用的是哪个二进制」与「有没有漂移」（与期望值一比即可），
        而且是启动时记下的 initializer 读：**零往返、零网络、零副作用**。
        取证路径与 ``pairing_note()`` 都靠它，所以绝不能在这里引入 IO。
        """
        if self._browser is None:
            return ""
        try:
            return str(self._browser.version)
        except Exception:  # noqa: BLE001 - 诊断字段，取不到就不报，绝不让取证因它失败
            return ""

    def version_facts(self) -> dict[str, Any]:
        """本次运行的**版本事实**，供证据包与诊断记录（``CLOAKBROWSER_API_REVIEW.md`` P11-④）。

        **为什么返回 ``dict`` 而不是一个类型**：字段类型属于 ``evidence`` 层，
        而 ``engine`` **不能依赖它**（层级方向由 ``test_architecture.py`` 守护）。
        这里只交**事实**，「怎么呈现」由调用方决定 —— 与 ``Scope`` 把
        ``network_log`` 交给采集器是同一种分工。

        **为什么取证需要它**：反检测的收益 100% 来自那个独立二进制，
        而它**会自己后台升版本**（``07`` 决策 C10 / §12.7.1）。因此一次失败现场
        如果不知道「当时跑的是哪个构建」，事后就无法判断结论还成不成立。

        每一项都是纯读（元数据 / 已存字段 / initializer），**不做任何 IO**。
        """
        facts: dict[str, Any] = {
            "playwright": compat.installed_version() or "",
            "required": compat.REQUIRED_VERSION,
            "profile": self._options.profile or "",
            "strategy": self.strategy_name,
            "browser": self.browser_version,
            # cloakbrowser **包**版本：独立二进制路径上，backend 依赖它的多个私有面
            # （get_chromium_version / _download_and_extract / binary_info 字段形状），
            # 所以「当时用的是哪个包版本」与「哪个构建」一样是事后判断结论的前提。
            # 未安装（自带浏览器路径）时是空串——纯读，零副作用。
            "cloakbrowser": compat.installed_cloakbrowser_version() or "",
        }
        # 「这个组合验过没有」（R8 反向铆钉）：带了 executable_path 就是**外部二进制**，
        # 它的版本要按独立二进制那一轴去比；否则是自带浏览器（那一轴记的是 None）。
        facts["pairing_gap"] = (
            compat.pairing_gap(
                facts["playwright"] or None,
                facts["browser"] if self._options.executable_path else None,
            )
            or ""
        )
        return facts

    @property
    def contexts(self) -> tuple[Context, ...]:
        """本引擎创建的 context 句柄（诊断泄漏用；顺序即创建顺序）。"""
        return tuple(self._contexts)

    # ── 生命周期 ────────────────────────────────────────────────────────────
    def start(self) -> "Engine":
        """启动 Playwright 并按配置的策略开启浏览器/上下文；重复调用是幂等的。

        阶段4.2 起，**档位与屏幕预设的展开在启动路径上自动完成**（编排收进引擎，
        见 :func:`prepare`）：``policy`` 非空视为已展开、幂等跳过；否则无论谁装配的
        配置都先过一遍展开——装配期错误（窗口参数冲突、缺依赖、未知档位）在
        **碰浏览器之前**就报出来。

        任何一步失败都会**回滚已经登记的资源**（资源栈的异常路径），
        不会留下「Playwright 起来了但浏览器没起来」的半成品状态。
        """
        if self._started:
            return self
        if self._options.policy is None:
            # ``policy`` 非空 = 配置已展开过（幂等守卫），原样使用；
            # 无档位/无预设时 prepare 是恒等函数，不会无中生有。
            self._options = prepare(self._options)
        strategy = Strategies.get(self._options.resolved_strategy)
        compat.ensure_supported()
        driver = self._start_playwright()
        try:
            result = self._open_with_retry(strategy, driver.raw)
            self._adopt_result(result)
        except BaseException:
            # 启动失败（含配置错误）：回滚已登记的资源，不留半成品状态。
            # 是否需要重试已经由 _open_with_retry 决定（配置错误不重试、其余按配置重试）。
            self._rollback()
            raise

        # ── 声明与事实的一致性校验（07 §2.3.2）────────────────────────────────
        # ``ResourceStack`` 的「登记即拥有」依赖 ``owns_browser``，而它派生自档位的
        # ``Ownership``。两者不一致时后果都是重的：
        #
        #   声明 OURS 但实际 owns_browser=False → **漏登记 → 进程泄漏**
        #   声明 EXTERNAL 但实际 owns_browser=True → **多登记 → 关掉使用者的浏览器**
        #
        # 归为 ``EngineError`` 而非 ``ConfigError``：这是**框架实现缺陷**
        # （档位注册表与策略对不上），不是使用者写错了配置。
        policy = self._options.policy
        if policy is not None and policy.owns_browser != result.owns_browser:
            raise EngineError(
                f"档位 {self._options.profile!r} 声明 ownership={policy.ownership.value}"
                f"（即 owns_browser={policy.owns_browser}），"
                f"但策略 {strategy.name!r} 返回 owns_browser={result.owns_browser}；"
                f"这是框架实现缺陷，不是配置错误 —— 请检查档位注册表与策略的对应关系"
            )

        self._playwright = driver.raw
        self._driver = driver
        self._browser = result.browser
        self._owns_browser = result.owns_browser
        self._launched_process = bool(result.context is not None) or (
            result.owns_browser and result.browser is not None
        )
        self._started = True
        logging.getLogger(_LOG).debug(
            "引擎已启动：owner=%s strategy=%s owns_browser=%s browser=%s",
            self._owner,
            strategy.name,
            self._owns_browser,
            "有" if self._browser is not None else "无（持久化模式）",
        )
        return self

    def shutdown(self) -> None:
        """关闭引擎（幂等）。

        释放顺序由资源栈保证逆序：页面 → context → browser → Playwright。
        ``owns_browser=False`` 时浏览器**没有登记在栈里**，因此这里不会关它。

        两层顺序刻意分开：

        1. 先释放**其他层**（scope）漏掉的资源，并告警——上层漏关是真问题，不能静默；
        2. 再释放本层：浏览器（若拥有）→ 停止 Playwright。

        先子后父，避免「浏览器已经关了、又去关它的 context」这种顺序错乱。
        """
        leaked = tuple(owner for owner in self._stack.owners if owner != self._owner)
        logger = logging.getLogger(_LOG)
        if leaked:
            logger.warning(
                "Engine.shutdown 时仍有未释放的作用域资源：%s（由引擎兜底关闭；"
                "正常情况下应由 Scope.__exit__ 释放）",
                list(leaked),
            )
            for owner in leaked:
                self._stack.close_own(owner)
        self._stack.close_own(self._owner)

        if self._launched_process and self._options.timeouts.shutdown_grace > 0:
            # 旧包在 stop() 里硬编码了 2 秒等待（浏览器进程与文件句柄真正释放）。
            # 现在它是配置项（Timeouts.shutdown_grace），且只在我们**真的启动过进程**时等：
            # 连别人的浏览器时白等 2 秒毫无意义。
            time.sleep(self._options.timeouts.shutdown_grace)

        self._playwright = None
        self._driver = None
        self._browser = None
        self._owns_browser = False
        self._launched_process = False
        self._persistent = None
        self._persistent_claimed = False
        self._contexts = []
        self._started = False
        # 浏览器没了，之前那个接管端点与参数记录也就失效了（下次启动要重新 bind）
        self._takeover_endpoint = ""
        self._takeover_params = (None, None, None)

    def __enter__(self) -> "Engine":
        return self.start()

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        self.shutdown()
        return False

    # ── 派生 ────────────────────────────────────────────────────────────────
    def new_context(self, **context_overrides: Any) -> Context:
        """创建新的 BrowserContext（每个作用域一个）。

        三种「有独立 browser」的策略（``launch`` / ``cdp`` / ``ws``）都走
        ``browser.new_context``。``persistent`` 策略**只能有一个 context**
        （引擎的既定限制：持久化上下文就是浏览器本身），因此它返回启动时创建的那一个，
        第二次调用直接报错——多身份场景必须换用 ``launch`` 策略，
        而不是两个 scope 悄悄共用一个 context（那会静默丢掉隔离）。

        :param context_overrides: 逐次覆盖 :class:`ContextOptions` 的字段
            （同样过 :class:`Assembly` 的白名单校验，写错的键会立刻抛 ``ConfigError``）
        """
        if not self._started:
            raise EngineError("引擎尚未启动；请先调用 Engine.start() 或把它当上下文管理器使用")
        if self._persistent is not None:
            if context_overrides:
                raise ConfigError(
                    "persistent 策略的 context 在启动时就已创建，无法再覆盖 "
                    f"{sorted(context_overrides)}；请在 EngineOptions.context 里声明"
                )
            if self._persistent_claimed:
                raise EngineError(
                    "persistent 策略只能提供一个 context（持久化上下文即浏览器本身）；"
                    "需要多身份/多 context 请改用 launch 策略"
                )
            self._persistent_claimed = True
            return self._persistent
        if self._browser is None:
            raise EngineError("引擎没有可用的 browser，无法创建 context（持久化模式请用启动时创建的 context）")

        # ── 档位对 context 的两种非默认语义（07 §5.3 / §5.5）───────────────────
        # 读 Policy，**不比较档位名** —— 判据从代码里消失，新档位只要声明自己的
        # Policy 就行，这里一行都不用改。
        isolation = self._options.policy.isolation if self._options.policy is not None else None
        if isolation is not None:
            if isolation.context == "existing":
                return self._attach_existing_context()
            if isolation.context != "per_worker":
                raise EngineError(self._unsupported_context_scope(isolation.context))

        self._scope_seq += 1
        owner = f"scope#{self._scope_seq}"
        kwargs = Assembly.context(
            self._options.context,
            passthrough=self._options.context_options,
            extra=context_overrides,
        )
        try:
            raw = self._browser.new_context(**kwargs)
        except Exception as err:  # noqa: BLE001 - 统一翻译为框架异常
            raise EngineError(f"创建 BrowserContext 失败：{err}") from err
        handle = Context(
            raw,
            stack=self._stack,
            owner=owner,
            timeouts=self._options.timeouts,
            backend=self.backend_name,
            allow_clock=self._allow_clock,
        )
        # 句柄登记在**引擎层**：它有两个职责——作用域正常关闭时由 Context.close() 关掉，
        # 以及作用域漏关时由 Engine.shutdown() 兜底。注意这与「context 自己的 owner」
        # （scope#N，用于释放页面）是两个不同的作用域，因此不会互相递归。
        self._stack.register(handle, owner=self._owner)
        self._contexts.append(handle)
        return handle

    def _attach_existing_context(self) -> Context:
        """**借用**一个已存在的 BrowserContext（``IsolationPolicy.context='existing'``）。

        ``attached`` 档位即此语义：接进使用者**已经开着**的那个浏览器，并且
        **只读**——绝不关它、绝不关它里面的页面（``Mutability.READ_ONLY``）。
        借用语义落在 :class:`~ui_ops.engine.context.Context` 的 ``borrowed=True`` 上，
        本方法只负责「找到那一个」并造出句柄。

        **为什么必须恰好一个**：

        * **0 个**说明压根没接上（端点写错 / 浏览器不是用 ``--remote-debugging-port`` 起的）。
          这时替他新建一个 context 是最坏的选择——他会看到一个空白页，
          然后以为「我的标签页不见了」；
        * **多个**说明**有歧义**。替他挑一个，他会在一张错的标签页上跑用例，
          而报错现场离真正原因很远。

        两种都报错并**列出实际看到的东西**，不猜。这与 ``persistent`` 策略对
        「只能有一个 context」的处置同型（那里第二次调用直接报错）。

        **不登记**：借来的 context 不归我们释放。这与 ``owns_browser=False`` 的 browser
        是同一条纪律——「登记即拥有」，不登记就不可能在 ``shutdown()`` 里被误关，
        也不依赖任何「关之前先判断一下」的运行时条件。
        """
        existing = list(self._browser.contexts)
        if not existing:
            raise EngineError(
                "档位要求复用**已存在**的 BrowserContext（IsolationPolicy.context='existing'，"
                "attached 档位即此语义），但当前浏览器一个 context 都没有。\n"
                "  通常意味着端点没接到真正开着的那个浏览器——请确认它以 "
                "--remote-debugging-port 启动、且 --po-endpoint 指向它。"
            )
        if len(existing) > 1:
            listing = "\n".join(
                f"    [{index}] {self._context_pages_hint(raw)}"
                for index, raw in enumerate(existing)
            )
            raise EngineError(
                f"档位要求复用已存在的 BrowserContext，但当前浏览器有 {len(existing)} 个，"
                "无法判断该接哪一个（框架不替你猜——挑错了会在别的标签页上跑用例）：\n"
                f"{listing}\n"
                "  请只留一个 context（关掉多余的隐私窗口）后重试。"
            )
        self._scope_seq += 1
        handle = Context(
            existing[0],
            stack=self._stack,
            owner=f"scope#{self._scope_seq}",
            timeouts=self._options.timeouts,
            borrowed=True,
            backend=self.backend_name,
            allow_clock=self._allow_clock,
        )
        self._contexts.append(handle)
        return handle

    @staticmethod
    def _context_pages_hint(raw: Any) -> str:
        """一行可读的 context 描述（页面数与 URL），用于「有多个 context」的报错。

        诊断信息本身**不值得让报错失败**——读不到就如实说读不到。
        """
        try:
            urls = [getattr(page, "url", "") or "<about:blank>" for page in raw.pages]
        except Exception:  # noqa: BLE001 - 诊断路径：读不到就退化成一句说明
            return "<无法读取该 context 的页面>"
        shown = ", ".join(urls[:5]) + (" …" if len(urls) > 5 else "")
        return f"{len(urls)} 个页面：{shown}"

    @staticmethod
    def _unsupported_context_scope(scope: str) -> str:
        """``IsolationPolicy.context`` 既不是 ``per_worker`` 也不是 ``existing`` 时的报错文本。

        目前只剩 ``forbidden`` 会走到这里（``existing`` 已由 :meth:`_attach_existing_context`
        实现）。**为什么是报错而不是「退化成新建一个」**：``forbidden`` 表示
        「一个 context 都不许建」，建了就是污染别人的共享资源；静默退化会让使用者
        看到与预期完全不同的东西。
        """
        return (
            f"档位的 IsolationPolicy.context={scope!r} 不允许创建 BrowserContext，"
            f"但调用方请求创建；这是档位语义与调用方的矛盾（不静默降级为新建）"
        )

    # 关于「作用域工厂」：``new_scope`` 已移到 :meth:`ui_ops.scope.scope.Scope.open`。
    # 工厂原先是 ``Engine.new_scope``，只能靠函数体内 ``from ..scope.scope import Scope``
    # 成立——那是一个 ``engine → scope → engine`` 的循环被藏起来，不是依赖方向正确。
    # 作用域是**用**引擎的东西，引擎不该认识作用域；移走上层后循环消失，
    # 返回类型也从 ``Any`` 变成真实的 ``Scope``。
    # （旧 docstring 曾断言「engine 仍然是底层，依赖方向没有反转」——函数体内 import
    #  不消除依赖，只隐藏它，所以那句断言不成立。）

    # ── 内部 ────────────────────────────────────────────────────────────────
    def _start_playwright(self) -> Any:
        """启动 Playwright 驱动进程并登记（**不重试**）。

        ⚠️ 这里刻意不做重试，与旧包「每次尝试都重新 ``sync_playwright().start()``」不同。
        原因是 Phase 1 实测到的**进程级事实**：一次失败的 ``sync_playwright()`` 会把事件循环
        状态留在进程里，同进程第二次 ``start()`` 会报
        ``It looks like you are using Playwright Sync API inside the asyncio loop``。
        也就是说「试错式启动驱动」在同步 API 下是自毁的：重试不但救不回来，还会让真正的
        失败原因被更晚的、看起来毫不相干的报错盖掉。

        因此重试只包住**策略的开启动作**（浏览器启动 / 连接），那才是瞬时失败会发生的地方。
        本决策记入 ``PHASE2_FINDINGS.md``。
        """
        try:
            return self._stack.open(lambda: Driver(sync_playwright().start()), owner=self._owner)
        except Exception as err:  # noqa: BLE001 - 驱动起不来时给出框架语言
            raise EngineError(f"启动引擎驱动失败（不做重试，见 Engine._start_playwright 文档）：{err}") from err

    def _open_with_retry(self, strategy: LaunchStrategy, playwright: Any) -> OpenResult:
        """按配置重试策略的开启动作（默认 3 次，退避 ``attempt * startup_backoff``）。"""
        attempts = self._options.startup_attempts
        backoff = self._options.startup_backoff
        logger = logging.getLogger(_LOG)
        last_error: Optional[BaseException] = None
        for attempt in range(1, attempts + 1):
            before = len(self._stack)
            try:
                return strategy.open(playwright, self._options, self._stack, owner=self._owner)
            except ConfigError:
                # 配置错误重试没有意义（endpoint / user_data_dir 缺失之类）
                raise
            except Exception as err:  # noqa: BLE001 - 翻译成框架异常后再决定重试
                last_error = err
                if len(self._stack) != before:
                    # 不变量：单次尝试要么成功、要么什么都没登记。
                    # 破坏了就不能再重试，否则会带着半成品状态继续（比失败更糟）。
                    raise EngineError(
                        f"{strategy.name} 策略的开启动作在中途失败且留下了未释放资源"
                        f"（栈内 {before} → {len(self._stack)}）；已停止重试。原始错误：{err}"
                    ) from err
                if attempt >= attempts:
                    break
                delay = backoff * attempt
                logger.warning(
                    "%s 策略第 %d/%d 次开启失败（%s）；%.1fs 后重试",
                    strategy.name,
                    attempt,
                    attempts,
                    err,
                    delay,
                )
                time.sleep(delay)
        raise EngineError(
            f"引擎启动失败（策略 {strategy.name}，已尝试 {attempts} 次）：{last_error}"
        ) from last_error

    def _adopt_result(self, result: OpenResult) -> None:
        """把策略产出的持久化 context 包成框架句柄（其余策略这里什么都不做）。"""
        if result.context is None:
            return
        self._scope_seq += 1
        handle = Context(
            result.context,
            stack=self._stack,
            owner=f"scope#{self._scope_seq}",
            timeouts=self._options.timeouts,
            backend=self.backend_name,
            allow_clock=self._allow_clock,
        )
        self._stack.register(handle, owner=self._owner)
        self._contexts.append(handle)
        self._persistent = handle

    def _rollback(self) -> None:
        """启动失败：回滚本层已登记的资源，不留半成品状态。

        ``close_own`` 会把驱动一并停掉（驱动由 :class:`Driver` 适配成 ``close()``），
        因此「驱动起来了、浏览器没起来」不会留下孤儿进程。
        """
        self._stack.close_own(self._owner)
        self._playwright = None
        self._driver = None
        self._browser = None
        self._owns_browser = False
        self._launched_process = False
        self._persistent = None
        self._contexts = []
        # 浏览器没了，接管端点与参数记录随之失效（下次启动要重新 bind）
        self._takeover_endpoint = ""
        self._takeover_params = (None, None, None)

    def timeouts(self) -> Timeouts:
        """当前超时配置（单位秒）。"""
        return self._options.timeouts

    # ── 人工接管（N10） ─────────────────────────────────────────────────────
    def bind_for_takeover(
        self,
        title: str,
        *,
        host: Optional[str] = None,
        port: Optional[int] = None,
        workspace_dir: Optional[str] = None,
    ) -> str:
        """把**正在运行**的浏览器暴露出去，供人工或外部工具接管（N10）。

        场景：**用例卡住了**。与其盯着日志猜，不如把浏览器挂出去，
        用 ``playwright-cli`` / MCP / Playwright Inspector 直接连上去看现场——
        元素到底在不在、有没有遮罩、控制台报了什么。

        :param title: 浏览器服务的名字（用于识别；多个引擎时区分彼此）
        :param host: 绑定的主机。**给了 host 或 port 就建 WebSocket 服务**
            （跨进程 / 跨机器可达）；都不给则建**命名管道**（仅本机，Windows 上是 ``\\\\.\\pipe\\...``）
        :param port: 绑定的端口；``0`` 表示让系统挑一个空闲端口
        :param workspace_dir: 关联的工作目录（可选，供外部工具展示用）
        :returns: 连接端点（``endpoint`` 字段）——把它交给外部工具即可连上
        :raises EngineError: 引擎未启动，或当前浏览器不支持 ``bind()``
            （需 ``playwright >= 1.59``；``persistent`` 策略下 browser 不可达）

        .. code-block:: python

            endpoint = engine.bind_for_takeover("卡住的用例", port=0)
            print(endpoint)   # 形如 ws://127.0.0.1:54321/...

        .. note::
           **这是调试通道，不是测试通道**。它不改变引擎的所有权语义：
           浏览器仍然由本引擎持有与释放（``owns_browser`` 不变），
           外部工具只是**接上去看**。因此不要在用例里用它做正常流程的断言。

        .. note::
           **引擎限制：同一个浏览器只能 bind 一次。** 实测第二次调用会得到
           ``Browser.bind: Server is already started.``（这是 Playwright 的行为，
           不是本框架的判定）。因此本方法**记住首次的端点并直接复用**：
           重复调用不会报错、也不会开第二个服务，返回的始终是同一个端点。
           要换端点需要重启浏览器——那是会话级决定，不该藏在调试方法里。

        :raises EngineError: 引擎未启动；或**用不同的 host/port 重复调用**（见下）。

        .. warning::
           **参数不一致时必须报错，不能静默返回旧端点**（实测踩到过）：
           引擎只允许 bind 一次，于是「先用命名管道 bind、再传 host/port 调一次」
           会拿回那个**管道端点**——而调用方以为自己要的是 WebSocket。
           这种「返回了别的东西却看起来成功」正是本框架要消除的失效模式，
           所以这里**显式比对参数**并在不一致时报错。
        """
        if not self._started or self._browser is None:
            raise EngineError(
                "引擎未启动（或该策略下 browser 不可达，如 persistent），"
                "无法 bind_for_takeover；请先 start()"
            )

        # 引擎只允许 bind 一次：已经绑过就复用，但**参数必须一致**。
        if self._takeover_endpoint:
            requested = (host, port, workspace_dir)
            if requested != self._takeover_params:
                raise EngineError(
                    f"该浏览器已经暴露过，且**参数不同**，无法再次 bind"
                    f"（引擎只允许 bind 一次）。\n"
                    f"  已有端点：{self._takeover_endpoint}\n"
                    f"  原参数：host={self._takeover_params[0]!r} "
                    f"port={self._takeover_params[1]!r} "
                    f"workspace_dir={self._takeover_params[2]!r}\n"
                    f"  本次请求：host={host!r} port={port!r} workspace_dir={workspace_dir!r}\n"
                    f"  要换形态请重启浏览器（那是会话级决定）；"
                    f"或直接用已给出的端点。"
                )
            logging.getLogger(_LOG).debug(
                "浏览器已暴露过，复用既有端点：%s", self._takeover_endpoint
            )
            return self._takeover_endpoint

        kwargs: dict[str, Any] = {}
        if host is not None:
            kwargs["host"] = host
        if port is not None:
            kwargs["port"] = port
        if workspace_dir is not None:
            kwargs["workspace_dir"] = workspace_dir

        try:
            result = self._browser.bind(title, **kwargs)
        except AttributeError as err:  # 引擎版本过旧
            raise EngineError(
                f"当前 Playwright 没有 browser.bind()（需 >=1.59）：{err}"
            ) from err
        except Exception as err:  # noqa: BLE001 - 统一翻译成框架异常
            raise EngineError(f"暴露浏览器供接管失败（title={title!r}）：{err}") from err

        endpoint = self._extract_endpoint(result)
        if not endpoint:
            raise EngineError(
                f"引擎返回的 bind 结果里没有可用端点：{result!r}\n"
                f"（不同 Playwright 版本的返回结构可能不同；"
                f"本框架读 ``['endpoint']``）"
            )
        self._takeover_endpoint = endpoint
        self._takeover_params = (host, port, workspace_dir)
        logging.getLogger(_LOG).info(
            "浏览器已暴露供接管：title=%s endpoint=%s", title, endpoint
        )
        return endpoint

    @staticmethod
    def _extract_endpoint(result: Any) -> str:
        """从 ``browser.bind()`` 的返回值里取出端点字符串（取不到时返回空串）。

        单独一个函数是为了让「结构变了」这件事**只有一处判断**：
        `bind` 的返回是 ``{'endpoint': str}``，但不同版本可能加字段或改形状，
        这里只认 ``endpoint`` 键，不把整个 dict 字符串化当端点（那会返回一段
        看起来像端点的垃圾，比空串更危险）。
        """
        if isinstance(result, str):
            return result
        if isinstance(result, dict):
            value = result.get("endpoint")
            return str(value) if value else ""
        return ""

    def __repr__(self) -> str:  # noqa: D105 - 诊断用
        state = "已启动" if self._started else "未启动"
        return (
            f"<Engine {self._owner} {state} strategy={self._options.resolved_strategy} "
            f"browser={self._options.browser} headless={self._options.headless} "
            f"owns_browser={self._owns_browser}>"
        )
