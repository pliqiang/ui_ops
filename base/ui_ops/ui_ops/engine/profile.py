"""启动档位：把「怎么起浏览器」命名化，并且**展开成完整、无歧义的配置**。

设计依据：``doc/architecture/07-launch-profiles.md`` §2.4（五个档位）、
§2.5（注册表）、§2.6（merge 规则）、§2.8（展开算法）。

**档位解决什么问题**：`07` 的调研结论是 —— 官方 runner 都在解决
「测试怎么拿到 Browser/Context/Page」，第三方在解决「业务用例怎么写」，
而**「浏览器从哪来、是谁的、怎么连、谁销毁、worker 之间怎么隔离」
在开源里是空的**。档位就是把这五件事从散文变成一张表。

**`Profile` 为什么把「配置值」与「运行语义」分成两个字段**：

* ``defaults`` —— **使用者可以覆盖的默认值**（``channel`` / ``executable_path`` …）；
* ``policy`` —— **档位这个词的含义**（``attached`` 就等于「只读」）。

若把 Policy 也做成可覆盖字段，``attached`` 就可以被配成「可写」——
**那它就不再是 ``attached`` 了**。所以 Policy 不参与 merge（§2.6.2）。

**注册表是类属性**（``Profiles.TABLE``），不是模块级变量：
全包禁止模块级可变全局，这条由 ``test_architecture.py`` 守护。
对外暴露的是 :func:`~types.MappingProxyType` **只读视图**——真正的表在 ``Profiles._TABLE``，
唯一合法的扩展入口是 :meth:`Profiles.register`（业务侧自定义档位见它的 docstring 示例）；
直接给 ``TABLE`` 赋值会当场 ``TypeError``，而不是静默改掉全局注册表。
"""

from __future__ import annotations

from dataclasses import dataclass, fields, replace
from types import MappingProxyType
from typing import Any, Mapping, Optional, Sequence

from ..errors import ConfigError
from .backend import Backends, BrowserBackend
from .options import EngineOptions, known_strategy_names
from .policy import IsolationPolicy, LifecyclePolicy, Mutability, Ownership, ProfilePolicy

#: ``launch`` 档位共用的运行语义（三个 self-hosted 档位完全一样）
_SELF_HOSTED = ProfilePolicy(
    ownership=Ownership.OURS,
    mutability=Mutability.FULL,
    isolation=IsolationPolicy("per_worker", "per_worker", "none"),
    lifecycle=LifecyclePolicy(close_browser=True, cleanup_context=True, single_worker=False),
)

#: ``docker`` 档位：**不是我们起的**（所以不 close），但可以清**我们建的** context。
#: ``context`` 是 ``per_worker`` 而不是 ``existing`` —— 共享 namespace 下必须各自建，
#: 否则两个 worker 会互相看到对方的页面（实测：B 一连上就看到 A 的页面）。
_REMOTE_CONTAINER = ProfilePolicy(
    ownership=Ownership.EXTERNAL,
    mutability=Mutability.CONTEXT_ONLY,
    isolation=IsolationPolicy("shared", "per_worker", "per_worker"),
    lifecycle=LifecyclePolicy(close_browser=False, cleanup_context=True, single_worker=False),
)

#: ``attached`` 档位：**只读**。绝不关、绝不清。
#: 与 ``docker`` 的 ``ownership`` 相同、``mutability`` 不同 —— 这就是那两个维度
#: 不能合并的直接证据（§2.3.1）。
_ATTACHED = ProfilePolicy(
    ownership=Ownership.EXTERNAL,
    mutability=Mutability.READ_ONLY,
    isolation=IsolationPolicy("shared", "existing", "shared"),
    lifecycle=LifecyclePolicy(close_browser=False, cleanup_context=False, single_worker=True),
)

#: 由框架自己填的字段 —— 使用者不能声明它们，档位也不该把它们写进 ``requires``
#: （否则报错信息会变成「你缺 ``policy``」，毫无意义）。
_FRAMEWORK_OWNED_FIELDS = frozenset({"profile", "policy", "context", "timeouts"})


@dataclass(frozen=True)
class Profile:
    """一个启动档位：命名启动意图。

    :param name: 档位名（也是 ``EngineOptions.profile`` 的取值）
    :param strategy: 用哪种连接策略起（``launch`` / ``cdp`` / ``ws`` / ``persistent``）；
        **这是唯一不可被使用者覆盖的字段** —— 其余 scalar 全部可覆盖
    :param backend: :class:`~ui_ops.engine.backend.BrowserBackend` 的名字，
        它提供二进制与默认参数（决策 **C8**：后端是「启动输入提供者」，不是启动器）
    :param summary: 一句话说明，用于 CLI 帮助与报错信息（避免帮助文本另有一份描述）
    :param requires: **必须由使用者提供**的字段名（如 ``docker`` 必须有 ``endpoint``）
    :param defaults: 只能覆盖 :class:`~ui_ops.engine.options.EngineOptions` 的既有字段
    :param policy: 运行语义（§2.3）
    """

    name: str
    strategy: str
    backend: str
    summary: str
    requires: frozenset[str]
    defaults: Mapping[str, Any]
    policy: ProfilePolicy

    def __post_init__(self) -> None:
        """注册表自检：**档位写错了是框架缺陷**，必须在构造时（而非运行时）暴露。

        四类检查，全是「拼错/改名」这一类：
        策略名、后端名、``requires`` 与 ``defaults`` 的键必须是真实字段。
        """
        if self.strategy not in known_strategy_names():
            raise ConfigError(
                f"档位 {self.name!r} 声明的策略 {self.strategy!r} 不存在；"
                f"应为 {list(known_strategy_names())}（含已登记的自定义策略）"
            )
        if self.backend not in Backends.names():
            raise ConfigError(
                f"档位 {self.name!r} 声明的后端 {self.backend!r} 不存在；应为 {list(Backends.names())}"
            )
        known = {item.name for item in fields(EngineOptions)}
        if unknown := sorted(set(self.defaults) - known):
            raise ConfigError(
                f"档位 {self.name!r} 的 defaults 含 EngineOptions 没有的字段 {unknown}；"
                f"档位默认值只能覆盖既有字段（否则它会静默不生效）"
            )
        if unknown := sorted(self.requires - known):
            raise ConfigError(
                f"档位 {self.name!r} 的 requires 含 EngineOptions 没有的字段 {unknown}"
            )
        if owned := sorted(self.requires & _FRAMEWORK_OWNED_FIELDS):
            raise ConfigError(
                f"档位 {self.name!r} 把 {owned} 声明为「必须由使用者提供」，"
                f"但这些字段由框架自己填；写进 requires 只会让报错信息变成「你缺 {owned[0]}」"
            )
        if overlap := sorted(self.requires & set(self.defaults)):
            raise ConfigError(
                f"档位 {self.name!r} 同时把 {overlap} 声明为「必须提供」与「有默认值」；"
                f"这两件事互斥，请只留一处"
            )


class Profiles:
    """档位注册表（声明式类属性表，与 :class:`~ui_ops.engine.strategies.Strategies` 同一约定）。

    ``TABLE`` 是**只读视图**（``MappingProxyType``）：查询随意（``get`` / ``names`` /
    迭代 / 下标），赋值当场 ``TypeError``——「注册表全局唯一」这件事不靠自觉，靠类型挡住。
    扩展走 :meth:`register`：业务侧自定义档位登记后，
    ``EngineOptions(profile=...)``、``--po-profile``、报错候选清单与 CLI 帮助**全链路自动生效**
    （帮助文本从注册表现查，不另写一份）。
    """

    #: 真正的表（可变）。**只有** :meth:`register` 与测试的快照/还原允许碰它；
    #: 其余代码一律走 ``TABLE`` 只读视图——直接改它是未定义行为。
    _TABLE: dict[str, Profile] = {
        "playwright": Profile(
            name="playwright",
            strategy="launch",
            backend="playwright",
            summary="Playwright 官方 Chromium，headless —— 默认档位，行为与旧包一致",
            requires=frozenset(),
            defaults={},
            policy=_SELF_HOSTED,
        ),
        "system": Profile(
            name="system",
            strategy="launch",
            backend="playwright",
            summary="用机器上已装的品牌浏览器（channel=chrome）—— 需要本机装了它",
            requires=frozenset(),
            defaults={"channel": "chrome"},
            policy=_SELF_HOSTED,
        ),
        "stealth": Profile(
            name="stealth",
            strategy="launch",
            backend="cloakbrowser",
            summary="CloakBrowser 的源码级补丁 Chromium —— 反爬；需要单独 pip install",
            requires=frozenset(),
            # 二进制与参数都是**动态**的（路径随缓存变、seed 每次随机），
            # 因此不写进 defaults，而由 backend 在展开时提供（见 Profiles.expand）。
            defaults={},
            # 反检测档位禁用页面时间控制（Clock 会破坏六个时间 API 的原生实现，
            # 实测见 probes/_probe_clock_stealth.py）——「禁 Clock」是 stealth 的语义，
            # 因此用独立策略实例表达；playwright / system 共享的 _SELF_HOSTED 不动。
            policy=replace(_SELF_HOSTED, clock_allowed=False),
        ),
        "docker": Profile(
            name="docker",
            strategy="cdp",
            backend="playwright",
            summary="连到容器化浏览器的 CDP 端点（如 cloakserve / grid）—— 需要 --po-endpoint",
            requires=frozenset({"endpoint"}),
            defaults={},
            policy=_REMOTE_CONTAINER,
        ),
        "attached": Profile(
            name="attached",
            strategy="cdp",
            backend="playwright",
            summary="只读接到**已经开着**的浏览器调试端口 —— 绝不关闭、绝不清理它",
            requires=frozenset({"endpoint"}),
            defaults={},
            policy=_ATTACHED,
        ),
    }

    #: 公开面：``_TABLE`` 的只读视图（``MappingProxyType`` 是架构测试
    #: ``_IMMUTABLE`` 白名单里的类型——「可注册、不可改写」由类型保证）。
    TABLE: MappingProxyType[str, Profile] = MappingProxyType(_TABLE)

    @classmethod
    def register(cls, item: Profile) -> Profile:
        """登记一个**业务侧自定义档位**（``TABLE`` 视图只读，这是唯一的扩展入口）。

        :param item: 完整构造好的 :class:`Profile`——构造即触发 ``__post_init__``
            的注册表自检（策略名、后端名、``defaults`` / ``requires`` 的键、
            框架自填字段、两组互斥），写错在**注册那一刻**报错，
            而不是第一次 ``expand`` 时
        :raises ConfigError: 档位名与既有档位重复（重名会让
            ``--po-profile=<名字>`` 的语义变得两可，绝不静默覆盖）
        :returns: 传入的 ``item``（便于声明式写法）

        Example（业务侧自定义档位）::

            from ui_ops.engine.policy import Ownership, Mutability, \\
                IsolationPolicy, LifecyclePolicy, ProfilePolicy
            from ui_ops.engine.profile import Profile, Profiles

            Profiles.register(Profile(
                name="intranet",
                strategy="launch",            # 与 playwright/system 同族
                backend="playwright",
                summary="内网 msedge 常驻浏览器 —— 需要配置 base_url",
                requires=frozenset({"base_url"}),
                defaults={"channel": "msedge"},
                policy=Profiles.get("playwright").policy,   # 复用内置运行语义
            ))
            # 此后 ``--po-profile=intranet``、``EngineOptions(profile="intranet")``
            # 与 ``--help`` 里的档位清单**全部自动生效**，框架代码零改动。

        """
        if not isinstance(item, Profile):
            raise ConfigError(
                f"Profiles.register 需要一个 Profile 实例，收到 {type(item).__name__}"
            )
        if item.name in cls._TABLE:
            raise ConfigError(
                f"档位名 {item.name!r} 已被占用（现有描述：{cls._TABLE[item.name].summary}）；"
                f"重名登记会让同名的两种配置无法区分，请换一个名字"
            )
        cls._TABLE[item.name] = item
        return item

    @classmethod
    def names(cls) -> tuple[str, ...]:
        """全部档位名（顺序固定，便于报错信息、CLI 帮助与测试断言）。"""
        return tuple(cls.TABLE)

    @classmethod
    def get(cls, name: str) -> Profile:
        """按名字取档位；未知名字抛 ``ConfigError``（装配期失败，不是运行时 ``KeyError``）。"""
        profile = cls.TABLE.get(name)
        if profile is None:
            raise ConfigError(
                f"未知的启动档位 {name!r}；应为 {list(cls.names())} 之一"
            )
        return profile

    @classmethod
    def describe(cls) -> str:
        """CLI 帮助用的一行式清单（**描述只有这一份**，不另写帮助文本）。"""
        return "；".join(f"{name}={cls.TABLE[name].summary}" for name in cls.names())

    # ── 展开（装配期，§2.8） ────────────────────────────────────────────────
    @classmethod
    def expand(cls, options: EngineOptions) -> EngineOptions:
        """把带档位的配置展开成**完整、无歧义**的配置。

        算法与 :mod:`doc.architecture.07-launch-profiles` §2.8 的七步一一对应：

        1. 查档位；未知 → ``ConfigError``
        2. 校验 ``strategy`` 矛盾 → ``ConfigError``
        3. 校验 ``requires`` 满足（``docker`` 必须有 ``endpoint``），
           并在这里做**二进制的装配期探测**（而不是留到启动期：
           否则 ``pytest -n 4`` 下四个 worker 会各失败一次）
        4. 用 ``defaults`` 填充**使用者没给的**字段
        5. ``args`` 按三态规则解析
        6. Policy 内部一致性（已在 :class:`~ui_ops.engine.policy.ProfilePolicy`
           构造时校验，因此这里只需断言它已被解析）
        7. 产出已解析的 :class:`~ui_ops.engine.options.EngineOptions`

        :raises ConfigError: 未知档位 / 策略矛盾 / 缺必需字段 / 二进制不可用，
            或**重复展开**（``policy`` 已被解析过）

        没有档位时**原样返回**：``expand`` 是恒等函数，不是「必须做点什么」的钩子。
        """
        if options.profile is None:
            return options
        if options.policy is not None:
            raise ConfigError(
                f"配置已经展开过了（policy 已解析，档位={options.profile}）；"
                f"请不要在展开结果上再次调用 expand —— 重复展开会把档位参数合并两遍"
            )

        profile = cls.get(options.profile)
        cls._check_strategy(options, profile)
        cls._check_requires(options, profile)
        backend = Backends.get(profile.backend)

        overrides = cls._scalar_overrides(options, profile)
        overrides["executable_path"] = cls._resolve_binary(options, backend)
        overrides["args"] = cls._resolve_args(options, backend)
        overrides["launch_options"] = cls._resolve_launch_options(options, backend)
        overrides["policy"] = profile.policy
        return options.fork(**overrides)

    # ── 展开的各步（拆开是为了让每一步都能被单独测到） ────────────────────────
    @staticmethod
    def _check_strategy(options: EngineOptions, profile: Profile) -> None:
        """只有 ``strategy`` 不可覆盖；**显式写了**与档位不同的值就当场报矛盾。

        阶段4.3 哨兵修正：``strategy`` 的默认值是 ``None``（= 使用者没提这件事），
        因此判据是**原始值**——``None`` 放行（展开成档位声明的策略），
        显式写了且与档位不同 → ``ConfigError``。
        旧实现拿 ``EngineOptions().strategy``（当时的默认值 ``"launch"``）当「没写」的判据，
        于是「显式写 ``launch`` + ``docker``（cdp）档位」被静默展开成 cdp——
        使用者的显式选择被吞掉，那正是哨兵化要消灭的失效模式。
        """
        if options.strategy is not None and options.strategy != profile.strategy:
            raise ConfigError(
                f"档位 {profile.name!r} 用 {profile.strategy!r} 起，但配置里写的是 "
                f"strategy={options.strategy!r}；strategy 是档位唯一不可覆盖的字段 "
                f"（否则会展开成「名义上是 {profile.name}、实际按 {options.strategy} 连」的自相矛盾配置）；"
                f"不写 strategy（保持 None）即随档位"
            )

    @staticmethod
    def _check_requires(options: EngineOptions, profile: Profile) -> None:
        """档位要求的字段必须由使用者提供 —— 缺了就在装配期说清缺什么。"""
        missing = sorted(f for f in profile.requires if getattr(options, f, None) is None)
        if missing:
            raise ConfigError(
                f"档位 {profile.name!r} 需要这些字段 {missing}，但配置里是空的；"
                f"{profile.summary}"
            )

    @staticmethod
    def _scalar_overrides(options: EngineOptions, profile: Profile) -> dict[str, Any]:
        """``defaults`` 只填**使用者留下 ``None`` 的**字段；``strategy`` 恒取档位声明。

        「使用者没给」的判据是 ``is None``，而不是「等于 dataclass 默认值」：
        后者会把「使用者显式写了 ``True``」误判成「没给」，
        于是档位的 ``False`` 静默盖掉使用者的显式选择。
        """
        overrides: dict[str, Any] = {"strategy": profile.strategy}
        for key, value in profile.defaults.items():
            if getattr(options, key) is None:
                overrides[key] = value
        return overrides

    @staticmethod
    def _resolve_binary(options: EngineOptions, backend: BrowserBackend) -> Optional[str]:
        """二进制优先级：**使用者显式值 > 环境变量 > 后端缓存**（§3.1.2）。

        环境变量那一步在 :meth:`~ui_ops.engine.backend.CloakBrowserBackend.binary_path`
        内部，因此这里只区分「使用者给了没有」。

        **这里调的是 ``prepared_binary_path()``（会检查版本、必要时下载），
        不是纯读的 ``binary_path()``** —— 因为这是**装配期**，也就是「启动前」：
        §3.4.6 要求二进制的问题在这里一次报清，而不是留到启动期让
        ``pytest -n 4`` 的四个 worker 各失败一次。诊断类代码仍然走纯读的那个，
        免得一次 ``--help`` 就触发 536MB 下载。
        """
        if options.executable_path is not None:
            return options.executable_path
        return backend.prepared_binary_path()

    @staticmethod
    def _resolve_args(options: EngineOptions, backend: BrowserBackend) -> Optional[Sequence[str]]:
        """``args`` 的三态（§2.6.1）：``None`` 继承 / ``()`` 清空 / 非空追加。"""
        profile_args = tuple(backend.default_args())
        user_args = options.args
        if user_args is None:
            return profile_args or None
        if len(user_args) == 0:
            return ()
        return profile_args + tuple(user_args)

    @staticmethod
    def _resolve_launch_options(options: EngineOptions, backend: BrowserBackend) -> Mapping[str, Any]:
        """把后端的 ``ignore_default_args`` 合进兜底字典，**沿用 ``args`` 的三态**。

        为什么不是「使用者的覆盖后端的」：那会让
        ``launch_options={"ignore_default_args": ["--disable-gpu"]}``
        **静默丢掉** ``--enable-unsafe-swiftshader`` —— 与 ``args`` 被覆盖时
        丢掉指纹参数是**同一个失效模式**（实测：丢了它 WebGL 会退化成
        ``SwiftShader``，一个显著的自动化特征）。因此：

        * 使用者没写 → 用后端的；
        * 使用者写 ``[]`` → **清空**（他知道自己在做什么）；
        * 使用者写非空 → 后端的 + 他的（追加并去重，保持顺序）。
        """
        merged: dict[str, Any] = dict(options.launch_options)
        backend_ignore = list(backend.ignore_default_args())
        if not backend_ignore:
            return merged

        key = "ignore_default_args"
        user_ignore = merged.get(key)
        if user_ignore is None:
            resolved = backend_ignore
        elif len(user_ignore) == 0:
            resolved = []
        else:
            resolved = backend_ignore + [a for a in user_ignore if a not in backend_ignore]
        merged[key] = resolved
        return merged


__all__ = ["Profile", "Profiles"]
