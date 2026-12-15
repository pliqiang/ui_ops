"""Phase 2 回归测试 21~22：版本垫片。

对应 ``doc/tasks/phase-2-engine.md`` 回归测试清单：

* 21 ``test_compat_warns_on_untested_version``
* 22 ``test_compat_rejects_too_old_version``

设计依据（风险表）：「版本区间定得过紧 → 换环境即报错」。
因此只有**已知不兼容的低版本**硬失败，高于已验证版本只发 warning + 一条可执行建议。
"""

from __future__ import annotations

import warnings

import pytest

from ui_ops import EngineOptions, Timeouts
from ui_ops.engine import compat
from ui_ops.engine.engine import Engine
from ui_ops.errors import EngineError

from _doubles import FakePlaywright, install_fake_playwright


def test_compat_rejects_too_old_version():
    """低于最低版本抛 :class:`EngineError`（语义保证不成立时硬失败比装作没事便宜）。"""
    assert compat.MIN_VERSION == (1, 30, 0)
    assert compat.parse("1.29.9") < compat.MIN_VERSION

    with pytest.raises(EngineError) as info:
        compat.check("1.20.0")
    message = str(info.value)
    assert "1.20.0" in message
    assert "1.30.0" in message, "报错里要写清要求的下限"
    assert compat.REQUIRED_VERSION in message, "报错里要写清本项目实际依赖与验证的版本"

    # 边界：恰好等于下限通过
    assert compat.check("1.30.0") == (1, 30, 0)
    assert compat.check("1.30") == (1, 30, 0)
    # 版本号后缀（b1 / dev1）不影响解析
    assert compat.parse("1.48.0b1") == (1, 48, 0)
    assert compat.parse("1.48.0.dev1") == (1, 48, 0)
    # 解析不了的版本号不猜：直接报错
    with pytest.raises(EngineError):
        compat.parse("not-a-version")


def test_compat_warns_on_untested_version():
    """高于已验证版本只发 warning（不硬失败），并给出可执行的建议。"""
    assert compat.TESTED_VERSION == (1, 62, 0)

    # 已验证版本：安静通过（连 warning 都不该有）
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert compat.check(compat.REQUIRED_VERSION) == compat.parse(compat.REQUIRED_VERSION)

    with pytest.warns(UserWarning) as record:
        assert compat.check("1.99.0") == (1, 99, 0)
    message = str(record[0].message)
    # 断言**从常量推导**而不是硬编码版本号：硬编码的话，每次升级这一行都要跟着改，
    # 而它想守的是「提示里写清了已验证到哪一版」，与具体版本号无关。
    tested = ".".join(str(part) for part in compat.TESTED_VERSION)
    assert "1.99.0" in message and tested in message
    assert "回归" in message, "warning 里要写清该怎么办"

    # 刚超过已验证版本**一个补丁号**：仍然只发 warning，不硬失败
    major, minor, patch = compat.TESTED_VERSION
    with pytest.warns(UserWarning):
        compat.check(f"{major}.{minor}.{patch + 1}")


def test_compat_reads_installed_version_and_describes_it():
    """已安装版本可读，且 ``describe()`` 给出一行事实（版本从常量推导，不硬编码）。"""
    installed = compat.installed_version()
    assert installed is not None, "运行环境里应当能读到引擎版本元数据"
    assert installed == compat.REQUIRED_VERSION, (
        f"pyproject 钉住的是 {compat.REQUIRED_VERSION}，实际装的是 {installed}"
        "——若这里失败，说明依赖漂移了，应当同步更新 compat 的声明"
    )
    assert compat.check() == compat.parse(installed)

    described = compat.describe()
    assert installed in described and compat.REQUIRED_VERSION in described


def test_engine_start_runs_the_version_check(monkeypatch):
    """``Engine.start()`` 真的会做版本检查：**两端都不放行**（R8 反向铆钉）。

    R8 之前这里是「过低不启动、过高发 warning 但仍启动」。改成两端都硬失败，
    理由见 ``compat`` 模块文档：用独立二进制时被约束的是
    **Playwright 驱动 × 那个 Chromium 构建**的组合，而组合只能靠实测。
    """
    fake = FakePlaywright()
    install_fake_playwright(monkeypatch, fake)

    monkeypatch.setattr(compat, "installed_version", lambda: "1.10.0")
    engine = Engine(EngineOptions(timeouts=Timeouts(shutdown_grace=0)))
    with pytest.raises(EngineError):
        engine.start()
    assert engine.started is False
    assert fake.log.count("start", "playwright") == 0, "版本没过关就不该动引擎"
    assert len(engine.stack) == 0

    # 过高**同样**不放行 —— 这正是 R8 改掉的那一条
    monkeypatch.setattr(compat, "installed_version", lambda: "99.0.0")
    newer = Engine(EngineOptions(timeouts=Timeouts(shutdown_grace=0)))
    with pytest.raises(EngineError) as info:
        newer.start()
    assert "99.0.0" in str(info.value)
    assert newer.started is False
    assert fake.log.count("start", "playwright") == 0

    # 钉住的那一版照常启动
    monkeypatch.setattr(compat, "installed_version", lambda: compat.REQUIRED_VERSION)
    ok = Engine(EngineOptions(timeouts=Timeouts(shutdown_grace=0)))
    ok.start()
    assert ok.started is True
    ok.shutdown()


def test_compat_missing_metadata_is_not_fatal():
    """查不到版本元数据（源码树直接跑）时不阻断启动，只是没有版本事实可报。"""
    assert compat.check("1.48.0") is not None
    text = compat.describe()
    assert "1.48" in text


# ══════════════════════════════════════════════════════════════════════════════
# R8 反向铆钉：Playwright 版本与**实测组合**
#
# 起因：``cloakbrowser`` 声明的是 ``playwright>=1.40``（上界敞开），
# 而原来的上限只发 warning —— 于是「驱动 × 独立二进制」这个组合
# 可以在没有任何告警的情况下变成没验过的那一对。
# ══════════════════════════════════════════════════════════════════════════════


def test_rivet_accepts_only_the_pinned_version():
    """铆钉的判据是**相等**，不是「在区间内」：两端都拒绝。"""
    assert compat.check_pinned(compat.REQUIRED_VERSION) == compat.parse(compat.REQUIRED_VERSION)

    for wrong in ("1.48.1", "1.49.0", "1.60.0", "99.0.0", "1.47.0", "1.30.0", "1.29.9"):
        with pytest.raises(EngineError) as info:
            compat.check_pinned(wrong)
        assert wrong in str(info.value)


def test_rivet_message_is_actionable():
    """报错必须能**照着修**：确切命令 + 已实测的组合 + 真要升级时改哪三个常量。"""
    with pytest.raises(EngineError) as info:
        compat.check_pinned("1.55.0")
    message = str(info.value)

    # ① 确切的一条修复命令（与 repair_command() 同一份，不各写一遍）
    assert compat.repair_command() in message
    assert "pip install playwright==" in message

    # ② **每一对**已实测的组合都要出现 —— 使用者才知道被约束的到底是什么
    for pair in compat.TESTED_PAIRS:
        assert pair.playwright in message
        assert (pair.chromium or "自带") in message

    # ③ 合法升级路径要写清楚（否则等于逼人改代码）
    assert "回归" in message
    assert "TESTED_PAIRS" in message
    assert "REQUIRED_VERSION" in message

    # ④ 方向也要说清（高/低是两种不同的排查方向）
    with pytest.raises(EngineError) as low:
        compat.check_pinned("1.10.0")
    assert "低于" in str(low.value)
    with pytest.raises(EngineError) as high:
        compat.check_pinned("1.99.0")
    assert "高于" in str(high.value)


def test_rivet_and_range_helper_are_different_contracts():
    """两个函数的分工要能被机械区分：``check`` 是区间问答，``check_pinned`` 是铆钉。

    保留 ``check`` 是因为「这个版本在支持区间内吗」仍然是一个有意义的公共问答
    （例如给使用者的诊断脚本用），但**引擎关卡**只走铆钉。
    """
    # 区间语义：过高只 warning，不抛
    with pytest.warns(UserWarning):
        assert compat.check("1.99.0") == (1, 99, 0)
    # 铆钉语义：同样输入直接抛
    with pytest.raises(EngineError):
        compat.check_pinned("1.99.0")

    # 引擎关卡走的是铆钉（同样的输入，区间放行、关卡不放行）
    with pytest.raises(EngineError):
        compat.ensure_supported("1.99.0")
    assert compat.ensure_supported(compat.REQUIRED_VERSION) is not None


def test_tested_pairs_are_internally_consistent():
    """``TESTED_PAIRS`` 是**手写的事实记录**，因此要守住「没有与其它声明分叉」。

    它不能从别处推导出来（推出来的是「应该是什么」，而它记的是「实际验了什么」），
    所以只能靠断言防止它悄悄写错。
    """
    assert compat.TESTED_PAIRS, "实测表不能是空的 —— 空表会让所有组合都判成「没验过」"

    for pair in compat.TESTED_PAIRS:
        # 每条记录都必须有证据，否则它就是愿望而不是事实
        assert pair.evidence.strip(), f"{pair.playwright} 这一对没有写证据"
        assert compat.parse(pair.playwright) >= compat.MIN_VERSION
        if pair.chromium is not None:
            # 独立二进制的版本号是 CloakBrowser 的五段式命名法
            assert pair.chromium.count(".") == 4, pair.chromium

    # 「官方自带浏览器」那一对必须与依赖声明、已验证版本一致
    bundled = [pair for pair in compat.TESTED_PAIRS if pair.chromium is None]
    assert len(bundled) == 1, "自带浏览器只应有一条实测记录"
    assert bundled[0].playwright == compat.REQUIRED_VERSION
    assert compat.parse(bundled[0].playwright) == compat.TESTED_VERSION

    # 独立二进制那一对必须存在（否则「反向铆钉」保护的组合根本没被记下来）
    assert [pair for pair in compat.TESTED_PAIRS if pair.chromium is not None]


def test_pairing_gap_is_exact_about_both_ends():
    """判据必须同时看两端 —— 只比 Chromium 一端会把没验过的组合判成「已验证」。

    这条守的是一个**真实发生过的错误**：R8 第一版用一个常量
    ``TESTED_PAIRING = ("1.48.0", "146.0.7680.177.5")`` 记录「实测组合」，
    而当时那个交叉组合**从来没跑过** —— 两个事实各自为真，拼成一对才是假的：

    * 框架测试跑在 ``.venv``（1.48.0）上，用的是**自带浏览器**；
    * 独立二进制的探针跑在另一个解释器（1.56.0）上。

    现在（§13.6.6 的 B 路线）那个交叉组合**已经真的跑过了**，所以它应当判为「已验过」。
    因此本测试用**一个确定没验过的版本**来守这条机制，
    而不是靠那个特定组合（否则它又会随事实变动而失效）。
    """
    chromium = "146.0.7680.177.5"
    #: 一个**确定没验过**的版本：高于表里任何一条，因此与事实变动无关
    #: （这正是本测试 docstring 说的那个教训 —— 别拿某个特定组合去守机制）
    untested_version = "1.99.0"

    # ① 表里真有的组合：不报
    assert compat.pairing_gap(compat.REQUIRED_VERSION, None) is None  # 自带浏览器（当前那一版）
    assert compat.pairing_gap("1.48.0", chromium) is None  # B 路线补齐的那一对
    assert compat.pairing_gap("1.56.0", chromium) is None  # 原 R5 证据

    # ② 没验过的版本：必须报
    untested = compat.pairing_gap(untested_version, chromium)
    assert untested is not None
    assert untested_version in untested and chromium in untested
    assert "没有实测记录" in untested
    # 消息要给出「这一来源实测过什么」+ 下一步怎么办
    known = next(pair.playwright for pair in compat.TESTED_PAIRS if pair.chromium == chromium)
    assert known in untested
    assert "TESTED_PAIRS" in untested

    # ③ 「自带浏览器 + 没验过的 Playwright」同样是缺口
    assert compat.pairing_gap(untested_version, None) is not None

    # ④ 缺信息不算不一致（否则会造出假报警）
    assert compat.pairing_gap(None, chromium) is None


def test_the_b_route_pair_is_recorded():
    """**本轮补齐的那一对必须在表里**（否则 §13.6.6 的结论无处体现）。

    这是「缺口已关闭」的回归守卫：若有人删掉这一对，
    ``--po-profile=stealth`` 在项目 ``.venv`` 上会重新变成「没有实测记录」。
    """
    pairs = {(pair.playwright, pair.chromium) for pair in compat.TESTED_PAIRS}
    assert (compat.REQUIRED_VERSION, "146.0.7680.177.5") in pairs


def test_pairing_mismatch_reports_only_real_mismatches():
    """粗判（只知道 Chromium 一端时）：缺信息不算不一致 —— 那会造出假报警。"""
    known = "146.0.7680.177.5"
    assert compat.pairing_mismatch(known) is None
    assert compat.pairing_mismatch(None) is None
    assert compat.pairing_mismatch("") is None

    note = compat.pairing_mismatch("147.0.0.1")
    assert note is not None
    assert "147.0.0.1" in note and known in note


def test_describe_carries_the_tested_pairs():
    """一行事实里必须能看到已实测的组合 —— 否则日志看不出关键约束。"""
    text = compat.describe()
    for pair in compat.TESTED_PAIRS:
        assert pair.playwright in text


