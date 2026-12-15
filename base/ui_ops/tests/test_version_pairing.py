"""A 项 · 版本对照表补上 **cloakbrowser 包版本**这一轴。

**为什么需要**：`TESTED_PAIRS` 原本只有 ``(playwright, chromium)`` 两个维度，
记不住「实测时用的是哪个 cloakbrowser 包版本」。

这不是形式问题：``cloakbrowser`` 不只是下载器，`backend.py` 实测依赖它的**多个私有面**
（``config.get_chromium_version()`` / ``download._download_and_extract(version=)`` /
``binary_info()`` 的字段形状）。**包版本变了，这些面可能跟着变**——
而对照表上看不出「我验的是哪个包版本」。

`REMAINING_WORK.md` §三 那条时效性风险（本机 0.4.3，上游已有 0.5.10）正是这个缺口的后果：
表里没有包版本，所以「换版本后必须重跑」这件事**只能靠人记着**。

> **本项只做记录与守护**：加字段、加机械守护、进证据包。
> **它不会让那批反检测结论变得可信**——0.4.3 → 0.5.10 之间**必须重跑探针**，
> 那是不可跳过的工作（单独立项）。
"""

from __future__ import annotations

import dataclasses

import pytest

from ui_ops.engine import compat


# ══════════════════════════════════════════════════════════════════════════
# 一、字段存在且语义明确
# ══════════════════════════════════════════════════════════════════════════
def test_tested_pair_has_cloakbrowser_field():
    """`TestedPair` 必须记录 cloakbrowser **包版本**（第四个维度）。"""
    names = [f.name for f in dataclasses.fields(compat.TestedPair)]
    assert "cloakbrowser" in names, f"TestedPair 缺少 cloakbrowser 字段，实际：{names}"


def test_bundled_pairs_have_no_cloakbrowser_version():
    """用**自带浏览器**的组合不该有 cloakbrowser 版本（`None`）。

    `None` = 这条路径根本没碰 cloakbrowser 包。写成 ``""`` 会让
    「没用到」与「用了但版本未知」混为一谈。
    """
    bundled = [p for p in compat.TESTED_PAIRS if p.chromium is None]
    assert bundled, "应当至少有一条自带浏览器的记录"
    for pair in bundled:
        assert pair.cloakbrowser is None, (
            f"自带浏览器这一对不该有 cloakbrowser 版本，实际 {pair.cloakbrowser!r}"
        )


def test_independent_binary_pairs_record_cloakbrowser_version():
    """用**独立二进制**的组合必须写明 cloakbrowser 版本。

    **为什么强制**：正是这一轴决定了「那些私有面是什么形状」。
    留空等于回到「表里看不出验的是哪个包版本」的老问题。
    """
    independent = [p for p in compat.TESTED_PAIRS if p.chromium is not None]
    assert independent, "应当至少有一条独立二进制的记录"
    for pair in independent:
        assert pair.cloakbrowser, (
            f"{pair.playwright}×{pair.chromium} 这一对没写 cloakbrowser 版本；"
            f"独立二进制路径必须记录包版本（私有面的形状由它决定）"
        )
        # 包版本是三段式（0.4.3），不是 Chromium 那种五段式
        assert pair.cloakbrowser.count(".") == 2, (
            f"cloakbrowser 版本应为三段式（如 0.4.3），实际 {pair.cloakbrowser!r}"
        )


# ══════════════════════════════════════════════════════════════════════════
# 二、describe 要把包版本说出来（否则报错信息里看不到关键约束）
# ══════════════════════════════════════════════════════════════════════════
def test_describe_mentions_cloakbrowser_version():
    """`describe()` 必须带上包版本——它是「已实测组合」的唯一人类可读出口。"""
    independent = next(p for p in compat.TESTED_PAIRS if p.chromium is not None)
    text = independent.describe()
    assert independent.cloakbrowser in text, (
        f"describe() 应包含 cloakbrowser 版本，实际：{text}"
    )


def test_describe_does_not_mention_cloakbrowser_for_bundled():
    """自带浏览器那一对**不该**提 cloakbrowser（它根本没用到那个包）。"""
    bundled = next(p for p in compat.TESTED_PAIRS if p.chromium is None)
    assert "cloakbrowser" not in bundled.describe().lower()


# ══════════════════════════════════════════════════════════════════════════
# 三、机械守护：表里的包版本必须与「实际装的」一致（不一致就红）
# ══════════════════════════════════════════════════════════════════════════
def test_installed_cloakbrowser_matches_the_recorded_one():
    """**核心守护**：本机装的 cloakbrowser 包版本，必须等于表里为
    「当前 REQUIRED_VERSION × 独立二进制」记录的那个版本。

    这条把「换版本后必须重跑」从**靠人记着**变成**机械可检**：
    包被升级而表没更新时，它立刻变红，并在消息里说清要做什么。

    未安装 cloakbrowser 时跳过（可选依赖，不是所有环境都有）。
    """
    recorded = [
        p for p in compat.TESTED_PAIRS
        if p.chromium is not None and p.playwright == compat.REQUIRED_VERSION
    ]
    assert recorded, "应当有一条「当前 REQUIRED_VERSION × 独立二进制」的记录"
    expected = {p.cloakbrowser for p in recorded}

    installed = compat.installed_cloakbrowser_version()
    if installed is None:
        pytest.skip("本机没装 cloakbrowser（可选依赖）；该守护在有它的环境里生效")

    assert installed in expected, (
        f"本机 cloakbrowser 是 {installed}，而对照表里为 "
        f"Playwright {compat.REQUIRED_VERSION} × 独立二进制记录的是 {sorted(expected)}。\n"
        f"包版本一变，backend 依赖的那些私有面（get_chromium_version / "
        f"_download_and_extract / binary_info 字段形状）就可能变——\n"
        f"请重跑 probes/ 那批反检测探针，然后更新 TESTED_PAIRS 里的 cloakbrowser 版本"
        f"（见 doc/architecture/07-launch-profiles.md §九）。"
    )


def test_installed_cloakbrowser_version_reads_real_metadata():
    """`installed_cloakbrowser_version()` 读的是**真实元数据**，不是硬编码。

    未安装时返回 ``None``（可选依赖，不能因此报错）。
    """
    value = compat.installed_cloakbrowser_version()
    if value is None:
        pytest.skip("本机没装 cloakbrowser")
    # 必须是三段式版本号（与表里的格式一致）
    assert compat.parse(value) >= (0, 0, 0)
    assert value.count(".") == 2, f"应当是 0.4.3 这样的三段式，实际 {value!r}"


# ══════════════════════════════════════════════════════════════════════════
# 四、内部一致性（沿用既有守护的强度，扩展到新字段）
# ══════════════════════════════════════════════════════════════════════════
def test_pairs_are_internally_consistent_with_new_axis():
    """新字段不能破坏既有的内部一致性规则。"""
    # 自带浏览器这一轴只保留一条（= 当前 REQUIRED_VERSION）
    bundled = [p for p in compat.TESTED_PAIRS if p.chromium is None]
    assert len(bundled) == 1, f"自带浏览器只应保留一条，实际 {len(bundled)} 条"
    assert bundled[0].playwright == compat.REQUIRED_VERSION

    # (playwright, chromium, cloakbrowser) 三元组不得重复
    triples = [(p.playwright, p.chromium, p.cloakbrowser) for p in compat.TESTED_PAIRS]
    assert len(triples) == len(set(triples)), f"对照表里有重复的组合：{triples}"

    # 每条都要有证据
    for pair in compat.TESTED_PAIRS:
        assert pair.evidence.strip(), f"{pair.playwright} 这一对没写证据"
