"""浏览器存储原语的回归（``Scope.local_storage`` / ``session_storage`` / ``clear_storage``）。

**这一组测试为什么存在**：旧包有 ``ops.set_local_storage`` / ``get_local_storage``，
业务层用它预置前端状态（实测调用点 ``web_ops/login_page.py:336`` 的 ``floatingBallState``）。
新框架若不给原语，业务代码只能 ``scope.page.raw.evaluate(...)``——而 ``raw`` 是文档写明
「仅供适配层」的毛细管，碰它就破坏了分层。

缺口是业务侧试点文件如实记下的（``web_ops/login_view.py`` 的「唯一真缺口」一节），
本文件把补上的原语按契约钉住。

**替身保真**：``_doubles.FakePage.evaluate`` 维护一份**真实的**存储字典，而不是空壳——
否则「读到的就是写进去的」这类断言会永远成立，等于没有测试（见 ``PHASE5_FINDINGS.md``
第 7 条总结的那条教训：替身里少一个真实行为，就少发现一类缺陷）。
"""

from __future__ import annotations

import pytest

from ui_ops.errors import EngineError, ScopeError


# ══════════════════════════════════════════════════════════════════════════
# 基本读写契约
# ══════════════════════════════════════════════════════════════════════════
def test_local_storage_write_then_read_round_trips(fake_scope):
    """写入的值必须能原样读回来（业务层 ``floatingBallState`` 的用法）。"""
    scope = fake_scope.scope
    scope.page.goto("https://app.example/v/list/ent")

    assert scope.local_storage("floatingBallState", "false") is None  # 写返回 None
    assert scope.local_storage("floatingBallState") == "false"


def test_local_storage_missing_key_returns_none(fake_scope):
    """键不存在返回 ``None``（与「没有存储」是**两种**情况，后者见下面的守卫用例）。"""
    scope = fake_scope.scope
    scope.page.goto("https://app.example/")

    assert scope.local_storage("never-set") is None


def test_local_storage_reads_whole_store_when_key_omitted(fake_scope):
    """不给 ``key`` 时读出整个存储（字典）。"""
    scope = fake_scope.scope
    scope.page.goto("https://app.example/")
    scope.local_storage("a", "1")
    scope.local_storage("b", "2")

    assert scope.local_storage() == {"a": "1", "b": "2"}


def test_local_storage_overwrite_is_last_write_wins(fake_scope):
    """覆盖写：后写的生效（不是追加、不是忽略）。"""
    scope = fake_scope.scope
    scope.page.goto("https://app.example/")

    scope.local_storage("k", "first")
    scope.local_storage("k", "second")

    assert scope.local_storage("k") == "second"


def test_session_storage_is_separate_from_local_storage(fake_scope):
    """两种存储**不共享**：同名键互不影响。

    这是真实浏览器的语义，也是「两个原语都有存在必要」的证明——
    若它们指向同一份数据，其中一个就是多余的。
    """
    scope = fake_scope.scope
    scope.page.goto("https://app.example/")

    scope.local_storage("token", "local-value")
    scope.session_storage("token", "session-value")

    assert scope.local_storage("token") == "local-value"
    assert scope.session_storage("token") == "session-value"


def test_clear_storage_empties_only_the_named_kind(fake_scope):
    """``clear_storage`` 只清指定的那一种存储。"""
    scope = fake_scope.scope
    scope.page.goto("https://app.example/")
    scope.local_storage("a", "1")
    scope.session_storage("b", "2")

    scope.clear_storage("local")

    assert scope.local_storage() == {}
    assert scope.session_storage("b") == "2"  # 另一种不受影响


def test_clear_storage_defaults_to_local(fake_scope):
    """默认清 ``localStorage``（旧包同名方法的默认语义）。"""
    scope = fake_scope.scope
    scope.page.goto("https://app.example/")
    scope.local_storage("a", "1")

    scope.clear_storage()

    assert scope.local_storage() == {}


# ══════════════════════════════════════════════════════════════════════════
# 链式与返回值约定
# ══════════════════════════════════════════════════════════════════════════
def test_clear_storage_returns_self_for_chaining(fake_scope):
    """``clear_storage`` 返回 ``self``，与 ``activate`` / ``idle`` / ``pause`` 一致。"""
    scope = fake_scope.scope
    scope.page.goto("https://app.example/")

    assert scope.clear_storage("local") is scope


def test_storage_return_values_are_plain_strings(fake_scope):
    """读写都是原生字符串——不包成自定义类型（业务层直接比较字符串）。"""
    scope = fake_scope.scope
    scope.page.goto("https://app.example/")

    scope.local_storage("flag", "false")
    value = scope.local_storage("flag")

    assert isinstance(value, str)
    assert value == "false"


# ══════════════════════════════════════════════════════════════════════════
# 守卫：没有存储的页面必须**大声报错**，绝不静默返回 None
# ══════════════════════════════════════════════════════════════════════════
def test_storage_on_about_blank_raises_scope_error(fake_scope):
    """``about:blank`` 没有 storage：抛 ``ScopeError`` 并提示先导航。

    ★ 这是**刻意不返回 ``None``** 的一处：把「页面没有存储」和「键不存在」混为一谈，
    会让「预置状态根本没生效」的用例假绿——而假绿正是这个框架最想消灭的东西
    （对照旧包 01 篇 3.1 的门面分叉：静默给出错误结果）。
    """
    scope = fake_scope.scope  # 替身页面的初始 URL 就是 about:blank

    with pytest.raises(ScopeError) as info:
        scope.local_storage("k")

    assert "没有浏览器存储" in str(info.value)
    assert "先导航" in str(info.value)


def test_clear_storage_on_about_blank_raises_scope_error(fake_scope):
    """清理同样受守卫（不因为「只是清理」就放过）。"""
    scope = fake_scope.scope

    with pytest.raises(ScopeError):
        scope.clear_storage("local")


def test_session_storage_on_about_blank_raises_scope_error(fake_scope):
    """两种存储的守卫是同一份实现，因此行为一致。"""
    scope = fake_scope.scope

    with pytest.raises(ScopeError):
        scope.session_storage("k")


@pytest.mark.parametrize("blank", ["about:blank", "about:srcdoc", ""])
def test_storage_guard_covers_every_builtin_page_form(fake_scope, blank):
    """内置页的三种表现形式都被守卫覆盖（含空 URL）。"""
    scope = fake_scope.scope
    scope.page._raw._url = blank  # 直接摆出该状态：这是被测的输入，不是断言

    with pytest.raises(ScopeError):
        scope.local_storage("k")


def test_storage_guard_is_lifted_after_navigation(fake_scope):
    """导航到真实地址后守卫解除——守卫拦的是「没有存储」，不是「用过一次就封」。"""
    scope = fake_scope.scope

    with pytest.raises(ScopeError):
        scope.local_storage("k")

    scope.page.goto("https://app.example/")

    assert scope.local_storage("k", "v") is None
    assert scope.local_storage("k") == "v"


# ══════════════════════════════════════════════════════════════════════════
# 引擎层：非法存储种类
# ══════════════════════════════════════════════════════════════════════════
def test_unknown_storage_kind_is_rejected_at_engine_layer(fake_scope):
    """``kind`` 是闭集：不认识的值抛 ``EngineError``。

    ``PageHandle.storage`` 是新增的公开方法，必须自己把参数错误拦住——
    真实 API 形状来自 ``Object.fromEntries(Object.entries(<store>))`` 这段脚本，
    拼错的种类会让引擎抛一句与业务无关的 JS 报错。
    """
    scope = fake_scope.scope
    scope.page.goto("https://app.example/")

    with pytest.raises(EngineError) as info:
        scope.page.storage("indexeddb", "k")

    assert "未知的存储种类" in str(info.value)


def test_storage_kinds_are_exactly_local_and_session(fake_scope):
    """闭集内容写死在这里：新增种类必须同时更新这条断言（防止悄悄扩大口子）。"""
    from ui_ops.engine.page import PageHandle

    assert PageHandle.STORAGE_KINDS == ("local", "session")


# ══════════════════════════════════════════════════════════════════════════
# 分层：存储走的不是 raw 毛细管
# ══════════════════════════════════════════════════════════════════════════
def test_storage_never_exposes_raw_evaluate_to_callers(fake_scope):
    """业务层的调用路径是 ``scope.<store>() → PageHandle → raw.evaluate``。

    断言的是**分层方向**：业务代码不需要、也拿不到 ``evaluate``——
    ``PageHandle._evaluate`` 是私有的，因此「想执行任意 JS」没有官方出口。
    """
    from ui_ops.engine.page import PageHandle

    assert hasattr(PageHandle, "_evaluate"), "存储应当走私有求值口"
    assert not hasattr(PageHandle, "evaluate"), "不得提供通用的 evaluate 透传口"

    # 公开面里只有三个存储入口，没有通用求值
    scope = fake_scope.scope
    assert callable(scope.local_storage)
    assert callable(scope.session_storage)
    assert callable(scope.clear_storage)
    assert not hasattr(scope, "evaluate")
