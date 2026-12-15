"""``engine/policy.py`` 的回归测试：两个维度、三条蕴含、一个派生。

设计依据：``doc/architecture/07-launch-profiles.md`` §2.3.1–§2.3.4。

这一组测试守的是**分类学**，不是行为——所以它们全是「构造即断言」：
Policy 是纯数据，能在构造期发现的问题绝不留到运行时。
"""

from __future__ import annotations

import dataclasses

import pytest

from ui_ops.engine.policy import (
    IsolationPolicy,
    LifecyclePolicy,
    Mutability,
    Ownership,
    ProfilePolicy,
)
from ui_ops.errors import ConfigError, FrameworkError


def _policy(
    ownership: Ownership = Ownership.OURS,
    mutability: Mutability = Mutability.FULL,
    *,
    isolation: IsolationPolicy | None = None,
    close_browser: bool = True,
    cleanup_context: bool = True,
    single_worker: bool = False,
) -> ProfilePolicy:
    return ProfilePolicy(
        ownership=ownership,
        mutability=mutability,
        isolation=isolation or IsolationPolicy("per_worker", "per_worker", "none"),
        lifecycle=LifecyclePolicy(close_browser, cleanup_context, single_worker),
    )


def test_owns_browser_is_derived_not_stored():
    """``owns_browser`` 从 ``Ownership`` **派生**——单一事实源，不重复存储。"""
    assert _policy(Ownership.OURS).owns_browser is True
    assert _policy(Ownership.EXTERNAL, Mutability.CONTEXT_ONLY).owns_browser is False

    # 「不重复存储」要能被机械检查：dataclass 的字段里根本没有 owns_browser
    assert "owns_browser" not in {item.name for item in dataclasses.fields(ProfilePolicy)}


def test_isolation_rejects_unknown_scope():
    """三层隔离各有自己的取值集合；拼错时给出「应该是哪些」。"""
    for kwargs, bad in (
        ({"browser": "per_hosst", "context": "per_worker", "endpoint": "none"}, "browser"),
        ({"browser": "shared", "context": "per_woker", "endpoint": "none"}, "context"),
        ({"browser": "shared", "context": "existing", "endpoint": "per_woker"}, "endpoint"),
    ):
        with pytest.raises(ConfigError) as info:
            IsolationPolicy(**kwargs)
        assert bad in str(info.value)
        assert isinstance(info.value, FrameworkError)

    # 三值语义都能表达（per_worker / existing / forbidden 不是二值）
    assert IsolationPolicy("shared", "forbidden", "shared").context == "forbidden"


def test_read_only_implies_no_context_cleanup():
    """``READ_ONLY`` **蕴含** ``cleanup_context=False``；不一致立刻报错。

    让 ``Mutability`` 作源、不要在 ``LifecyclePolicy`` 里再写一遍——
    两处都写就是同一个意思有两个事实源，迟早会不一致。
    """
    with pytest.raises(ConfigError) as info:
        _policy(Ownership.EXTERNAL, Mutability.READ_ONLY, cleanup_context=True)
    assert "READ_ONLY" in str(info.value)
    assert "cleanup_context" in str(info.value)

    # 一致的那一侧合法
    ok = _policy(Ownership.EXTERNAL, Mutability.READ_ONLY, close_browser=False, cleanup_context=False)
    assert ok.lifecycle.cleanup_context is False
    assert ok.owns_browser is False


def test_two_dimensions_cannot_be_merged():
    """**两个维度都必要**：反例都合理，而任一单维度都表达不出来。

    这是本模块存在的核心理由，因此用「四条组合都存在」来守护，
    而不是只断言 ``docker != attached``。
    """
    # docker 与 attached 的 ownership 相同、mutability 不同 → 合并就丢了信息
    docker = _policy(Ownership.EXTERNAL, Mutability.CONTEXT_ONLY, close_browser=False)
    attached = _policy(
        Ownership.EXTERNAL, Mutability.READ_ONLY, close_browser=False, cleanup_context=False
    )
    assert docker.ownership is attached.ownership
    assert docker.mutability is not attached.mutability

    # 两个反例（单维度表达不出来）
    ours_read_only = _policy(Ownership.OURS, Mutability.READ_ONLY, cleanup_context=False)
    assert ours_read_only.owns_browser is True
    assert ours_read_only.mutability is Mutability.READ_ONLY

    external_full = _policy(Ownership.EXTERNAL, Mutability.FULL)
    assert external_full.owns_browser is False
    assert external_full.mutability is Mutability.FULL

    # 四条组合互不相同（枚举确实被用满）
    assert len({(p.ownership, p.mutability) for p in
                (docker, attached, ours_read_only, external_full)}) == 4


def test_policy_is_frozen_and_hashable_in_shape():
    """配置只能派生、不能原地改写：Policy 与既有的三个 options 一样是 frozen 的。"""
    policy = _policy()
    with pytest.raises(dataclasses.FrozenInstanceError):
        policy.ownership = Ownership.EXTERNAL  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        policy.isolation.browser = "shared"  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        policy.lifecycle.close_browser = False  # type: ignore[misc]

    # 相等性按值（可比较、可放进集合去重），不是按身份
    assert _policy() == _policy()
    assert _policy() != _policy(mutability=Mutability.CONTEXT_ONLY)
