"""取证与报告层：失败现场的材料、报告后端协议、可选适配器。

设计依据：``doc/architecture/05-lifecycle-and-scope.md`` 第三节（失败取证时序与
``EvidenceBundle`` 内容）、``doc/architecture/02-target-architecture.md`` 第四节。

四个文件，四个职责，**互相不越界**：

============================  =========================================================
模块                           职责
============================  =========================================================
:mod:`bundle`                  ``EvidenceBundle`` —— 一份证据**长什么样**（纯数据）
:mod:`reporter`                 ``Reporter`` 协议 + ``NullReporter`` —— 报告**往哪去**
:mod:`collector`               怎么采（截图 / DOM / 定位解析 / 网络尾部 / 步骤栈）
:mod:`adapters.allure`          Allure 适配（可选依赖、延迟 import、缺失时降级）
============================  =========================================================

**本层不做的事**（边界写在这里，因为它最容易被越界）：

* **不决定何时取证**：那是 ``scope`` / 生命周期层的策略（``Scope.capture(reason=...)``
  是入口，pytest 的 ``when == "call"`` 钩子在 Phase 5）；
* **不 import 引擎库**：截图与 DOM 走 ``PageHandle``，网络走 ``Scope.network_log``；
* **不持有全局状态**：没有模块级单例，报告后端由调用方（或 ``Scope``）持有。

时序上的关键事实（05 篇第三节）：pytest 在 ``when == "call"`` 阶段生成报告时，
fixture 的 teardown 还没跑，因此那一刻 context 与所有 page 都还活着——
这正是「失败当场取证」能成立的原因。
"""

from .bundle import EngineInfo, EvidenceBundle, LocatorResolution, NetworkEntry, PageInfo
from .collector import MAX_SAMPLES, collect
from .policies import (
    CAPTURE_CHOICES,
    MAX_ATTACH_BYTES,
    SCREENSHOT_CHOICES,
    TRACE_CHOICES,
    VIDEO_CHOICES,
    EvidencePolicies,
    ScopeRecording,
    cleanup_directory,
    policies_from_mapping,
)
from .reporter import (
    MIME_HTML,
    MIME_JSON,
    MIME_PNG,
    MIME_TEXT,
    MIME_WEBM,
    MIME_ZIP,
    MemoryReporter,
    NullReporter,
    Reporter,
    attach_evidence,
)

__all__ = [
    "EngineInfo",
    "EvidenceBundle",
    "LocatorResolution",
    "NetworkEntry",
    "PageInfo",
    "collect",
    "MAX_SAMPLES",
    "EvidencePolicies",
    "ScopeRecording",
    "policies_from_mapping",
    "cleanup_directory",
    "TRACE_CHOICES",
    "VIDEO_CHOICES",
    "SCREENSHOT_CHOICES",
    "CAPTURE_CHOICES",
    "MAX_ATTACH_BYTES",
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
