"""Allure 适配器：**可选依赖 + 延迟 import + 未安装时降级**。

设计依据：``doc/tasks/phase-4-ui-verify.md`` 任务 4.12 与
``doc/architecture/02-target-architecture.md`` 的 F6（报告工具是可替换的）。

三条硬规则：

1. **模块层不 import allure**：``import ui_ops.evidence.adapters.allure`` 在没有安装 allure
   的环境里必须成功（因此本模块只在**方法体内**导入它）；
2. **降级要显式**：``find_spec`` 通过但真正 ``import`` 失败（残缺安装 / 版本不兼容）时
   也要退化成 :class:`~ui_ops.evidence.reporter.NullReporter`，并留一条 warning——
   静默吞掉才是错的，因为那等于「报告里什么都没有，却没人知道为什么」；
3. **单个附件失败不中断**：``attach`` 出错只记 warning。取证与报告是**附加价值**，
   它损坏了也不该把用例的原始失败顶掉。

> 本阶段**不依赖** ``allure-pytest``：这里只做「协议抽象 + 适配 + 降级」，
> pytest 侧的钩子属于 Phase 5（``ui_ops/pytest_plugin.py``）。
"""

from __future__ import annotations

import importlib.util
import logging
from typing import Any, ContextManager, Optional

from ..reporter import (
    MIME_HTML,
    MIME_JSON,
    MIME_PNG,
    MIME_TEXT,
    MIME_WEBM,
    MIME_ZIP,
    NullReporter,
    Reporter,
)

_LOG = "ui_ops.evidence.adapters.allure"

__all__ = ["AllureReporter", "create_reporter", "is_available"]


def is_available() -> bool:
    """本环境是否装了 allure（只做探测，**不导入**模块本身）。"""
    try:
        return importlib.util.find_spec("allure") is not None
    except Exception:  # noqa: BLE001 - 探测本身失败（例如 sys.modules 里是 None）也算「没有」
        return False


def _allure() -> Any:
    """真正导入 allure（只在方法体内调用）。"""
    import allure  # noqa: PLC0415 - 延迟导入是本模块的全部意义

    return allure


class _AllureStep:
    """``allure.step`` 的上下文管理器包装（失败只记 warning，不打断用例）。"""

    def __init__(self, module: Any, title: str) -> None:
        self._module = module
        self._title = title
        self._cm: Any = None

    def __enter__(self) -> "_AllureStep":
        try:
            self._cm = self._module.step(self._title)
            self._cm.__enter__()
        except Exception as exc:  # noqa: BLE001 - 见模块文档第 3 条
            self._cm = None
            logging.getLogger(_LOG).warning("Allure 步骤 %r 开启失败（已忽略）：%s", self._title, exc)
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        if self._cm is None:
            return False
        try:
            return bool(self._cm.__exit__(exc_type, exc, tb))
        except Exception as exc2:  # noqa: BLE001 - 见上
            logging.getLogger(_LOG).warning("Allure 步骤 %r 闭合失败（已忽略）：%s", self._title, exc2)
            return False


class AllureReporter:
    """把 :class:`~ui_ops.evidence.reporter.Reporter` 协议接到 Allure 上。

    **构造它不需要装 allure**（所有导入都在方法体内）；真正调用时才需要。
    因此「装了 allure 但版本不兼容」这种半坏状态不会在导入期炸掉整个包。
    """

    def step(self, title: str) -> ContextManager[Any]:
        """开一个 Allure 步骤。"""
        try:
            module = _allure()
        except Exception as exc:  # noqa: BLE001 - allure 不可用时退化成空步骤
            logging.getLogger(_LOG).warning("Allure 不可用，步骤 %r 退化为空（%s）", title, exc)
            return NullReporter().step(title)
        return _AllureStep(module, title)

    def attach(self, name: str, content: Any, *, mime: str = MIME_TEXT) -> None:
        """附加一份材料（按 mime 映射成 Allure 的附件类型）。"""
        try:
            module = _allure()
            module.attach(content, name=name, attachment_type=_attachment_type(module, mime))
        except Exception as exc:  # noqa: BLE001 - 见模块文档第 3 条
            logging.getLogger(_LOG).warning("附加 %r 到 Allure 失败（已忽略）：%s", name, exc)

    def fail(self, message: str, *, evidence: Any = None) -> None:
        """把失败消息（以及证据包的各部分）附到报告里。

        **不抛异常、也不改变用例结果**：用例的成败由断言与异常决定，
        报告后端只负责呈现（若在这里再抛一次，真实失败原因就会被顶掉）。
        """
        self.attach("失败说明", message)
        if evidence is None:
            return
        from ..reporter import attach_evidence  # 局部导入：避免模块层的循环引用风险

        attach_evidence(self, evidence)

    def __repr__(self) -> str:  # noqa: D105 - 诊断用
        return "<AllureReporter>"


def create_reporter(*, prefer_allure: bool = True) -> Reporter:
    """按可用性挑一个报告后端：有 allure 用它，否则用 :class:`NullReporter`。

    :param prefer_allure: 显式关掉可以让「有 allure 但不想用」的场景退回空实现
    """
    if not prefer_allure:
        return NullReporter()
    if not is_available():
        logging.getLogger(_LOG).info("未安装 allure，报告后端降级为 NullReporter（框架功能不受影响）")
        return NullReporter()
    try:
        _allure()  # 探测通过 ≠ 能导入（残缺安装 / 依赖缺失），因此这里真的试一次
    except Exception as exc:  # noqa: BLE001 - 降级并留痕
        logging.getLogger(_LOG).warning(
            "检测到 allure 但导入失败，报告后端降级为 NullReporter：%s: %s", type(exc).__name__, exc
        )
        return NullReporter()
    return AllureReporter()


def _attachment_type(module: Any, mime: str) -> Optional[Any]:
    """mime → ``allure.attachment_type``（未知类型退化为 TEXT）。"""
    types = getattr(module, "attachment_type", None)
    if types is None:
        return None
    mapping = {
        MIME_PNG: "PNG",
        MIME_HTML: "HTML",
        MIME_JSON: "JSON",
        MIME_TEXT: "TEXT",
        # 录制产物也走同一条协议（trace 是 zip，video 是 webm）；漏映射会退化成 TEXT，
        # 报告里「视频/压缩包」被当纯文本呈现，等于没录。
        MIME_ZIP: "ZIP",
        # allure-python 的 attachment_type 没有 WEBM 成员：webm 字节按 MP4 类型挂载
        # （同为视频容器，Allure 报告可正常内联播放）。
        MIME_WEBM: "MP4",
    }
    return getattr(types, mapping.get(mime, "TEXT"), None)
