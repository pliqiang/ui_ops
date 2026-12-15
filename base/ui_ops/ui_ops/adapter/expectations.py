"""断言原语：全包唯一调用 Playwright ``expect()`` 的地方。

设计依据：``doc/architecture/03-core-concepts.md`` 第六节（Check）。

框架**不发明新词汇**：``check(el).to_be_visible()`` 与 ``expect(locator).to_be_visible()``
一一对应，官方文档可直接迁移。这一层的增量价值只有三件事：

1. 失败从 ``AssertionError`` 升级为 :class:`~ui_ops.errors.ExpectationError`
   （携带 selector / url / matches / 业务描述，Phase 4 再挂证据包）；
2. 超时单位仍是秒，换算只在 :func:`~ui_ops.adapter.translate.ms` 发生一次；
3. 引擎异常照旧翻译（``raise ... from err``），保留原始异常。
"""

from __future__ import annotations

from types import MappingProxyType
from typing import Any, Mapping, Optional

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import expect

from ..errors import ConfigError, ExpectationError
from .translate import OpContext, ms, translate

#: 本阶段实现的 ``expect`` 方法子集（元组不可变，避免模块级可变全局）
#:
#: 注意这里**没有** ``to_be_detached``：Playwright 的 ``expect`` 并没有这个名字
#: （03 篇文档把它列进了方法表，实测不存在）。等价的写法是 ``not_to_be_attached()``。
#:
#: **2026-09-19 大幅补齐否定形**：此前只有 20 个（Playwright 有 52 个 Locator 级 +
#: 6 个 Page 级），导致「断言某东西不存在 / 不包含」只能绕道或写裸 ``assert``。
#: 现补齐到 48 个，**每个名字都逐个 ``hasattr`` 核实过真实存在**（不自造词汇）。
#: 仍未收录的 10 个及理由见 :data:`NOT_YET_SUPPORTED`。
SUPPORTED: tuple[str, ...] = (
    # ── 存在与可见性 ──
    "to_be_visible",
    "not_to_be_visible",
    "to_be_hidden",
    "not_to_be_hidden",
    "to_be_attached",
    "not_to_be_attached",
    "to_be_focused",
    "not_to_be_focused",
    "to_be_in_viewport",
    "not_to_be_in_viewport",
    "to_be_empty",
    "not_to_be_empty",
    # ── 文本与值 ──
    "to_have_text",
    "not_to_have_text",
    "to_contain_text",
    "not_to_contain_text",
    "to_have_value",
    "not_to_have_value",
    "to_have_values",
    "not_to_have_values",
    "to_have_count",
    "not_to_have_count",
    # ── 属性与状态 ──
    "to_have_attribute",
    "not_to_have_attribute",
    "to_have_js_property",
    "not_to_have_js_property",
    "to_have_class",
    "not_to_have_class",
    "to_contain_class",
    "not_to_contain_class",
    "to_have_css",
    "not_to_have_css",
    "to_have_id",
    "not_to_have_id",
    "to_have_role",
    "not_to_have_role",
    "to_be_enabled",
    "not_to_be_enabled",
    "to_be_disabled",
    "not_to_be_disabled",
    "to_be_checked",
    "not_to_be_checked",
    "to_be_editable",
    "not_to_be_editable",
    # ── 无障碍 ──
    "to_have_accessible_name",
    "not_to_have_accessible_name",
    "to_have_accessible_description",
    "not_to_have_accessible_description",
    "to_have_accessible_error_message",
    "not_to_have_accessible_error_message",
    # ── 页面级 ──
    "to_have_title",
    "to_have_url",
    "not_to_have_title",
    "not_to_have_url",
)

#: Playwright 有、我们**故意还没收**的方法（附理由）。
#:
#: 显式登记的理由：守卫此前只断言「``Check`` 是 ``expect`` 的**子集**」，
#: 因此**缺口它检测不到**——漏了 36 个也一直是绿的。
#: 现在 `test_check.py` 改成「子集 + 未收录项必须在此登记」，
#: 于是 Playwright 升级带来新方法时，守卫会**变红并要求你二选一**：
#: 实现它，或在这里写下不收的理由。
#:
#: **为什么是 ``MappingProxyType`` 而不是普通 dict**：架构测试
#: `test_no_module_level_mutable_state` 禁止模块级可变容器（多 worker / 多配置
#: 共存时会被互相改写）。只读视图既满足这条硬约束，又保持按名字查理由的用法。
NOT_YET_SUPPORTED: Mapping[str, str] = MappingProxyType({
    # 快照测试是另一套范式（与断言测试分工不同），需要先决定快照存哪、怎么更新
    "to_match_aria_snapshot": "ARIA 快照测试范式，未决定快照存储与更新策略（07 §八 N2）",
    "not_to_match_aria_snapshot": "同上",
})


def apply(
    target: Any,
    method: str,
    *args: Any,
    ctx: OpContext,
    timeout: Optional[float] = None,
    desc: Optional[str] = None,
    **kwargs: Any,
) -> None:
    """在 ``target``（原生 Locator 或 Page）上执行一次 ``expect`` 断言。

    :param method: 必须是 Playwright ``expect`` 的既有方法名（见 :data:`SUPPORTED`）
    :param ctx: 出错的上下文（selector / url / matches / frame_chain）
    :param desc: 业务描述，进失败消息
    """
    if method not in SUPPORTED:
        raise ConfigError(f"{method!r} 不在本阶段支持的 expect 方法子集内：{list(SUPPORTED)}")

    api = expect(target)
    fn = getattr(api, method, None)
    if fn is None:
        raise ConfigError(f"Playwright expect 不提供 {method!r}")

    try:
        fn(*args, timeout=ms(timeout), **kwargs)
    except AssertionError as err:
        raise _failure(method, args, err, ctx, desc) from err
    except PlaywrightError as err:
        raise translate(err, ctx) from err


def _failure(
    method: str,
    args: tuple[Any, ...],
    err: AssertionError,
    ctx: OpContext,
    desc: Optional[str],
) -> ExpectationError:
    """把引擎的 ``AssertionError`` 包装成带上下文的框架异常。"""
    expectation = method.replace("to_", "").replace("_", " ")
    if args:
        expectation = f"{expectation} {args[0]!r}"
    subject = desc or ctx.selector or "目标"
    first_line = str(err).splitlines()[0] if str(err) else ""
    return ExpectationError(
        f"断言失败：期望「{subject}」{expectation}；{first_line}".rstrip("；"),
        selector=ctx.selector,
        matches=ctx.matches,
        url=ctx.url,
        frame_chain=ctx.frame_chain,
        expectation=method,
    )
