"""Phase 2 回归测试 1~2：配置的不可变性 / 派生，以及「单位统一为秒」。

对应 ``doc/tasks/phase-2-engine.md`` 回归测试清单：

* 1 ``test_options_are_immutable_and_forkable``
* 2 ``test_timeouts_are_seconds_everywhere``

这一层的测试全部是**替身/纯数据单测**，不启动浏览器：配置正确性与浏览器无关，
放在真实浏览器上跑只会把「毫秒级回归」变成「分钟级回归」。
"""

from __future__ import annotations

from dataclasses import dataclass, fields

import pytest

from ui_ops import units
from ui_ops.engine.options import ContextOptions, EngineOptions, STRATEGY_NAMES, Timeouts


def test_options_are_immutable_and_forkable():
    """三个配置对象全 frozen；改动只能靠 ``fork`` 派生，且派生不影响原对象。

    旧包 ``managed_context`` 的做法是临时改写 ``self.video_config`` 再在 ``finally`` 里还原——
    嵌套或并发调用时配置会串味。不可变配置从类型上把这条路堵死。
    """
    for cls in (Timeouts, ContextOptions, EngineOptions):
        assert cls.__dataclass_params__.frozen is True, f"{cls.__name__} 必须是 frozen"

    base = EngineOptions()
    derived = base.fork(headless=False)
    assert base.headless is True and derived.headless is False
    assert base is not derived

    try:
        base.headless = False  # type: ignore[misc]
        raise AssertionError("frozen dataclass 不该允许就地赋值")
    except Exception as error:  # noqa: BLE001 - 具体类型由 dataclasses 决定
        assert "frozen" in str(error).lower() or "cannot assign" in str(error).lower()

    # 嵌套派生：timeouts / context 各自 fork 之后装回父对象，原对象不受影响
    nested = base.fork(
        timeouts=base.timeouts.fork(action=1.5),
        context=base.context.fork(locale="zh-CN"),
    )
    assert nested.timeouts.action == 1.5 and base.timeouts.action == 15.0
    assert nested.context.locale == "zh-CN" and base.context.locale is None

    # 未知字段必须在**派生期**就报错：否则要在 dataclasses.replace 里看一个没有上下文的 TypeError
    for options, bad in ((base, {"headles": True}), (base.timeouts, {"aciton": 1}), (base.context, {"local": "zh"})):
        try:
            options.fork(**bad)  # type: ignore[arg-type]
            raise AssertionError(f"{type(options).__name__} 应当拒绝未知字段 {bad}")
        except ValueError as error:
            assert list(bad)[0] in str(error)

    # 策略名是数据层的事实源，必须与注册表一致（注册表在 strategies.py，见 test_engine_strategies）
    assert STRATEGY_NAMES == ("launch", "cdp", "ws", "persistent")

    # 策略名与重试参数在**构造期**就被拒绝，而不是等到启动时
    for bad_kwargs in ({"strategy": "selenium"}, {"startup_attempts": 0}, {"startup_backoff": -1}):
        try:
            EngineOptions(**bad_kwargs)  # type: ignore[arg-type]
            raise AssertionError(f"应当拒绝 {bad_kwargs}")
        except ValueError:
            pass


def test_timeouts_are_seconds_everywhere():
    """所有超时以**秒**表达，唯一换算点是 ``units.ms``。

    旧包的反例：``ElementAction.rtime(timeout=15)`` 收秒并乘 1000，
    而 ``PageIframe.wait_for_frame(timeout=30000)`` 直接收毫秒——
    同一个包里同一个语义两种单位，调用方按秒传 15 会静默变成 15 毫秒。
    """
    timeouts = Timeouts()

    documented = {
        "launch": 30.0,
        "connect": 30.0,
        "context": 30.0,
        "navigation": 30.0,
        "action": 15.0,
        "expectation": 15.0,
        "event": 120.0,
        "download": 30.0,
        "shutdown_grace": 2.0,
    }
    for name, expected in documented.items():
        assert getattr(timeouts, name) == expected, f"{name} 的出厂值应当是 {expected} 秒"

    # 九项之外还有 settle 的轮询间隔（它是间隔不是超时，单独列出）
    assert set(timeouts.as_dict()) == set(documented) | {"poll"}

    # 秒制：换算后才落到毫秒量级，且**未换算**时不可能是毫秒数
    assert units.ms(timeouts.action) == 15000
    assert units.ms(timeouts.launch) == 30000
    assert timeouts.action == 15.0, "配置里存的是秒（15），不是毫秒（15000）"

    # 字段名里不许出现 _ms：一旦出现，就说明又混进了第二种单位
    assert [name for name in timeouts.as_dict() if name.endswith("_ms")] == []
    # 唯一的毫秒字段是 slow_mo（它不是超时，因此不纳入 Timeouts；名字里写明 _ms）
    assert EngineOptions().slow_mo_ms == 0

    # fork 之后仍然是秒
    assert units.ms(timeouts.fork(action=0.5).action) == 500

    # 负超时是配置错误，早期拒绝（否则到了引擎层会变成「立刻超时」，极难排查）
    for bad in ({"action": -1}, {"launch": -0.1}):
        try:
            Timeouts(**bad)  # type: ignore[arg-type]
            raise AssertionError(f"应当拒绝负超时 {bad}")
        except ValueError:
            pass


def test_timeouts_as_dict_is_field_driven():
    """★ ``as_dict`` 由 ``dataclasses.fields(self)`` 驱动：新增字段自动进视图与校验。

    手工罗列字段名有两个必然漂移点：新增字段忘了加进字典（视图静默少一项）；
    更隐蔽的是 ``__post_init__`` 的负值校验恰恰**靠 as_dict 枚举**全字段——
    漏掉的字段连「负值拒绝」都会一起漏掉（负超时到引擎层变成「立刻超时」）。
    本测试把「as_dict 必须与字段表一致」钉成回归契约，防止退回手工罗列。
    """
    timeouts = Timeouts()

    assert timeouts.as_dict() == {
        item.name: getattr(timeouts, item.name) for item in fields(Timeouts)
    }

    # 将来扩展的回归形态：子类新增一个超时字段，as_dict 必须自动带上它，
    # 且 __post_init__ 的负值校验必须覆盖到它（手工罗列版会同时漏掉这两件事）。
    @dataclass(frozen=True)
    class ExtendedTimeouts(Timeouts):
        telemetry: float = 5.0

    extended = ExtendedTimeouts()
    assert extended.as_dict()["telemetry"] == 5.0, "新增字段必须自动进 as_dict 视图"

    with pytest.raises(ValueError) as info:
        ExtendedTimeouts(telemetry=-1.0)

    assert "telemetry" in str(info.value), "负值校验必须覆盖到新增字段"


def test_strategy_is_a_sentinel_with_resolved_value():
    """★ 阶段4.3：``strategy`` 是三态哨兵（默认 ``None``），解析值从 ``resolved_strategy`` 读。

    旧默认 ``"launch"`` 让「没写」与「显式写了 launch」无法区分：带 cdp 档位时，
    使用者显式写的 launch 会被展开静默改成 cdp。哨兵化之后，显式值与档位的矛盾
    在展开期报错（档位侧用例见 ``test_engine_profile.py``）；本文件钉住选项层本身。
    """
    assert EngineOptions().strategy is None, "默认值是哨兵 None，不是策略名"
    assert EngineOptions().resolved_strategy == "launch", "未显式指定解析为 launch"
    assert EngineOptions(strategy="cdp").resolved_strategy == "cdp", "显式值原样解析"
    assert EngineOptions(strategy=None).strategy is None, "显式 None 与缺省等价"

    # 校验落在**解析值**上：显式写了不存在的策略名照样在构造期报错
    with pytest.raises(ValueError) as info:
        EngineOptions(strategy="selenium")
    assert "selenium" in str(info.value)

    # frozen 不可变：resolved_strategy 是只读属性，字段只能经 fork 派生
    options = EngineOptions()
    assert options.fork(strategy="cdp").resolved_strategy == "cdp"
    assert options.resolved_strategy == "launch", "fork 不影响原对象"
