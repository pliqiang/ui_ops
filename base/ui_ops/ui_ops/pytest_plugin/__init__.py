"""pytest 集成：会话级浏览器复用、CLI/ini/标记三级配置、失败**当场**取证。

设计依据：``doc/tasks/phase-5-pytest-plugin.md`` 任务 5.1~5.6 与
``doc/architecture/05-lifecycle-and-scope.md`` 第二、三、四节。

**为什么是一个包而不是单文件**（阶段 3.1 结构重构，纯代码搬移、零时序变化）：
单文件长到 1200+ 行后，「配置」「引擎接缝」「夹具阶梯」「报告钩子」四种变化原因
挤在一个命名空间里，任何一处改动都要在 1200 行里找位置。拆开后每个子模块
只回答一个问题，``__init__`` 保持为**纯再导出**——对 pytest 的插件注册
（``pytest_plugins = ["ui_ops.pytest_plugin"]``）与全部既有使用方而言，
导入路径、名字、签名、时序一字未变。

====================  ===========================================================
子模块                 职责
====================  ===========================================================
``_settings``          可选导入守卫 + 配置表（``--po-*``）+ 解析 + 会话钩子
``_engine``            引擎接缝：pick_channel / create_engine / stop_engine
``_fixtures``          夹具阶梯与作用域装配（含 Reporter 接线）
``_reporting``         失败当场取证钩子（pytest_runtest_makereport）
``_stash``             item.stash 状态键与读写族（get_evidence 是公开入口）
``_xdist``             xdist 事实：_worker_id / worker_count
====================  ===========================================================

三条硬约束（与整个包一致，且**由既有回归网守护**）：

1. **导入本包不需要 pytest**。子模块里没有一行顶层的测试框架导入——
   旧包把 ``import pytest`` 放在 ``allure_tools.py`` 顶部，于是「导入一个与业务无关的封装」
   都要先把测试框架装上。这里用「可选导入 + 守卫装饰器」实现同样的能力：
   没有 pytest 时本包照常可导入（只是提供不了夹具与钩子，
   :data:`IMPLEMENTED` 会如实反映这一点）；
2. **不 import 引擎库**：本包只通过框架门面与纯数据（``Engine`` / ``EngineOptions`` …）
   与浏览器打交道，验证脚本会扫描「除 ``engine`` / ``adapter`` 外不得出现引擎导入」；
3. **没有模块级可变全局**：会话状态全部挂在 pytest 的 ``item`` / ``config`` 上，
   策略与录制都是**实例**。多 worker（``-n 4``）下不会互相覆盖。

失败取证为什么能成立（05 篇第三节，pytest 的时序事实）：``pytest_runtest_makereport``
在 ``when == "call"`` 阶段被调用时，**fixture 的 teardown 还没跑**，
因此那一刻 context 与所有 page 都还活着。钩子就在那里取证，
并且把「失败时作用域的活动页」显式交给采集器——而不是旧包那样取 ``context.pages[-1]``。

> ⚠️ 同目录下的 ``ui_ops/pytest_plugin.py`` **不是**本包的入口：
> regular package 的导入优先级高于同名模块文件，那个文件永远不会被 import，
> 它只是为「按路径读取插件源码」的静态守护测试保留的外观占位（见其模块 docstring）。
"""

from __future__ import annotations

from ._engine import *  # noqa: F401,F403 - 纯再导出（各子模块用 __all__ 精确列出）
from ._fixtures import *  # noqa: F401,F403
from ._reporting import *  # noqa: F401,F403
from ._settings import *  # noqa: F401,F403
from ._stash import *  # noqa: F401,F403
from ._xdist import *  # noqa: F401,F403
from ..evidence.adapters import create_reporter

__all__ = [
    # ── _settings：守卫、配置表、解析与会话钩子 ──
    "IMPLEMENTED",
    "MARKER_NAME",
    "ENGINE_SHAPING",
    "PROFILES",
    "SCREENS",
    "SETTINGS",
    "Setting",
    "PluginOptions",
    "resolve_options",
    "options_for_node",
    "engine_shape_mismatch",
    "pytest_addoption",
    "pytest_configure",
    "pytest_report_header",
    # ── _engine：引擎接缝 ──
    "pick_channel",
    "create_engine",
    "stop_engine",
    # ── _fixtures：夹具阶梯（``scope`` 见文末说明）──
    "po_options",
    "po_engine",
    "po_current",
    "po_scope",
    # ── _reporting：失败当场取证 ──
    "pytest_runtest_makereport",
    # ── _stash：公开入口 ──
    "get_evidence",
    # ── _xdist ──
    "worker_count",
    # ── 报告后端接缝（阶段 1b）：_open_scope 在调用时经包命名空间取它，
    # 替换本属性即可为整场会话注入替身后端（test_pytest_plugin 的端到端依赖这一点）
    "create_reporter",
]
# ⚠️ ``scope`` 夹具**是**本包的属性（star 导入带进来了，pytest 按属性发现夹具），
# 但不能声明进 ``__all__``：``import ui_ops`` 会把子包 ``ui_ops.scope`` 绑成包根的同名属性，
# 而公共符号契约测试按「对象同一性」比对包根与子包声明——同名不同物必撞。
# 其余名字与包根/其他子包均无冲突。
