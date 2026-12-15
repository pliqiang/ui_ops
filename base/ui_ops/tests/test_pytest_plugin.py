"""Phase 5 清单第 1~15 条：插件的会话/用例两级 fixture、CLI 配置与共存。

守护对象是 ``doc/tasks/phase-5-pytest-plugin.md`` 第二节的任务表与第四节的清单。
执行方式分三类（每题在 docstring 里写明是哪一类）：

* **隔离会话 + 替身驱动**（``_plugin_support.Session(fake=True)``）：
  真的跑一场**子进程** pytest，只把驱动进程换成替身。fixture 阶梯、报告钩子、
  证据链路、配置解析全部是真实代码路径；统计由内层会话落成 JSON 供外层断言；
* **真实浏览器**（``Session(fake=False)``）：只有真引擎才回答得了的问题
  （浏览器进程真的起没起、cookies/storage 真的隔离了吗）。本机只有系统 Chrome，
  且 Chrome 在被反复快速拉起时会间歇性拒绝启动——那种情况下**跳过**而不是假装通过；
* **纯静态 / 纯函数**：配置优先级、组合矩阵、架构约束这类不需要跑会话的判据。

> 选子进程而不是 ``runpytest_inprocess`` 是刻意的：内层会话要替换
> ``ui_ops.engine.engine.sync_playwright`` 并打两个类方法计数钩子，
> 一旦发生在同一个进程里，外层 248 条回归网就会悄悄跑在替身上（**假绿**）。
"""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import pytest

from _plugin_support import PACKAGE_DIR, Session, browser_unavailable

from ui_ops import pytest_plugin
from ui_ops.engine.engine import Engine, prepare
from ui_ops.engine.options import EngineOptions
from ui_ops.errors import ConfigError


def _assemble(options: EngineOptions) -> EngineOptions:
    """插件映射测试的装配入口：走**引擎拥有的同一条**展开路径（阶段4.2 起）。

    展开编排已收进 :meth:`ui_ops.engine.engine.Engine.start`；这些测试要断言的
    「``--po-*`` 映射 + 档位/预设语义」因此经 :func:`ui_ops.engine.engine.prepare`
    显式触发（与 ``Engine.start`` 内部是同一个函数），而不是在插件里重排 expand 链。
    """
    return prepare(options)

# ── 清单 1 / 2：引擎跨用例复用，浏览器只启动一次 ─────────────────────────────
_TWO_CASES = '''
def test_first(scope):
    assert scope.alive_pages


def test_second(scope):
    assert scope.alive_pages
'''


def test_engine_is_session_scoped(pytester):
    """清单 1：``po_engine`` 是 session 作用域——两个用例共用**同一个引擎**。

    判据是「引擎只启动/关闭过一次」（计数钩子打在真实的 ``Engine.start`` / ``shutdown``
    上）。若引擎退化成 function 作用域，这里会看到 2 次。
    """
    session = Session(pytester, name="session-scope").add(test_two_cases=_TWO_CASES)
    result = session.run()
    result.assert_outcomes(passed=2)
    stats = session.stats()
    assert stats["engine_starts"] == 1, f"引擎应当整个会话只启动一次，实际 {stats['engine_starts']}"
    assert stats["engine_shutdowns"] == 1, f"会话结束应当关闭一次引擎，实际 {stats['engine_shutdowns']}"
    assert stats["driver_starts"] == 1, f"驱动进程也只该起一次，实际 {stats['driver_starts']}"


def test_browser_launch_count_is_one_per_session(pytester):
    """清单 2：**启动开销摊薄**——3 个用例只启动 1 次浏览器。

    这正是 Phase 5 最直接的收益（05 篇第一节：冷启动从 N 次降到 1 次）。
    隔离并没有因此变弱：下一题断言「每用例一个 context」，
    那是 Playwright 官方的隔离单元。
    """
    session = Session(pytester, name="launch-count").add(test_three_cases='''
def test_a(scope):
    assert scope.alive_pages


def test_b(scope):
    assert scope.alive_pages


def test_c(scope):
    assert scope.alive_pages
''')
    result = session.run()
    result.assert_outcomes(passed=3)
    stats = session.stats()
    assert stats["launches"] == 1, f"浏览器应当整个会话只启动一次，实际 {stats['launches']}"
    assert stats["contexts"] == 3, f"每个用例应有一个独立 context，实际 {stats['contexts']}"
    assert stats["context_closes"] == 3, f"每个 context 都应被释放，实际 {stats['context_closes']}"


# ── 清单 3 / 4 / 5：function 作用域、隔离与异常路径释放 ──────────────────────
def test_scope_is_function_scoped(pytester):
    """清单 3：``scope`` 是 function 作用域——每用例一个独立 context，**用完就关**。

    第二条用例里回看第一条用例留下的 context 句柄（持有已关闭的句柄是安全的）：
    它必须是 ``is_closed``，且与本用例的不是同一个——这才是「function 作用域」的完整语义。
    """
    session = Session(pytester, name="function-scope").add(test_records_context='''
CONTEXTS = []


def test_one(scope):
    CONTEXTS.append(scope.context)


def test_two(scope):
    previous = CONTEXTS[0]
    assert previous.is_closed is True, "上一个用例的 context 没有被释放"
    assert scope.context is not previous, "两个用例共用了同一个 context"
    assert scope.context.owner != previous.owner
    CONTEXTS.append(scope.context)
''')
    result = session.run()
    result.assert_outcomes(passed=2)
    stats = session.stats()
    assert stats["contexts"] == 2
    assert stats["context_closes"] == 2


def test_context_isolation_between_cases(pytester, site_url, browser_channel):
    """清单 4：用例间 cookies / storage 隔离——**真实浏览器**。

    判据用 localStorage 而不是「context 对象不同」：对象不同只是实现细节，
    而「前一个用例写进去的东西后一个用例看不见」才是隔离的**语义**。

    必须用真实的 http 源（本套测试自带本地站点）：``data:`` URL 的源是不透明的，
    ``localStorage`` 会直接抛 ``SecurityError``（本用例第一版就踩了这个坑）。
    """
    session = Session(pytester, name="isolation", fake=False)
    session.add(test_isolation=f'''
HOME = {site_url!r} + "/slice.html"


def test_writes_local_storage(scope):
    scope.page.goto(HOME)
    # ``page.raw`` 是引擎与上层之间的毛细管；用例里用它只为「写一条浏览器级状态」，
    # 好让下一个用例去读它——框架还没有（也不该有）「写 localStorage」这种业务原语。
    scope.page.raw.evaluate("localStorage.setItem('ui_ops_probe', 'written')")
    assert scope.page.raw.evaluate("localStorage.getItem('ui_ops_probe')") == "written"


def test_does_not_see_it(scope):
    scope.page.goto(HOME)
    value = scope.page.raw.evaluate("localStorage.getItem('ui_ops_probe')")
    assert value is None, "上一个用例的 localStorage 泄漏到了本用例：%r" % (value,)
''')
    result = session.run(*_channel_args(browser_channel))
    reason = browser_unavailable(result)
    if reason:
        pytest.skip(reason)
    result.assert_outcomes(passed=2)


def test_scope_released_on_exception(pytester):
    """清单 5：用例抛异常时 context / page 仍被完整释放。

    用例体里的**非断言异常**是 Phase 4 明确推迟给本阶段的场景：
    它不会经过 ``check`` 的自动取证路径，因此必须由报告钩子 + 夹具 teardown 兜住。
    """
    session = Session(pytester, name="release-on-error").add(test_raises='''
class Boom(RuntimeError):
    pass


def test_ok(scope):
    assert scope.alive_pages


def test_boom(scope):
    raise Boom("用例体里的非断言异常")


def test_after(scope):
    assert scope.alive_pages
''')
    result = session.run()
    result.assert_outcomes(passed=2, failed=1)
    stats = session.stats()
    assert stats["teardown_errors"] == [], f"释放路径不该报 teardown error：{stats['teardown_errors']}"
    assert stats["contexts"] == 3, "三个用例各一个 context"
    assert stats["context_closes"] == 3, "失败的用例也必须释放自己的 context"
    assert stats["page_closes"] >= 3, "页面也要跟着关掉"


# ── 清单 6：无残留 ──────────────────────────────────────────────────────────
def test_no_residual_browser_process(pytester):
    """清单 6：会话结束不留残留——引擎释放后**资源栈为空**、驱动进程已停。

    「栈为空」是框架语言里的「无残留」判据：登记即拥有，栈空了就说明
    页面 / context / 浏览器 / 驱动都被逆序释放过。这里再加一条真实浏览器侧的检查
    （见 :func:`test_real_browser_session_has_no_residual_process`）——
    替身能证明释放链走完了，只有真进程才能证明「真的没有僵尸 Chrome」。
    """
    session = Session(pytester, name="no-residual").add(test_residual='''
def test_opens_and_closes(scope):
    scope.new_page()          # 多开一个标签，验证它也被登记与释放
    assert len(scope.alive_pages) == 2


def test_second(scope):
    assert len(scope.alive_pages) == 1
''')
    result = session.run()
    result.assert_outcomes(passed=2)
    stats = session.stats()
    assert stats["engine_shutdowns"] == 1
    assert stats["stack_after_shutdown"] == 0, "引擎释放后资源栈必须为空（无残留登记）"
    assert stats["driver_stops"] == 1, "Playwright 驱动必须被停掉（否则浏览器进程会留着）"


# ── 清单 7 / 8 / 9：配置来源、优先级与不可变性 ───────────────────────────────
_INI = """[pytest]
po_trace = on
po_video = retain-on-failure
"""


def test_cli_overrides_ini_and_default(pytester):
    """清单 7：优先级 **默认 < ini < CLI**。

    两场会话各断言一半：

    * 只给 ini：``trace`` 取 ini 的 ``on``（> 默认 ``retain-on-failure``）、
      ``video`` 取 ini 的 ``retain-on-failure``（> 默认 ``off``），
      而没配置的 ``screenshot`` 仍是默认值——**没有配置的项不会被上一级的空值盖掉**；
    * 同时给 ini 与 CLI：``trace`` 取 CLI 的 ``off``（> ini 的 ``on``）。
    """
    ininame = _INI
    source = '''
def test_sees_ini(po_current):
    assert po_current.trace == "on"
    assert po_current.video == "retain-on-failure"
    assert po_current.screenshot == "on-failure", "没配置的项必须保留默认值"
'''

    ini_only = Session(pytester, name="ini-only").add(test_config=source)
    ini_only.write_ini(ininame)
    result = ini_only.run()
    result.assert_outcomes(passed=1)

    cli_wins = Session(pytester, name="cli-wins").add(test_config='''
def test_sees_cli(po_current):
    assert po_current.trace == "off", "CLI 必须盖过 ini"
    assert po_current.video == "retain-on-failure", "没有 CLI 覆盖的项仍然取 ini"
''')
    cli_wins.write_ini(ininame)
    result = cli_wins.run(fake_args={"trace": "off"})
    result.assert_outcomes(passed=1)


def test_config_rejects_bad_values():
    """清单 7 的反面：非法取值**当场报错**，绝不静默降级成默认值。

    旧包 6 个环境变量 + 手写 ``str2bool`` 的写法在这里会静默接受一切；
    新实现选择「拼错就炸」——因为「我明明开了 trace 却没有产物」的排查成本远高于一条报错。
    """
    with pytest.raises(ConfigError):
        pytest_plugin.PluginOptions(trace="retain-on-failuer")
    with pytest.raises(ConfigError):
        pytest_plugin.PluginOptions(browser="safari")
    with pytest.raises(ConfigError):
        pytest_plugin.PluginOptions(slow_mo=-1)
    with pytest.raises(ConfigError):
        pytest_plugin._as_bool("maybe", name="po_headed")


def test_marker_overrides_cli(pytester):
    """清单 8：用例标记是**最高优先级**（``@pytest.mark.po(...)`` 盖过 CLI）。"""
    session = Session(pytester, name="marker-wins").add(test_marker='''
import pytest


def test_defaults(po_current):
    assert po_current.trace == "off", "没打标记的用例取 CLI 的值"


@pytest.mark.po(trace="on", video="on")
def test_marked(po_current):
    assert po_current.trace == "on", "标记必须盖过 CLI"
    assert po_current.video == "on"


@pytest.mark.po(identity="admin")
def test_marker_identity(po_current, scope):
    assert po_current.identity == "admin"
    assert scope.identity == "admin", "标记里的 identity 要真的作用到作用域上"
''')
    result = session.run(fake_args={"trace": "off"})
    result.assert_outcomes(passed=3)


def test_marker_rejects_unknown_option(pytester):
    """清单 8 的反面：标记里写错键名要在**收集/执行期**报错，不是静默忽略。"""
    session = Session(pytester, name="marker-typo").add(test_typo='''
import pytest


@pytest.mark.po(trac="on")
def test_typo(po_current):
    assert True
''')
    result = session.run()
    assert result.ret != 0, "未知选项必须让会话失败"
    assert "不支持这些选项" in "\n".join(result.outlines)


def test_options_are_forked_not_mutated():
    """清单 9：配置**只派生、不原地改**（纯静态，不需要会话）。

    ``frozen=True`` 从类型上杜绝了原地改写；``fork`` 产出的是新对象、原对象不变；
    未知字段立刻报错（避免 ``dataclasses.replace`` 抛一个看不出所以然的 ``TypeError``）。
    """
    base = pytest_plugin.PluginOptions()
    derived = base.fork(trace="on", headed=True)
    assert derived is not base
    assert base.trace == "retain-on-failure" and derived.trace == "on"
    assert base.headed is False and derived.headed is True
    with pytest.raises(Exception):
        base.trace = "off"  # type: ignore[misc]
    with pytest.raises(ConfigError):
        base.fork(trac="on")
    # 策略视图同样是派生的：改 evidence_dir 会如实反映到 policies 上
    assert base.policies.directory is None
    assert base.fork(evidence_dir="D:/tmp/ev").policies.directory == "D:/tmp/ev"


def test_engine_options_are_derived_from_plugin_options():
    """清单 9 的延伸：插件配置 → 引擎配置的映射是**纯函数**且不共享可变状态。"""
    options = pytest_plugin.PluginOptions(headed=True, channel="chrome", slow_mo=120, base_url="http://x")
    engine_options = options.engine_options()
    assert engine_options.headless is False  # headed 是反过来映射的
    assert engine_options.channel == "chrome"
    assert engine_options.slow_mo_ms == 120
    assert engine_options.base_url == "http://x"
    # video 不进引擎配置：它是 context 的创建选项，必须逐用例传
    recording = options.fork(video="on", evidence_dir="D:/tmp/ev")
    overrides = recording.context_overrides(test_id="tests/test_a.py::test_x", worker="gw0")
    assert "record_video_dir" in overrides and "gw0" in overrides["record_video_dir"]
    assert options.context_overrides(test_id="t") == {}, "video=off 时不产生任何覆盖"


# ── 清单 10 / 11：开关组合矩阵 ──────────────────────────────────────────────
def test_headed_keep_browser_matrix():
    """清单 10：``--po-headed`` / ``--po-keep-browser`` 的组合行为与 05 篇第四节矩阵一致。

    矩阵的四行在这里逐格走一遍（纯函数，毫秒级）：

    ============ =============== ================== ==========================
    场景          headed          keep_browser       结果
    ============ =============== ================== ==========================
    常规 CI       False           False              无头，会话结束关浏览器
    本地看效果    True            False              有头，会话结束关浏览器
    调试连续性    True            True               有头，**保留**浏览器
    断点式调试    True            True (+pause)      有头，保留，失败进 Inspector
    ============ =============== ================== ==========================

    ⚠️ **「常规 CI」这一行现在要显式写 ``screen="native"``**：插件的默认组合是
    ``fullscreen``（全屏 + 有头，见 ``07`` §十五），也就是说**默认不再是 CI 形态**。
    本测试用 ``native`` 表达「无头 CI」这一行，正是使用者今天要写的那份配置。
    """
    ci = pytest_plugin.PluginOptions(screen="native")
    local = ci.fork(headed=True)
    debug = local.fork(keep_browser=True)
    breakpoint_ = debug.fork(pause_on_failure=True)

    assert (ci.headed, ci.keep_browser, ci.effective_pause) == (False, False, False)
    assert (local.headed, local.keep_browser, local.effective_pause) == (True, False, False)
    assert (debug.headed, debug.keep_browser, debug.effective_pause) == (True, True, False)
    assert (breakpoint_.headed, breakpoint_.keep_browser, breakpoint_.effective_pause) == (True, True, True)
    # 矩阵的每一行都能被描述出来（抬头里就打印这些）
    assert "有头/chromium" in debug.describe()
    assert "无头/chromium" in ci.describe()
    assert "会话共享浏览器" in debug.describe()
    assert "每用例一个浏览器" in debug.fork(isolated_browser=True).describe()
    assert debug.matrix_warnings() == ()
    # 组合语义是**显式**的：不满足前置条件的开关会被明确告知，而不是静默忽略
    assert any("--po-headed" in note for note in ci.fork(pause_on_failure=True).matrix_warnings())
    assert any("需要 --po-keep-browser" in note for note in local.fork(pause_on_failure=True).matrix_warnings())
    assert ci.fork(headed=True, keep_browser=True, pause_on_failure=True, no_pause=True).effective_pause is False
    assert any(
        "否决" in note
        for note in ci.fork(headed=True, keep_browser=True, pause_on_failure=True, no_pause=True).matrix_warnings()
    )


def test_a_requires_headed_screen_preset_also_satisfies_pause():
    """「看得见屏幕」有两个来源：``--po-headed``，或一个自带窗口的屏幕预设。

    这条是默认组合变更的**连带语义**：默认的 ``fullscreen`` 已经让浏览器可见，
    于是 ``--po-pause-on-failure`` 只差 ``--po-keep-browser`` 一步 ——
    若这里仍按 ``self.headed``（而不是 :attr:`effective_headed`）判断，
    抬头会写着「有头」而告警却说「无头下 pause 是空操作」，两份信息互相打脸。
    """
    with_preset = pytest_plugin.PluginOptions(screen="fullscreen", keep_browser=True, pause_on_failure=True)
    assert with_preset.effective_headed is True
    assert with_preset.effective_pause is True
    assert not any("空操作" in note for note in with_preset.matrix_warnings())


def test_keep_browser_keeps_the_engine_alive(pytester):
    """清单 10 的运行期一半：``--po-keep-browser`` 时**不调用** ``Engine.shutdown()``。

    文档对它的定义是「只关闭 context，不关闭 browser」——释放责任仍按所有权分层：
    ``Scope`` 关自己的 context，``Engine`` 才会关浏览器。
    """
    session = Session(pytester, name="keep-browser").add(test_keep='''
def test_ok(scope):
    assert scope.alive_pages
''')
    result = session.run(fake_args={"keep-browser": True})
    result.assert_outcomes(passed=1)
    stats = session.stats()
    assert stats["engine_shutdowns"] == 0, "开了 --po-keep-browser 就不该关闭引擎/浏览器"
    assert stats["context_closes"] == 1, "context 仍然要照常关闭"


def test_pause_on_failure_matrix(pytester):
    """清单 11：``--po-pause-on-failure`` 只在「有头 + 保留浏览器」时才真的暂停。

    两场会话各走一格：

    * 无头 + pause-on-failure + keep-browser → **不暂停**（无头下引擎把 pause 当空操作，
      框架不替你把它降级成一次长时间 sleep）；
    * 有头 + keep-browser + pause-on-failure → 失败的用例暂停一次、通过的用例不暂停。

    ⚠️ 无头那一行要显式 ``screen="native"``：默认的 ``fullscreen`` 预设**自带窗口**，
    它其实是有头的（见 ``07`` §十五），用默认值就测不到「无头下不该暂停」了。
    """
    body = '''
def test_ok(scope):
    assert scope.alive_pages


def test_bad(scope):
    assert False, "故意失败"
'''
    headless = Session(pytester, name="pause-headless").add(test_pause=body)
    result = headless.run(fake_args={"screen": "native", "pause-on-failure": True, "keep-browser": True})
    result.assert_outcomes(passed=1, failed=1)
    assert headless.stats()["pauses"] == 0, "无头下不该暂停"

    headed = Session(pytester, name="pause-headed").add(test_pause=body)
    result = headed.run(fake_args={"headed": True, "keep-browser": True, "pause-on-failure": True})
    result.assert_outcomes(passed=1, failed=1)
    assert headed.stats()["pauses"] == 1, "有头 + 保留浏览器时，只有失败的用例该暂停一次"


# ── 清单 12 / 13：退回旧行为与多余标签 ───────────────────────────────────────
def test_isolated_browser_fallback(pytester):
    """清单 12：``--po-isolated-browser`` 退回「每个用例一个浏览器进程」。

    这是给「用例要装浏览器插件 / 改浏览器级设置」这类需要**进程级隔离**的场景留的退路。
    三个用例 → 三次浏览器启动、三次引擎起停；会话级那一个引擎**根本不会被创建**。
    """
    session = Session(pytester, name="isolated").add(test_isolated='''
def test_a(scope):
    assert scope.alive_pages


def test_b(scope):
    assert scope.alive_pages


def test_c(scope):
    assert scope.alive_pages
''')
    result = session.run(fake_args={"isolated-browser": True})
    result.assert_outcomes(passed=3)
    stats = session.stats()
    assert stats["launches"] == 3, f"每个用例一个浏览器，实际 {stats['launches']}"
    assert stats["engine_starts"] == 3 and stats["engine_shutdowns"] == 3
    assert stats["contexts"] == 3
    assert stats["stack_after_shutdown"] == 0, "每个用例的引擎都要释放干净"


def test_close_extra_tabs_option(pytester):
    """清单 13：``--po-close-extra-tabs`` 按策略关闭多余标签。

    判据不是「页面最终都关了」（不开关也会随 context 一起关），而是
    **``Scope.close_others()`` 有没有被调用**：它是这个开关唯一的行为落点。
    """
    body = '''
def test_two_tabs(scope):
    scope.new_page()
    assert len(scope.alive_pages) == 2
'''
    off = Session(pytester, name="tabs-off").add(test_tabs=body)
    result = off.run()
    result.assert_outcomes(passed=1)
    assert off.stats()["close_others"] == 0

    on = Session(pytester, name="tabs-on").add(test_tabs=body)
    result = on.run(fake_args={"close-extra-tabs": True})
    result.assert_outcomes(passed=1)
    stats = on.stats()
    assert stats["close_others"] == 1, "开了开关就该调一次 close_others"
    assert stats["page_closes"] >= 2, "两个标签仍然都要被释放"


# ── 清单 14 / 15：共存与零依赖 ──────────────────────────────────────────────
def test_plugin_coexists_with_legacy_context_fixture(pytester, browser_channel):
    """清单 14：**并行期两套 fixture 共存**——这正是本阶段最关键的设计点。

    模拟一个尚未迁移完的项目：conftest 里已经有老式 ``context`` / ``scope`` 夹具，
    同时又注册了框架插件。断言四件事：

    1. 老夹具**没有被插件顶掉**（同名 ``scope`` 由 conftest 胜出，这符合 pytest 的就近优先）；
    2. 老用例照常跑（拿到的是老作用域）；
    3. 新迁移的用例用 ``po_scope`` 明确取**新框架**的那一个；
    4. 两套可以出现在同一场会话里而互不干扰。
    """
    session = Session(pytester, name="coexist", fake=False)
    session.conftest('''
import pytest

LEGACY = []


@pytest.fixture
def context():
    """老式夹具（并行期仍在服务未迁移的 POM）。"""
    return {"kind": "legacy-context"}


@pytest.fixture
def scope(context):
    """同名夹具：pytest 的就近优先会让它盖住插件里的 ``scope``。"""
    LEGACY.append(context)
    return {"kind": "legacy-scope", "context": context}
''')
    session.add(test_legacy_style='''
def test_legacy_scope(scope, context):
    assert scope["kind"] == "legacy-scope", "老用例必须继续拿到老夹具"
    assert context["kind"] == "legacy-context"


def test_new_style_uses_po_scope(po_scope):
    assert po_scope.alive_pages, "新迁移的用例用 po_scope 明确取新框架的作用域"
    assert po_scope.owner.startswith("scope#")
''')
    result = session.run(*_channel_args(browser_channel))
    reason = browser_unavailable(result)
    if reason:
        pytest.skip(reason)
    result.assert_outcomes(passed=2)


def test_plugin_does_not_require_allure(pytester):
    """清单 15：没有 allure 也能跑完整场会话。

    做法是把 ``allure`` 从 ``sys.modules`` 里屏蔽掉再跑（真实环境装了 allure-pytest，
    所以只有子进程屏蔽才测得出来）。旧包的 ``allure_tools.py`` 顶层 ``import allure``，
    在这里会直接导入失败。
    """
    session = Session(pytester, name="no-allure")
    session.conftest('''
import sys

sys.modules["allure"] = None      # 模拟「没装 allure」
''')
    session.add(test_no_allure='''
def test_runs_without_allure(scope):
    scope.context  # 取证链路里的 recording/reporter 都不许依赖 allure
    assert "allure" in __import__("sys").modules
    assert __import__("sys").modules["allure"] is None
''')
    result = session.run()
    result.assert_outcomes(passed=1)


def test_plugin_module_top_level_has_no_test_framework_import():
    """清单 15 的静态一半：插件的**模块顶层**不得 import pytest / allure。

    这条在 Phase 0 就立下了（有子进程用例守护 `import ui_ops` 不需要 pytest），
    Phase 5 把插件写实之后必须仍然成立——所以本模块用「可选导入 + 守卫装饰器」。
    """
    source = (PACKAGE_DIR / "ui_ops" / "pytest_plugin.py").read_text(encoding="utf-8")
    offenders: list[str] = []
    for node in ast.parse(source).body:
        roots: list[str] = []
        if isinstance(node, ast.Import):
            roots = [alias.name.split(".")[0] for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            roots = [node.module.split(".")[0]]
        if {"pytest", "allure"} & set(roots):
            offenders.append(f"pytest_plugin.py:{node.lineno}")
    assert not offenders, f"插件模块顶层不得依赖测试框架：{offenders}"
    assert pytest_plugin.IMPLEMENTED is True, "装了 pytest 的环境里插件应当可用"


def test_plugin_help_lists_all_po_options(pytester):
    """清单 5.1：9 个 ``--po-*`` 参数（外加本阶段补的几个）都能在 ``pytest --help`` 里看到。"""
    required = {
        "--po-headed",
        "--po-trace",
        "--po-video",
        "--po-screenshot",
        "--po-slow-mo",
        "--po-pause-on-failure",
        "--po-keep-browser",
        "--po-isolated-browser",
        "--po-close-extra-tabs",
        # 本阶段按「至少覆盖无头/有头、浏览器通道、是否取证、取证目录、pause 是否禁止」补的
        "--po-browser",
        "--po-channel",
        "--po-capture",
        "--po-evidence-dir",
        "--po-no-pause",
        # 报告后端（阶段 1b 接通 Reporter）
        "--po-report",
        # 启动档位四件套（本阶段补：浏览器从哪来 / 是谁的 / 谁销毁）
        "--po-profile",
        "--po-endpoint",
        "--po-args",
        "--po-clear-args",
        "--po-no-sandbox",
        # 屏幕适应预设（本阶段补：全屏 / 固定大小的一次成对选择）
        "--po-screen",
    }
    session = Session(pytester, name="help", fake=False)
    result = session.run("--help")
    text = "\n".join(result.outlines)
    missing = sorted(name for name in required if name not in text)
    assert not missing, f"--help 里看不到这些参数：{missing}"
    # ini 键也必须可见（「开关可发现性的另一半」）
    assert "po_trace" in text and "po_evidence_dir" in text
    assert "po_profile" in text and "po_clear_args" in text
    assert "po_screen" in text
    assert "po_report" in text
    # 档位清单直接来自注册表 —— 帮助文本不可能与实现漂移
    for name in pytest_plugin.PROFILES:
        assert name in text, f"--help 里没有档位 {name}"
    # 屏幕预设清单同理
    for name in pytest_plugin.SCREENS:
        assert name in text, f"--help 里没有屏幕预设 {name}"


# ── 启动档位的 CLI 出口（第 6 步） ────────────────────────────────────────────
def test_engine_options_expand_the_profile():
    """``--po-profile`` 会展成完整配置，并把档位语义带上（引擎要用它做所有权校验）。

    阶段4.2 起展开收进 ``Engine.start``；本测试经引擎的同一条入口
    （:func:`_assemble` → ``prepare``）断言映射与展开语义不变。
    """
    plain = pytest_plugin.PluginOptions()
    assert plain.engine_options().profile is None
    assert plain.engine_options().policy is None

    system = pytest_plugin.PluginOptions(profile="system")
    resolved = _assemble(system.engine_options())
    assert resolved.profile == "system"
    assert resolved.channel == "chrome"  # 档位默认值填进来了
    assert resolved.policy is not None
    assert resolved.policy.owns_browser is True

    # 使用者显式给的 channel 优先于档位默认值
    assert (
        _assemble(pytest_plugin.PluginOptions(profile="system", channel="msedge").engine_options()).channel
        == "msedge"
    )

    # 抬头里必须出现档位，否则同一份日志看不出这次跑的是哪一个浏览器
    assert "档位=system" in system.describe()
    assert "档位" not in plain.describe()


# ── 屏幕适应（07 §十五 / 决策 C12） ───────────────────────────────────────────
def test_default_screen_preset_is_fullscreen_headed():
    """**默认组合 = 全屏 + 有头**（本项目选定；无头环境改用 ``native``）。

    这里同时钉住「默认不止是一个样式开关」：``fullscreen`` 自带的有头语义
    **必须**反映到引擎配置上（``headless=False``）与抬头文字上 ——
    否则使用者会拿一份写着「无头」的日志去排查一个真的弹了窗口的会话。
    """
    default = pytest_plugin.PluginOptions()
    assert default.screen == "fullscreen"

    resolved = _assemble(default.engine_options())
    assert resolved.headless is False, "预设自带的有头语义必须落到引擎配置上"
    assert resolved.args == ("--start-maximized",)
    assert resolved.context.no_viewport is True

    assert "有头" in default.describe() and "屏幕=fullscreen" in default.describe()
    assert any("需要看得见屏幕" in note for note in default.matrix_warnings())


def test_headless_side_of_the_screen_presets():
    """无头可用的两条路：``native``（不干预）与 ``fixed``（固定视口）。"""
    native = _assemble(pytest_plugin.PluginOptions(screen="native").engine_options())
    assert native.headless is True
    assert native.args is None and native.context.viewport is None

    fixed = pytest_plugin.PluginOptions(screen="fixed")
    assert _assemble(fixed.engine_options()).context.viewport == {"width": 1920, "height": 960}
    assert "无头" in fixed.describe()
    # 固定视口的 DPI 代价必须出声（实测 window.screen 与 devicePixelRatio 一起被钉住）
    assert any("devicePixelRatio" in note for note in fixed.matrix_warnings())


def test_headed_flag_and_screen_preset_do_not_contradict():
    """``--po-headed`` 与预设自带的有头是同一件事说两遍，不构成矛盾。

    （正面对撞的那一种 —— 预设要有头而配置确实是无头 —— 只在**引擎层**可能发生，
    由 ``test_engine_screen.py::test_preset_requires_headed_or_it_is_a_lie`` 覆盖：
    插件这一层总是把预设的要求先满足掉。）
    """
    resolved = pytest_plugin.PluginOptions(headed=True, screen="fullscreen").engine_options()
    assert resolved.headless is False
    # 无头侧换了预设也一样：headed 开关只说一次，预设不再要求有头
    assert pytest_plugin.PluginOptions(headed=True, screen="fixed").engine_options().headless is False


def test_screen_preset_conflicts_fail_on_engine_start(monkeypatch):
    """★ 阶段4.2 回归：窗口参数冲突在 **``Engine.start`` 路径**必然报错。

    展开编排收进引擎后，调用方不再自己拼 expand 链——「先屏幕后档位」的顺序被
    拼反、或者干脆忘了展开从而静默跳过冲突检测，这两类缺口都从结构上消失：
    无论配置经谁的手、以什么顺序装配，``start()`` 都会在**碰浏览器之前**撞上
    同一条「窗口参数只能有一个来源」的校验（实测：浏览器自己不会报这种错，
    它只会让其中一方静默失效）。
    """
    from _doubles import FakePlaywright, install_fake_playwright

    install_fake_playwright(monkeypatch, FakePlaywright())

    options = pytest_plugin.PluginOptions(
        screen="fullscreen", args=("--window-size=1280,720",)
    ).engine_options()
    engine = Engine(options)
    assert engine.started is False

    with pytest.raises(ConfigError) as info:
        engine.start()
    assert "窗口参数只能有一个来源" in str(info.value)
    assert engine.started is False, "装配失败不留半成品状态"

    # 第二种冲突（固定视口 vs --start-maximized）同样在启动路径被拦下
    other = pytest_plugin.PluginOptions(screen="fixed", args=("--start-maximized",)).engine_options()
    with pytest.raises(ConfigError) as other_info:
        Engine(other).start()
    assert "静默失效" in str(other_info.value)


def test_screen_is_engine_shaping():
    """``screen`` 塑形 args 与 context 两半 → 会话启动后改不动，必须进 ``ENGINE_SHAPING``。"""
    assert "screen" in pytest_plugin.ENGINE_SHAPING
    base = pytest_plugin.PluginOptions()
    assert "screen" in pytest_plugin.engine_shape_mismatch(base, base.fork(screen="native"))


def test_unknown_screen_preset_is_rejected_at_construction():
    """``@pytest.mark.po(screen=...)`` 绕过 choice 校验的那条路也要在收集期被抓住。"""
    with pytest.raises(ConfigError) as info:
        pytest_plugin.PluginOptions(screen="fullscren")
    message = str(info.value)
    assert "fullscren" in message and "native" in message


def test_args_are_repeatable_and_clear_is_exclusive():
    """``--po-args`` 可重复（不切坏 ``--window-size=1920,1080``）；清空是独立开关。

    ⚠️ 本组用 ``screen="native"``（= 屏幕预设不干预）：默认的 ``fullscreen`` 预设
    **自己也会往 args 里追加窗口参数**（那是它的另一半，见 ``07`` §十五），
    混在一起就测不出 ``args`` 三态本身了。两者的叠加在最后一条单独钉住。
    """
    # ① 不给 → None = 继承档位参数
    assert pytest_plugin.PluginOptions(screen="native").engine_options().args is None

    # ② 追加：含逗号的值**不被切开**（这正是没用逗号分隔的原因）
    appended = pytest_plugin.PluginOptions(
        screen="native", args=("--window-size=1920,1080", "--disable-gpu")
    ).engine_options()
    assert appended.args == ("--window-size=1920,1080", "--disable-gpu")

    # ③ 清空：独立开关，因为 CLI 把空串当「没配置」，无法用它表达第三态
    cleared = pytest_plugin.PluginOptions(
        screen="native", clear_args=True, profile="playwright"
    ).engine_options()
    assert cleared.args == ()
    assert cleared.profile == "playwright", "清空参数不等于关闭档位"

    # ④ 两个意图同时给 → 报错，而不是靠猜哪一个优先
    with pytest.raises(ConfigError) as info:
        pytest_plugin.PluginOptions(clear_args=True, args=("--disable-gpu",))
    message = str(info.value)
    assert "po-clear-args" in message and "po-args" in message

    # ⑤ 清空**档位**参数不等于拒绝屏幕预设的窗口参数：后者是另一路
    #    （否则「清空档位参数」会把使用者选的 fullscreen 预设悄悄弄坏）
    preset_args = _assemble(pytest_plugin.PluginOptions(clear_args=True, screen="fullscreen").engine_options())
    assert preset_args.args == ("--start-maximized",)


def test_no_sandbox_maps_to_the_named_field():
    """``--po-no-sandbox`` 走具名字段（``chromium_sandbox``），不往 args 里塞字符串。

    这样它就不会与 ``args`` 的三态互相干扰（清空档位参数时仍然关得掉沙箱）。
    """
    assert pytest_plugin.PluginOptions().engine_options().chromium_sandbox is None
    assert pytest_plugin.PluginOptions(no_sandbox=True).engine_options().chromium_sandbox is False
    # 与「清空档位参数」叠加时依然生效（若往 args 里塞就会被清空吃掉）
    # （用 native 屏幕预设隔离出 args 三态本身，见上一条测试的说明）
    both = pytest_plugin.PluginOptions(
        screen="native", no_sandbox=True, clear_args=True
    ).engine_options()
    assert both.chromium_sandbox is False
    assert both.args == ()


def test_unknown_profile_is_rejected_at_construction():
    """档位名的**唯一出处**是注册表：``@pytest.mark.po(profile=...)`` 也走同一条校验。"""
    with pytest.raises(ConfigError) as info:
        pytest_plugin.PluginOptions(profile="stealthy")
    message = str(info.value)
    assert "stealthy" in message
    assert "attached" in message


def test_stealth_profile_fails_at_engine_start_with_fix_command(monkeypatch):
    """``stealth`` 缺可选依赖时：**启动路径**报错 + 修复命令。

    这条刻意**不用替身**：它要证明的正是「真后端遇到没装的依赖时会怎样」。
    但「没装」这个前提**显式强制**，而不是依赖本机恰好没装 ——
    §13.6.6 的 B 路线把 ``cloakbrowser`` 装进了项目 ``.venv``，
    原来那种写法会直接变成 skip，等于丢掉这条覆盖。

    阶段4.2 起，二进制探测随展开一起收进 ``Engine.start``（编排收进引擎）：
    错误仍然在**碰浏览器之前**抛出（展开先于任何驱动动作）。
    """
    monkeypatch.setitem(sys.modules, "cloakbrowser", None)

    options = pytest_plugin.PluginOptions(profile="stealth").engine_options()
    with pytest.raises(ConfigError) as info:
        Engine(options).start()
    message = str(info.value)
    assert "pip install" in message and "install" in message


def test_engine_prepare_is_identity_and_guarded():
    """★ ``prepare`` 是装配入口的两条不变量：无档位/无预设恒等；重复展开被守卫拒绝。

    恒等保证「无档位的既有配置经过 ``Engine.start`` 零行为变化」；
    守卫保证「插件早诊断展开过的配置交给 start 时不会二次合并档位参数」
    （start 对 ``policy`` 非空的配置幂等跳过，守卫兜住其余的重复调用）。
    """
    plain = EngineOptions()
    assert prepare(plain) is plain, "无档位无预设：prepare 是恒等函数"

    resolved = prepare(pytest_plugin.PluginOptions(profile="system").engine_options())
    assert resolved.policy is not None
    with pytest.raises(ConfigError) as info:
        prepare(resolved)
    assert "已经展开" in str(info.value)


# ── 阶段 1b：``--po-report`` 把 Reporter 接进插件 ────────────────────────────
class _FakeOptionConfig:
    """``resolve_options`` 的最小替身：CLI 一律「没配置」，ini 按表给。

    ``_from_cli`` 把 ``ValueError`` 当「这一级没配置」（插件被晚加载的同一条路），
    因此这里对缺席的键抛 ``ValueError`` 就是「CLI 没给」的等价物。
    """

    def __init__(self, ini: dict | None = None, cli: dict | None = None) -> None:
        self._ini = dict(ini or {})
        self._cli = dict(cli or {})

    def getoption(self, name: str) -> Any:
        if name in self._cli:
            return self._cli[name]
        raise ValueError(name)

    def getini(self, name: str) -> str:
        return self._ini.get(name, "")


def test_report_setting_is_wired_through_the_table():
    """阶段 1b（纯静态）：``report`` 进了 SETTINGS 表——默认 allure、可 off、非法值当场报错。

    表驱动的注册与解析是既有机制，本条只验证「新行接上了」：CLI/ini 的名字、
    choice 取值、字段默认值与 fork / 构造期校验都在这里钉住。
    """
    setting = next(item for item in pytest_plugin.SETTINGS if item.name == "report")
    assert (setting.cli, setting.ini, setting.kind) == ("po-report", "po_report", "choice")
    assert setting.choices == ("off", "allure")
    assert pytest_plugin.PluginOptions().report == "allure", "默认接报告后端（allure）"
    assert pytest_plugin.PluginOptions(report="off").report == "off"
    assert pytest_plugin.PluginOptions().fork(report="off").report == "off"
    # ``@pytest.mark.po(report=...)`` 绕过 choice 校验的那条路也要在构造期被抓住
    with pytest.raises(ConfigError):
        pytest_plugin.PluginOptions(report="junit")


def test_report_resolution_follows_default_ini_cli():
    """阶段 1b（纯函数）：``po_report`` 走同一条「默认 < ini < CLI」解析链。"""
    assert pytest_plugin.resolve_options(_FakeOptionConfig()).report == "allure"
    ini_only = pytest_plugin.resolve_options(_FakeOptionConfig(ini={"po_report": "off"}))
    assert ini_only.report == "off", "ini 能把默认的 allure 改成 off"
    cli_wins = pytest_plugin.resolve_options(
        _FakeOptionConfig(ini={"po_report": "off"}, cli={"po_report": "allure"})
    )
    assert cli_wins.report == "allure", "CLI 盖过 ini"
    with pytest.raises(ConfigError):
        pytest_plugin.resolve_options(_FakeOptionConfig(ini={"po_report": "bogus"}))


#: 内层 conftest 的一段：把 ``ui_ops.pytest_plugin.create_reporter`` 换成**记录型替身**，
#: 并顺手捕获插件记录器的 warning，会话结束落成 JSON 供外层断言。
#: 为什么在子进程里换：与 _FAKE 同一条理由——在外层进程里替换插件的名字，
#: 外层回归网就会悄悄跑在替身上（假绿）。
#:
#: ``expectations.expect`` 同理：playwright 的 ``expect`` 不认识 ``FakeLocator``
#: （实测会抛 ``ValueError: Unsupported type``），而「断言 → 取证 → ``reporter.fail``」
#: 这条链恰恰要经过它。这里装一个**只复刻被用到的那条语义**的最小替身：
#: ``matches == 0`` → ``AssertionError``（真实 expect 的可见性失败就是 AssertionError），
#: 于是 check 的真实代码路径（异常包装、当场取证、``reporter.fail``）原样跑完。
_REPORTER_PATCH = '''
import json
import logging
from pathlib import Path

from ui_ops import pytest_plugin as _plugin
from ui_ops.adapter import expectations as _expectations
from ui_ops.evidence.reporter import NullReporter

REPORTER_REPORT = str(Path(__file__).resolve().parent / "reporter-records.json")
RECORDS = {"prefer_allure": [], "events": [], "plugin_warnings": []}


class RecordingReporter:
    """把 Reporter 协议的三类调用记成可 JSON 化的事件（只记录，不模仿 Allure 的行为）。"""

    def step(self, title):
        RECORDS["events"].append({"event": "step", "title": title})
        return NullReporter().step(title)

    def attach(self, name, content, *, mime="text/plain"):
        RECORDS["events"].append({"event": "attach", "name": name, "mime": mime})

    def fail(self, message, *, evidence=None):
        RECORDS["events"].append({
            "event": "fail",
            "message": message,
            "evidence_kind": type(evidence).__name__ if evidence is not None else None,
            "reason": getattr(evidence, "reason", None),
        })


def _patched_create_reporter(*, prefer_allure=True):
    RECORDS["prefer_allure"].append(bool(prefer_allure))
    return RecordingReporter() if prefer_allure else NullReporter()


_plugin.create_reporter = _patched_create_reporter


class _FakeExpectations:
    """``expect`` 的最小替身：只实现本组用例要用的 ``to_be_visible``。

    ``is_visible`` 是真实 Playwright Locator 与 ``FakeLocator`` 共有的 API
    （替身对 0 命中如实返回 False），判定语义因此与真实 expect 同源。
    """

    def __init__(self, target):
        self._target = target

    def to_be_visible(self, *args, timeout=None, **kwargs):
        if not self._target.is_visible():
            raise AssertionError("Locator expected to be visible")
        return None


_expectations.expect = _FakeExpectations


class _CaptureWarnings(logging.Handler):
    def emit(self, record):
        if record.levelno >= logging.WARNING:
            RECORDS["plugin_warnings"].append(record.getMessage())


logging.getLogger("ui_ops.pytest_plugin").addHandler(_CaptureWarnings())


def pytest_sessionfinish(session, exitstatus):
    with open(REPORTER_REPORT, "w", encoding="utf-8") as handle:
        json.dump(RECORDS, handle, ensure_ascii=False, indent=2)
'''

#: 模拟「本环境没装 allure-pytest」。conftest 的导入期早于 ``pytest_configure``，
#: 这个屏蔽来得及被配置期的探测看到（与清单 15 屏蔽 ``allure`` 是同一手法）。
_BLOCK_ALLURE_PYTEST = '''
import sys

sys.modules["allure_pytest"] = None
'''

#: 失败用例：check 失败的完整链路——断言失败 → 当场取证 → ``reporter.fail(evidence=bundle)``。
#: 定位器按替身行为表声明为 0 命中（``setup_locator``，见 ``tests/_doubles.py``），
#: 替身 ``expect`` 于是按真实语义判「不可见」。
_FAILING_CHECK = '''
from ui_ops import Element, L, check


def test_check_failure(scope):
    scope.page.raw.setup_locator("#missing", matches=0)
    element = Element(scope, L.css("#missing").desc("不存在的元素").spec)
    check(element, desc="失败断言", timeout=0.3).to_be_visible()
'''


def _reporter_records(pytester) -> dict:
    """读回内层会话落下的 reporter 统计（``_REPORTER_PATCH`` 产出）。"""
    path = pytester.path / "reporter-records.json"
    assert path.exists(), "内层会话没有落下 reporter 统计文件"
    return json.loads(path.read_text(encoding="utf-8"))


def test_failing_case_feeds_the_report_backend(pytester):
    """阶段 1b 正面：默认（report=allure）下，失败用例把 ``reporter.fail`` 与证据包送进报告后端。

    判据有四层，缺一不可：后端是按 allure 挑的；失败经 ``reporter.fail`` 进后端
    （且带着真正的 :class:`~ui_ops.evidence.bundle.EvidenceBundle`）；证据包的各部分
    经 ``reporter.attach`` 进后端；带 ``desc`` 的断言以步骤形式进后端。
    """
    session = Session(pytester, name="report-allure").add(test_failure=_FAILING_CHECK)
    session.conftest(_REPORTER_PATCH)
    result = session.run()
    result.assert_outcomes(failed=1)

    records = _reporter_records(pytester)
    assert records["prefer_allure"] == [True], "默认要按 allure 挑后端"
    fails = [event for event in records["events"] if event["event"] == "fail"]
    assert fails, f"失败必须经 reporter.fail 写进报告后端：{records['events']}"
    assert any(f["evidence_kind"] == "EvidenceBundle" for f in fails), fails
    assert any(f["reason"] == "check 失败" for f in fails), fails
    names = {event["name"] for event in records["events"] if event["event"] == "attach"}
    assert {"证据摘要", "证据包（JSON）"} <= names, "证据包的各部分必须经 reporter.attach 进后端"
    steps = [event["title"] for event in records["events"] if event["event"] == "step"]
    assert "断言：失败断言" in steps, "带 desc 的断言要以步骤形式进报告后端"


def test_report_off_keeps_the_backend_silent(pytester):
    """阶段 1b 反面：``--po-report=off`` 维持接通前的现状——后端收不到任何事件。

    「收不到」的判据是记录型替身**零事件**（off 换的是 NullReporter，它什么都不做）；
    同时用例照样失败、会话照样跑——off 只关报告，不改变任何用例结果。
    """
    session = Session(pytester, name="report-off").add(test_failure=_FAILING_CHECK)
    session.conftest(_REPORTER_PATCH)
    result = session.run(fake_args={"report": "off"})
    result.assert_outcomes(failed=1)

    records = _reporter_records(pytester)
    assert records["prefer_allure"] == [False], "off 要显式要空实现（prefer_allure=False）"
    assert records["events"] == [], f"off 时报告后端收不到任何事件：{records['events']}"
    # 插件记录器只允许有与屏幕预设相关的组合提醒，不许出现 allure 的可用性提醒
    assert not any("allure_pytest" in text for text in records["plugin_warnings"]), records["plugin_warnings"]


def test_missing_allure_pytest_warns_at_configure_but_does_not_fail(pytester):
    """阶段 1b 提醒：report=allure 但环境里没有 allure-pytest → 配置期一条 warning，不失败。

    屏蔽 ``allure_pytest`` 之后 ``find_spec`` 会抛 ``ImportError``——插件的探测必须把它
    当「没有」处理并出声提醒，而不是让会话挂掉；用例照常通过。
    """
    session = Session(pytester, name="report-warn").add(test_ok='''
def test_ok(scope):
    assert scope.alive_pages
''')
    session.conftest(_REPORTER_PATCH + _BLOCK_ALLURE_PYTEST)
    result = session.run()
    result.assert_outcomes(passed=1)

    records = _reporter_records(pytester)
    assert records["prefer_allure"] == [True], "提醒改变不了后端选择"
    assert any("allure_pytest" in text for text in records["plugin_warnings"]), records["plugin_warnings"]


# ── 真实浏览器：整场会话只起一次浏览器 + 无残留进程 ─────────────────────────
def test_real_browser_session_has_no_residual_process(pytester, browser_channel):
    """清单 2 / 6 的真实浏览器一半：一场会话起 **1** 次浏览器，且结束后没有残留进程。

    为什么需要真引擎：替身能证明「释放链走完了」，只有真进程才能证明
    「真的没有僵尸 Chrome」。

    ⚠️ **判据只统计「我们自己的」浏览器进程**（:func:`_our_chrome_pids`）。
    原先这里是「全局 `chrome.exe` 前后差集」，实测**会误判**：
    用户自己的 Chrome 在这段窗口里新开一个标签就会产生新 PID，
    而那些 PID 永远不会消失，于是框架被报成「泄漏」。
    本仓库的 ``probes/README.md`` 已经为同一类假阳性吃过一次亏
    （数进程必须按来源分桶），这条测试当时漏了这一课。
    """
    before = _our_chrome_pids({})
    session = Session(pytester, name="real-browser", fake=False)
    session.add(test_real='''
def test_one(scope):
    assert scope.alive_pages


def test_two(scope):
    assert scope.alive_pages
''')
    result = session.run(*_channel_args(browser_channel))
    reason = browser_unavailable(result)
    if reason:
        pytest.skip(reason)
    result.assert_outcomes(passed=2)

    leaked = _wait_for_new_chrome(before, timeout=20.0)
    assert not leaked, f"会话结束后仍有残留的**我们的** Chrome 进程：{leaked}"


def test_our_browser_is_distinguishable_from_the_users(engine):
    """**正面对照**：判据必须能看见我们**正在运行**的浏览器。

    没有这一条，「判据因为失效而永远返回空集」会伪装成「没有残留」——
    那正是本文件反复强调的静默失效。
    ``engine`` 是会话级真浏览器，因此此刻必然有属于我们的浏览器进程在跑。

    （这也是为什么不硬编码 playwright 的临时 profile 前缀：那个前缀变了，
    这条断言会**立刻失败**，而不是让泄漏检测悄悄失灵。）
    """
    ours = _our_chrome_pids({})
    assert ours, (
        "按「--user-data-dir 落在系统临时目录下」的判据，看不到我们自己正在运行的浏览器；"
        "残留检测已失效（它会永远判「没有残留」）"
    )


def test_our_cmdline_predicate_separates_us_from_the_users_chrome():
    """判据的单元测试：用**实测观测到的**真实命令行形态喂它。

    正例来自 2026-09-13 的实测（三种启动形态的全部进程），
    反例来自用户自己那 29 个 Chrome 进程。
    """
    temp_profile = os.path.join(tempfile.gettempdir(), "playwright_chromiumdev_profile-1PBWFJ")

    # ── 正例：我们自己的（根进程带全套标记，子进程只继承 user-data-dir）──
    assert _is_our_cmdline(["chrome.exe", f"--user-data-dir={temp_profile}", "--headless"])
    assert _is_our_cmdline(["chrome.exe", f"--user-data-dir={temp_profile}"])
    assert _is_our_cmdline([
        "chrome.exe", "--remote-debugging-pipe", "--user-data-dir=" + temp_profile,
        "--headless", "--enable-automation", "--no-startup-window",
    ])

    # ── 反例：用户自己的 Chrome（实测路径）──
    local = os.environ.get("LOCALAPPDATA", r"C:\Users\x\AppData\Local")
    user_profile = os.path.join(local, "Google", "Chrome", "User Data")
    assert not _is_our_cmdline(["chrome.exe", f"--user-data-dir={user_profile}"])

    # ── 反例：读不到命令行、或压根没有这个参数（用户 Chrome 的子进程实测就是这样）──
    assert not _is_our_cmdline(None)
    assert not _is_our_cmdline([])
    assert not _is_our_cmdline(["chrome.exe"])
    assert not _is_our_cmdline(["chrome.exe", "--type=renderer"])
    # 只有 ``--user-data-dir=`` 空值也不能算
    assert not _is_our_cmdline(["chrome.exe", "--user-data-dir="])


# ── 辅助 ────────────────────────────────────────────────────────────────────
def _channel_args(channel) -> tuple:
    """真实浏览器会话的参数：把外层探测到的通道传给内层会话（``None`` 时让它自己探测）。"""
    return () if channel is None else (f"--po-channel={channel}",)


#: 浏览器进程的**映像名**（``tasklist`` 的 ``IMAGENAME``）。
#:
#: ⚠️ 这张表是「**要去查哪些进程**」，不是判据本身 —— 判据在 :func:`_is_our_cmdline`
#: （``--user-data-dir`` 是否落在系统临时目录下）。名字变了只会让这里**漏掉**候选，
#: 而 :func:`test_our_browser_is_distinguishable_from_the_users` 会立刻把这种漏掉报出来
#: —— 2026-09-14 升级到 Playwright 1.62 时它就是这么报的。
#:
#: 为什么有两个名字：Playwright 1.57 起无头模式改用 ``chrome-headless-shell``
#: （发行说明原文：*带界面模式使用 ``chrome``；无界面模式使用 ``chrome-headless-shell``*），
#: 映像名不再是 ``chrome.exe``。实测（``_upgrade_snapshot/probe_procname.py``）：
#: 1.62 自带 chromium 起 headless 后新增的 4 个进程**全部**是 ``chrome-headless-shell.exe``。
_CHROME_IMAGES: tuple[str, ...] = (
    "chrome.exe",  # 有头模式；以及 channel="chrome" 的系统 Chrome
    "chrome-headless-shell.exe",  # 1.57+ 无头模式的默认二进制
)


def _chrome_pids() -> set:
    """当前浏览器进程的进程号集合（非 Windows 上返回空集，测试会自然跳过）。

    查 ``tasklist`` 全表再按 :data:`_CHROME_IMAGES` 过滤：**不能只查 ``chrome.exe``**
    —— 无头模式在 1.57+ 起的是 ``chrome-headless-shell.exe``，只查前者会让
    「我们自己的浏览器」在无头下**永远看不见**，残留检测便静默失效。
    """
    if os.name != "nt":  # pragma: no cover - 本仓库只在 Windows 上跑
        return set()
    done = subprocess.run(
        ["tasklist", "/FO", "CSV", "/NH"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    pids = set()
    for line in done.stdout.splitlines():
        parts = [item.strip('"') for item in line.split('","')]
        if len(parts) >= 2 and parts[0].lower() in _CHROME_IMAGES:
            pids.add(parts[1])
    return pids


def _is_our_cmdline(cmdline) -> bool:
    """**纯判据**：这条命令行属于**我们自己启动**的浏览器吗？

    判据是 ``--user-data-dir`` 落在**系统临时目录**下 —— 这是实测选出来的：

    * 我们三种启动形态（``channel="chrome"`` / Playwright 自带 chromium /
      cloakbrowser 二进制）的**全部**进程都带
      ``--user-data-dir=%TEMP%\\playwright_chromiumdev_profile-*``；
    * 用户自己的 Chrome 指向 ``%LOCALAPPDATA%\\Google\\Chrome\\User Data``。

    ⚠️ **为什么不用 `--remote-debugging-pipe` / `--headless` / `--enable-automation`**：
    实测它们**只出现在根进程**上，子进程只继承 ``--user-data-dir``。
    用它们会漏掉我们自己的子进程 —— 那是**假阴性**，比假阳性更危险。

    ⚠️ **为什么不硬编码 playwright 的内部前缀**：那串名字是 Playwright 的实现细节，
    一改名判据就永远返回 ``False``，于是「没有残留」变成**永远成立**。
    「profile 在临时目录里」是**语义**判据，稳定得多；
    且由 :func:`test_our_browser_is_distinguishable_from_the_users`
    用**正在运行的**浏览器守住这条前提。

    ⚠️ 读不到命令行（``None`` / 空）时返回 ``False``（**不算我们的**）：
    这是刻意选的偏向 —— 宁可漏报一条我们自己的残留，
    也不能把用户自己的 Chrome 算成框架的泄漏（那会让整个套件不可信，
    本文件最后一段就是为这件事写的）。
    """
    temp_root = os.path.abspath(tempfile.gettempdir())
    for arg in cmdline or []:
        if not isinstance(arg, str) or not arg.startswith("--user-data-dir="):
            continue
        value = arg.split("=", 1)[1].strip().strip('"')
        if value and os.path.abspath(value).startswith(temp_root):
            return True
    return False


def _cmdline_of(pid: str):
    """某 PID 的命令行；读不到时返回 ``None``（**不猜**）。

    优先 ``psutil``（快），退回到 PowerShell 的 CIM 查询。
    两者只是**数据来源**，判据始终是 :func:`_is_our_cmdline` ——
    因此「有没有 psutil」不会改变结论（否则就成了两套语义）。
    """
    try:
        import psutil
    except ImportError:
        psutil = None
    if psutil is not None:
        try:
            return list(psutil.Process(int(pid)).cmdline())
        except Exception:  # noqa: BLE001 - 进程刚退出 / 权限不足都算「读不到」
            return None
    return _cmdline_via_cim(pid)


def _cmdline_via_cim(pid: str):
    """没有 psutil 时的退回路径：一次查询只问**一个** PID。"""
    script = f"(Get-CimInstance Win32_Process -Filter 'ProcessId={int(pid)}').CommandLine"
    try:
        done = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
    except Exception:  # noqa: BLE001
        return None
    text = (done.stdout or "").strip()
    return text.split() if text else None


def _our_chrome_pids(seen: dict) -> set:
    """**我们自己的**浏览器 PID 集合（用户自己的 Chrome 被排除在外）。

    :param seen: ``pid -> bool`` 缓存。命令行的读取（尤其没有 psutil 的退回路径）
        不便宜，而轮询会反复看到同一批 PID
    """
    ours = set()
    for pid in _chrome_pids():
        if pid not in seen:
            seen[pid] = _is_our_cmdline(_cmdline_of(pid))
        if seen[pid]:
            ours.add(pid)
    return ours


def _wait_for_new_chrome(before: set, *, timeout: float) -> set:
    """等新起的**我们的**浏览器进程消失（最多 ``timeout`` 秒）；返回仍然残留的那些。"""
    import time

    seen: dict = {}
    deadline = time.monotonic() + timeout
    leftover = set()
    while time.monotonic() < deadline:
        leftover = _our_chrome_pids(seen) - before
        if not leftover:
            return set()
        time.sleep(0.5)
    return leftover
