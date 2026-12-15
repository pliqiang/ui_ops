"""Phase 2 回归测试 7~9：资源栈的逆序、分层与异常隔离。

对应 ``doc/tasks/phase-2-engine.md`` 回归测试清单：

* 7 ``test_resource_stack_closes_in_reverse_order``
* 8 ``test_resource_stack_close_own_isolated``
* 9 ``test_resource_stack_survives_one_failing_close``

以及 Phase 1 findings 第 1 条（交错 owner 的静默空释放）与 Phase 2 新增的
``release()``（已释放的资源不该继续留在栈里）的行为守护。
"""

from __future__ import annotations

import logging
from typing import Optional

from ui_ops.engine.stack import ResourceStack


class Tracked:
    """可追踪释放轨迹的资源替身。"""

    def __init__(self, name: str, *, log: list, error: Optional[BaseException] = None) -> None:
        self.name = name
        self._log = log
        self._error = error

    def close(self) -> None:
        """记录一次释放；``error`` 非空时抛出它（模拟释放失败的资源）。"""
        self._log.append(self.name)
        if self._error is not None:
            raise self._error

    def __repr__(self) -> str:  # noqa: D105 - 诊断用
        return f"<Tracked {self.name}>"


def test_resource_stack_closes_in_reverse_order():
    """释放顺序 == 创建顺序的逆序（页面先于 context，context 先于浏览器）。"""
    log: list[str] = []
    stack = ResourceStack()
    for name in ("A", "B", "C"):
        stack.open(lambda name=name: Tracked(name, log=log), owner="o")

    assert [kind for _, kind in stack.entries] == ["Tracked"] * 3
    released = stack.close_own("o")

    assert log == ["C", "B", "A"], "必须是逆序释放"
    assert released == 3
    assert len(stack) == 0

    # 幂等：再释放一次什么都不做，也不报错
    assert stack.close_own("o") == 0
    assert log == ["C", "B", "A"]


def test_resource_stack_close_own_isolated():
    """分层释放不代管他人资源——**交错登记**时也必须成立（Phase 1 findings 第 1 条）。"""
    log: list[str] = []
    stack = ResourceStack()
    # 交错场景：[engine#1, scope#1, engine#1, scope#2, scope#1]
    stack.register(Tracked("engine-A", log=log), owner="engine#1")
    stack.register(Tracked("s1-B", log=log), owner="scope#1")
    stack.register(Tracked("engine-C", log=log), owner="engine#1")
    stack.register(Tracked("s2-D", log=log), owner="scope#2")
    stack.register(Tracked("s1-E", log=log), owner="scope#1")

    # 关 scope#1：只释放它名下的 s1-E / s1-B（逆序），且**不会**因为栈顶是 scope#2 而空释放
    assert stack.close_own("scope#1") == 2
    assert log == ["s1-E", "s1-B"], "只应释放 scope#1 自己的资源"
    assert stack.owners == ("engine#1", "scope#2")
    assert [kind for _, kind in stack.entries] == ["Tracked"] * 3

    # 关 scope#2 不影响 engine#1
    assert stack.close_own("scope#2") == 1
    assert log == ["s1-E", "s1-B", "s2-D"]
    assert stack.owners == ("engine#1",)

    # 未知 owner 是静默无操作（返回 0），不是异常——它本来就是「不代管任何人」
    assert stack.close_own("scope#9") == 0


def test_resource_stack_survives_one_failing_close(caplog):
    """单个资源释放失败：记 warning、继续释放其余，绝不中断释放链。"""
    log: list[str] = []
    stack = ResourceStack()
    stack.register(Tracked("A", log=log), owner="o")
    stack.register(Tracked("B", log=log, error=RuntimeError("关闭失败")), owner="o")
    stack.register(Tracked("C", log=log), owner="o")

    with caplog.at_level(logging.WARNING, logger="ui_ops.engine.stack"):
        released = stack.close_own("o")

    assert released == 3, "失败的那一个也算「已尝试释放」"
    assert log == ["C", "B", "A"], "B 失败不影响 A 被释放"
    assert len(stack) == 0, "失败也必须出栈（否则会被反复尝试释放）"
    assert any("关闭失败" in record.message for record in caplog.records), "失败必须记 warning，不能静默"

    # close_all 同样隔离异常：一个失败不阻止其余资源出栈
    log.clear()
    other = ResourceStack()
    other.register(Tracked("X", log=log), owner="a")
    other.register(Tracked("Y", log=log, error=RuntimeError("又失败了")), owner="b")
    with caplog.at_level(logging.WARNING, logger="ui_ops.engine.stack"):
        assert other.close_all() == 2
    assert log == ["Y", "X"]
    assert len(other) == 0


def test_resource_stack_release_removes_already_closed_object():
    """``release()``：资源自己先关掉了，就从登记表里摘掉（会话内不留已关闭资源）。

    没有它，``Scope.close()`` 之后 context 句柄会一直躺在栈里到引擎 shutdown，
    诊断视图失真、长会话无界增长（Phase 2 的实测发现）。
    """
    stack = ResourceStack()
    handle = object()
    stack.register(handle, owner="scope#1")
    stack.register(handle, owner="scope#1")  # 同一个对象登记两次：只摘第一次匹配

    assert stack.release(handle) is True
    assert len(stack) == 1
    assert stack.release(handle) is True
    assert len(stack) == 0

    # 不在栈里的对象：返回 False，不抛异常
    assert stack.release(handle) is False
    assert stack.release(object()) is False

    # release 不调用 close（调用方已经关过了）
    log: list[str] = []
    tracked = Tracked("A", log=log)
    stack.register(tracked, owner="o")
    stack.release(tracked)
    assert log == []
