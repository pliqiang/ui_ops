"""屏幕适应预设：**窗口那一半与视口那一半必须成对，且互斥**。

设计依据：``doc/architecture/07-launch-profiles.md`` §十五（决策 **C12**）。

**为什么需要这个模块**：Playwright 里「让浏览器的窗口看起来像人用的那一个」这件事，
参数被拆在**两个不相干的地方**：

* **窗口**（launch 级）：``EngineOptions.args`` 里的 ``--start-maximized`` / ``--window-size``；
* **视口**（context 级）：``ContextOptions.viewport`` / ``no_viewport``。

只配一半**不会报错**，只会静默产生自相矛盾的配置。本机实测（Playwright 1.48，
真实屏幕 2048×1280 / DPR 1.25，探针 ``probes/_probe_screen_adaptation.py``）：

===============================  =============  ===============  =========
配置                              innerW/H      **outerW/H**     dpr
===============================  =============  ===============  =========
``no_viewport`` + ``--start-``    2048×1146     2048×1232        **1.25**
``maximized``
``viewport=1920×960``             1920×960      **1938×1050**    **1.0**
``viewport`` + ``--start-``       1920×960      **1011×1214**    **1.0**
``maximized``
``viewport`` + ``--window-size``  1920×960      **1938×1050**    **1.0**
===============================  =============  ===============  =========

三条结论，每一条都对应下面的一条纪律：

1. **固定视口会把 ``window.screen`` 与 ``devicePixelRatio`` 一起改掉**
   （真实 1.25 → 1.0）—— 在 125% 缩放的机器上，页面与真人看到的比例**不一致**；
2. **固定视口 + 全屏开关 = 谁都不生效**（inner 1920 / outer 1011）：页面按 1920 排版，
   真实窗口只有 1011 宽。**旧包那条「点击之后占比变小又放大」就是这一行**；
3. **固定视口 + ``--window-size`` 会被静默覆盖**（窗口仍被调成视口大小）——
   典型的「看起来配了、实际没生效」。

**所以屏幕适应是一次成对选择**：使用者选一个预设（或什么都不选 = ``native``），
:meth:`Screens.expand` 在**装配期**把它展开成「窗口参数 + 视口参数」两半，
并在配置自相矛盾时报 :class:`ConfigError`（含修复方式）—— 而不是留给浏览器去静默处理。

**本模块是纯数据**：不 import playwright，也不碰任何进程（与 ``profile.py`` 同一条收口规则）。
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from types import MappingProxyType
from typing import Any, Mapping, Optional, Sequence

from ..errors import ConfigError
from .options import ContextOptions, EngineOptions

#: 「窗口几何」类启动参数：它们决定真实窗口有多大。
#:
#: 为什么用**前缀匹配**而不是全等：``--window-size=1920,1080`` 自带逗号
#: （这也正是 ``--po-args`` 必须可重复的原因），归一化到 ``=`` 之前才能比。
#: 这个清单是**冲突判据**，不是白名单 —— 使用者当然可以自己写它们，
#: 只要不同时选一个「也要动窗口」的预设（见 :meth:`Screens._check_window_args`）。
WINDOW_GEOMETRY_FLAGS: tuple[str, ...] = (
    "--start-maximized",
    "--kiosk",
    "--window-size",
    "--window-position",
)


@dataclass(frozen=True)
class ScreenPreset:
    """一个屏幕适应预设：**窗口那一半与视口那一半的一次成对选择**。

    :param name: 预设名（``--po-screen`` 的取值）
    :param summary: 一句话说明（CLI 帮助与报错信息**共用这一份**，不另写）
    :param window_args: 追加到 ``args`` 的窗口参数；空元组 = 本预设不碰窗口
    :param viewport: 固定视口（``ContextOptions.viewport``）；``None`` = 不固定
    :param no_viewport: ``ContextOptions.no_viewport``；``True`` = 跟随真实窗口
    :param requires_headed: 本预设是否**必须有头**（无头下它表达的东西不存在）

    ``requires_headed`` 的判据是**实测**而不是直觉：``no_viewport`` 在无头下拿到的
    是 Playwright 的默认无头窗口 **800×600**，既不是屏幕大小、也不是使用者写的尺寸 ——
    「自动全屏」在那里只是一句空话，因此宁可装配期报错，也不静默给一个假全屏。
    """

    name: str
    summary: str
    window_args: tuple[str, ...] = ()
    viewport: Optional[Mapping[str, int]] = None
    no_viewport: bool = False
    requires_headed: bool = False

    def __post_init__(self) -> None:
        """注册表自检：**预设写错了是框架缺陷**，必须在构造时（而非运行时）暴露。

        三类矛盾，全是「这一对选择自己不自洽」：

        * 又固定视口又说跟随窗口（同一个问题的两个互斥答案）；
        * 又固定视口又追加窗口参数（实测：``--window-size`` 会被静默覆盖，
          见模块文档表格第四行）；
        * 名字为空（报错与 ``--help`` 都会失去指代）。
        """
        if not self.name:
            raise ConfigError("屏幕预设必须有名字（它是 --po-screen 的取值与报错里的指代）")
        if self.viewport is not None and self.no_viewport:
            raise ConfigError(
                f"屏幕预设 {self.name!r} 同时声明了固定视口与 no_viewport；"
                f"这是同一个问题的两个互斥答案，只能留一个"
            )
        if self.viewport is not None and self.window_args:
            raise ConfigError(
                f"屏幕预设 {self.name!r} 同时声明了固定视口与窗口参数 {list(self.window_args)}；"
                f"实测固定视口下窗口会被 Playwright 自己调整，那些参数不生效（静默失效）"
            )

    @property
    def fixes_viewport(self) -> bool:
        """本预设是否走「固定大小」那一侧（否则是「跟随窗口」或「不干预」）。"""
        return self.viewport is not None


class Screens:
    """屏幕适应预设的注册表（类属性表，与 ``Profiles.TABLE`` / ``Strategies.TABLE`` 同一约定）。

    **四个预设覆盖两种模式加两个变体**：

    ==============  ================  ==================  ============
    预设             窗口               视口                适用
    ==============  ================  ==================  ============
    ``fullscreen``   最大化            ``no_viewport``      **默认**，有头
    ``window``       1600×900         ``no_viewport``      有头
    ``fixed``        不碰              1920×960            无头/有头
    ``native``       不碰              不碰                Playwright 原生
    ==============  ================  ==================  ============

    ``native`` 不是「第五种模式」，而是**明确的「这一层不干预」**：
    它让「我就想自己写 ``args`` 与 ``viewport``」这件事有一个可命名的答案
    （也给 CI 提供了「恢复无头」的开关，见 §十五）。

    ``TABLE`` 是**只读视图**（``MappingProxyType``）：扩展走 :meth:`register`，
    例如业务侧把「1950 双屏固定视口」这类公司规范命名成一个预设，
    ``--po-screen=<名字>`` 与报错候选清单即自动收录。
    """

    #: 真正的表（可变）。**只有** :meth:`register` 允许写；其余代码走 ``TABLE`` 视图。
    _TABLE: dict[str, ScreenPreset] = {
        "fullscreen": ScreenPreset(
            name="fullscreen",
            summary="最大化窗口并跟随真实窗口（真·有头全屏）—— 需要看得见屏幕",
            window_args=("--start-maximized",),
            no_viewport=True,
            requires_headed=True,
        ),
        "window": ScreenPreset(
            name="window",
            summary="固定窗口尺寸 1600×900 并跟随窗口 —— 需要看得见屏幕",
            window_args=("--window-size=1600,900",),
            no_viewport=True,
            requires_headed=True,
        ),
        "fixed": ScreenPreset(
            name="fixed",
            summary="固定视口 1920×960（沿用旧包语义）—— 无头/有头都可以，DPR 会被钉成 1",
            viewport={"width": 1920, "height": 960},
        ),
        "native": ScreenPreset(
            name="native",
            summary="不干预屏幕适应，交给 Playwright 原生默认（1280×720 / 跟随启动方）",
        ),
    }

    #: 公开面：``_TABLE`` 的只读视图（架构测试 ``_IMMUTABLE`` 白名单类型）。
    TABLE: MappingProxyType[str, ScreenPreset] = MappingProxyType(_TABLE)

    @classmethod
    def register(cls, item: ScreenPreset) -> ScreenPreset:
        """登记一个业务侧自定义屏幕预设（``TABLE`` 视图只读，这是唯一的扩展入口）。

        :param item: 完整构造好的 :class:`ScreenPreset`——构造即触发
            ``__post_init__`` 的三类自检（名字非空、视口与 no_viewport 互斥、
            固定视口与窗口参数互斥），写错在**注册那一刻**报错
        :raises ConfigError: 预设名与既有预设重复（重名会让
            ``--po-screen=<名字>`` 的语义变得两可，绝不静默覆盖）
        :returns: 传入的 ``item``
        """
        if not isinstance(item, ScreenPreset):
            raise ConfigError(
                f"Screens.register 需要一个 ScreenPreset 实例，收到 {type(item).__name__}"
            )
        if item.name in cls._TABLE:
            raise ConfigError(
                f"屏幕预设名 {item.name!r} 已被占用（现有描述：{cls._TABLE[item.name].summary}）；"
                f"重名登记会让同名的两种屏幕形态无法区分，请换一个名字"
            )
        cls._TABLE[item.name] = item
        return item

    #: 默认预设 = 「全屏 + 有头」。插件层用它（``PluginOptions.screen``），
    #: 引擎层则保持 ``screen=None``（= 不干预）—— 两侧的分工写在 §十五。
    DEFAULT: str = "fullscreen"

    @classmethod
    def names(cls) -> tuple[str, ...]:
        """全部预设名（顺序固定，便于报错信息、CLI 帮助与测试断言）。"""
        return tuple(cls.TABLE)

    @classmethod
    def get(cls, name: str) -> ScreenPreset:
        """按名字取预设；未知名字抛 ``ConfigError``（装配期失败，不留到运行时 ``KeyError``）。"""
        preset = cls.TABLE.get(name)
        if preset is None:
            raise ConfigError(
                f"未知的屏幕预设 {name!r}；应为 {list(cls.names())} 之一"
            )
        return preset

    @classmethod
    def describe(cls) -> str:
        """CLI 帮助用的一行式清单（**描述只有这一份**，不另写帮助文本）。"""
        return "；".join(f"{name}={cls.TABLE[name].summary}" for name in cls.names())

    # ── 展开（装配期，与 Profiles.expand 同一时机） ──────────────────────────
    @classmethod
    def expand(cls, options: EngineOptions) -> EngineOptions:
        """把「一个预设名」展开成**窗口参数 + 视口参数**两半，并校验它们不自相矛盾。

        与 :meth:`~ui_ops.engine.profile.Profiles.expand` 的分工：

        * 档位回答「浏览器**从哪来**」，**先**展开（``args`` 的三态在那时解析完）；
        * 预设回答「窗口**长什么样**」，**后**展开（它追加的窗口参数是**另一路**，
          不受 ``args=()`` 那三态影响 —— 后者清的是**档位给的**参数）。

        **谁调它**（阶段4.2 起）：编排收进引擎——:meth:`~ui_ops.engine.engine.Engine.start`
        会对 ``policy`` 为空的配置自动执行 :func:`~ui_ops.engine.engine.prepare`
        （= ``Screens.expand(Profiles.expand(options))``，先档位后屏幕），
        任何调用方都不必、也不该再自己拼 expand 链；
        需要在启动前单独拿展开结果时（例如插件的装配期早诊断），
        也请调同一个入口而不是两级 expand。

        :raises ConfigError: 未知预设 / 预设要求有头而当前是无头 /
            使用者已经自己配了窗口或视口（两组开关会静默打架）

        没有预设时**原样返回**：``expand`` 是恒等函数，不是「必须做点什么」的钩子。
        """
        if options.screen is None:
            return options

        preset = cls.get(options.screen)
        if cls._looks_applied(options, preset):
            raise ConfigError(
                f"屏幕预设 {preset.name!r} 的效果已经在配置里了（窗口参数与视口两半都在）——"
                f"这份配置看起来**已经展开过**。重复展开会把同一套参数合并两遍，"
                f"请在未展开的配置上调用一次（与 Profiles.expand 的幂等守卫同一个理由）"
            )
        cls._check_headed(options, preset)
        cls._check_window_args(options, preset)
        cls._check_context_conflict(options.context, preset)
        return options.fork(
            args=cls._merge_args(options.args, preset),
            context=cls._apply_context(options.context, preset),
        )

    @staticmethod
    def _looks_applied(options: EngineOptions, preset: ScreenPreset) -> bool:
        """这份配置看起来**已经是本预设展开过的结果**吗？

        判据是**两半都在**（而不是只看一半）：只看一半会把「使用者自己写了一个
        ``--start-maximized`` 又选了 ``fullscreen``」这种真实的配置错误
        误报成「你重复展开了」—— 那两种情况的修复方式完全不同。

        对 ``native``（什么都不写）恒为 ``False``：它没有效果可以被重复施加。
        """
        args = tuple(options.args or ())
        window_ok = all(flag in args for flag in preset.window_args) if preset.window_args else True
        if preset.viewport is not None:
            context_ok = dict(options.context.viewport or {}) == dict(preset.viewport)
        elif preset.no_viewport:
            context_ok = options.context.no_viewport is True
        else:
            context_ok = True
        has_effect = bool(preset.window_args) or preset.viewport is not None or preset.no_viewport
        return has_effect and window_ok and context_ok

    # ── 展开的各步（拆开是为了让每一步都能被单独测到） ────────────────────────
    @staticmethod
    def _check_headed(options: EngineOptions, preset: ScreenPreset) -> None:
        """预设要「跟随窗口」，而这次是**无头**：装配期报错，绝不静默给个假全屏。

        实测：无头 + ``no_viewport`` 得到的是 Playwright 默认的无头窗口 **800×600**，
        既不是屏幕大小、也不是使用者写的尺寸。把它当「全屏」跑下去，
        使用者拿到的截图与「真人看到的」毫无关系，而且**没有任何提示**。
        """
        if preset.requires_headed and options.headless:
            raise ConfigError(
                f"屏幕预设 {preset.name!r} 需要看得见屏幕（有头），但配置是无头；"
                f"实测无头下 no_viewport 只会得到 800×600 的默认窗口，不是屏幕大小。"
                f"两种改法：① 改成有头（CLI 用 --po-headed，Python 侧写 headless=False）；"
                f"② 改用不要求有头的预设（fixed / native）"
            )

    @staticmethod
    def _check_window_args(options: EngineOptions, preset: ScreenPreset) -> None:
        """窗口参数只能有**一个来源**：预设，或者使用者自己。

        两个来源同时出现时，浏览器不会报错 —— 它只是让其中一方静默失效
        （实测：固定视口 + ``--window-size`` 时窗口仍被调成视口大小）。
        """
        used = _window_flags(options.args)
        if not used:
            return
        if preset.window_args:
            raise ConfigError(
                f"屏幕预设 {preset.name!r} 自己要给窗口参数 {list(preset.window_args)}，"
                f"而 args 里已经有 {sorted(used)}；窗口参数只能有一个来源。"
                f"要么去掉 args 里的那一个，要么改用 --po-screen=native 自己全权负责"
            )
        if preset.fixes_viewport:
            raise ConfigError(
                f"屏幕预设 {preset.name!r} 固定的是**视口**，而 args 里有 {sorted(used)}——"
                f"实测这两者会打架：窗口会被 Playwright 按视口重新调整，"
                f"该参数静默失效（旧包「点击后占比变小又放大」正是这个组合）。"
                f"要固定视口就不要动窗口；要看真实窗口请改用 --po-screen=fullscreen/native"
            )

    @staticmethod
    def _check_context_conflict(context: ContextOptions, preset: ScreenPreset) -> None:
        """视口也只能有一个来源：预设与使用者显式字段不能同时表态。"""
        if preset.viewport is not None and context.viewport is not None:
            raise ConfigError(
                f"屏幕预设 {preset.name!r} 与 ContextOptions.viewport 同时给了视口；"
                f"同一个引擎参数有两个来源会造出第二个事实源，请只留一处"
                f"（要自定义尺寸就用 --po-screen=native 并自己写 viewport）"
            )
        if preset.no_viewport and context.no_viewport:
            raise ConfigError(
                f"屏幕预设 {preset.name!r} 已经声明 no_viewport，"
                f"而 ContextOptions.no_viewport 也是 True；请只留一处"
            )

    @staticmethod
    def _merge_args(args: Optional[Sequence[str]], preset: ScreenPreset) -> Optional[Sequence[str]]:
        """追加窗口参数；预设不碰窗口时**原样返回**（含 ``None`` 与 ``()`` 两种三态取值）。

        注意 ``args=()``（清空档位参数）与「预设追加窗口参数」不冲突：
        前者清的是**档位给的**参数，后者是屏幕预设自己的那一半
        （``--po-clear-args --po-screen=fullscreen`` 仍然会有 ``--start-maximized``）。
        """
        if not preset.window_args:
            return args
        return tuple(args or ()) + preset.window_args

    @staticmethod
    def _apply_context(context: ContextOptions, preset: ScreenPreset) -> ContextOptions:
        """把预设的视口那一半写进 context 配置（不碰的项保持原值）。"""
        overrides: dict[str, Any] = {}
        if preset.viewport is not None:
            overrides["viewport"] = preset.viewport
        if preset.no_viewport:
            overrides["no_viewport"] = True
        return replace(context, **overrides) if overrides else context


def _window_flags(args: Optional[Sequence[str]]) -> frozenset[str]:
    """从 ``args`` 里挑出窗口几何参数（归一化 ``--k=v`` → ``--k``，保留顺序无关）。"""
    if not args:
        return frozenset()
    names = {str(arg).split("=", 1)[0] for arg in args}
    return frozenset(names & set(WINDOW_GEOMETRY_FLAGS))


__all__ = ["ScreenPreset", "Screens", "WINDOW_GEOMETRY_FLAGS"]
