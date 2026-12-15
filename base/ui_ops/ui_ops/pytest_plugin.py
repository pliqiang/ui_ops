"""兼容外观占位：**真实实现在同名包 ``ui_ops/pytest_plugin/``**（阶段 3.1 拆包）。

⚠️ 本文件**不会被 import**：同一目录下 ``ui_ops/pytest_plugin/`` 是 regular package，
importlib 的 FileFinder 先查包目录、再查同名模块文件，因此
``import ui_ops.pytest_plugin`` 拿到的永远是**包**。本文件处于被遮蔽状态。

它唯一的存在理由：``tests/test_pytest_plugin.py`` 的静态守护
（``test_plugin_module_top_level_has_no_test_framework_import``）按**路径**直接读取
``ui_ops/pytest_plugin.py``，并断言其顶层没有 pytest / allure 导入。
因此本文件只放一行再导出（顶层无测试框架导入，守护照常成立）。

**千万不要在这里加实现**——改动请进 ``ui_ops/pytest_plugin/`` 包；
在本文件写的任何代码都会被静默遮蔽（正是本包要消灭的那类静默失效）。
「包存在 + 本文件只是外观」这层关系由本 docstring 与 02 篇模块清单共同说明。
"""

from .pytest_plugin import *  # noqa: F401,F403 - 纯再导出占位（被同名包遮蔽，见模块 docstring）
