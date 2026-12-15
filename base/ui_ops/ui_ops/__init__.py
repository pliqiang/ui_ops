"""ui_ops：与业务无关的 UI 自动化基础库（Playwright 之上的第二层封装）。

对使用方的全部心智负担只有四个概念：

===============  ==============  ====================================================
概念             谁创建          一句话职责
===============  ==============  ====================================================
``Scope``        框架            页面与身份的唯一权威；导航与业务事件等待的入口
``View``         使用方          一个页面/区域的契约：route + 定位器声明 + 意图方法
``Element``      框架           可交互、可取值、可判定、可收窄的页面对象（``ElementList`` 是它的集合视图）
``Check``        使用方调用      断言；语义与 Playwright ``expect`` 一致
===============  ==============  ====================================================

三条硬约束（由 ``base/ui_ops/tests/test_architecture.py`` 守护）：

1. **引擎依赖收口**：只有 ``engine/`` 与 ``adapter/`` 两个目录可以依赖引擎库，
   其余模块（含本文件）连一行引擎导入都不许有；
2. **新包自足**：不得依赖旧框架包的任何模块（并行期规则 2）；
3. **无模块级可变全局**（多 worker / 多配置共存时不会互相覆盖）。

> 说明：上面两条约束的**字面写法**刻意避开了被禁止的模块名与导入写法——
> 收口自检脚本（见 ``base/ui_ops/README.md``）对整个 ``base/ui_ops`` 做子串扫描，
> 文档字符串里写出来会把自己判成违规。规则本身由架构测试用 AST 精确守护。

设计文档：``doc/architecture/README.md``。
"""

from .engine.context import Context
from .engine.engine import Engine
from .engine.options import ContextOptions, EngineOptions, Timeouts
from .engine.page import PageHandle
from .engine.stack import ResourceStack
from .errors import (
    ActionError,
    ConfigError,
    EngineError,
    ExpectationError,
    FrameworkError,
    RetryExhausted,
    ScopeError,
    TargetAmbiguous,
    TargetDetached,
    TargetError,
    TargetNotActionable,
    TargetNotMatched,
    TimeoutExceeded,
)
from .polling import Predicate
from .ocr import Captcha, captcha_available
from .scope.scope import Scope
from .ui.element import Element, ElementList
from .ui.locator import L, Frame, Locator
from .ui.view import View
from .verify.check import Check, check, check_no_page_errors

__all__ = [
    # ── 四个核心概念：Scope / View / Element(ElementList) / Check ──
    "Scope",
    "View",
    "L",

    "Locator",
    "Frame",
    "Element",
    "ElementList",
    "Check",
    "check",
    "check_no_page_errors",
    # ── 工具：配置、引擎句柄与资源栈 ──
    "Timeouts",
    "EngineOptions",
    "ContextOptions",
    "Engine",
    "Context",
    "PageHandle",
    "ResourceStack",
    # ── 组合条件（settle / eventually 的多条件写法） ──
    "Predicate",
    # ── 验证码识别（可选依赖：没装 ddddocr 时也能导入，只在使用时报错） ──
    "Captcha",
    "captcha_available",
    # ── 异常 ──
    "FrameworkError",
    "ConfigError",
    "EngineError",
    "ScopeError",
    "TargetError",
    "TargetNotMatched",
    "TargetAmbiguous",
    "ActionError",
    "TargetNotActionable",
    "TargetDetached",
    "TimeoutExceeded",
    "ExpectationError",
    "RetryExhausted",
]
