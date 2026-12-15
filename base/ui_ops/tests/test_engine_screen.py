"""``engine/screen.py`` 的回归测试：屏幕适应预设（全屏 / 固定大小 / 不干预）。

设计依据：``doc/architecture/07-launch-profiles.md`` §十五（决策 **C12**），
实测数据来自 ``probes/_probe_screen_adaptation.py`` 与 ``_probe_screen_adaptation_headed.py``。

这一组守两件事，都是「配错了不会报错」那一类：

1. **注册表自检**：预设自己不能自相矛盾（固定视口 + 跟随窗口 / 固定视口 + 窗口参数）；
2. **装配期互斥**：使用者自己配的窗口或视口与预设打架时**必须报错** ——
   实测这几种组合都**不会**让浏览器报错，只会静默产生 innerWidth≠outerWidth 的状态。
"""

from __future__ import annotations

from types import MappingProxyType

import pytest

from ui_ops.engine.options import ContextOptions, EngineOptions
from ui_ops.engine.screen import ScreenPreset, Screens, WINDOW_GEOMETRY_FLAGS
from ui_ops.errors import ConfigError

ALL_PRESETS = ("fullscreen", "window", "fixed", "native")


# ── 注册表本身 ────────────────────────────────────────────────────────────────


def test_registry_has_exactly_four_presets_in_fixed_order():
    """四个预设、名字固定、每个都自带描述（帮助文本不另写一份）。"""
    assert Screens.names() == ALL_PRESETS
    for name in ALL_PRESETS:
        preset = Screens.get(name)
        assert preset.name == name
        assert preset.summary, f"{name} 没有描述，--help 与报错就会各写一份"
    assert Screens.describe().count("；") == len(ALL_PRESETS) - 1


def test_default_preset_is_fullscreen_and_headed():
    """默认组合 = **全屏 + 有头**（本项目选定的默认；无头环境改用 ``native``）。"""
    assert Screens.DEFAULT == "fullscreen"
    default = Screens.get(Screens.DEFAULT)
    assert default.requires_headed is True
    assert default.window_args == ("--start-maximized",)
    assert default.no_viewport is True


def test_preset_self_check_rejects_contradictions():
    """预设自己写错 = 框架缺陷，必须在**构造时**炸，而不是运行时。"""
    with pytest.raises(ConfigError) as info:
        ScreenPreset(name="x", summary="s", viewport={"width": 1, "height": 1}, no_viewport=True)
    assert "互斥" in str(info.value)

    with pytest.raises(ConfigError) as info:
        ScreenPreset(
            name="x", summary="s", viewport={"width": 1, "height": 1}, window_args=("--window-size=1,1",)
        )
    assert "窗口参数" in str(info.value)

    with pytest.raises(ConfigError):
        ScreenPreset(name="", summary="s")


def test_every_preset_is_self_consistent():
    """把自检当**断言**跑一遍注册表：加预设时忘了自洽，这里先红。"""
    for name in ALL_PRESETS:
        preset = Screens.get(name)
        assert not (preset.viewport is not None and preset.no_viewport)
        assert not (preset.viewport is not None and preset.window_args)
        assert preset.fixes_viewport == (preset.viewport is not None)


def test_unknown_preset_lists_the_candidates():
    with pytest.raises(ConfigError) as info:
        Screens.get("fullscren")
    message = str(info.value)
    assert "fullscren" in message and "fullscreen" in message


def test_register_custom_preset_and_table_view_is_read_only():
    """阶段 4.1：``Screens.register`` 是唯一的扩展入口；``TABLE`` 视图只读。

    注册表是进程级类状态：注册过自定义预设的用例退出前必须还原，
    否则会泄漏进后续用例的「四个预设」清单断言。构造期自检（``__post_init__``）
    在注册之前就已把矛盾挡下（见 ``test_preset_self_check_rejects_contradictions``）。
    """
    snapshot = dict(Screens._TABLE)
    try:
        dual = ScreenPreset(
            name="dual-1950",
            summary="1950 双屏固定视口 —— 公司规范预设",
            viewport={"width": 1950, "height": 1040},
        )
        assert Screens.register(dual) is dual
        assert Screens.get("dual-1950") is dual
        assert "dual-1950=" in Screens.describe()

        with pytest.raises(ConfigError) as info:
            Screens.register(
                ScreenPreset(name="dual-1950", summary="重名")
            )
        assert "已被占用" in str(info.value)
        assert Screens.get("dual-1950").summary == "1950 双屏固定视口 —— 公司规范预设"

        with pytest.raises(ConfigError) as info:
            Screens.register("native")  # type: ignore[arg-type]
        assert "ScreenPreset" in str(info.value)

        assert isinstance(Screens.TABLE, MappingProxyType)
        with pytest.raises(TypeError):
            Screens.TABLE["dual-1950"] = dual  # type: ignore[index]
    finally:
        Screens._TABLE.clear()
        Screens._TABLE.update(snapshot)


# ── 展开：两种模式各写出哪两半 ────────────────────────────────────────────────


def test_expand_is_identity_without_a_preset():
    """没有预设时 ``expand`` 是恒等函数（不是「必须做点什么」的钩子）。"""
    options = EngineOptions()
    assert Screens.expand(options) is options
    assert options.screen is None


def test_fullscreen_writes_both_halves():
    """``fullscreen`` = 窗口那一半（args）+ 视口那一半（no_viewport），缺一不可。"""
    resolved = Screens.expand(EngineOptions(screen="fullscreen", headless=False))
    assert resolved.args == ("--start-maximized",)
    assert resolved.context.no_viewport is True
    assert resolved.context.viewport is None


def test_window_preset_pins_a_real_size_and_follows_it():
    """``window`` 用 ``--window-size`` 固定窗口，视口仍然跟随窗口（实测 outer 1602×902）。"""
    resolved = Screens.expand(EngineOptions(screen="window", headless=False))
    assert resolved.args == ("--window-size=1600,900",)
    assert resolved.context.no_viewport is True


def test_fixed_preset_pins_the_viewport_and_touches_nothing_else():
    """``fixed`` 只写视口那一半；窗口交给 Playwright 自己适配（实测 outer 1938×1050）。"""
    resolved = Screens.expand(EngineOptions(screen="fixed"))
    assert resolved.context.viewport == {"width": 1920, "height": 960}
    assert resolved.args is None, "固定大小模式不许再动窗口参数"
    assert resolved.context.no_viewport is None, "不许同时说跟随窗口"


def test_native_preset_leaves_everything_alone():
    """``native`` = 这一层不干预：args 与 context 原样不动（含 None 与 ()）。"""
    for args in (None, (), ("--disable-gpu",)):
        options = EngineOptions(screen="native", args=args)
        resolved = Screens.expand(options)
        assert resolved.args == args
        assert resolved.context == options.context


def test_preset_does_not_mutate_the_original_config():
    """配置只派生、不原地改（与 ``Profiles.expand`` 同一条纪律）。"""
    original = EngineOptions(screen="fullscreen", headless=False, args=("--disable-gpu",))
    resolved = Screens.expand(original)
    assert original.args == ("--disable-gpu",)
    assert original.context.no_viewport is None
    assert resolved is not original
    assert resolved.args == ("--disable-gpu", "--start-maximized")


def test_preset_args_append_after_the_profile_args():
    """窗口参数追加在档位参数**之后**（顺序稳定，便于日志与断言）。"""
    resolved = Screens.expand(EngineOptions(screen="window", headless=False, args=["--disable-gpu"]))
    assert resolved.args == ("--disable-gpu", "--window-size=1600,900")


# ── 装配期互斥（本模块存在的核心理由） ────────────────────────────────────────


def test_context_viewport_and_no_viewport_are_mutually_exclusive():
    """两个互斥答案同时给 → 配置构造当场报错（实测：不报错时 inner≠outer）。"""
    with pytest.raises(ConfigError) as info:
        ContextOptions(viewport={"width": 800, "height": 600}, no_viewport=True)
    assert "互斥" in str(info.value)

    # 显式 False 不构成矛盾
    assert ContextOptions(viewport={"width": 800, "height": 600}, no_viewport=False).viewport


def test_preset_requires_headed_or_it_is_a_lie():
    """无头下 ``no_viewport`` 只会得到 800×600 的默认窗口 —— 装配期报错，不静默给假全屏。"""
    for name in ("fullscreen", "window"):
        with pytest.raises(ConfigError) as info:
            Screens.expand(EngineOptions(screen=name))
        message = str(info.value)
        assert "--po-headed" in message and "native" in message
    # 无头可用的那一侧不受影响
    assert Screens.expand(EngineOptions(screen="fixed")).headless is True


def test_preset_and_user_window_args_cannot_both_apply():
    """窗口参数只能有一个来源（实测：两个都给时其中一方静默失效）。"""
    with pytest.raises(ConfigError) as info:
        Screens.expand(
            EngineOptions(screen="fullscreen", headless=False, args=["--window-size=1280,720"])
        )
    assert "窗口参数只能有一个来源" in str(info.value)

    # 归一化：--k=v 会被切成 --k 再比，因此等号形式同样抓得住
    for flag in WINDOW_GEOMETRY_FLAGS:
        with pytest.raises(ConfigError):
            Screens.expand(EngineOptions(screen="window", headless=False, args=[f"{flag}=1,1"]))


def test_fixed_viewport_refuses_window_geometry_arguments():
    """固定视口 + 窗口参数 = 实测里最坏的那一行（窗口被调成视口大小，参数静默失效）。"""
    for flag in ("--start-maximized", "--window-size=1600,900", "--kiosk"):
        with pytest.raises(ConfigError) as info:
            Screens.expand(EngineOptions(screen="fixed", args=[flag]))
        assert "静默失效" in str(info.value)


def test_preset_and_explicit_context_fields_cannot_both_apply():
    """视口也只能有一个来源：预设与使用者显式字段不能同时表态。"""
    with pytest.raises(ConfigError) as info:
        Screens.expand(EngineOptions(screen="fixed", context=ContextOptions(viewport={"width": 1, "height": 1})))
    assert "第二个事实源" in str(info.value)

    with pytest.raises(ConfigError) as info:
        Screens.expand(
            EngineOptions(screen="fullscreen", headless=False, context=ContextOptions(no_viewport=True))
        )
    assert "只留一处" in str(info.value)


def test_native_preset_never_blocks_the_user():
    """``native`` 是逃生通道：使用者自己写窗口与视口时必须放行。"""
    options = EngineOptions(
        screen="native",
        args=("--start-maximized",),
        context=ContextOptions(no_viewport=True),
    )
    resolved = Screens.expand(options)
    assert resolved.args == ("--start-maximized",)
    assert resolved.context.no_viewport is True


def test_repeated_expansion_is_rejected_with_its_own_message():
    """重复展开要有**自己的**报错，不能被误报成「窗口参数有两个来源」。

    两种情况的修复方式完全不同：前者是「别展开两次」，后者是「去掉一处配置」。
    判据因此是**两半都在**（否则使用者自己写了一个 ``--start-maximized``
    又选了 ``fullscreen`` 会被误判成重复展开）。
    """
    once = Screens.expand(EngineOptions(screen="fullscreen", headless=False))
    with pytest.raises(ConfigError) as info:
        Screens.expand(once)
    assert "已经展开过" in str(info.value)

    # 只写了一半（自己给了窗口参数，但没写 no_viewport）→ 仍然是「两个来源」那条
    with pytest.raises(ConfigError) as info:
        Screens.expand(
            EngineOptions(screen="fullscreen", headless=False, args=("--start-maximized",))
        )
    assert "窗口参数只能有一个来源" in str(info.value)

    # native 没有效果可以被重复施加
    twice = Screens.expand(Screens.expand(EngineOptions(screen="native")))
    assert twice.screen == "native"


def test_screen_preset_name_is_not_the_emulated_screen_size():
    """``EngineOptions.screen``（预设名）与 ``ContextOptions.screen``（模拟的屏幕尺寸）
    **同名不同物** —— 这条测试存在的意义就是把这个坑写下来，而不是靠人记住。

    前者由 :class:`Screens` 消费（展开成 args + 视口），**不是任何引擎 API 的参数**；
    后者是 ``Browser.new_context(screen=...)`` 的真实参数，走 ``CONTEXT_MAP``。
    """
    from ui_ops.engine.assembly import Assembly

    assert "screen" not in set(Assembly.LAUNCH_MAP)
    assert Assembly.CONTEXT_MAP["screen"] == "screen", "后者是 ContextOptions.screen（模拟屏幕尺寸）"

    resolved = Screens.expand(EngineOptions(screen="fixed"))
    # 预设只写视口，不替使用者表态「页面看到的屏幕有多大」
    assert "screen" not in Assembly.context(resolved.context)
    assert {"width": 1920, "height": 960} == Assembly.context(resolved.context)["viewport"]
