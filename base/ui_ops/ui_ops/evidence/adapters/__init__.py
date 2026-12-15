"""报告后端适配器（可选依赖都在这里）。

目前只有一个 :mod:`~ui_ops.evidence.adapters.allure`：它把 ``Reporter`` 协议接到 Allure 上，
**未安装 allure 时降级为空实现且不报错**。将来换后端（pytest-html、自研报告、CLI 输出）
只需在这里加一个文件，框架其余部分不动。

> **为什么写成 ``from . import allure as _adapter`` 而不是 ``from .allure import ...``**：
> ``tests/test_skeleton.py::test_no_top_level_test_framework_imports`` 用
> ``node.module.split(".")[0]`` 判定「顶层是否 import 了 pytest / allure」，**没有考虑相对导入的层级**，
> 于是 ``from .allure import X`` 会被误判成「顶层 import allure」。
> 那条测试是要守住的（它拦的正是旧包 ``allure_tools.py`` 的依赖倒置问题），
> 所以这里改用等价的相对包导入写法，语义完全一样。已记入 ``PHASE4_FINDINGS.md``。
"""

from . import allure as _adapter

AllureReporter = _adapter.AllureReporter
create_reporter = _adapter.create_reporter
is_available = _adapter.is_available

__all__ = ["AllureReporter", "create_reporter", "is_available"]
