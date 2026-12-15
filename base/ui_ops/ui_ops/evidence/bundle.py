"""``EvidenceBundle``：失败现场的一组材料（纯数据，可序列化）。

设计依据：``doc/architecture/05-lifecycle-and-scope.md`` 第三节「EvidenceBundle 内容」。

八类材料一一对应（文档表格 → 本模块字段）：

==================  ============================================================
文档要求              字段
==================  ============================================================
失败页截图            :attr:`EvidenceBundle.screenshot`（PNG 字节）
DOM 快照              :attr:`EvidenceBundle.dom`
定位器解析结果        :attr:`EvidenceBundle.resolution`（匹配数 + 文本片段）
活动页信息            :attr:`EvidenceBundle.page`（URL / 标题 / 标签列表）
最近网络请求尾部      :attr:`EvidenceBundle.network_tail`
身份与作用域          :attr:`EvidenceBundle.identity` / :attr:`scope_owner` / :attr:`test_id`
步骤栈                :attr:`EvidenceBundle.steps`
版本事实              :attr:`EvidenceBundle.engine`（引擎 / 档位 / **实际浏览器构建**）
==================  ============================================================

三条刻意的设计：

1. **全部字段可省略**：取证是**尽力而为**的（某个页面已经关掉、后端不支持截图、
   根本没开网络记录），因此每一项都有默认值，缺失用 ``None`` / 空元组表达，
   *不会*因为「证据不全」而让取证本身失败；
2. **frozen**：证据是事实快照，取证之后不该再被改写（与 ``engine/events.py`` 的事件同一约定）；
3. **不含任何引擎对象**：截图是字节、DOM 是字符串、网络条目是纯数据——
   因此证据包可以直接进 JSON、进报告、跨进程传。
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .reporter import MIME_HTML, MIME_JSON, MIME_PNG, MIME_TEXT

__all__ = [
    "EngineInfo",
    "LocatorResolution",
    "PageInfo",
    "NetworkEntry",
    "EvidenceBundle",
]


@dataclass(frozen=True)
class LocatorResolution:
    """失败时该定位表达式的解析结果（「当时匹配到几个、都是什么文本」）。"""

    #: 整条解析链的可读文本（``css=#rows >> nth(0)``）
    selector: str
    #: 人类可读描述（显式 desc → 属性名 → 选择器文本）
    desc: str = ""
    #: 匹配到的元素个数；数不出来时为 ``None``
    matches: Optional[int] = None
    #: 前几个匹配元素的可见文本片段（默认取前 5 个）
    samples: Tuple[str, ...] = ()
    #: **iframe 链**（从页面根算起，空表示元素在页面根上）。
    #: 失败时「元素在第几层 iframe 里」是排查的第一手信息：
    #: 同样的定位器在页面根与在 iframe 里是完全不同的问题。
    frame_chain: Tuple[str, ...] = ()
    #: 解析本身的失败原因（
    #: 「数不出来 / 取不到文本」时记在这里，不影响其余证据）
    error: Optional[str] = None

    def describe(self) -> str:
        """一行可读描述。"""
        count = "未知" if self.matches is None else str(self.matches)
        text = f"；样本 {list(self.samples)}" if self.samples else ""
        frame = f"；iframe 链 {list(self.frame_chain)}" if self.frame_chain else ""
        error = f"；解析失败：{self.error}" if self.error else ""
        return f"{self.desc or self.selector} → 匹配 {count} 个{frame}{text}{error}"

    def as_dict(self) -> Dict[str, Any]:
        """JSON 友好字典。"""
        return {
            "selector": self.selector,
            "desc": self.desc,
            "matches": self.matches,
            "samples": list(self.samples),
            "frame_chain": list(self.frame_chain),
            "error": self.error,
        }


@dataclass(frozen=True)
class PageInfo:
    """失败发生时的活动页信息。"""

    url: str = ""
    title: str = ""
    #: 本作用域全部存活页面的 URL（多标签场景：一眼看出失败时开着的标签）
    tabs: Tuple[str, ...] = ()
    #: **取证时使用的那一页**在 :attr:`tabs` 里的下标（对不上时为 ``None``）。
    #: 正常情况下它就是「失败发生时处于活动状态的那一页」——``check`` 总是把
    #: 失败发生的那一页显式交给采集器（见 :meth:`ui_ops.ui.element.Element._expect_target`），
    #: 而 Element 又总是解析作用域的当前页，因此两者一致；
    #: 只有在调用方显式指定了**非活动页**时（例如「后台标签上的失败」）才会不同，
    #: 那时这个下标跟着**失败页**走，这正是排查时想知道的那一页。
    active_index: Optional[int] = None
    #: 读取失败的原因（页面已被关闭等）
    error: Optional[str] = None

    def describe(self) -> str:
        """一行可读描述。"""
        active = f"[{self.active_index}]" if self.active_index is not None else ""
        return f"{active}{self.url or '<未知>'}（{self.title or '无标题'}），共 {len(self.tabs)} 个标签"

    def as_dict(self) -> Dict[str, Any]:
        """JSON 友好字典。"""
        return {
            "url": self.url,
            "title": self.title,
            "tabs": list(self.tabs),
            "active_index": self.active_index,
            "error": self.error,
        }


@dataclass(frozen=True)
class NetworkEntry:
    """最近网络请求尾部的一条（引擎记录的**归一化**副本）。"""

    method: str = ""
    url: str = ""
    status: Optional[int] = None
    resource_type: str = ""
    #: 请求失败的原因（成功请求为空串）
    failure: str = ""
    #: 发起该请求的页面 URL（多标签下判断「这一条是哪一页发的」）
    page_url: str = ""

    def describe(self) -> str:
        """一行可读描述。"""
        status = self.status if self.status is not None else ("失败" if self.failure else "—")
        return f"{self.method} {self.url} → {status}{('（' + self.failure + '）') if self.failure else ''}"

    def as_dict(self) -> Dict[str, Any]:
        """JSON 友好字典。"""
        return {
            "method": self.method,
            "url": self.url,
            "status": self.status,
            "resource_type": self.resource_type,
            "failure": self.failure,
            "page_url": self.page_url,
        }


@dataclass(frozen=True)
class EngineInfo:
    """取证时的**版本事实**：引擎 / 档位 / **实际启动的浏览器构建**。

    **为什么它属于证据包**（``CLOAKBROWSER_API_REVIEW.md`` P11-④）：反检测的收益
    100% 来自 CloakBrowser 那个独立二进制，而它**会自己后台升版本**
    （``07`` 决策 C10 / 该文 §12.7.1：``binary_info()['version']`` 是「漂移后」的值）。
    因此一次失败现场若不知道「当时跑的是哪个构建」，
    事后**无法判断当初那些实测结论还成不成立**。

    :param playwright: 引擎版本（``importlib.metadata`` 读，纯读）
    :param required: 本项目**铆住并实测过**的那一版（``compat.REQUIRED_VERSION``）
    :param browser: **实际启动的浏览器构建**（漂移后这里就是漂移后的值）
    :param cloakbrowser: **cloakbrowser 包**版本（``importlib.metadata`` 读）；
        自带浏览器路径下为空串（那条路没用到这个包）
    :param profile: 启动档位名（``stealth`` / ``docker`` …；没走档位时为空串）
    :param strategy: 连接策略名（``launch`` / ``cdp`` / ``ws`` / ``persistent``）
    :param pairing_gap: 「Playwright × 浏览器来源」这一对**有没有实测记录**；
        空串 = 在记录里（R8 反向铆钉）

    **为什么 ``cloakbrowser`` 也要记**：那个包不只是下载器 ——
    ``backend`` 依赖它的多个私有面（``config.get_chromium_version()``、
    ``download._download_and_extract(version=)``、``binary_info()`` 的字段形状）。
    **包版本变了，这些面的形状就可能变**，于是「当时的实测结论还成不成立」
    同样取决于它。只记 Chromium 构建版本会漏掉这一半。

    刻意**不提供** ``drifted`` 之类的派生量：二进制该跟哪个版本比是 backend 的知识
    （只有 ``CloakBrowserBackend.version_status()`` 同时握有钉住与生效两端），
    证据层复制那份判断只会造出第二个事实源。
    """

    playwright: str = ""
    required: str = ""
    browser: str = ""
    cloakbrowser: str = ""
    profile: str = ""
    strategy: str = ""
    pairing_gap: str = ""

    def describe(self) -> str:
        """一行可读描述。"""
        parts = [
            f"Playwright {self.playwright or '<未知>'}",
            f"浏览器 {self.browser or '<未启动>'}",
        ]
        if self.cloakbrowser:
            parts.append(f"cloakbrowser {self.cloakbrowser}")
        if self.required and self.required != self.playwright:
            parts.append(f"（本项目铆住 {self.required}）")
        if self.profile:
            parts.append(f"档位 {self.profile}")
        if self.strategy:
            parts.append(f"策略 {self.strategy}")
        return "，".join(parts)

    def as_dict(self) -> Dict[str, Any]:
        """JSON 友好字典。"""
        return {
            "playwright": self.playwright,
            "required": self.required,
            "browser": self.browser,
            "cloakbrowser": self.cloakbrowser,
            "profile": self.profile,
            "strategy": self.strategy,
            "pairing_gap": self.pairing_gap,
        }


@dataclass(frozen=True)
class EvidenceBundle:
    """一次取证的结果。

    :param reason: 为什么取证（``"check 失败"`` / ``"manual"`` …）——必填，
        与 ``settle(desc=)`` / ``pause(reason=)`` 同一条纪律：不问「为什么」的取证等于噪声
    :param captured_at: 取证时刻（``time.time()``，便于与日志对齐）
    :param warnings: 取证过程中**单项失败**的记录（取证不中断，但要留下痕迹）
    """

    reason: str
    captured_at: float = field(default_factory=time.time)
    page: Optional[PageInfo] = None
    resolution: Optional[LocatorResolution] = None
    #: 取证时的版本事实（引擎 / 档位 / **实际浏览器构建**）；拿不到时为 ``None``
    #: 并往 :attr:`warnings` 记一条 —— 与其余各项同一条纪律（单项失败不中断）
    engine: Optional[EngineInfo] = None
    #: 失败页截图（PNG 字节）；页面不可截时保持 ``None``
    screenshot: Optional[bytes] = None
    #: 失败页 DOM（HTML 文本）
    dom: Optional[str] = None
    network_tail: Tuple[NetworkEntry, ...] = ()
    steps: Tuple[str, ...] = ()
    identity: Optional[str] = None
    scope_owner: str = ""
    #: pytest 用例标识（nodeid）；由调用方（Phase 5 的报告钩子）填入，默认空
    test_id: str = ""
    warnings: Tuple[str, ...] = ()
    #: 失败消息（``check`` 失败时是原始异常消息；手动取证时为空）
    message: str = ""

    # ── 呈现 ────────────────────────────────────────────────────────────────
    def summary(self) -> str:
        """一段可读的多行摘要（进日志、进报告步骤、也进 ``ExpectationError`` 消息）。"""
        lines: List[str] = [f"证据包（{self.reason}）"]
        if self.message:
            lines.append(f"  失败：{self.message}")
        if self.page is not None:
            lines.append(f"  页面：{self.page.describe()}")
        if self.resolution is not None:
            lines.append(f"  定位：{self.resolution.describe()}")
        if self.engine is not None:
            lines.append(f"  引擎：{self.engine.describe()}")
        if self.steps:
            lines.append("  步骤：" + " > ".join(self.steps))
        lines.append(f"  材料：截图={'有' if self.screenshot else '无'}，"
                     f"DOM={'有' if self.dom else '无'}，"
                     f"网络尾部={len(self.network_tail)} 条")
        if self.warnings:
            lines.append("  取证告警：" + "；".join(self.warnings))
        return "\n".join(lines)

    def attachments(self) -> Tuple[Tuple[str, Any, str], ...]:
        """按 ``(名字, 内容, mime)`` 给出全部可附加材料（顺序稳定，便于断言）。"""
        items: List[Tuple[str, Any, str]] = []
        if self.screenshot:
            items.append(("失败截图", self.screenshot, MIME_PNG))
        if self.dom:
            items.append(("失败页 DOM", self.dom, MIME_HTML))
        items.append(("证据摘要", self.summary(), MIME_TEXT))
        items.append(("证据包（JSON）", json.dumps(self.as_dict(), ensure_ascii=False, indent=2), MIME_JSON))
        return tuple(items)

    def as_dict(self) -> Dict[str, Any]:
        """JSON 友好字典（**不含二进制**：截图只留字节数）。"""
        return {
            "reason": self.reason,
            "message": self.message,
            "captured_at": self.captured_at,
            "identity": self.identity,
            "scope_owner": self.scope_owner,
            "test_id": self.test_id,
            "page": None if self.page is None else self.page.as_dict(),
            "resolution": None if self.resolution is None else self.resolution.as_dict(),
            "engine": None if self.engine is None else self.engine.as_dict(),
            "screenshot_bytes": len(self.screenshot) if self.screenshot else 0,
            "dom_chars": len(self.dom) if self.dom else 0,
            "network_tail": [item.as_dict() for item in self.network_tail],
            "steps": list(self.steps),
            "warnings": list(self.warnings),
        }

    def to_json(self) -> str:
        """序列化为 JSON 文本。"""
        return json.dumps(self.as_dict(), ensure_ascii=False, indent=2)

    def save(self, directory: Any, *, prefix: str = "evidence") -> Tuple[str, ...]:
        """把二进制/大块材料落盘；返回写出的文件路径（截图为空的项不写）。

        为什么需要它：报告后端不总是能收字节（例如只接受路径的第三方工具），
        而「先落盘再附加路径」是调用方的策略——本方法只提供**呈现**能力，不决定时机。
        """
        written: List[str] = []
        target_dir = Path(directory)
        target_dir.mkdir(parents=True, exist_ok=True)
        if self.screenshot:
            path = target_dir / f"{prefix}.png"
            path.write_bytes(self.screenshot)
            written.append(str(path))
        if self.dom:
            path = target_dir / f"{prefix}.html"
            path.write_text(self.dom, encoding="utf-8")
            written.append(str(path))
        path = target_dir / f"{prefix}.json"
        path.write_text(self.to_json(), encoding="utf-8")
        written.append(str(path))
        return tuple(written)

    def __repr__(self) -> str:  # noqa: D105 - 诊断用
        return (
            f"<EvidenceBundle {self.reason!r} page={self.page.url if self.page else None!r} "
            f"screenshot={bool(self.screenshot)} dom={bool(self.dom)} "
            f"network={len(self.network_tail)} steps={len(self.steps)}>"
        )
