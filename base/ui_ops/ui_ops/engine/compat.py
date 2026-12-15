"""版本垫片：声明验证过的引擎版本区间，并把**实测组合**铆钉成硬约束。

设计依据：``doc/tasks/phase-2-engine.md`` 任务 2.10 与风险表「版本区间定得过紧 → 换环境即报错」，
以及 ``doc/architecture/07-launch-profiles.md`` §13.6（**R8 反向铆钉**）。

**为什么有下限**：本框架用到的引擎能力有一批是逐步补齐的——strict 模式、
``expect`` 断言族、``context.expect_event``、``Download`` / ``Dialog`` 事件、
``Locator.count`` 的批量语义。低于下限时不是「某些用例失败」，
而是「框架的语义保证不成立」，因此**硬失败**比让它跑起来更便宜。

**R8：为什么上限从「只发 warning」改成了硬失败**
（这一条**取代**了本模块原来的决定，理由是新发现的一个未铆钉接头）：

原来的理由是「高版本通常向后兼容，硬失败会把维护成本推给使用者」。
那个理由**对官方浏览器路径成立**，但一旦用上**独立二进制**（``stealth`` 档位的
CloakBrowser 二进制）就不再成立，因为那时约束的不是「Playwright 自己」，
而是 **Playwright 驱动 × 那个 Chromium 构建** 的组合：

.. code-block:: text

    pyproject.toml   playwright==1.62.0            ← 我们钉住了
    cloakbrowser     playwright>=1.40              ← 上界**敞开**
    CHROMIUM_VERSION 146.0.7680.177.5              ← 它自己钉的二进制

**单独看任何一端都看不出「这个组合有没有验过」**：
Playwright 1.62 自带的 Chromium（151）与 146 相差很远，我们是靠
``launch(executable_path=…)`` 直接拉起那个二进制的（实测可行），
但「可行」这件事**只在我们实测过的那一对版本上成立**。
被拖到别的版本时，原来那条 warning 会静默放行 —— 而回归不会自己跑。

因此现在：**已安装版本必须恰好是 :data:`REQUIRED_VERSION`**，
不一致时给出确切的一条修复命令；并且把
:data:`TESTED_PAIRS`（一组「Playwright × 浏览器来源」的**带证据**记录）作为
**一处事实**记下来，让「我们验过哪些组合」可查、可报、可在替换后被发现。

:func:`check` 的**区间**语义保留（它是「这个版本在支持区间内吗」的公共问答，
仍然只对下限硬失败），但**引擎的启动关卡**走 :func:`check_pinned`。
"""

from __future__ import annotations

import re
import warnings
from dataclasses import dataclass
from typing import Optional

from ..errors import EngineError


@dataclass(frozen=True)
class TestedPair:
    """一对**实测过**的「Playwright × 浏览器来源」组合。

    :param playwright: 实测时用的 Playwright 版本
    :param chromium: **独立二进制**的 Chromium 版本；``None`` = 用 Playwright 自带的
    :param cloakbrowser: 实测时用的 **cloakbrowser 包**版本；``None`` = 这条路径没用到它
    :param evidence: 这一对是被什么证据验证的（没有证据的组合不该出现在表里）

    **为什么 ``cloakbrowser`` 是独立的一轴**（而不是写进 evidence 文字里）：
    那个包**不只是下载器** —— :mod:`ui_ops.engine.backend` 实测依赖它的多个私有面
    （``config.get_chromium_version()``、``download._download_and_extract(version=)``、
    ``binary_info()`` 的字段形状）。**包版本变了，这些面的形状就可能变**，
    而写在散文里的版本号既不会被机械核对、也不会在报错信息里出现。

    它同时把 ``REMAINING_WORK.md`` §三 那条时效性风险
    （「本机 0.4.3，上游已有 0.5.10，换版本后必须重跑」）
    从**靠人记着**变成**机械可检**：包被升级而表没更新时，
    ``test_installed_cloakbrowser_matches_the_recorded_one`` 立刻变红。
    """

    playwright: str
    chromium: Optional[str]
    cloakbrowser: Optional[str]
    evidence: str

    def describe(self) -> str:
        source = self.chromium or "Playwright 自带浏览器"
        # 包版本只在**用到它**时出现：自带浏览器路径根本没碰那个包，
        # 写上去会让人以为它也有关系（与 `None` 而不是 `""` 是同一条判据）。
        package = f" + cloakbrowser {self.cloakbrowser}" if self.cloakbrowser else ""
        return f"Playwright {self.playwright} × {source}{package}（证据：{self.evidence}）"


#: 低于这个版本直接抛 :class:`EngineError`
MIN_VERSION: tuple[int, int, int] = (1, 30, 0)
#: 本项目**实际验证过**的最高版本（等于 pyproject 里钉住的版本）
TESTED_VERSION: tuple[int, int, int] = (1, 62, 0)
#: 本项目声明的依赖版本（与 pyproject 的 ``playwright==1.62.0`` 一致）
REQUIRED_VERSION: str = "1.62.0"

#: **实测过的组合**：``(Playwright 版本, Chromium 版本或 None, 证据)``。
#:
#: ``chromium=None`` 表示「用 Playwright 自带的浏览器」；否则是**独立二进制**
#: 的 Chromium 版本。
#:
#: ⚠️ **这是记录，不是愿望** —— 每一项都必须有对应的实测证据，否则就是自欺。
#: 本表在 R8 落地时**修正过一次错误**，值得写下来：
#: 第一版把「Playwright 1.48.0 × Chromium 146.0.7680.177.5」写成实测组合，
#: 而实际上**那一对从来没跑过** ——
#: 独立二进制的全部探针都跑在 ``D:\miniconda3`` 那侧（``playwright==1.56.0``），
#: 因为 ``cloakbrowser`` 只装在那里；项目 ``.venv``（1.48.0）跑的是官方自带浏览器，
#: **没碰过独立二进制**。两个事实各自为真，但把它们拼成一对就是假的。
TESTED_PAIRS: tuple[TestedPair, ...] = (
    # ── 自带浏览器这一轴**只保留一条**（= 当前 REQUIRED_VERSION）──
    # test_tested_pairs_are_internally_consistent 机械守护这一点：留成多条会让
    # 「我们现在到底跑在哪一版上」变得不可回答。历史不写在这里。
    TestedPair(
        playwright="1.62.0",
        chromium=None,
        cloakbrowser=None,  # 自带浏览器路径**没碰** cloakbrowser 包
        evidence=(
            "全量回归 base/ui_ops/tests + base/playwright_ops/tests 通过"
            "（1.62 自带 chromium-1234 / Chrome 151.0.7922.34；2026-09-14 升级）"
        ),
    ),
    TestedPair(
        playwright="1.62.0",
        chromium="146.0.7680.177.5",
        cloakbrowser="0.5.10",
        evidence=(
            "probes/ 全部探针在 0.5.10 上重跑（2026-09-19 升级，逐条复现 0.4.3 的结论）："
            "四组对照 C1=C2=C3≠C4 且**八项独有指纹逐字相同**（真 NVIDIA GPU / plugins=5 / webdriver gone）；"
            "路线 A 可行 + 同驱动并发 2 实例；_probe_coexist ×5 = 4 失败 + 串行 OK 且错误文本逐字相同；"
            "生命周期按**基线差**回收（12→18→12）、pw.stop() 幂等；humanize 四项契约全破；"
            "PID 泄漏 0；binary_info() 零 httpx 请求。全量回归 664 passed（唯一失败的是"
            "「包版本≠表里记录」那条守护本身，更新本表后转绿）"
        ),
    ),
    TestedPair(
        playwright="1.62.0",
        chromium="146.0.7680.177.5",
        cloakbrowser="0.4.3",
        evidence=(
            "probes/ 全部探针在项目 .venv 上以 1.62.0 重跑（2026-09-14 升级，10/10 复现记录的判定）："
            "路线 A 可行 + 同一驱动并发 2 实例 + 真 GPU；"
            "_probe_coexist ×5 = 4 失败 + 串行 OK，且错误文本与 1.48/1.56 两侧**逐字相同**；"
            "生命周期收尾 6→0 与 pw.stop() 幂等；humanize 四项契约；PID 泄漏基线 6→12→6 已回收"
        ),
    ),
    TestedPair(
        playwright="1.48.0",
        chromium="146.0.7680.177.5",
        cloakbrowser="0.4.3",
        evidence=(
            "probes/ 全部探针在项目 .venv 上重跑（§13.6.6 的 B 路线补齐）："
            "路线 A 可行 + 并发 2 实例 + 真 GPU、四组对照 C1=C2=C3≠C4、"
            "生命周期 6→0 与 pw.stop() 幂等、humanize 四项契约、共存错误文本逐字相同"
        ),
    ),
    TestedPair(
        playwright="1.56.0",
        chromium="146.0.7680.177.5",
        cloakbrowser="0.4.3",
        evidence="probes/ 全部独立二进制探针（原 R5 证据，跑在装了 cloakbrowser 的另一个解释器上）",
    ),
)



#: 版本号解析：取前导的数字段，忽略 ``b1`` / ``dev1`` / ``+local`` 这类后缀。
#: 这里刻意放**字符串**而不是 ``re.compile`` 的结果：架构测试把模块级的 ``re.Pattern``
#: 判成「可变全局」（它不在白名单类型里），而 ``re`` 模块自己带编译缓存，
#: 用字符串没有性能损失也没有规则例外（实测细节见 ``PHASE2_FINDINGS.md``）。
_VERSION_PATTERN = r"^(\d+)\.(\d+)(?:\.(\d+))?"


def parse(text: str) -> tuple[int, int, int]:
    """把版本字符串解析成三元组；解析不了时抛 :class:`EngineError`（不猜）。"""
    match = re.match(_VERSION_PATTERN, str(text).strip())
    if match is None:
        raise EngineError(f"无法解析引擎版本号：{text!r}（期望形如 1.48.0）")
    major, minor, patch = match.groups()
    return (int(major), int(minor), int(patch or 0))


def installed_version() -> Optional[str]:
    """已安装的引擎版本；查不到时返回 ``None``（例如源码树里直接跑）。"""
    try:
        from importlib.metadata import version

        return str(version("playwright"))
    except Exception:  # noqa: BLE001 - 元数据缺失不是致命问题，交给调用方决定
        return None


def installed_cloakbrowser_version() -> Optional[str]:
    """已安装的 **cloakbrowser 包**版本；未安装或读不到时返回 ``None``。

    **为什么需要单独一个函数**：那个包是**可选依赖**（只在 ``stealth`` 档位用），
    未安装是合法状态，不能因此报错。但一旦装了，它的版本就是
    :data:`TESTED_PAIRS` 里必须记录的一轴（见 :class:`TestedPair` 的说明）。

    读的是**真实元数据**（``importlib.metadata``），不是模块属性——
    元数据是发行版的事实，而 ``__version__`` 是包自己声明的，两者可能不一致。
    元数据缺失时回落到 ``__version__``（实测该属性存在，但只有装好才读得到）。
    """
    try:
        from importlib.metadata import version

        return str(version("cloakbrowser"))
    except Exception:  # noqa: BLE001 - 未安装是合法状态
        pass
    try:  # 回落：元数据被裁剪的环境里读包自己的声明
        import cloakbrowser

        raw = getattr(cloakbrowser, "__version__", None)
        return str(raw) if raw else None
    except Exception:  # noqa: BLE001
        return None


def check(version: Optional[str] = None) -> Optional[tuple[int, int, int]]:
    """检查版本；返回解析结果（查不到版本时返回 ``None``）。

    :param version: 显式指定版本（测试与诊断用）；``None`` 时读已安装版本
    :raises EngineError: 低于 :data:`MIN_VERSION`
    :raises UserWarning: 高于 :data:`TESTED_VERSION`（发出的是一条 warning，不抛异常）
    """
    text = version if version is not None else installed_version()
    if text is None:
        return None
    parsed = parse(text)
    if parsed < MIN_VERSION:
        raise EngineError(
            f"引擎版本过低：{text}（本框架要求 >= "
            f"{'.'.join(str(part) for part in MIN_VERSION)}）；"
            f"请升级依赖后重试，本项目已验证的版本是 {REQUIRED_VERSION}"
        )
    if parsed > TESTED_VERSION:
        warnings.warn(
            f"引擎版本 {text} 高于本框架已验证的 "
            f"{'.'.join(str(part) for part in TESTED_VERSION)}："
            f"大概率兼容，但请跑一遍回归；已知不兼容的低版本会被硬拒绝，高版本只发这条提示",
            UserWarning,
            stacklevel=2,
        )
    return parsed


def repair_command() -> str:
    """把引擎装回钉住版本的**确切**命令（报错信息与 CI 提示共用同一份，不各写一遍）。"""
    return f"pip install playwright=={REQUIRED_VERSION}"


def check_pinned(version: Optional[str] = None) -> Optional[tuple[int, int, int]]:
    """**铆钉**检查：已安装版本必须**恰好**是 :data:`REQUIRED_VERSION`。

    与 :func:`check` 的分工：

    ==================  ==========================  ==================================
    函数                语义                        超上限时
    ==================  ==========================  ==================================
    ``check()``         「在支持区间内吗」            warning（区间语义不变）
    ``check_pinned()``  「就是我们验过的那一版吗」    **硬失败**（R8 铆钉）
    ==================  ==========================  ==================================

    :raises EngineError: 版本不等于 :data:`REQUIRED_VERSION`（过高过低都算），
        消息里带上确切的修复命令与实测组合
    """
    text = version if version is not None else installed_version()
    if text is None:
        # 拿不到元数据时**不阻断**：源码树里直接跑、或元数据被裁剪的环境，
        # 会在后面的 import 处更准确地失败。这个判断本身不该变成新的失败点。
        return None
    parsed = parse(text)
    required = parse(REQUIRED_VERSION)
    if parsed != required:
        direction = "高于" if parsed > required else "低于"
        pairs = "\n".join(f"    - {pair.describe()}" for pair in TESTED_PAIRS)
        raise EngineError(
            f"引擎版本不是本项目铆钉的那一版：已安装 {text}，{direction} "
            f"{REQUIRED_VERSION}。\n"
            f"  已实测的组合（**不同浏览器来源各自验过不同的 Playwright 版本**）：\n{pairs}\n"
            f"  修复：{repair_command()}\n"
            f"  若你确实要升级，请升级后跑一遍全量回归，并把 "
            f"REQUIRED_VERSION / TESTED_VERSION / TESTED_PAIRS 一起更新"
            f"（三者在 ui_ops/engine/compat.py 一处）"
        )
    return parsed


def pairing_gap(playwright: Optional[str], chromium: Optional[str]) -> Optional[str]:
    """``(Playwright 版本, 浏览器来源)`` 这一对**在实测表里吗**？

    不在就返回一段说明（含**已有证据的两对**），在、或信息不足时返回 ``None``。

    **为什么是「在不在表里」而不是「等不等于某个常量」**：
    真实情况是**不同的浏览器来源各自在各自的 Playwright 上验过**
    （自带浏览器当前是 1.62.0，而独立二进制**历史上**验过 1.48.0 / 1.56.0 / 1.62.0），
    用一个常量表达会逼着我们把其中一半说成假的 —— 上一版就是这么错的。

    :param chromium: 独立二进制的 Chromium 版本；``None`` = 用自带的浏览器
    """
    if not playwright:
        return None  # 信息不足不算不一致（那会造出假报警）
    tested = tuple(
        pair for pair in TESTED_PAIRS if pair.chromium == chromium
    )
    if any(pair.playwright == playwright for pair in tested):
        return None

    source = chromium or "Playwright 自带浏览器"
    known = "；".join(pair.describe() for pair in tested) or "（这一来源没有任何实测记录）"
    return (
        f"组合 Playwright {playwright} × {source} **没有实测记录**。\n"
        f"  这一来源实测过的是：{known}\n"
        f"  版本组合只能靠实测 —— Playwright 保证的是它与**自带** Chromium 的兼容，"
        f"不是与一个外部构建的兼容（CDP 是有版本的协议）。\n"
        f"  要么换回实测过的版本，要么补齐证据：跑一遍相关探针与全量回归，"
        f"然后把新的一对加进 ui_ops/engine/compat.py 的 TESTED_PAIRS"
    )


def pairing_mismatch(chromium: Optional[str]) -> Optional[str]:
    """给定**实际会用到**的 Chromium 版本，核对它是否偏离了任一实测过的组合。

    ⚠️ 这是给「只有 Chromium 信息、不知道 Playwright 版本」的场景用的粗判，
    会**偏保守**：只要该 Chromium 出现在任何一对里就不报。
    要精确判定请用 :func:`pairing_gap`（它同时看 Playwright 版本）。
    """
    if not chromium:
        return None
    if any(pair.chromium == chromium for pair in TESTED_PAIRS):
        return None
    expected = sorted({pair.chromium for pair in TESTED_PAIRS if pair.chromium})
    return (
        f"独立二进制的 Chromium 版本是 {chromium}，而实测过的只有 {expected}；"
        f"这个组合没有被验证过 —— 反检测收益来自那个二进制，版本一变收益的前提就变了"
    )



def ensure_supported(version: Optional[str] = None) -> Optional[tuple[int, int, int]]:
    """**启动前的版本关卡**（:class:`~ui_ops.engine.engine.Engine` 调用它）。

    R8 起走**铆钉**语义（:func:`check_pinned`）而不是区间语义：
    环境与声明不一致时必须失败并给出修复命令，而不是发一条会被忽略的 warning。
    """
    return check_pinned(version)


def describe() -> str:
    """一行版本事实（日志与报告用）——**含已实测的组合**，否则这一行看不出关键约束。"""
    installed = installed_version()
    bound = "-".join(str(part) for part in TESTED_VERSION)
    pairs = "；".join(
        f"{pair.playwright}×{pair.chromium or '自带'}"
        + (f"(cb {pair.cloakbrowser})" if pair.cloakbrowser else "")
        for pair in TESTED_PAIRS
    )
    # cloakbrowser 是可选依赖：装了就说出版本（它是独立二进制路径上的前提），
    # 没装就不提（自带浏览器路径根本没用到那个包）。
    package = installed_cloakbrowser_version()
    suffix = f"；cloakbrowser {package}" if package else ""
    if installed is None:
        return (
            f"引擎版本未知（未安装元数据）；本框架依赖 {REQUIRED_VERSION}，"
            f"已验证至 {bound}；已实测组合：{pairs}{suffix}"
        )
    return (
        f"引擎版本 {installed}；本框架依赖 {REQUIRED_VERSION}，已验证至 {bound}；"
        f"已实测组合：{pairs}{suffix}"
    )


__all__ = [
    "MIN_VERSION",
    "REQUIRED_VERSION",
    "TESTED_PAIRS",
    "TESTED_VERSION",
    "TestedPair",
    "check",
    "check_pinned",
    "describe",
    "ensure_supported",
    "installed_cloakbrowser_version",
    "installed_version",
    "pairing_gap",
    "pairing_mismatch",
    "parse",
    "repair_command",
]
