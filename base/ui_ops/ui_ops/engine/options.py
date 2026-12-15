"""引擎层纯数据配置。

三个 frozen dataclass：

* :class:`Timeouts` —— 全框架唯一的时间事实源，单位统一为**秒**；
* :class:`ContextOptions` —— BrowserContext / 持久化上下文的创建参数；
* :class:`EngineOptions` —— 引擎级配置（浏览器、连接策略、启动重试），聚合上面两者。

设计依据：``doc/architecture/04-engine-layer.md`` 决策 1（连接策略）、决策 3（装配）与决策 4（超时与单位）。

**为什么全部 frozen**：配置只能派生（``fork``），不能原地改写。
旧包 ``managed_context`` 临时改写 ``self.video_config`` 再于 ``finally`` 还原的做法，
在嵌套或并发调用时会串味；不可变配置从类型上杜绝了这件事。

**字段为什么只列这些**：这里的字段是「配置可以表达什么」的**白名单源头**——
``engine/assembly.py`` 的显式映射表逐字段对应到引擎参数，多一个字段就必须多写一行映射，
因此不会出现旧包「反射展开所有字段 → 运行时 ``TypeError``」的失效模式。

**但白名单不再等于「其余参数不可达」**（R7 起）：``EngineOptions`` 另有
``launch_options`` / ``context_options`` 两个**兜底字典**，让长尾参数
（``ignore_default_args`` / ``firefox_user_prefs`` / ``record_har_*`` …）也能到达引擎。
它们**不是绕过校验的后门** —— 装配期仍按目标 API 的**真实签名**做白名单校验，
并且与具名字段**冲突时直接报错**（两处设置同一个引擎参数会造出第二个事实源）。
详见 :meth:`~ui_ops.engine.assembly.Assembly._with_passthrough`。
"""

from __future__ import annotations

from dataclasses import dataclass, field, fields, replace
from typing import TYPE_CHECKING, Any, Mapping, Optional, Sequence

from ..errors import ConfigError

if TYPE_CHECKING:  # 只为注解；运行时不需要，避免 options ↔ policy 的无谓依赖
    from .policy import ProfilePolicy

#: **出厂**的四种连接策略名（与 :class:`~ui_ops.engine.strategies.Strategies` 的注册表一致）。
#: 注意：**校验不读这个常量**——它读 :func:`known_strategy_names`（活注册表），
#: 否则 ``Strategies.register`` 登记的自定义策略会在构造期被这个静态元组拒掉，
#: 注册表就成了装饰品。这里保留它是因为「出厂有哪四种」本身是一处需要断言的事实。
STRATEGY_NAMES: tuple[str, ...] = ("launch", "cdp", "ws", "persistent")


def known_strategy_names() -> tuple[str, ...]:
    """当前**注册表**里的策略名：出厂四种 + 业务侧 ``Strategies.register`` 登记的。

    延迟导入 ``strategies`` 是必须的：该模块在模块级 import 本模块（要 ``EngineOptions``），
    在这里模块级反向 import 会成环；校验发生在构造期（不是导入期），一次函数内 import
    的代价可以忽略。
    """
    from .strategies import Strategies

    return Strategies.names()


@dataclass(frozen=True)
class Timeouts:
    """全框架唯一的时间事实源，单位统一为**秒**。

    唯一换算点是 :func:`ui_ops.units.ms`（中立叶子模块，engine 与上层适配层各自导入它，
    两层之间没有依赖边）；除此之外任何地方都不许出现 ``* 1000``。
    旧包把秒与毫秒混用（``PageIframe.wait_for_frame`` 直接收毫秒），
    调用方按秒传 ``15`` 会得到 15 毫秒——这个陷阱在新框架里从类型和收口两个方向被封死。

    九项覆盖了引擎从起（``launch`` / ``connect`` / ``context``）到停（``shutdown_grace``）
    的全部等待点，另有 ``poll`` 作为 ``settle`` 的轮询间隔（它是间隔不是超时，单独列出）。
    """

    launch: float = 30.0
    connect: float = 30.0
    context: float = 30.0
    navigation: float = 30.0
    action: float = 15.0
    expectation: float = 15.0
    event: float = 120.0
    download: float = 30.0
    shutdown_grace: float = 2.0
    #: settle 的轮询间隔（文档决策 4 提到「超时与轮询间隔全局可调」，此处补上间隔）
    poll: float = 0.25

    def __post_init__(self) -> None:
        """早期拒绝负值：负超时到了引擎层会变成「立刻超时」，排查成本极高。"""
        for name, value in self.as_dict().items():
            if value < 0:
                raise ValueError(f"超时 {name} 不能为负（单位是秒）：{value!r}")

    def as_dict(self) -> dict[str, float]:
        """全部超时的只读视图（``{名字: 秒}``），供诊断与测试枚举。

        **为什么按 :func:`dataclasses.fields(self)` 驱动而不是手工罗列字段名**：
        手工罗列有两个必然漂移点，且第二个比第一个隐蔽得多——

        1. 新增字段时忘了往字典里加一行 → 视图静默少一项，诊断与测试枚举失真；
        2. :meth:`__post_init__` 的负值校验恰恰**靠本方法枚举**全字段——
           手工字典漏掉的新字段，连「负值拒绝」都会一起漏掉
           （负超时到了引擎层会变成「立刻超时」，极难排查，见上）。

        字段驱动让「声明即生效」：新增字段自动进视图、自动被校验，两处漂移一次消除。
        """
        return {item.name: getattr(self, item.name) for item in fields(self)}

    def fork(self, **overrides: float) -> "Timeouts":
        """派生一份改动过的副本（参数名见 :func:`dataclasses.replace`）。"""
        _reject_unknown(self, overrides, kind="Timeouts")
        return replace(self, **overrides)


@dataclass(frozen=True)
class ContextOptions:
    """BrowserContext 的创建参数（纯数据）。

    只声明本阶段支持的字段；未列出的 Playwright 参数到不了引擎，
    这正是「装配期即拒绝未知字段」的一半（另一半在 :class:`~ui_ops.engine.assembly.Assembly`）。

    两处刻意的缺席，写下来避免被当成疏漏：

    * ``base_url`` —— 导航基址属于 ``Scope`` 的语义（``scope.absolute()``），
      放进 context 会造出第二个事实源；
    * ``strict_selectors`` —— 框架的严格模式在定位器解析处实现（能区分「匹配到多个」），
      引擎级开关只会让同一件事有两个开关。
    """

    viewport: Optional[Mapping[str, int]] = None
    locale: Optional[str] = None
    timezone_id: Optional[str] = None
    user_agent: Optional[str] = None
    is_mobile: Optional[bool] = None
    has_touch: Optional[bool] = None
    ignore_https_errors: Optional[bool] = None
    bypass_csp: Optional[bool] = None
    permissions: Optional[Sequence[str]] = None
    extra_http_headers: Optional[Mapping[str, str]] = None
    accept_downloads: Optional[bool] = None
    offline: Optional[bool] = None
    #: 视频产物目录（决策 8：video 是 context 的创建**选项**，不是录制策略）
    record_video_dir: Optional[str] = None
    record_video_size: Optional[Mapping[str, int]] = None
    storage_state: Optional[str] = None
    geolocation: Optional[Mapping[str, float]] = None
    http_credentials: Optional[Mapping[str, str]] = None
    color_scheme: Optional[str] = None
    device_scale_factor: Optional[float] = None
    java_script_enabled: Optional[bool] = None
    no_viewport: Optional[bool] = None
    reduced_motion: Optional[str] = None
    #: 模拟的**屏幕尺寸**（页面里 ``window.screen.width/height``）；``None`` = 用引擎默认
    #: （实测默认值**等于视口**，见 ``07`` §十五）。
    #:
    #: ⚠️ 与 :attr:`EngineOptions.screen` **同名不同物**：那个是屏幕适应**预设名**
    #: （``fullscreen`` / ``fixed`` …），只管「窗口 + 视口」这一对；
    #: 本字段是给页面的**模拟屏幕尺寸**，属于「页面看到的世界长什么样」。
    screen: Optional[Mapping[str, int]] = None
    service_workers: Optional[str] = None

    def __post_init__(self) -> None:
        """语义互斥校验：``viewport`` 与 ``no_viewport`` 是同一个问题的两个答案。

        **为什么这条不放在装配期**（与 ``Profiles.expand`` 那种「装配期报错」不同）：
        它不需要任何环境信息（不看浏览器在不在、不看有头无头），
        在**构造配置的当场**就能判定 —— 越早报错越便宜。

        **为什么用 ``ConfigError`` 而不是本文件其他自检用的 ``ValueError``**：
        另外几处是「单个字段的取值非法」，这一处是「两个字段互相矛盾」，
        而本包对后者的既有口径就是 ``ConfigError``（见 ``PluginOptions`` 的
        ``--po-clear-args`` × ``--po-args``），且插件层正是按这个类型区分
        「配置错了必须失败」与「环境不满足可以 skip」。

        实测（Playwright 1.48）：两者同时给**不会报错**，只会静默产生
        ``innerWidth=1920`` 而 ``outerWidth=800`` 的自相矛盾状态
        （见 ``07`` §十五 / 决策 **C12**）。
        """
        if self.viewport is not None and self.no_viewport:
            raise ConfigError(
                "viewport 与 no_viewport=True 互斥：前者是「固定视口」，"
                "后者是「跟随真实窗口」，同时给不会报错，只会静默产生 "
                "innerWidth 与 outerWidth 不一致的自相矛盾状态。"
                "请只留一处（要固定大小就写 viewport，要跟随窗口就写 no_viewport=True）"
            )

    def fork(self, **overrides: Any) -> "ContextOptions":
        """派生一份改动过的副本。"""
        _reject_unknown(self, overrides, kind="ContextOptions")
        return replace(self, **overrides)


@dataclass(frozen=True)
class EngineOptions:
    """引擎与浏览器的配置。

    :param browser: ``chromium`` / ``firefox`` / ``webkit``（引擎库里浏览器类型的属性名）
    :param strategy: 连接策略的**显式声明**（三态哨兵：``None`` = 未指定，见字段注释），
        四种之一：``launch`` / ``cdp`` / ``ws`` / ``persistent``。它们的不对称是显式建模的
        （见决策 1）：``launch`` 拥有浏览器，``cdp`` / ``ws`` 连到别人的浏览器
        （``owns_browser=False``），``persistent`` 拿不到独立的 browser
        （``OpenResult.browser is None``）。消费点与校验都读
        :attr:`resolved_strategy`（``None`` 解析为 ``"launch"``）；
        显式值与档位声明的策略矛盾时，展开期当场报错（``Profiles._check_strategy``）。
    :param channel: 使用系统安装的浏览器通道（如 ``"chrome"`` / ``"msedge"``），
        在缺少 bundled 浏览器二进制时可以照常跑真实浏览器
    :param slow_mo_ms: 每步动作的额外延迟，单位**毫秒**（沿用 ``--po-slow-mo`` 的既有语义，
        它不是超时，因此不纳入 :class:`Timeouts` 的秒制约定）
    :param endpoint: ``cdp`` 策略的调试端点（如 ``http://127.0.0.1:9222``）
        或 ``ws`` 策略的 WebSocket 地址（如 ``ws://127.0.0.1:9222/devtools/browser/<id>``）
    :param user_data_dir: ``persistent`` 策略的用户目录（登录态持久化）
    :param base_url: 导航基址；``scope.goto(ViewCls)`` 用它把 ``ViewCls.route`` 拼成绝对地址
    :param startup_attempts: 启动尝试次数（沿用旧包语义：3 次）
    :param startup_backoff: 每次失败后的退避基数，单位秒；第 n 次失败后退避 ``n * startup_backoff``
        （旧包写死 ``(attempt + 1) * 0.5``，这里把它变成配置）
    :param profile: 启动档位名（如 ``"stealth"`` / ``"docker"``）；``None`` = 不用档位。
        档位的**展开**在 :mod:`ui_ops.engine.profile`，本字段只承载「用了哪个档位」这一事实，
        让引擎能在拿到 :class:`~ui_ops.engine.strategies.OpenResult` 后
        校验「档位声明的所有权」与「策略事实」是否一致。
    :param launch_options: ``BrowserType.launch`` 的**兜底字典**（长尾参数）
    :param context_options: ``Browser.new_context`` 的**兜底字典**（长尾参数）
    :param args: 启动参数的**三态**载体；语义写在字段声明处（``None`` 继承 / ``()`` 清空 / 非空追加）
    :param policy: 档位展开后解析出的运行语义；``None`` 表示还没展开。由
        :meth:`~ui_ops.engine.profile.Profiles.expand` 填充，**使用者不要直接写它**
    """

    browser: str = "chromium"
    #: 连接策略名；**三态哨兵**（阶段4.3）：``None`` = 未显式指定（:attr:`resolved_strategy`
    #: 解析为 ``"launch"``）。默认值从 ``"launch"`` 改为 ``None`` 的理由：
    #: 旧默认让「没写」与「显式写了 ``launch``」在配置里**无法区分**——带 cdp 档位
    #: （如 ``docker``）时，使用者显式写的 ``launch`` 会被 ``Profiles.expand`` 静默
    #: 覆盖成档位声明的 ``cdp``（名义上是使用者选的 launch，实际按 cdp 连）。
    #: 哨兵化之后，显式值与档位矛盾在展开期**当场报错**（见 ``Profiles._check_strategy``），
    #: 解析值统一从 :attr:`resolved_strategy` 读。
    strategy: Optional[str] = None
    profile: Optional[str] = None
    #: **屏幕适应预设名**（``fullscreen`` / ``window`` / ``fixed`` / ``native``）；
    #: ``None`` = 这一层不干预（把 ``args`` 与 ``viewport`` 完全交给使用者）。
    #:
    #: 引擎层的默认值是 ``None`` 而不是注册表里的 ``DEFAULT``，这是刻意的：
    #: 引擎是低层，「默认替我全屏」会让每一次 ``EngineOptions()`` 都变成有头，
    #: 而那在 CI 里根本起不来。面向使用者的默认组合由 pytest 插件给出
    #: （``PluginOptions.screen``），两侧的分工写在 ``07`` §十五。
    #:
    #: 展开在 :mod:`~ui_ops.engine.screen`，时机是**档位展开之后**
    #: （档位先解析 ``args`` 的三态，预设再追加它自己那一半窗口参数）。
    #:
    #: ⚠️ 与 :attr:`ContextOptions.screen` **同名不同物**：那个是模拟的屏幕尺寸。
    screen: Optional[str] = None
    #: 档位展开后**解析出来的**运行语义；``None`` = 还没展开（或压根没用档位）。
    #:
    #: 这个字段同时兼任**展开的幂等守卫**：:meth:`~ui_ops.engine.profile.Profiles.expand`
    #: 见到它已经是非 ``None`` 就报错，绝不会把档位参数合并两次。
    #: 没有这个守卫时「重复展开」会把档位 args 追加两遍——而合并后的 ``args``
    #: 与使用者自己写的 ``args`` 在值上无法区分，只能靠猜（那就是本包拒绝的启发式）。
    policy: Optional["ProfilePolicy"] = None
    headless: bool = True
    channel: Optional[str] = None
    executable_path: Optional[str] = None
    slow_mo_ms: int = 0
    #: 启动参数，**三态**（这是全配置里唯一的复合字段，见 ``07`` §2.6.1）：
    #:
    #: * ``None``（默认）—— **继承**档位给的参数；没有档位时等于「不设置」；
    #: * ``()``（空元组）—— **清空**档位给的参数（但档位本身仍然生效）；
    #: * 非空元组 —— **档位参数 + 你写的参数**（追加）。
    #:
    #: **为什么不能是「覆盖」**：若覆盖，``profile="stealth"`` 配上
    #: ``args=["--window-size=..."]`` 会把指纹参数全部挤掉 ——
    #: 档位名义上生效、实际语义丢了，是最危险的一类静默失效。
    args: Optional[Sequence[str]] = None
    downloads_path: Optional[str] = None
    proxy: Optional[Mapping[str, Any]] = None
    chromium_sandbox: Optional[bool] = None
    env: Optional[Mapping[str, str]] = None
    endpoint: Optional[str] = None
    #: ``endpoint`` 是**从哪个基准端点按 worker 序号偏移来的**（``None`` = 未偏移）。
    #:
    #: 存在的理由是一条实测过的可诊断性缺口：`docker` 档位在 `-n 4` 下会把
    #: ``--po-endpoint=http://127.0.0.1:9222`` 偏移成 ``…:9223`` / ``…:9224``，
    #: 而连接失败时（容器没起 / 少起了一个）原始报错只有
    #: ``ECONNREFUSED 127.0.0.1:9223`` —— 使用者会困惑「我明明配的是 9222」。
    #: 记下基准之后，报错能说清「这个端口是 9222 + worker 1 算出来的」。
    endpoint_base: Optional[str] = None
    user_data_dir: Optional[str] = None
    base_url: Optional[str] = None
    startup_attempts: int = 3
    startup_backoff: float = 0.5
    timeouts: Timeouts = field(default_factory=Timeouts)
    context: ContextOptions = field(default_factory=ContextOptions)
    #: **兜底字典**：`BrowserType.launch` 的长尾参数（见 `assembly.py` 的 `_with_passthrough`）。
    #: 存在的理由：上面那组具名字段是「配置可以表达什么」的白名单，
    #: 但引擎的参数远多于我们愿意提升为具名字段的那些（如 `ignore_default_args` /
    #: `firefox_user_prefs` / `record_har_*`）。没有这条通道时，使用者只能绕开引擎自己 launch。
    #:
    #: **它不是绕过校验的后门**：装配期仍按 `BrowserType.launch` 的真实签名白名单校验，
    #: 拼错的参数名一样在装配期抛 `ConfigError`。
    launch_options: Mapping[str, Any] = field(default_factory=dict)
    #: **兜底字典**：`Browser.new_context` 的长尾参数，校验与冲突规则同 ``launch_options``。
    context_options: Mapping[str, Any] = field(default_factory=dict)

    @property
    def resolved_strategy(self) -> str:
        """策略名的**解析值**：未显式指定（``strategy is None``）即 ``"launch"``。

        引擎与策略层的消费点一律读这里——``strategy`` 字段本身是三态哨兵，
        ``None`` 表达「使用者没提这件事」，它不是策略名，消费方不能把哨兵当值用。
        校验也落在解析值上（:meth:`__post_init__`）：显式写了不存在的策略名照样在
        构造期报错。
        """
        return self.strategy if self.strategy is not None else "launch"

    def __post_init__(self) -> None:
        """配置级自检：策略名（**解析值**）必须在注册表里；重试次数至少 1；退避不为负；兜底字典形状正确。"""
        known = known_strategy_names()
        if self.resolved_strategy not in known:
            raise ValueError(
                f"未知的连接策略 {self.strategy!r}；应为 {list(known)} 之一"
            )
        if self.startup_attempts < 1:
            raise ValueError(f"startup_attempts 至少为 1，实际 {self.startup_attempts!r}")
        if self.startup_backoff < 0:
            raise ValueError(f"startup_backoff 不能为负（单位秒），实际 {self.startup_backoff!r}")
        _check_passthrough(self.launch_options, kind="launch_options")
        _check_passthrough(self.context_options, kind="context_options")

    def fork(self, **overrides: Any) -> "EngineOptions":
        """派生一份改动过的副本；``timeouts`` / ``context`` 也可以用 ``fork`` 逐层派生。"""
        _reject_unknown(self, overrides, kind="EngineOptions")
        return replace(self, **overrides)


def _reject_unknown(target: Any, overrides: Mapping[str, Any], *, kind: str) -> None:
    """``fork`` 的键必须是本 dataclass 声明的字段。

    没有这一步时 ``options.fork(headles=False)`` 会在 :func:`dataclasses.replace` 里报
    ``TypeError``（消息里只有键名，看不出是配置写错还是内部 bug）；
    这里直接给出「哪个字段不认识」，与装配期的 ``ConfigError`` 同源。

    **注意这只用于 ``fork`` 的键校验**：装配到引擎参数时走的是
    :class:`~ui_ops.engine.assembly.Assembly` 的显式映射表，
    那里的校验对象是**引擎 API 的签名**，不是本对象的字段表（决策 3）。
    """
    unknown = sorted(set(overrides) - {item.name for item in fields(target)})
    if unknown:
        raise ValueError(f"{kind} 不认识这些字段 {unknown}；可用字段见 {kind} 的声明")


def _check_passthrough(value: Any, *, kind: str) -> None:
    """兜底字典的形状检查：必须是「字符串键的映射」。

    在**这里**（配置对象构造时）就拒绝非映射与非法键，理由是报错位置：
    等到装配期才发现「你传了一个 list」，消息里只剩引擎参数名，
    使用者看不出是自己配置写错了。
    """
    if not isinstance(value, Mapping):
        raise ValueError(f"{kind} 必须是映射（字段名 → 引擎参数值），实际 {type(value).__name__}")
    if bad := sorted(key for key in value if not isinstance(key, str)):
        raise ValueError(f"{kind} 的键必须是字符串，实际含 {bad!r}")
