"""Phase 0 骨架的其余守护：异常上下文、替身能力、单位单一事实源、无 pytest 依赖。

这些是 ``doc/tasks/phase-0-skeleton.md``「回归测试清单」里除五条架构测试之外的三条
（``test_errors_carry_context_fields`` / ``test_doubles_multiple_pages`` /
``test_doubles_closed_page``），另外补上两条本阶段硬约束的守护：
``ms()`` 是唯一换算点、导入本包不需要 pytest。
"""

from __future__ import annotations

import ast
import os
import subprocess
import sys
from pathlib import Path

import pytest

from ui_ops.errors import (
    ActionError,
    ConfigError,
    EngineError,
    ExpectationError,
    FrameworkError,
    RetryExhausted,
    ScopeError,
    TargetAmbiguous,
    TargetDetached,
    TargetError,
    TargetNotActionable,
    TargetNotMatched,
    TimeoutExceeded,
)

TESTS_DIR = Path(__file__).resolve().parent
PACKAGE_DIR = TESTS_DIR.parent / "ui_ops"  # 被扫描的包目录 base/ui_ops/ui_ops
PACKAGE_PARENT = PACKAGE_DIR.parent  # 加到 sys.path 的目录 base/ui_ops


def test_errors_carry_context_fields():
    """``TargetError`` 家族携带 selector / matches / url / frame_chain，且层次可分辨。"""
    error = TargetAmbiguous(
        "匹配到多个元素",
        selector="css=.row",
        matches=3,
        url="http://127.0.0.1/slice.html",
        frame_chain=["#ibm-iframe"],
    )
    assert error.selector == "css=.row"
    assert error.matches == 3
    assert error.url == "http://127.0.0.1/slice.html"
    assert error.frame_chain == ("#ibm-iframe",)
    assert "matches=3" in str(error) and "css=.row" in str(error)
    assert error.as_dict()["frame_chain"] == ("#ibm-iframe",)

    # 「没找到」与「找到多个」必须是两个类，不能都退化成超时
    assert issubclass(TargetNotMatched, TargetError)
    assert issubclass(TargetAmbiguous, TargetError)
    assert not issubclass(TargetNotMatched, TargetAmbiguous)

    # 动作类失败与定位类失败也是两个分支
    assert issubclass(TargetNotActionable, ActionError)
    # 元素脱钩两种语义都成立：既能被 except TargetError 捕到，也能被 except ActionError 捕到
    assert issubclass(TargetDetached, TargetError) and issubclass(TargetDetached, ActionError)

    # 全部异常都能被 FrameworkError 一次捕获
    for cls in (
        ConfigError,
        EngineError,
        ScopeError,
        TargetError,
        TargetNotMatched,
        TargetAmbiguous,
        ActionError,
        TargetNotActionable,
        TargetDetached,
        TimeoutExceeded,
        ExpectationError,
        RetryExhausted,
    ):
        assert issubclass(cls, FrameworkError)

    # 非定位类异常可以直接用消息构造
    for cls in (
        ConfigError,
        EngineError,
        ScopeError,
        ActionError,
        TargetNotActionable,
        TimeoutExceeded,
        ExpectationError,
        RetryExhausted,
    ):
        assert cls("消息").args == ("消息",)

    # 定位类异常**必须**带上 selector：消息里没有定位信息就无法排查
    assert TargetNotMatched("没找到", selector="#x", matches=0).args == ("没找到",)
    assert TargetAmbiguous("多匹配", selector="#x", matches=3).selector == "#x"
    assert TargetDetached("脱钩", selector="#x").selector == "#x"
    with pytest.raises(TypeError):
        TargetAmbiguous("缺少 selector")  # type: ignore[call-arg]

    # 断言失败可以携带证据包（Phase 4 填充）
    assert ExpectationError.evidence is None
    evidence = object()
    assert ExpectationError("失败", evidence=evidence).evidence is evidence

    # 重试耗尽的轨迹字段可读
    exhausted = RetryExhausted("用尽", desc="点确认直到弹窗关闭", attempts=6, executed=6, trace=[1, 2])
    assert exhausted.desc == "点确认直到弹窗关闭"
    assert exhausted.trace == (1, 2)


def test_doubles_multiple_pages(fake_scope):
    """替身支持多页：``context.pages`` 返回多个，且 ``activate`` 能切换当前页。"""
    raw = fake_scope.raw
    first = raw.pages[0]
    second = raw.open_page(url="http://127.0.0.1/second.html", name="page2")

    assert len(fake_scope.scope.alive_pages) == 2
    assert fake_scope.scope.page is not None

    fake_scope.scope.activate(1)
    assert fake_scope.scope.page.raw is second
    fake_scope.scope.activate(0)
    assert fake_scope.scope.page.raw is first
    fake_scope.scope.activate(-1)
    assert fake_scope.scope.page.raw is second


def test_doubles_closed_page(fake_scope):
    """替身支持已关闭页：``alive_pages`` 过滤掉它，激活它要报错。"""
    raw = fake_scope.raw
    first = raw.pages[0]
    second = raw.open_page(name="page2")

    # 当前页被关掉 → 自动退回另一个存活页（不留悬垂引用）
    fake_scope.scope.activate(0)
    first.close()
    assert [page.raw for page in fake_scope.scope.alive_pages] == [second]
    assert fake_scope.scope.page.raw is second

    # 全部关掉 → 明确报错，而不是静默返回一个死页面
    second.close()
    assert fake_scope.scope.alive_pages == []
    with pytest.raises(ScopeError):
        _ = fake_scope.scope.page

    # 激活一个已经关闭的页面也要报错
    with pytest.raises(ScopeError):
        fake_scope.scope.activate(first)


def test_ms_is_the_only_second_to_millisecond_conversion():
    """``ms()`` 是全包唯一的秒→毫秒换算点（旧包的四处重复换算正是单位事故的来源）。

    Phase 2 起它的**实现**在中立叶子 ``ui_ops.units``（engine 也需要它，而 engine 不许依赖
    适配层）；``ui_ops.adapter.translate.ms`` 只是同一个函数对象的重新导出。
    这里同时断言两件事：换算点唯一（AST 扫全包），以及重新导出**不是**第二份实现。
    """
    from ui_ops import units
    from ui_ops.adapter.translate import ms

    assert ms is units.ms, "translate.ms 必须是 units.ms 本身，而不是另写一份实现"
    assert ms(None) is None
    assert ms(15) == 15000
    assert ms(0.5) == 500

    #: 允许出现 ``* 1000`` 的文件（相对包内路径）；除它们之外的任何地方都算违规
    allowed = {("units.py",), ("adapter", "translate.py")}
    offenders: list[str] = []
    for path in sorted(PACKAGE_DIR.rglob("*.py")):
        relative = path.relative_to(PACKAGE_DIR)
        if relative.parts in allowed:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.BinOp) or not isinstance(node.op, ast.Mult):
                continue
            if any(
                isinstance(side, ast.Constant) and side.value == 1000
                for side in (node.left, node.right)
            ):
                offenders.append(f"{relative}:{node.lineno}")
    assert not offenders, f"这些地方自己做了秒→毫秒换算，应改用 ui_ops.units.ms：{offenders}"


def test_package_does_not_require_pytest_on_import():
    """导入本包（含**已实现**的 ``pytest_plugin``）不需要 pytest / allure。

    旧包 ``allure_tools.py`` 顶层 ``import pytest`` + ``import allure``——导入一个
    「与业务无关的封装」都要先把测试框架装上。**本包的插件是真实实现**（Phase 5，
    ``pytest_plugin.py``；它也是这套纪律里最难满足的一个：插件本体依赖 pytest），
    所以它必须**优雅降级**——pytest 不在时 ``IMPLEMENTED`` 为 ``False``，
    而不是让导入炸掉。这里用子进程把 ``pytest`` / ``allure`` 从 ``sys.modules``
    里屏蔽掉，再真实导入一次。

    .. note::
       本 docstring 原先写的是「含 ``pytest_plugin`` **占位**」，那是 Phase 0 的说法；
       Phase 5 把插件写实之后它就不再成立（``PHASE5_FINDINGS.md`` §3 记录了当时
       故意不回改的理由——避免在同一次验收里重写历史叙述）。此处在收尾阶段统一订正。
    """
    code = (
        "import sys;"
        "sys.modules['pytest'] = None;"
        "sys.modules['allure'] = None;"
        "import ui_ops, ui_ops.pytest_plugin;"
        "print('ok', ui_ops.pytest_plugin.IMPLEMENTED)"
    )
    env = dict(os.environ)
    env["PYTHONPATH"] = str(PACKAGE_PARENT)
    env["PYTHONIOENCODING"] = "utf-8"
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=120,
    )
    assert result.returncode == 0, f"导入失败：{result.stderr}"
    assert result.stdout.strip().endswith("False")


def test_no_top_level_test_framework_imports():
    """静态守护：包内模块顶层不得 import pytest / allure。"""
    offenders: list[str] = []
    for path in sorted(PACKAGE_DIR.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in tree.body:
            roots: list[str] = []
            if isinstance(node, ast.Import):
                roots = [alias.name.split(".")[0] for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                roots = [node.module.split(".")[0]]
            if {"pytest", "allure"} & set(roots):
                offenders.append(f"{path.relative_to(PACKAGE_DIR)}:{node.lineno}")
    assert not offenders, f"包内模块顶层不得依赖测试框架：{offenders}"


def test_engine_options_are_immutable():
    """配置不可变：fork 派生，绝不原地改写（旧包 managed_context 的串味问题）。"""
    from ui_ops import EngineOptions, Timeouts

    options = EngineOptions()
    derived = options.fork(headless=False)
    assert options.headless is True and derived.headless is False
    assert options is not derived
    with pytest.raises(Exception):
        options.headless = False  # type: ignore[misc]

    timeouts = Timeouts()
    assert timeouts.fork(action=1).action == 1
    assert timeouts.action == 15.0
