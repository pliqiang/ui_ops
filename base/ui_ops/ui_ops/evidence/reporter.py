"""Reporter 协议与两个零依赖实现（``NullReporter`` / ``MemoryReporter``）。

设计依据：``doc/architecture/02-target-architecture.md`` 第四节（``evidence/reporter.py``）
与 ``doc/architecture/05-lifecycle-and-scope.md`` 第三节。

**为什么是协议而不是基类/单例**：旧包 ``playwright_utils/allure_tools.py`` 顶层
``import pytest`` + ``import allure``，于是「与业务无关的 Playwright 封装」在导入期就要求
测试框架与报告后端同时存在（见 01 篇 2.3 的依赖倒置结论）。这里把报告后端变成**可选适配器**：

* :class:`Reporter` 是结构化的（``Protocol``，运行时用不上继承）；
* :class:`NullReporter` 是**默认实现**，零依赖、零副作用——没有报告后端时框架照常工作；
* Allure 只是 ``evidence/adapters/allure.py`` 里的一个实现，**延迟 import**。

三个方法就是全部约定（任务 4.8）：

============  ==========================================================
方法           语义
============  ==========================================================
``step``      开一个报告步骤，返回**上下文管理器**；``with`` 块结束时步骤闭合
``attach``    附加一份材料（文本 / HTML / 图片字节 / JSON 字符串）
``fail``      报告一次失败（异常消息 + 可选的证据包）
============  ==========================================================

> 本模块**不认识** pytest、allure、Scope 与 EvidenceBundle：它只认「名字 + 内容 + mime」。
> 因此 ``import ui_ops`` 在不装 allure 的环境里照常工作（由子进程用例守护）。
"""

from __future__ import annotations

from typing import Any, ContextManager, List, Optional, Protocol, Tuple, runtime_checkable

#: 常用的 mime 常量（**不可变字符串**，不构成模块级可变全局）
MIME_TEXT = "text/plain"
MIME_HTML = "text/html"
MIME_PNG = "image/png"
MIME_JSON = "application/json"
#: Phase 5 起：录制产物也要经同一条协议附加（trace 是 zip，video 是 webm）
MIME_ZIP = "application/zip"
MIME_WEBM = "video/webm"

__all__ = [
    "Reporter",
    "NullReporter",
    "MemoryReporter",
    "attach_evidence",
    "MIME_TEXT",
    "MIME_HTML",
    "MIME_PNG",
    "MIME_JSON",
    "MIME_ZIP",
    "MIME_WEBM",
]


@runtime_checkable
class Reporter(Protocol):
    """报告后端协议（``step`` / ``attach`` / ``fail``）。

    实现方只需这三个方法；框架与使用方**都不依赖任何具体后端**。
    """

    def step(self, title: str) -> ContextManager[Any]:
        """开一个报告步骤；``with`` 块结束时闭合（嵌套即层级）。"""
        ...

    def attach(self, name: str, content: Any, *, mime: str = MIME_TEXT) -> None:
        """附加一份材料；``content`` 是 ``str`` 或 ``bytes``。"""

    def fail(self, message: str, *, evidence: Any = None) -> None:
        """报告一次失败；``evidence`` 通常是 :class:`~ui_ops.evidence.bundle.EvidenceBundle`。"""


class _NullStep:
    """空步骤的上下文管理器（不做任何事，也不吞异常）。"""

    def __enter__(self) -> "_NullStep":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        return False


class NullReporter:
    """**默认实现**：什么都不做。

    为什么需要它：「框架不依赖报告后端」这条必须有一个具体承载——没有它，
    ``View`` 的自动记步骤就要写成 ``if reporter is not None`` 满天飞。

    它**不是静默降级**：报告后端本来就是可选的，没有后端时「不产生报告」是正确行为，
    而「假装产生了报告」才是错的。真正的降级（``allure`` 装了却没装全 / 导入失败）
    由 :func:`ui_ops.evidence.adapters.allure.create_reporter` 明确记 warning。
    """

    def step(self, title: str) -> ContextManager[Any]:
        """返回一个空步骤（不记录、不计时）。"""
        return _NullStep()

    def attach(self, name: str, content: Any, *, mime: str = MIME_TEXT) -> None:
        """不附加任何东西。"""

    def fail(self, message: str, *, evidence: Any = None) -> None:
        """不报告任何失败（异常本身照常向上抛，失败不会因此消失）。"""

    def __repr__(self) -> str:  # noqa: D105 - 诊断用
        return "<NullReporter>"


class _MemoryStep:
    """``MemoryReporter`` 的步骤上下文管理器（记录进入、退出与块内异常）。"""

    def __init__(self, reporter: "MemoryReporter", title: str) -> None:
        self._reporter = reporter
        self._title = title

    def __enter__(self) -> "_MemoryStep":
        self._reporter._enter_step(self._title)
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        self._reporter._exit_step(self._title, exc)
        return False


class MemoryReporter:
    """把步骤 / 附件 / 失败记在**实例**里的实现（零依赖）。

    用途有两类：

    * 单测里断言「框架有没有真的记步骤、附证据」（比捕获 Allure 输出可靠得多）；
    * 不需要报告后端、但想在失败时留一份可读材料的场景（例如桌面壳 / CLI）。

    状态全在实例上，**没有模块级单例**——两个并行的作用域可以各持一个互不干扰。
    """

    def __init__(self) -> None:
        self._steps: List[str] = []
        self._open: List[str] = []
        self._attachments: List[Tuple[str, Any, str]] = []
        self._failures: List[Tuple[str, Any]] = []

    # ── Reporter 协议 ───────────────────────────────────────────────────────
    def step(self, title: str) -> ContextManager[Any]:
        """开一个步骤；退出时闭合，块内异常被记为「步骤内失败」。"""
        return _MemoryStep(self, title)

    def attach(self, name: str, content: Any, *, mime: str = MIME_TEXT) -> None:
        """记下一份材料。"""
        self._attachments.append((name, content, mime))

    def fail(self, message: str, *, evidence: Any = None) -> None:
        """记下一次失败。"""
        self._failures.append((message, evidence))

    # ── 观测（全部返回元组/只读视图，调用方改不动内部状态） ──────────────────
    @property
    def steps(self) -> Tuple[str, ...]:
        """按进入顺序记录的全部步骤标题。"""
        return tuple(self._steps)

    @property
    def open_steps(self) -> Tuple[str, ...]:
        """当前仍然开着的步骤（= 步骤栈）。"""
        return tuple(self._open)

    @property
    def attachments(self) -> Tuple[Tuple[str, Any, str], ...]:
        """全部附件：``(名字, 内容, mime)``。"""
        return tuple(self._attachments)

    @property
    def failures(self) -> Tuple[Tuple[str, Any], ...]:
        """全部失败：``(消息, 证据)``。"""
        return tuple(self._failures)

    def attachment(self, name: str) -> Optional[Any]:
        """按名字取一份附件（不存在返回 ``None``）。"""
        for item_name, content, _ in reversed(self._attachments):
            if item_name == name:
                return content
        return None

    # ── 内部（供 _MemoryStep 回调） ─────────────────────────────────────────
    def _enter_step(self, title: str) -> None:
        self._steps.append(title)
        self._open.append(title)

    def _exit_step(self, title: str, exc: Optional[BaseException]) -> None:
        if self._open and self._open[-1] == title:
            self._open.pop()
        elif title in self._open:
            self._open.remove(title)  # 嵌套不配对时也不留脏状态
        if exc is not None:
            self._failures.append((f"步骤「{title}」内失败：{exc}", None))

    def __repr__(self) -> str:  # noqa: D105 - 诊断用
        return f"<MemoryReporter steps={len(self._steps)} attachments={len(self._attachments)}>"


def attach_evidence(reporter: Reporter, bundle: Any) -> Tuple[str, ...]:
    """把证据包的各部分经 ``reporter`` 附加；返回**实际附加成功**的名字。

    **单项失败不中断**（任务 4.10 的同一条纪律）：一份材料附不上（后端报错、内容过大、
    mime 不支持）不应该让「已经失败的用例」再多一个失败——那种失败只会掩盖真正的原因。
    失败的项记进返回值之外，还会写一条 logging warning。
    """
    import logging

    attached: List[str] = []
    for name, content, mime in tuple(bundle.attachments()):
        try:
            reporter.attach(name, content, mime=mime)
            attached.append(name)
        except Exception as exc:  # noqa: BLE001 - 见函数文档
            logging.getLogger("ui_ops.evidence.reporter").warning(
                "附加证据 %s 失败（已忽略，不影响原始失败）：%s", name, exc
            )
    return tuple(attached)
