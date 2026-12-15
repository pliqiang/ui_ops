"""Phase 2 回归测试 3~6：装配期校验、空值语义、显式映射。

对应 ``doc/tasks/phase-2-engine.md`` 回归测试清单：

* 3 ``test_assembly_rejects_unknown_field``
* 4 ``test_assembly_keeps_empty_container``
* 5 ``test_assembly_drops_none_only``
* 6 ``test_assembly_launch_and_context_maps_are_explicit``

旧包 ``get_launch_args()`` 用 ``dataclasses.fields()`` 反射展开所有非空字段，两个后果：
加一个非引擎字段会在**运行时**抛 ``TypeError``；空 list/dict 被静默丢弃
（``viewport={}`` 会悄悄退回浏览器默认值）。这四条测试就是那两件事的守护。
"""

from __future__ import annotations

import ast
from dataclasses import fields
from pathlib import Path

import pytest

from ui_ops.engine.assembly import Assembly
from ui_ops.engine.options import ContextOptions, EngineOptions
from ui_ops.errors import ConfigError, FrameworkError

PACKAGE_DIR = Path(__file__).resolve().parent.parent / "ui_ops"

#: EngineOptions 里**不该**进引擎参数的字段（它们由框架自己消费，或只被策略用作位置参数）
NON_ENGINE_FIELDS = {
    "browser",
    "strategy",
    "endpoint",
    # endpoint_base 是**诊断元数据**（「这个端点是哪个基准 + worker 序号算出来的」），
    # 只在连接失败时用于解释端口来历，绝不能作为参数传给引擎
    # （见 EngineOptions.endpoint_base 与 engine/strategies.py 的 _endpoint_origin）
    "endpoint_base",
    "user_data_dir",
    "base_url",
    "startup_attempts",
    "startup_backoff",
    "timeouts",
    "context",
    # 档位名与展开后的 policy 由 engine/profile.py 消费；两个兜底字典也不走映射表
    # （它们由 Assembly._with_passthrough 单独装配，见下面的专项测试）
    "profile",
    "policy",
    "launch_options",
    "context_options",
    # 屏幕预设名由 engine/screen.py 消费：它展开成**两半**（args 里的窗口参数 +
    # ContextOptions 的视口），本身不是任何引擎 API 的参数（见 07 §十五 / 决策 C12）
    "screen",
}

#: 走「兜底字典」而不是映射表的字段。它们**必须**有专门的装配入口，
#: 不能被 NON_ENGINE_FIELDS 顺手排除掉却无人接管（那就是配置静默不生效）。
PASSTHROUGH_FIELDS = ("launch_options", "context_options")


def test_assembly_rejects_unknown_field(monkeypatch):
    """白名单校验在**装配期**生效，而不是等引擎抛 TypeError。"""
    original = Assembly.LAUNCH_MAP

    # ① 映射表写了配置对象上没有的字段（笔误）
    monkeypatch.setattr(Assembly, "LAUNCH_MAP", {"headles": "headless"})
    with pytest.raises(ConfigError) as info:
        Assembly.launch(EngineOptions())
    assert "headles" in str(info.value)
    assert isinstance(info.value, FrameworkError)

    # ② 映射表写了引擎 API 上不存在的参数（引擎改名 / 拼错）
    monkeypatch.setattr(Assembly, "LAUNCH_MAP", {"headless": "headless_mode"})
    with pytest.raises(ConfigError) as info:
        Assembly.launch(EngineOptions())
    assert "headless_mode" in str(info.value)

    # 恢复原表，再验证「正常路径不报错」——否则上面两条可能只是因为「永远报错」而通过
    monkeypatch.setattr(Assembly, "LAUNCH_MAP", original)

    # ③ 调用点临时补充的参数同样过白名单（绝不静默丢弃未知键）
    with pytest.raises(ConfigError) as info:
        Assembly.context(ContextOptions(), extra={"viewprot": {"width": 1}})
    assert "viewprot" in str(info.value)

    # ④ 正常路径
    assert Assembly.launch(EngineOptions())["headless"] is True
    assert Assembly.context(ContextOptions(viewport={"width": 1920, "height": 960})) == {
        "viewport": {"width": 1920, "height": 960}
    }


def test_assembly_keeps_empty_container():
    """空 list / dict / tuple 是**显式传空**，必须原样下传，绝不静默丢弃。"""
    context_options = ContextOptions(permissions=[], extra_http_headers={}, viewport={})
    kwargs = Assembly.context(context_options)
    assert kwargs["permissions"] == []
    assert kwargs["extra_http_headers"] == {}
    assert kwargs["viewport"] == {}
    assert set(kwargs) == {"permissions", "extra_http_headers", "viewport"}

    # 空 tuple 同理
    assert Assembly.launch(EngineOptions(args=[]))["args"] == []
    assert Assembly.launch(EngineOptions(args=()))["args"] == ()

    # args 的默认值是 None = 「继承」（三态的第一态）——它**不下传**，因此不出现在参数里。
    # 这与「显式传空」是两件事，档位展开依赖这个区别（见 test_engine_profile.py）。
    assert EngineOptions().args is None
    assert "args" not in Assembly.launch(EngineOptions())

    # 持久化上下文把两张表合起来装配，空容器在合并后依然在
    persistent = Assembly.persistent_context(
        EngineOptions(args=[], context=ContextOptions(permissions=[]))
    )
    assert persistent["args"] == []
    assert persistent["permissions"] == []


def test_assembly_drops_none_only():
    """``None`` = 不设置（用引擎默认）；除此之外**没有第二种被丢弃的值**。"""
    # 全 None 的配置装配出空字典（一个参数都不下传）
    assert Assembly.context(ContextOptions()) == {}

    # 对照实验：同一个字段，None 被丢弃、空列表被保留
    assert "permissions" not in Assembly.context(ContextOptions(permissions=None))
    assert Assembly.context(ContextOptions(permissions=[]))["permissions"] == []

    # False / 0 / "" 不是 None，必须保留（把 falsy 当 None 是这类装配最经典的 bug）
    kwargs = Assembly.context(ContextOptions(offline=False, accept_downloads=True))
    assert kwargs == {"offline": False, "accept_downloads": True}
    assert Assembly.launch(EngineOptions(headless=False))["headless"] is False
    assert EngineOptions(context=ContextOptions(locale="")).fork() is not None

    # 显式超时：秒进、毫秒出（换算只发生在 units.ms）
    assert Assembly.launch(EngineOptions(), timeout=30)["timeout"] == 30000
    assert Assembly.connect(EngineOptions(), timeout=30, over_cdp=True)["timeout"] == 30000
    assert "timeout" not in Assembly.launch(EngineOptions(), timeout=None)

    # 调用点补充的参数里 None 也同样是「不设置」
    assert Assembly.context(ContextOptions(), extra={"locale": None}) == {}


def test_assembly_launch_and_context_maps_are_explicit():
    """映射表是显式的、可枚举的、两向自洽的——**不靠反射**。"""
    source = (PACKAGE_DIR / "engine" / "assembly.py").read_text(encoding="utf-8")

    # ① 静态：装配实现里不许出现反射展开配置字段的写法
    #    用 AST 找**调用**而不是字符串匹配——散文里提到 `dataclasses.fields()` 是合法的
    #    （Phase 1 吃过这个亏：子串扫描会把「守护规则的说明」判成违规）
    tree = ast.parse(source)
    imported = {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    }
    assert "dataclasses" not in imported, "装配不得依赖 dataclasses 反射"
    fields_calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and (
            (isinstance(node.func, ast.Name) and node.func.id == "fields")
            or (isinstance(node.func, ast.Attribute) and node.func.attr == "fields")
        )
    ]
    assert not fields_calls, f"装配不得调用 fields() 反射展开配置：{[node.lineno for node in fields_calls]}"


    # ② 静态：映射表必须是类属性（模块级可变全局被架构测试禁止）
    assert isinstance(Assembly.LAUNCH_MAP, dict) and Assembly.LAUNCH_MAP
    assert isinstance(Assembly.CONTEXT_MAP, dict) and Assembly.CONTEXT_MAP
    assert isinstance(Assembly.CONNECT_MAP, dict) and Assembly.CONNECT_MAP
    for table in (Assembly.LAUNCH_MAP, Assembly.CONTEXT_MAP, Assembly.CONNECT_MAP):
        assert all(isinstance(key, str) and isinstance(value, str) for key, value in table.items())

    # ③ 不变量：ContextOptions 的**每一个**字段都必须有映射
    #    （声明了配置字段却忘了映射 = 配置静默不生效，正是旧包的失效模式）
    assert set(Assembly.CONTEXT_MAP) == {item.name for item in fields(ContextOptions)}

    # ④ EngineOptions 的每个字段要么有映射，要么在显式排除清单里
    assert set(Assembly.LAUNCH_MAP) | NON_ENGINE_FIELDS == {item.name for item in fields(EngineOptions)}
    # 两张表之间不重叠：否则合并装配（persistent）会互相覆盖
    assert not set(Assembly.LAUNCH_MAP.values()) & set(Assembly.CONTEXT_MAP.values())
    # 四个兜底字段确实在排除清单里（防止有人把它们悄悄从排除清单删掉）
    assert set(PASSTHROUGH_FIELDS) <= NON_ENGINE_FIELDS

    # ⑤ 行为：产出的键只能是映射表的值（+ 显式超时），不可能出现「凭空多出来的参数」
    produced = set(
        Assembly.context(
            ContextOptions(locale="zh-CN", viewport={"width": 800, "height": 600}, permissions=[])
        )
    )
    assert produced <= set(Assembly.CONTEXT_MAP.values())
    assert set(Assembly.launch(EngineOptions(channel="chrome", slow_mo_ms=50))) <= set(
        Assembly.LAUNCH_MAP.values()
    )

    # ⑥ 字段名与引擎参数名不同的地方必须写在表里（不看反射，靠人写明）
    assert Assembly.LAUNCH_MAP["slow_mo_ms"] == "slow_mo"


# ── 兜底字典（R7 第 1 步）：长尾参数可达，但不是绕过校验的后门 ─────────────────


def test_passthrough_reaches_engine_after_signature_check():
    """兜底字典让长尾参数到达引擎；拼错的名字仍然在**装配期**报错。"""
    # ① launch 级长尾参数（映射表里刻意没有的参数）
    assert "ignore_default_args" not in set(Assembly.LAUNCH_MAP.values())
    opts = EngineOptions(launch_options={"ignore_default_args": ["--enable-automation"]})
    assert Assembly.launch(opts)["ignore_default_args"] == ["--enable-automation"]

    # ② ContextOptions 刻意没有的字段（base_url / strict_selectors）只能经兜底字典到达
    declared = {item.name for item in fields(ContextOptions)}
    assert {"base_url", "strict_selectors"}.isdisjoint(declared)
    assert Assembly.context(
        ContextOptions(), passthrough={"base_url": "https://example.com"}
    ) == {"base_url": "https://example.com"}

    # ③ 引擎不认识的名字 → ConfigError（与映射表同一条纪律，不是静默丢弃）
    with pytest.raises(ConfigError) as info:
        Assembly.launch(EngineOptions(launch_options={"headles": True}))
    assert "headles" in str(info.value)
    with pytest.raises(ConfigError) as info:
        Assembly.context(ContextOptions(), passthrough={"viewprot": {}})
    assert "viewprot" in str(info.value)

    # ④ persistent 的签名是「两张表合一」，因此两个兜底字典都要生效
    persistent = Assembly.persistent_context(
        EngineOptions(
            launch_options={"ignore_default_args": []},
            context_options={"base_url": "https://example.com"},
        )
    )
    assert persistent["ignore_default_args"] == []
    assert persistent["base_url"] == "https://example.com"

    # ⑤ 空容器不被丢弃（与既有的空值语义一致）
    assert Assembly.launch(
        EngineOptions(launch_options={"ignore_default_args": []})
    )["ignore_default_args"] == []

    # ⑥ 兜底字典**确实能超出映射表**——这正是它存在的理由
    produced = set(Assembly.context(ContextOptions(), passthrough={"base_url": "https://x"}))
    assert not produced <= set(Assembly.CONTEXT_MAP.values())


def test_passthrough_conflicts_with_named_field():
    """同一个引擎参数只能有一个来源：具名字段与兜底字典撞车时**直接报错**。

    让它静默覆盖会造出「谁生效取决于执行顺序」——那正是本包拒绝的失效模式。
    """
    with pytest.raises(ConfigError) as info:
        Assembly.launch(EngineOptions(channel="chrome", launch_options={"channel": "msedge"}))
    assert "channel" in str(info.value)
    assert "launch_options" in str(info.value)

    # None = 不设置，因此**不构成冲突**（与既有 None 语义一致）
    assert Assembly.launch(
        EngineOptions(channel="chrome", launch_options={"channel": None})
    )["channel"] == "chrome"

    # 上下文级同样
    with pytest.raises(ConfigError) as info:
        Assembly.context(ContextOptions(locale="zh-CN"), passthrough={"locale": "en-US"})
    assert "locale" in str(info.value)

    # persistent 下两个兜底字典之间撞车也要抓住（否则后者静默盖掉前者）
    with pytest.raises(ConfigError):
        Assembly.persistent_context(
            EngineOptions(
                launch_options={"handle_sigint": True},
                context_options={"handle_sigint": False},
            )
        )


def test_passthrough_shape_rejected_at_config_time():
    """形状错误在**配置构造时**就报，而不是等装配期（那时消息里只剩引擎参数名）。"""
    with pytest.raises(ValueError) as info:
        EngineOptions(launch_options=["--no-sandbox"])
    assert "launch_options" in str(info.value)

    with pytest.raises(ValueError) as info:
        EngineOptions(context_options={1: "x"})
    assert "字符串" in str(info.value)

    # fork 走同一条自检路径（replace 会重新跑 __post_init__）
    forked = EngineOptions().fork(launch_options={"ignore_default_args": []})
    assert forked.launch_options == {"ignore_default_args": []}
    assert EngineOptions().launch_options == {}

    # 默认值是每实例一份，不是共享的可变对象
    a, b = EngineOptions(), EngineOptions()
    assert a.launch_options is not b.launch_options

