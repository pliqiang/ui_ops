"""Phase 2 回归测试 20：引擎能力包装里**不含任何策略判断**。

对应 ``doc/tasks/phase-2-engine.md`` 回归测试清单第 20 条
``test_tracing_capability_has_no_policy``。

风险表里写得很直白：「引擎能力包装里悄悄混入策略 → 重蹈旧包 ``RecordingManager`` 覆辙」；
代码评审的判据是「逐行问一遍：这是机械动作还是策略判断」——
这里把那条判据变成可执行的检查（静态标识符扫描 + 行为断言）。
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from _doubles import CallLog, FakeCdpSession, FakeTracing
from ui_ops.engine.capabilities import CdpSession, Clock, Tracing
from ui_ops.errors import ConfigError, EngineError

PACKAGE_DIR = Path(__file__).resolve().parent.parent / "ui_ops"

#: 一旦出现这些标识符，就说明包装里在做「什么时候做」的判断
_POLICY_IDENTIFIERS = (
    "policy",
    "strategy",
    "retain",
    "should",
    "decide",
    "when",
    "on_failure",
    "auto_dismiss",
    "auto_record",
    "maybe_",
)


def test_tracing_capability_has_no_policy():
    """能力包装里不许出现策略性标识符，且每个方法只做一次机械转发。"""
    source = (PACKAGE_DIR / "engine" / "capabilities.py").read_text(encoding="utf-8")
    tree = ast.parse(source)

    offenders: list[str] = []
    for node in ast.walk(tree):
        candidates: list[str] = []
        if isinstance(node, ast.Name):
            candidates = [node.id]
        elif isinstance(node, ast.Attribute):
            candidates = [node.attr]
        elif isinstance(node, ast.arg):
            candidates = [node.arg]
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            candidates = [node.name]
        for name in candidates:
            lowered = name.lower()
            if any(token in lowered for token in _POLICY_IDENTIFIERS):
                offenders.append(f"{name}（第 {getattr(node, 'lineno', '?')} 行）")
    assert not offenders, f"能力包装里出现了策略性标识符：{sorted(set(offenders))}"

    # 行为：参数原样转发，不替引擎猜默认值
    fake = FakeTracing()
    tracing = Tracing(fake, owner="scope#1")

    tracing.start(screenshots=True)
    assert fake.started_with == [{"screenshots": True}], "只下传显式给出的参数"
    tracing.start(snapshots=False)
    assert fake.started_with[-1] == {"snapshots": False}, "False 不是 None，必须下传"
    tracing.start()
    assert fake.started_with[-1] == {}, "全 None 时一个键都不下传（默认值由引擎决定）"

    assert tracing.stop() is None
    assert fake.stopped_with == [{}], "不给 path 就不传 path"
    assert tracing.stop("traces/x.zip") == "traces/x.zip"
    assert fake.stopped_with[-1] == {"path": "traces/x.zip"}

    # 每次调用只做**一次**引擎动作：没有重试、没有多余的探测调用
    log = CallLog()
    counting = Tracing(FakeTracing(log=log))
    counting.start()
    counting.stop()
    assert log.names() == ["start", "stop"], f"每次调用只能转发一次，实际 {log.names()}"

    # 记账只反映「本包装是否 start 过」，不参与判断
    assert counting.active is False
    counting.start()
    assert counting.active is True


def test_tracing_translates_failure_without_swallowing_or_retrying():
    """引擎报错时翻译成框架异常并抛出：**不吞、不重试**（吞掉或重试都是策略判断）。"""

    class Boom:
        """总是失败的 tracing 引擎对象替身。"""

        def __init__(self) -> None:
            self.calls = 0

        def start(self, **kwargs: object) -> None:
            """总是失败。"""
            self.calls += 1
            raise RuntimeError("引擎拒绝")

        def stop(self, **kwargs: object) -> None:
            """总是失败。"""
            self.calls += 1
            raise RuntimeError("引擎拒绝")

    boom = Boom()
    tracing = Tracing(boom)
    try:
        tracing.start()
        raise AssertionError("失败必须抛出")
    except EngineError as error:
        assert isinstance(error.__cause__, RuntimeError)

    try:
        tracing.stop()
        raise AssertionError("失败必须抛出")
    except EngineError:
        pass

    assert boom.calls == 2, "每次都只尝试一次：不重试"


def test_tracing_repr_reports_state():
    """诊断字符串能反映状态（包装不该是黑箱）。"""
    tracing = Tracing(FakeTracing(), owner="scope#7")
    assert "空闲" in repr(tracing)
    tracing.start()
    assert "录制中" in repr(tracing)
    assert "scope#7" in repr(tracing)


def test_cdp_session_forwards_commands_and_detaches():
    """CDP 会话包装：命令原样转发、``None`` 参数不下传、关闭幂等。"""
    fake = FakeCdpSession(session_id="cdp-9")
    session = CdpSession(fake, owner="scope#1")

    assert session.send("Network.enable") == {"method": "Network.enable"}
    assert fake.sent == [("Network.enable", None)], "params=None 时不下传"

    session.send("Network.emulateNetworkConditions", {"offline": True})
    assert fake.sent[-1] == ("Network.emulateNetworkConditions", {"offline": True})
    assert session.session_id == "cdp-9"

    session.detach()
    assert fake.detached is True and session.detached is True
    session.detach()  # 幂等
    assert fake.detached is True

    # 关闭之后再用必须明确报错（而不是静默失败）
    try:
        session.send("Runtime.evaluate")
        raise AssertionError("已关闭的会话不该继续可用")
    except EngineError as error:
        assert "已关闭" in str(error)

    # 上下文管理器：退出即 detach
    with CdpSession(FakeCdpSession()) as managed:
        assert managed.detached is False
    assert managed.detached is True

    # 释放失败只记 warning，绝不打断调用方的释放链
    class Stubborn:
        """detach 会失败的会话替身。"""

        def detach(self) -> None:
            """总是失败。"""
            raise RuntimeError("会话已经没了")

    CdpSession(Stubborn()).detach()


# ══════════════════════════════════════════════════════════════════════════
# Clock：时间控制能力 + **反检测档位下的硬拒绝**
# ══════════════════════════════════════════════════════════════════════════
class FakeClock:
    """只记录转发的调用；**不做任何判断**（能力包装的判据：机械转发）。"""

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple, dict]] = []

    def _record(self, name: str, *args: object, **kwargs: object) -> None:
        self.calls.append((name, args, kwargs))

    def names(self) -> list[str]:
        """被调用过的方法名，按顺序。"""
        return [name for name, _, _ in self.calls]

    def set_fixed_time(self, time: object) -> None:
        """见名。"""
        self._record("set_fixed_time", time)

    def set_system_time(self, time: object) -> None:
        """见名。"""
        self._record("set_system_time", time)

    def install(self, **kwargs: object) -> None:
        """注意是 ``**kwargs``：这样「全 None 不下传」这条纪律才验得出来。"""
        self._record("install", **kwargs)

    def pause_at(self, time: object) -> None:
        """见名。"""
        self._record("pause_at", time)

    def fast_forward(self, ticks: object) -> None:
        """见名。"""
        self._record("fast_forward", ticks)

    def run_for(self, ticks: object) -> None:
        """见名。"""
        self._record("run_for", ticks)

    def resume(self) -> None:
        """见名。"""
        self._record("resume")


def test_clock_forwards_each_call_exactly_once():
    """每次调用只做**一次**引擎动作（不重试、不探测），参数原样转发、全 None 不下传。"""
    fake = FakeClock()
    clock = Clock(fake, owner="scope#1")

    clock.set_fixed_time("2026-01-01T10:00:00")
    assert fake.calls[-1] == ("set_fixed_time", ("2026-01-01T10:00:00",), {})

    clock.install(time="2026-01-01T10:00:00")
    assert fake.calls[-1] == ("install", (), {"time": "2026-01-01T10:00:00"})
    assert clock.installed is True, "install 之后进入接管状态"

    clock.fast_forward("30:00")
    clock.run_for(2000)
    clock.pause_at("2026-01-01T11:00:00")
    clock.resume()
    assert fake.names() == [
        "set_fixed_time",
        "install",
        "fast_forward",
        "run_for",
        "pause_at",
        "resume",
    ]
    assert clock.installed is False, "resume 之后不再处于接管状态"

    # install 不给 time：**一个键都不下传**（默认值由引擎决定）——与 Tracing 同一条纪律
    bare = Clock(FakeClock())
    bare.install()
    assert bare.raw.calls[-1] == ("install", (), {})


def test_clock_requires_install_before_advancing():
    """未 ``install`` 就快进必须明确报错：页面用的是真实时间，**没有「快进」可言**。

    静默变成 no-op 是最坏的结果 —— 用例会以「什么都没发生」的样子跑下去。
    """
    clock = Clock(FakeClock())
    for method in (clock.fast_forward, clock.run_for):
        with pytest.raises(EngineError) as info:
            method("30:00")
        assert "install" in str(info.value)


def test_clock_reports_missing_api_instead_of_a_bare_attribute_error():
    """引擎缺方法时给人话报错，并指向版本垫片（而不是裸 ``AttributeError``）。"""
    clock = Clock(object())
    with pytest.raises(EngineError) as info:
        clock.set_fixed_time(0)
    message = str(info.value)
    assert "1.45" in message and "REQUIRED_VERSION" in message


def test_clock_refuses_when_policy_disallows():
    """★★ **反检测档位（``clock_allowed=False``）下硬拒绝**，且报错说清为什么。

    阶段4.4 起判定由 :class:`~ui_ops.engine.policy.ProfilePolicy.clock_allowed`
    持有（``Context`` 建 ``Clock`` 时传入 ``allow_clock=``）——不再是
    ``backend == "cloakbrowser"`` 的魔法字符串：那会把「允不允许用 Clock」
    埋进后端名里，自定义反检测后端会静默绕过守卫。
    守卫的依据仍是**实测**（``probes/_probe_clock_stealth.py``，
    同一个 cloak 二进制、唯一变量是装不装 Clock）：装上之后
    ``Date`` / ``setTimeout`` / ``setInterval`` / ``requestAnimationFrame`` /
    ``performance.now`` 等六个时间 API **全部不再是原生实现**
    （``Function.prototype.toString`` 不再含 ``native code``）—— 那正是反爬指纹的经典检查项。
    而反检测收益是那个档位存在的**全部理由**，所以宁可硬失败也不静默削弱它。
    """
    with pytest.raises(ConfigError) as info:
        Clock(FakeClock(), owner="scope#1", allow_clock=False)

    message = str(info.value)
    assert "反检测" in message and "scope#1" in message, "报错要指名是谁"
    assert "原生实现" in message, "要说清代价是什么"
    assert "_probe_clock_stealth.py" in message, "要指向实测证据，别只给结论"
    assert "playwright 档位" in message, "要给出路，不能只说不行"


def test_clock_allows_by_default_regardless_of_names():
    """默认（``allow_clock=True``）一律放行——守卫不能变成假报警。

    判定改由 Policy 持有后，「后端/owner 名字」不再参与判断：
    任何名字下默认都放行，拒绝只来自 ``allow_clock=False``。
    """
    for name in ("playwright", "cloakbrowser", "docker", ""):
        assert isinstance(Clock(FakeClock(), owner=name), Clock)
