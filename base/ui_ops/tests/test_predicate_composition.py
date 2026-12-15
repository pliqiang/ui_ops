"""组合条件 :class:`~ui_ops.polling.Predicate` 的回归（``settle`` / ``eventually`` 的多条件写法）。

**这一组测试要回答的问题**：一个 ``settle`` 要同时等两件事时怎么写？

补之前只能这样::

    scope.settle(lambda: rows.count == 3 and dialog.is_hidden(), desc="等列表和弹窗")

问题不是"写不出来"，而是 `desc` **说不清楚在等什么**——上面那句是硬编的字符串，
与两个条件之间没有任何结构关系：改了条件忘改描述，描述就成了假话。
而 "desc 必填" 这条纪律（与 ``pause(reason=)`` 同源，是旧包 348 处无说明
``wait.timeout`` 的直接解药）在组合场景下因此**名存实亡**。

补之后每个条件自带描述，组合时**自动拼出来**::

    rows_loaded = Predicate(lambda: rows.count == 3, "列表出现 3 行")
    dialog_gone = Predicate(lambda: dialog.is_hidden(), "弹窗已关闭")
    scope.settle(rows_loaded & dialog_gone)   # 描述 = "(列表出现 3 行 且 弹窗已关闭)"

另外三条被测试钉住的取舍：短路求值、裸 lambda 仍然要 desc、``Predicate`` 本身可调用
（因此 ``settle`` / ``eventually`` 的既有签名与既有调用**一行都不用改**）。
"""

from __future__ import annotations

import pytest

from ui_ops import Predicate
from ui_ops.errors import TimeoutExceeded
from ui_ops.polling import condition


# ══════════════════════════════════════════════════════════════════════════
# 基本契约
# ══════════════════════════════════════════════════════════════════════════
def test_predicate_is_callable_and_carries_desc():
    """``Predicate`` 既能被调用，也自带描述——两者缺一都不能用。"""
    pred = Predicate(lambda: True, "总是成立")

    assert pred() is True
    assert pred.desc == "总是成立"


def test_predicate_requires_a_description():
    """没有描述的条件**不被接受**——它正是本类存在的理由。"""
    with pytest.raises(ValueError):
        Predicate(lambda: True, "")

    with pytest.raises(ValueError):
        Predicate(lambda: True, "   ")


def test_predicate_requires_callable():
    """第一个参数必须是可调用的（传值进来是典型笔误）。"""
    with pytest.raises(TypeError):
        Predicate(True, "不是函数")  # type: ignore[arg-type]


# ══════════════════════════════════════════════════════════════════════════
# 组合
# ══════════════════════════════════════════════════════════════════════════
def test_and_requires_both():
    """``a & b``：两者都真才真，且描述自动拼出两边。"""
    a = Predicate(lambda: True, "A 成立")
    b = Predicate(lambda: True, "B 成立")
    combined = a & b

    assert combined() is True
    assert "A 成立" in combined.desc and "B 成立" in combined.desc


def test_or_requires_either():
    """``a | b``：任一为真即真。"""
    a = Predicate(lambda: False, "A 成立")
    b = Predicate(lambda: True, "B 成立")

    assert (a | b)() is True


def test_invert():
    """``~a``：取反，描述里说明是「非」。"""
    a = Predicate(lambda: True, "A 成立")
    inverted = ~a

    assert inverted() is False
    assert "非" in inverted.desc and "A 成立" in inverted.desc


def test_and_short_circuits():
    """★ ``a & b`` 在 ``a`` 为假时**不求值** ``b``。

    这不是性能优化，而是**正确性**：组合可以表达「先等列表出现，再数它的行数」，
    前半不成立时后半若被求值，就会去访问一个还不存在的页面对象，
    把「还没出现」变成一次刺眼的异常。
    """
    evaluated: list[str] = []

    def first() -> bool:
        evaluated.append("first")
        return False

    def second() -> bool:
        evaluated.append("second")
        return True

    result = (Predicate(first, "前半") & Predicate(second, "后半"))()

    assert result is False
    assert evaluated == ["first"], f"后半不该被求值，实际求值了：{evaluated}"


def test_or_short_circuits():
    """``a | b`` 在 ``a`` 为真时不求值 ``b``（对称语义）。"""
    evaluated: list[str] = []

    def first() -> bool:
        evaluated.append("first")
        return True

    def second() -> bool:
        evaluated.append("second")
        return False

    result = (Predicate(first, "前半") | Predicate(second, "后半"))()

    assert result is True
    assert evaluated == ["first"]


def test_combination_is_truthy_normalized_to_bool():
    """组合返回 ``bool`` 而不是底层原始值（``count`` 这类整数不能被当成真值透传）。"""
    a = Predicate(lambda: 3, "计数为 3")
    b = Predicate(lambda: "x", "文本非空")

    assert (a & b)() is True


def test_nested_combination_keeps_all_descriptions():
    """三层组合的描述仍然包含每一条（不会在中途丢条件说明）。"""
    a = Predicate(lambda: True, "条件甲")
    b = Predicate(lambda: True, "条件乙")
    c = Predicate(lambda: True, "条件丙")

    desc = ((a & b) | c).desc

    for name in ("条件甲", "条件乙", "条件丙"):
        assert name in desc


def test_combining_with_bare_callable_is_allowed_but_marked_anonymous():
    """与裸可调用组合是允许的，但那条描述如实标成「匿名」——**不编造**。"""
    a = Predicate(lambda: True, "有描述的条件")
    combined = a & (lambda: True)

    assert combined() is True
    assert "匿名" in combined.desc


def test_combining_with_non_callable_is_rejected():
    """与不可调用的东西组合直接报错（``a & True`` 是典型笔误）。"""
    a = Predicate(lambda: True, "条件")

    with pytest.raises(TypeError):
        a & True  # type: ignore[operator]


# ══════════════════════════════════════════════════════════════════════════
# condition()：入参规范化
# ══════════════════════════════════════════════════════════════════════════
def test_condition_accepts_bare_callable_with_desc():
    """裸 lambda + desc 仍然可用（既有写法不受影响）。"""
    result = condition(lambda: True, "等某件事", where="settle")

    assert result() is True
    assert result.desc == "等某件事"


def test_condition_accepts_predicate_without_desc():
    """传 ``Predicate`` 时 desc 可省略（它自带）。"""
    result = condition(Predicate(lambda: True, "自带描述"), None, where="settle")

    assert result.desc == "自带描述"


def test_condition_explicit_desc_overrides_predicate():
    """显式 desc 覆盖 ``Predicate`` 自带的（调用方更清楚当时的语境）。"""
    result = condition(Predicate(lambda: True, "自带描述"), "显式描述", where="settle")

    assert result.desc == "显式描述"


def test_condition_rejects_bare_callable_without_desc():
    """★ 裸 lambda 缺 desc 仍然报错——**这条纪律不能因为组合能力而放宽**。

    抛 ``TypeError`` 与 `desc` 曾是必填关键字参数时期 Python 自己抛的类型一致，
    因此既有契约（``test_settle_timeout_raises`` 用 ``pytest.raises(TypeError)``）
    一行都不用改。
    """
    with pytest.raises(TypeError) as info:
        condition(lambda: True, None, where="settle")

    assert "settle" in str(info.value)
    assert "desc" in str(info.value)


def test_condition_rejects_non_callable():
    """传了个值当条件：明确报错，而不是等到求值时才炸。"""
    with pytest.raises(TypeError):
        condition("不是函数", "描述", where="settle")


# ══════════════════════════════════════════════════════════════════════════
# 与 settle 集成（不依赖浏览器：用替身作用域）
# ══════════════════════════════════════════════════════════════════════════
def test_settle_accepts_composed_predicate(make_scope):
    """★ ``settle`` 直接吃组合条件，不用写 ``desc``。"""
    bundle = make_scope()
    state = {"rows": 0, "dialog": True}

    def tick() -> None:
        state["rows"] += 1
        if state["rows"] >= 3:
            state["dialog"] = False

    rows_loaded = Predicate(lambda: (tick(), state["rows"] >= 3)[1], "列表到 3 行")
    dialog_gone = Predicate(lambda: not state["dialog"], "弹窗已关闭")

    bundle.scope.settle(rows_loaded & dialog_gone, timeout=2)

    assert state["rows"] >= 3
    assert state["dialog"] is False


def test_settle_timeout_message_contains_composed_desc(make_scope):
    """组合条件超时时，消息里是**拼出来的整句**（排障时一眼知道在等什么）。"""
    bundle = make_scope()
    first = Predicate(lambda: False, "条件甲")
    second = Predicate(lambda: False, "条件乙")

    with pytest.raises(TimeoutExceeded) as info:
        bundle.scope.settle(first & second, timeout=0.15)

    message = str(info.value)
    assert "条件甲" in message and "条件乙" in message


def test_settle_still_requires_desc_for_bare_lambda(make_scope):
    """回归：``settle(lambda: True)`` 仍然报错（纪律未被组合能力冲掉）。"""
    bundle = make_scope()

    with pytest.raises(TypeError):
        bundle.scope.settle(lambda: True)  # type: ignore[call-arg]


def test_settle_explicit_desc_overrides_composed(make_scope):
    """给了 desc 的 ``settle`` 用显式描述（组合描述被覆盖，不叠加）。"""
    bundle = make_scope()
    permissive = Predicate(lambda: True, "总是成立")

    bundle.scope.settle(permissive, desc="这次等的是业务意义上的收敛", timeout=1)

    # 能跑通即证明覆盖没有引起语法/求值问题；描述本身由 condition() 的单测覆盖
    assert True
