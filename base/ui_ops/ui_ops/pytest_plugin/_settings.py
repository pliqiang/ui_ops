"""插件的**声明面**：可选导入守卫、配置表（``--po-*``）、配置解析与会话钩子。

拆包前的 ``pytest_plugin.py`` 里，这一块回答的问题是——
「这次会话允许使用者配置什么、从哪里来（默认 < ini < CLI < 用例标记）、
非法值在什么时候报错」。它是其余子模块的**地基**：``PluginOptions`` 是纯数据，
解析是纯函数，谁都可以安全地导入它而不触碰浏览器。

三条硬约束（与整个包一致，且**由既有回归网守护**）：

1. **导入本模块不需要 pytest**。这里没有一行顶层的测试框架导入——
   旧包把 ``import pytest`` 放在 ``allure_tools.py`` 顶部，于是「导入一个与业务无关的封装」
   都要先把测试框架装上。这里用「可选导入 + 守卫装饰器」实现同样的能力：
   没有 pytest 时本模块照常可导入（只是提供不了夹具与钩子，
   :data:`IMPLEMENTED` 会如实反映这一点）；
2. **不 import 引擎库**：本模块只通过 :class:`~ui_ops.engine.options.EngineOptions` 这类
   框架纯数据与浏览器打交道，验证脚本会扫描「除 ``engine`` / ``adapter`` 外不得出现引擎导入」；
3. **没有模块级可变全局**：会话状态全部挂在 pytest 的 ``item`` / ``config`` 上，
   配置是 frozen dataclass。多 worker（``-n 4``）下不会互相覆盖。
"""

from __future__ import annotations

import importlib.util
import logging
from dataclasses import dataclass, fields, replace
from typing import Any, Mapping, Optional, Tuple

# ⚠️ 这里刻意**不用**「顶层 import pytest」的写法，而是放进 try 里：
# 顶层出现测试框架导入会被 ``tests/test_skeleton.py`` 的静态守护直接判违规，
# 而「导入本包不需要 pytest」是 Phase 0 就立下的硬约束（有子进程用例守护）。
try:  # pragma: no cover - 两个分支分别由子进程用例与整个测试套件覆盖
    import pytest as _pytest
except ImportError:  # pragma: no cover
    _pytest = None  # type: ignore[assignment]

from ..engine.endpoint import endpoint_for_worker
from ..engine.options import EngineOptions
from ..engine.profile import Profiles
from ..engine.screen import Screens
from ..evidence.policies import (
    CAPTURE_CHOICES,
    SCREENSHOT_CHOICES,
    TRACE_CHOICES,
    VIDEO_CHOICES,
    EvidencePolicies,
)
from ..errors import ConfigError

_LOG = "ui_ops.pytest_plugin"


def policy_of(options: EngineOptions) -> Optional[Any]:
    """档位的**运行语义**：已展开用 ``options.policy``，否则查注册表，无档位为 ``None``。

    阶段4.2 起展开收进 :meth:`~ui_ops.engine.engine.Engine.start`，但插件有两处决策
    必须发生在展开**之前**——per-worker 端点分配（``_allocate_endpoint``）与
    single-worker 约束检查（会话引擎夹具）。它们从这里拿与 expand 完全同一个
    Policy 对象（``Profiles.expand`` 填的就是 ``Profiles.get(profile).policy``，
    见 ``engine/profile.py``）——查的是**注册表数据**，不是在插件里重排展开链。
    """
    if options.policy is not None:
        return options.policy
    if options.profile is None:
        return None
    return Profiles.get(options.profile).policy

__all__ = [
    "IMPLEMENTED",
    "MARKER_NAME",
    "ENGINE_SHAPING",
    "PROFILES",
    "SCREENS",
    "SETTINGS",
    "Setting",
    "PluginOptions",
    "resolve_options",
    "options_for_node",
    "engine_shape_mismatch",
    "pytest_addoption",
    "pytest_configure",
    "pytest_report_header",
    "_pytest",
    "_LOG",
    "_fixture",
    "_hookimpl",
    "_TRUE_WORDS",
    "_FALSE_WORDS",
    "_as_bool",
    "_as_arg_list",
    "_coerce",
    "_from_cli",
    "_from_ini",
    "_allure_pytest_available",
    "_warn_when_allure_pytest_missing",
]

#: 本插件当前是否**可用**：Phase 5 已实现，但「可用」还要求当前环境装了 pytest
#: （没有 pytest 时本模块仍可安全导入，只是它提供不了夹具与钩子，也就谈不上可用）。
#:
#: 用「可用」而不是「已实现」的口径不是文字游戏：Phase 0 的子进程用例
#: （``tests/test_skeleton.py::test_package_does_not_require_pytest_on_import``）
#: 在屏蔽掉 pytest 之后 import 本模块并断言这个标志位为假。
#: **那条用例的断言因此一字未动**——它守护的是「包的自足性」，而标志位如实地
#: 描述「在当下这个进程里插件能不能用」。在装好 pytest 的环境里它是 ``True``。
IMPLEMENTED: bool = _pytest is not None

#: 用例级覆盖用的标记名：``@pytest.mark.po(trace="on")``
MARKER_NAME = "po"

#: 这些配置在**会话级引擎启动之后**就改不动了（浏览器已经起来了）。
#: 用例标记里覆盖它们只有在 ``--po-isolated-browser`` 下才有意义，否则会记一条 warning。
ENGINE_SHAPING: Tuple[str, ...] = (
    "headed",
    "browser",
    "channel",
    "slow_mo",
    "base_url",
    # 档位四件套同样塑形：换档位等于换「浏览器从哪来」，会话中途换不了
    "profile",
    "endpoint",
    "args",
    "clear_args",
    "no_sandbox",
    # 屏幕预设塑形的是 args 与 context 两半，同样只在会话启动前生效
    "screen",
)


# ── 可选测试框架的守卫 ──────────────────────────────────────────────────────
def _fixture(*args: Any, **kwargs: Any) -> Any:
    """``pytest.fixture`` 的守卫包装：没有 pytest 时退化为恒等装饰器。

    这样做的唯一目的是让本模块**在没有 pytest 的环境里也能被导入**：
    那种环境下这些函数根本不会被当成夹具使用，恒等装饰器不会有任何行为差异。
    """
    if _pytest is None:  # pragma: no cover - 由子进程用例覆盖
        if len(args) == 1 and not kwargs and callable(args[0]):
            return args[0]
        return lambda func: func
    return _pytest.fixture(*args, **kwargs)


def _hookimpl(**kwargs: Any) -> Any:
    """``pytest.hookimpl`` 的守卫包装（理由同 :func:`_fixture`）。"""
    if _pytest is None:  # pragma: no cover
        return lambda func: func
    return _pytest.hookimpl(**kwargs)


@dataclass(frozen=True)
class Setting:
    """一个可配置项的完整描述：字段名、CLI 参数、ini 键、类型与帮助文本。

    **一张表就是全部事实来源**：``pytest_addoption`` 用它生成 CLI 与 ini 选项，
    :func:`resolve_options` 用它实现「默认 < ini < CLI」，
    ``tests/test_pytest_plugin.py`` 用它断言「9 个 ``--po-*`` 都在 ``--help`` 里」。
    旧包那 6 个环境变量 + 手写 ``str2bool`` 的写法正是反面教材：
    无类型、无校验、``--help`` 看不到、也没法按用例覆盖。
    """

    #: :class:`PluginOptions` 里的字段名（同时也是 ``@pytest.mark.po(...)`` 的键名）
    name: str
    #: CLI 参数名（不含前导 ``--``）
    cli: str
    #: ini 键名（``pyproject.toml`` / ``pytest.ini`` 里的 ``po_*``）
    ini: str
    #: ``flag``（布尔开关）/ ``int`` / ``choice`` / ``text`` / ``args``（可重复的字符串列表）
    kind: str
    help: str
    choices: Tuple[str, ...] = ()

    @property
    def dest(self) -> str:
        """``argparse`` 里的属性名（``po-headed`` → ``po_headed``）。"""
        return self.cli.replace("-", "_")


#: 档位名清单（**从注册表来**，不在这里再写一遍——否则加档位要改两处）
PROFILES: Tuple[str, ...] = Profiles.names()

#: 屏幕预设名清单（同上，唯一出处是 :class:`~ui_ops.engine.screen.Screens`）
SCREENS: Tuple[str, ...] = Screens.names()


#: 全部 ``--po-*`` 选项。**顺序即 ``--help`` 里的顺序**。
SETTINGS: Tuple[Setting, ...] = (
    Setting("headed", "po-headed", "po_headed", "flag", "有头模式运行浏览器（默认无头）"),
    Setting("browser", "po-browser", "po_browser", "choice", "浏览器类型",
            ("chromium", "firefox", "webkit")),
    Setting("channel", "po-channel", "po_channel", "text",
            "使用系统安装的浏览器通道（chrome / msedge）；留空则先探测 bundled"),
    Setting("slow_mo", "po-slow-mo", "po_slow_mo", "int", "每步动作的额外延迟（毫秒）"),
    Setting("identity", "po-identity", "po_identity", "text",
            "作用域身份标识（进日志与证据包，多账号用例有用）"),
    Setting("base_url", "po-base-url", "po_base_url", "text", "导航基址（View.route 的拼接前缀）"),
    Setting("trace", "po-trace", "po_trace", "choice", "trace 录制策略", TRACE_CHOICES),
    Setting("video", "po-video", "po_video", "choice", "视频录制策略", VIDEO_CHOICES),
    Setting("screenshot", "po-screenshot", "po_screenshot", "choice", "截图策略", SCREENSHOT_CHOICES),
    Setting("capture", "po-capture", "po_capture", "choice", "失败取证策略", CAPTURE_CHOICES),
    Setting("evidence_dir", "po-evidence-dir", "po_evidence_dir", "text",
            "取证与录制产物的落盘目录（默认落在 pytest 的临时目录里）"),
    Setting("report", "po-report", "po_report", "choice",
            "报告后端：allure（装了 allure 就把步骤/附件/失败写进 Allure，"
            "没装自动降级为空实现）/ off（不用报告后端）", ("off", "allure")),
    Setting("pause_on_failure", "po-pause-on-failure", "po_pause_on_failure", "flag",
            "失败时进入 Inspector（需要 --po-headed 与 --po-keep-browser）"),
    Setting("no_pause", "po-no-pause", "po_no_pause", "flag",
            "**全局禁止**任何 pause（CI 安全阀，优先级高于 --po-pause-on-failure）"),
    Setting("keep_browser", "po-keep-browser", "po_keep_browser", "flag",
            "会话结束**只关 context、不关浏览器**，便于继续观察"),
    Setting("isolated_browser", "po-isolated-browser", "po_isolated_browser", "flag",
            "退回旧行为：每个用例一个独立浏览器进程（放弃启动开销摊薄）"),
    Setting("close_extra_tabs", "po-close-extra-tabs", "po_close_extra_tabs", "flag",
            "用例结束自动关闭多余标签"),
    # ── 启动档位（浏览器从哪来 / 是谁的 / 谁销毁）—— 见 doc/architecture/07 ──
    Setting("profile", "po-profile", "po_profile", "choice",
            f"启动档位：{Profiles.describe()}", PROFILES),
    Setting("endpoint", "po-endpoint", "po_endpoint", "text",
            "CDP 端点（docker / attached 档位必填，如 http://127.0.0.1:9222）"),
    Setting("args", "po-args", "po_args", "args",
            "追加的浏览器启动参数（可重复：--po-args=--disable-gpu）；"
            "与档位参数**追加**而不是覆盖"),
    Setting("clear_args", "po-clear-args", "po_clear_args", "flag",
            "**清空**档位给的启动参数（档位其余部分仍然生效）；与 --po-args 互斥"),
    Setting("no_sandbox", "po-no-sandbox", "po_no_sandbox", "flag",
            "关掉 Chromium 沙箱（容器 / root 用户下必需）"),
    # ── 屏幕适应（全屏 / 固定大小）—— 见 doc/architecture/07 §十五（决策 C12）──
    Setting("screen", "po-screen", "po_screen", "choice",
            f"屏幕适应预设（默认 {Screens.DEFAULT}）：{Screens.describe()}",
            Screens.names()),
)

#: 布尔 ini 取值（大小写不敏感）；空串表示「没配置」
_TRUE_WORDS = frozenset({"1", "true", "yes", "on"})
_FALSE_WORDS = frozenset({"0", "false", "no", "off"})


@dataclass(frozen=True)
class PluginOptions:
    """插件的**运行期配置**（默认 < ini < CLI < 用例标记 < 显式传参）。

    全部字段都是不可变的数据：派生用 :meth:`fork`，**绝不原地改写**。
    这是 ``EngineOptions`` 的同一条纪律——旧包 ``managed_context`` 临时改写配置
    再于 ``finally`` 还原的做法，在嵌套或并发调用时会串味。

    :param headed: 有头运行
    :param browser: ``chromium`` / ``firefox`` / ``webkit``
    :param channel: 系统浏览器通道；``None`` 表示按候选表探测（bundled → chrome → msedge）
    :param slow_mo: 每步动作的额外延迟（**毫秒**，沿用既有语义，不属于秒制的 ``Timeouts``）
    :param identity: 作用域身份标识
    :param base_url: 导航基址
    :param trace: ``off`` / ``on`` / ``retain-on-failure``
    :param video: ``off`` / ``on`` / ``retain-on-failure``
    :param screenshot: ``off`` / ``on-failure`` / ``always``
    :param capture: ``off`` / ``on-failure`` / ``always``
    :param evidence_dir: 产物落盘目录；``None`` 时由 ``po_options`` 夹具给一个临时目录
    :param report: 报告后端：``allure``（默认；装了 allure 用它、没装自动降级空实现）/ ``off``
    :param pause_on_failure: 失败时进入 Inspector（**请求**，能否生效见 :attr:`effective_pause`）
    :param no_pause: 全局禁止 pause（CI 安全阀）
    :param keep_browser: 会话结束只关 context、不关浏览器
    :param isolated_browser: 每个用例一个独立浏览器（退回旧行为）
    :param close_extra_tabs: 用例结束自动关闭多余标签
    :param profile: 启动档位名（``None`` = 不用档位，行为与旧包一致）
    :param endpoint: CDP 端点（``docker`` / ``attached`` 档位必填）
    :param args: 追加的启动参数；``None`` = 继承档位参数（三态的第一态）
    :param clear_args: 清空档位参数（三态的第三态；与 ``args`` 互斥）
    :param no_sandbox: 关掉 Chromium 沙箱
    :param screen: 屏幕适应预设（见 ``07`` §十五）；默认 ``fullscreen`` = **全屏 + 有头**
    """

    headed: bool = False
    browser: str = "chromium"
    channel: Optional[str] = None
    slow_mo: int = 0
    identity: Optional[str] = None
    base_url: Optional[str] = None
    trace: str = "retain-on-failure"
    video: str = "off"
    screenshot: str = "on-failure"
    capture: str = "on-failure"
    evidence_dir: Optional[str] = None
    #: 报告后端（阶段 1b 接通）：``allure`` = 作用域创建时经
    #: :func:`~ui_ops.evidence.adapters.allure.create_reporter` 挑后端
    #: （有 allure 用 AllureReporter，没装**自动降级** NullReporter）；
    #: ``off`` = 显式要空实现（``prefer_allure=False``），维持接通前的现状。
    #: 后端随**作用域**走（``Scope.set_reporter``），不是全局单例——
    #: 多 worker / 多配置共存时不会互相覆盖。
    report: str = "allure"
    pause_on_failure: bool = False
    no_pause: bool = False
    keep_browser: bool = False
    isolated_browser: bool = False
    close_extra_tabs: bool = False
    profile: Optional[str] = None
    endpoint: Optional[str] = None
    args: Optional[Tuple[str, ...]] = None
    clear_args: bool = False
    no_sandbox: bool = False
    #: 屏幕适应预设。**默认是全屏 + 有头**（``fullscreen``）—— 这是本项目选定的
    #: 默认组合：UI 用例的价值有一半在「看得见」。无头环境（CI）请显式改成
    #: ``--po-screen=native``，那时它退回「不干预屏幕适应」。
    #:
    #: 预设本身自带模式（见 :class:`~ui_ops.engine.screen.ScreenPreset`），
    #: 因此它不是一个「纯样式」开关：``fullscreen`` / ``window`` 会**要求有头**。
    screen: str = Screens.DEFAULT

    def __post_init__(self) -> None:
        """构造期校验：非法值在这里报错，而不是等用例跑到一半。

        校验交给 :class:`~ui_ops.evidence.policies.EvidencePolicies`（取证四项）
        与这里的浏览器类型检查——**同一份知识只有一个出处**。
        """
        if self.browser not in ("chromium", "firefox", "webkit"):
            raise ConfigError(
                f"未知的浏览器 {self.browser!r}；应为 ['chromium', 'firefox', 'webkit'] 之一"
            )
        # 报告后端同理：``@pytest.mark.po(report=...)`` 绕过 choice 校验的那条路
        # 也要在构造期被抓住——否则拼错的取值会**静默**变成「off」
        if self.report not in ("off", "allure"):
            raise ConfigError(f"未知的报告后端 {self.report!r}；应为 ['off', 'allure'] 之一")
        if self.slow_mo < 0:
            raise ConfigError(f"slow_mo 不能为负（单位毫秒）：{self.slow_mo!r}")
        # 档位名的校验交给注册表（**唯一出处**）；顺便让 `@pytest.mark.po(profile="...")`
        # 这种绕过 choice 校验的入口也能在收集期就被发现
        if self.profile is not None:
            Profiles.get(self.profile)
        # 屏幕预设名同理（`@pytest.mark.po(screen="...")` 绕过 choice 校验的那条路）
        Screens.get(self.screen)
        # 「清空档位参数」与「追加参数」是互斥的两个意图，同时给出来只能靠猜
        if self.clear_args and self.args:
            raise ConfigError(
                "--po-clear-args（清空档位参数）与 --po-args（追加参数）互斥；"
                "清空后再追加请直接写 --po-args=<你要的全部参数>"
            )
        # 触发取证策略的取值校验（构造即校验，失败消息由 policies 给出）
        _ = self.policies

    # ── 派生 ────────────────────────────────────────────────────────────────
    def fork(self, **overrides: Any) -> "PluginOptions":
        """派生一份改动过的副本；未知字段立刻报错。"""
        unknown = sorted(set(overrides) - {item.name for item in fields(self)})
        if unknown:
            raise ConfigError(
                f"PluginOptions 不认识这些字段 {unknown}；"
                f"可用字段见 {[item.name for item in fields(self)]}"
            )
        return replace(self, **overrides)

    # ── 派生视图 ────────────────────────────────────────────────────────────
    @property
    def policies(self) -> EvidencePolicies:
        """证据策略（由取证四项 + 产物目录组装，**每次读都是新的不可变对象**）。"""
        return EvidencePolicies(
            trace=self.trace,
            video=self.video,
            screenshot=self.screenshot,
            capture=self.capture,
            directory=self.evidence_dir,
        )

    @property
    def effective_headed(self) -> bool:
        """**引擎实际会不会有头** —— ``--po-headed`` **或**屏幕预设自带的有头语义。

        两者是「同一件事的两种说法」，所以取「或」而不是「谁覆盖谁」：
        ``--po-screen=fullscreen`` 已经蕴含「看得见屏幕」，而 ``--po-headed``
        只是把它再说一遍。真正的对撞（预设要有头 + 配置确实无头）在**引擎层**被拒
        （见 :meth:`~ui_ops.engine.screen.Screens.expand`）。

        **为什么所有判断都读它、而不是读 ``self.headed``**：抬头、pause 矩阵、
        引擎配置三处若各读各的，就会出现「日志写着无头、浏览器却真的弹出来了」
        —— 那正是本包要求消灭的静默不一致。
        """
        return bool(self.headed or Screens.get(self.screen).requires_headed)

    @property
    def effective_pause(self) -> bool:
        """失败时是否**真的**会进入 Inspector——05 篇第四节矩阵的合取式。

        ``--po-no-pause`` 是硬否决（CI 安全阀）：它一旦打开，其余三个开关再全开也不暂停。
        """
        return bool(
            self.pause_on_failure and not self.no_pause and self.effective_headed and self.keep_browser
        )

    def matrix_warnings(self) -> Tuple[str, ...]:
        """组合矩阵里「开了但不会生效」的那些情况——**显式告知，不静默忽略**。

        旧包把这类规则藏在 ``managed_context`` 的 ``if effective_video: close_browser = True``
        里，使用方只能靠读源码知道「为什么我开了视频浏览器还是关了」。
        这里把每一条都变成一个可断言、可打印的字符串。
        """
        notes: list = []
        preset = Screens.get(self.screen)
        if preset.requires_headed and not self.headed:
            # 预设自带「有头」语义，使用者没写 --po-headed：不是冲突，但**必须出声**，
            # 否则「我明明没加 --po-headed，浏览器怎么弹出来了」只能靠读源码解释。
            notes.append(
                f"--po-screen={preset.name} 需要看得见屏幕 → 本次按**有头**运行"
                f"（无头环境请改用 --po-screen=native）"
            )
        if preset.fixes_viewport and preset.viewport:
            size = preset.viewport
            notes.append(
                f"--po-screen={preset.name} 固定视口 {size.get('width')}×{size.get('height')}："
                f"实测 window.screen 与 devicePixelRatio 会跟着一起被钉住（DPR 变 1），"
                f"页面比例与真人看到的可能不一致"
            )
        if self.pause_on_failure and self.no_pause:
            notes.append("--po-pause-on-failure 被 --po-no-pause 否决（CI 硬开关优先）")
        elif self.pause_on_failure and not self.effective_headed:
            notes.append(
                "--po-pause-on-failure 需要看得见屏幕（--po-headed，或一个自带窗口的屏幕预设）；"
                "无头下引擎把 pause 当空操作"
            )
        elif self.pause_on_failure and not self.keep_browser:
            notes.append("--po-pause-on-failure 需要 --po-keep-browser（否则暂停期间浏览器已被关闭）")
        if self.keep_browser and self.isolated_browser:
            notes.append("--po-keep-browser 与 --po-isolated-browser 同时开启：每个用例的浏览器仍会被关，只有会话级那一个会保留")
        if self.keep_browser and self.policies.records_video:
            notes.append("--po-keep-browser 下浏览器不关闭，视频产物要等会话真正结束才写得完")
        return tuple(notes)

    def engine_options(self, worker: Optional[str] = None) -> EngineOptions:
        """把插件配置映射成 :class:`~ui_ops.engine.options.EngineOptions`。

        :param worker: 当前 xdist worker 标识（``gw0`` / ``gw1`` …；非并行时留空）。
            仅当档位的 ``IsolationPolicy.endpoint`` 是 ``per_worker`` 时起作用 ——
            那时把 ``--po-endpoint`` 给的**基准**端点按 worker 序号偏移，
            使 ``-n 4`` 下四路各连自己的浏览器端点（``07`` §5.5 / §七 步骤 7，即 G2）。

        **video 不在这里**：它是 context 的创建选项，必须逐用例传
        （见 :meth:`context_overrides`），而引擎级配置整个会话只有一份。

        **展开（档位 + 屏幕预设）不在本方法**（阶段4.2 起）：编排收进引擎——
        :meth:`~ui_ops.engine.engine.Engine.start` 会对 ``policy`` 为空的配置自动执行
        :func:`~ui_ops.engine.engine.prepare`（先档位后屏幕，幂等守卫在 expand 内）。
        此前由调用方自己拼 expand 链，「顺序拼反就静默跳过冲突检测」这类缺口
        从结构上不再存在；本方法只保留**早诊断**：
        未知屏幕预设/档位在 :meth:`Screens.get` 与构造期校验就报，
        档位的 ``requires`` / 二进制探测等装配期校验统一由引擎在启动路径给出。

        **``headed`` 为什么是「或」而不是「覆盖」**：``fullscreen`` / ``window``
        两个预设**定义了「有头」这件事**（实测：无头下 ``no_viewport`` 只有 800×600）。
        使用者写 ``--po-headed`` 只是把同一件事又说了一遍，不构成矛盾；
        真正的矛盾（预设要有头 + 配置是无头）由
        :meth:`~ui_ops.engine.screen.Screens.expand` 在装配期报出来。
        """
        headless = not self.effective_headed
        resolved = EngineOptions(
            browser=self.browser,
            headless=headless,
            channel=self.channel,
            slow_mo_ms=int(self.slow_mo),
            base_url=self.base_url,
            profile=self.profile,
            screen=self.screen,
            endpoint=self.endpoint,
            args=() if self.clear_args else self.args,
            chromium_sandbox=False if self.no_sandbox else None,
        )
        # ``Screens.get`` 是**早诊断**：未知预设名在映射当场就报（而不是等引擎启动），
        # 与「``--po-clear-args`` × ``--po-args`` 互斥在构造期报」同一条纪律。
        Screens.get(self.screen)
        return self._allocate_endpoint(resolved, worker)

    def _allocate_endpoint(self, resolved: EngineOptions, worker: Optional[str]) -> EngineOptions:
        """档位声明 ``endpoint=per_worker`` 时，把基准端点偏移到本 worker 的端口。

        **为什么在这里而不是引擎层**：引擎不得依赖 pytest（架构约束 1），
        所以「哪个 worker 该连哪个端口」必须由 pytest 层算好后经
        ``EngineOptions.endpoint`` 传入 —— 引擎只看到一个已经确定好的端点。
        分配逻辑本身是 ``engine/endpoint.py`` 里的纯函数（不依赖 pytest），
        这样它也能被非 pytest 的调用方复用。

        ``endpoint`` 不是 ``per_worker`` 的档位（含无档位）**原样返回**：
        单 worker 场景与既有行为完全一致。
        """
        policy = policy_of(resolved)
        if policy is None or policy.isolation.endpoint != "per_worker":
            return resolved

        allocated = endpoint_for_worker(resolved.endpoint, worker)
        # 0 号 worker 是**恒等变换**（单 worker 场景），此时没有「偏移」可言，
        # 不记基准 —— 否则失败信息会附上一段无意义的来历说明。
        if allocated == resolved.endpoint:
            return resolved

        # 记下基准端点：连接失败时要能说清「这个端口是 <基准> + worker N 算出来的」，
        # 否则使用者看到 ECONNREFUSED …:9223 会困惑「我配的是 9222」
        # （见 EngineOptions.endpoint_base 的说明）。
        return resolved.fork(endpoint=allocated, endpoint_base=resolved.endpoint)

    def context_overrides(self, *, test_id: str, worker: str = "") -> Mapping[str, Any]:
        """逐用例的 context 覆盖项（目前只有视频目录；``video=off`` 时是空映射）。"""
        policies = self.policies
        if not policies.records_video:
            return {}
        directory = policies.directory_for(test_id, worker=worker)
        if directory is None:
            return {}
        return {"record_video_dir": str(directory)}

    def describe(self) -> str:
        """一行可读描述（进 pytest 抬头）。

        **有头/无头取的是「引擎实际会怎么跑」，不是 ``--po-headed`` 这个开关**：
        屏幕预设 ``fullscreen`` / ``window`` 自带有头语义，抬头若仍写「无头」，
        使用者就会拿一份**不实**的日志去排查（本包一贯拒绝这类静默不一致）。
        """
        mode = "有头" if self.effective_headed else "无头"
        browser = self.channel or self.browser
        scope = "每用例一个浏览器" if self.isolated_browser else "会话共享浏览器"
        # 档位是「浏览器从哪来」的决定性信息，抬头里必须出现（否则同一份日志
        # 看不出这次跑的是官方 Chromium 还是打过补丁的那个）
        profile = f"，档位={self.profile}" if self.profile else ""
        # 屏幕预设同样必须出现：它决定「有没有窗口」，而抬头里的有头/无头
        # 可能正是**预设**推出来的（使用者并没有写 --po-headed）
        screen = f"，屏幕={self.screen}"
        return f"{mode}/{browser}{profile}{screen}，{scope}，{self.policies.describe()}"


# ── 配置解析：默认 < ini < CLI ───────────────────────────────────────────────
def _as_bool(value: Any, *, name: str) -> Optional[bool]:
    """把 ini 里的字符串解析成布尔；空串 → ``None``（= 没配置）；其余非法即报错。"""
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if not text:
        return None
    if text in _TRUE_WORDS:
        return True
    if text in _FALSE_WORDS:
        return False
    raise ConfigError(f"{name} 的取值 {value!r} 不是布尔；可用 {sorted(_TRUE_WORDS | _FALSE_WORDS)}")


def _as_arg_list(value: Any, *, name: str) -> Optional[Tuple[str, ...]]:
    """把「可重复的启动参数」归一化成元组；空 → ``None``（= 这一级没配置）。

    **为什么是可重复选项而不是逗号分隔**：``--window-size=1920,1080`` 自己就含逗号，
    逗号分隔会把它切成两个非法参数 —— 一个「看起来能用、实际传错」的静默失效。
    ini 侧用 pytest 的 ``type="args"``（走 ``shlex``），同样不会切坏。
    """
    if value is None:
        return None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        # ini 走 type="args" 时已经是列表；这里是防御分支（理论上到不了）
        return tuple(text.split())
    items = tuple(str(item).strip() for item in value if str(item).strip())
    return items or None


def _coerce(raw: Any, setting: Setting, *, source: str) -> Any:
    """按 :class:`Setting` 的类型把原始值归一化；``None`` 表示「这个来源没配置」。"""
    if setting.kind == "flag":
        return _as_bool(raw, name=f"{source}:{setting.ini}")
    if setting.kind == "args":
        # 必须在下面「空串 = 没配置」之前分流：那一分支正是列表型取值不能走的
        return _as_arg_list(raw, name=f"{source}:{setting.ini}")
    if raw is None:
        return None
    text = str(raw).strip() if not isinstance(raw, int) else raw
    if text == "":
        return None
    if setting.kind == "int":
        try:
            return int(text)
        except (TypeError, ValueError) as err:
            raise ConfigError(f"{source}:{setting.ini} 需要一个整数，收到 {raw!r}") from err
    if setting.kind == "choice":
        if text not in setting.choices:
            raise ConfigError(
                f"{source}:{setting.ini} 的取值 {text!r} 不合法；应为 {list(setting.choices)} 之一"
            )
        return text
    return text


def resolve_options(config: Any) -> PluginOptions:
    """按「默认 < ini < CLI」解析会话级配置（**用例标记是下一级，见** :func:`options_for_node`）。

    没有第三个来源会覆盖 ``None`` 的判定：``None`` 一律表示「这一级没配置」，
    于是 ``PluginOptions`` 的字段默认值自然成为最低优先级——
    这正是旧包做不到的事（环境变量一旦设了就永远是最高优先级）。
    """
    values: dict = {}
    for setting in SETTINGS:
        value = _from_cli(config, setting)
        if value is None:
            value = _from_ini(config, setting)
        values[setting.name] = value
    # ``None`` 表示「这一级没配置」，**必须把键去掉**而不是传 None：
    # 传 None 会把 ``PluginOptions`` 的字段默认值整个盖掉
    # （这是本文件第一次自测抓到的问题——``browser=None`` 直接让配置校验报错）。
    return PluginOptions(**{name: value for name, value in values.items() if value is not None})


def _from_cli(config: Any, setting: Setting) -> Any:
    """读一个 CLI 选项；选项不存在（插件被晚加载）时返回 ``None``。"""
    try:
        raw = config.getoption(setting.dest)
    except (ValueError, AttributeError, KeyError):
        return None
    return _coerce(raw, setting, source="命令行")


def _from_ini(config: Any, setting: Setting) -> Any:
    """读一个 ini 键；未声明或未配置时返回 ``None``。"""
    try:
        raw = config.getini(setting.ini)
    except (ValueError, KeyError):
        return None
    return _coerce(raw, setting, source="ini")


def options_for_node(base: PluginOptions, node: Any, *, engine_started: bool = True) -> PluginOptions:
    """应用 ``@pytest.mark.po(...)`` 的**用例级**覆盖（优先级最高）。

    两条纪律：

    * **未知键立刻报错**：``@pytest.mark.po(trac="on")`` 拼错了就该在收集期炸掉，
      而不是让「我明明标了却没有生效」变成一次昂贵的排查；
    * **引擎塑形项只在必要时生效**：``headed`` / ``browser`` / ``channel`` /
      ``slow_mo`` / ``base_url`` 在**会话级引擎启动之后**改不动了。此时它们会被保留在
      返回的配置里（这样 :func:`engine_shape_mismatch` 能把它报出来），
      但真正生效要等 ``--po-isolated-browser``（每个用例一个引擎）。
      绝不静默忽略——由调用方记一条 warning。
    """
    marker = getattr(node, "get_closest_marker", None)
    found = marker(MARKER_NAME) if callable(marker) else None
    if found is None:
        return base
    # ``node`` 与 ``found`` 都是**鸭子类型**（本模块刻意不依赖 pytest 的私有类型：
    # ``pytest.Mark`` 并不在公开 API 里），因此两个字段也用 ``getattr`` 取，
    # 而不是 ``found.args``——后者会让检查器把 ``found`` 当成裸 ``object`` 而报错。
    args = tuple(getattr(found, "args", ()) or ())
    if args:
        raise ConfigError(
            f"@pytest.mark.{MARKER_NAME} 只接受关键字参数（例如 "
            f'@pytest.mark.{MARKER_NAME}(trace="on")），收到的位置参数是 {args!r}'
        )
    kwargs = dict(getattr(found, "kwargs", {}) or {})
    unknown = sorted(set(kwargs) - {item.name for item in fields(PluginOptions)})
    if unknown:
        raise ConfigError(
            f"@pytest.mark.{MARKER_NAME} 不支持这些选项 {unknown}；"
            f"可用的是 {[item.name for item in fields(PluginOptions)]}"
        )
    return base.fork(**kwargs)


def engine_shape_mismatch(base: PluginOptions, item_options: PluginOptions) -> Tuple[str, ...]:
    """列出生效不了的那些引擎塑形项（会话引擎已经启动）。

    单独抽成纯函数是为了让它**可断言**：报告钩子 / 夹具用它记 warning，
    ``tests/test_pytest_plugin.py`` 用它钉住「哪些项算引擎塑形」这份判据。
    """
    return tuple(
        name for name in ENGINE_SHAPING if getattr(base, name) != getattr(item_options, name)
    )


# ── pytest 钩子：参数、标记与抬头 ────────────────────────────────────────────
def pytest_addoption(parser: Any) -> None:
    """注册 ``--po-*`` 命令行参数与 ``po_*`` ini 键（**全部来自** :data:`SETTINGS`）。"""
    group = parser.getgroup("ui_ops", "ui_ops：浏览器生命周期、证据与录制")
    for setting in SETTINGS:
        kwargs: dict = {"help": setting.help}
        if setting.kind == "flag":
            kwargs["action"] = "store_true"
        elif setting.kind == "int":
            kwargs["type"] = int
        elif setting.kind == "choice":
            kwargs["choices"] = list(setting.choices)
            kwargs["metavar"] = "{" + ",".join(setting.choices) + "}"
        elif setting.kind == "args":
            # 可重复：--po-args=--disable-gpu --po-args=--window-size=1920,1080
            kwargs["action"] = "append"
            kwargs["metavar"] = "ARG"
        # 默认一律 None：这样「这一级没配置」与「配置成假值」才区分得开，
        # 上层才能实现「默认 < ini < CLI」的三级覆盖（旧包的环境变量做不到）。
        kwargs["default"] = None
        group.addoption(f"--{setting.cli}", **kwargs)
        # 列表型 ini 用 pytest 的 "args"（走 shlex），其余是字符串 ——
        # 两者都由 SETTINGS 驱动，不额外加分支
        ini_type = "args" if setting.kind == "args" else "string"
        parser.addini(setting.ini, f"[ui_ops] {setting.help}（命令行 --{setting.cli} 覆盖本项）",
                      type=ini_type, default=[] if ini_type == "args" else "")


def pytest_configure(config: Any) -> None:
    """注册 ``po`` 标记，并做一次**报告后端的可用性提醒**。

    只注册标记，**不在这里解析配置**：解析要用到 ``tmp_path_factory``，
    而那是夹具层的资源；会话配置统一由 ``po_options`` 夹具产出（一处产出、多处消费）。
    提醒是这里唯一做的事（见 :func:`_warn_when_allure_pytest_missing`），且**只提醒不失败**。
    """
    config.addinivalue_line(
        "markers",
        f"{MARKER_NAME}(**options): 用例级覆盖 ui_ops 插件配置（优先级最高，"
        f"可覆盖的键见 ui_ops.pytest_plugin.PluginOptions）",
    )
    _warn_when_allure_pytest_missing(config)


def _allure_pytest_available() -> bool:
    """allure-pytest 装了没有（**只探测、不导入**，与 ``is_available`` 同一条纪律）。

    探测本身出错（``sys.modules`` 里躺着 ``None`` 之类的残缺状态）一律按「没有」算——
    这条函数只回答「能不能指望 pytest 侧生成 Allure 报告」，宁可多提醒一次。
    """
    try:
        return importlib.util.find_spec("allure_pytest") is not None
    except Exception:  # noqa: BLE001 - 残缺安装也算「没有」
        return False


def _warn_when_allure_pytest_missing(config: Any) -> None:
    """``report=allure`` 但环境里没有 allure-pytest 时打**一条** warning（不失败）。

    为什么要提醒：``create_reporter`` 的降级只看 ``allure`` 包在不在——
    「装了 allure、没装 allure-pytest」时作用域内的步骤/附件照常上报，
    但 pytest 结束后**不会生成任何 Allure 报告文件**，这正是使用者最容易困惑的
    「我开了 allure 怎么什么都没有」。配置本身的错误（非法 ini 取值等）不在提醒，
    它会由 ``po_options`` 夹具正式报错。
    """
    try:
        options = resolve_options(config)
    except Exception:  # noqa: BLE001 - 配置错误由夹具正式报；这里只负责提醒
        return
    if options.report != "allure" or _allure_pytest_available():
        return
    logging.getLogger(_LOG).warning(
        "--po-report=allure：本环境没有 allure_pytest，用例内的步骤/附件会经报告后端上报，"
        "但 pytest 结束后不会生成 Allure 报告文件；需要报告文件请安装 allure-pytest，"
        "不需要报告请改用 --po-report=off"
    )


def pytest_report_header(config: Any) -> Optional[str]:
    """在测试抬头打印生效的配置（开关可发现性的另一半：``--help`` + 抬头）。"""
    try:
        options = resolve_options(config)
    except Exception as exc:  # noqa: BLE001 - 抬头是附加信息，坏了不该让整个会话起不来
        return f"ui_ops: 配置解析失败：{type(exc).__name__}: {exc}"
    notes = options.matrix_warnings()
    line = f"ui_ops: {options.describe()}"
    return line if not notes else line + "\n" + "\n".join(f"       注意：{note}" for note in notes)
