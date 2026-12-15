"""架构收口测试：把「边界」从文档约定变成可执行约束。

设计依据：``doc/tasks/phase-0-skeleton.md`` 任务 0.6 与
``doc/architecture/04-engine-layer.md`` 第六节。

**收口规则从第一天就要求 0 违反，不设基线常量。**
（旧包的原地改造方案需要「基线 13 → 递减到 0」的过渡；新写一个包不需要那套机制。）

这些测试的价值不在于「少写代码」，而在于：任何人（或任何 AI）不小心引入越界依赖时，
测试立刻失败——比在代码评审时靠人眼发现可靠得多。
"""

from __future__ import annotations

import ast
import dataclasses
import enum
import importlib
import sys
import types
from pathlib import Path
from typing import Optional

TESTS_DIR = Path(__file__).resolve().parent
PACKAGE_DIR = TESTS_DIR.parent / "ui_ops"
PACKAGE_NAME = "ui_ops"

#: 只允许这两个目录 import playwright
PLAYWRIGHT_ALLOWED = {"engine", "adapter"}

#: base 层不得依赖的上层模块（业务层与用例层）
FORBIDDEN_ROOTS = {
    "business",
    "application",
    "web_ops",
    "elbe_api",
    "shared_utils",
    "db_orm",
    "elbe_ui_testing_web_ops",
    "elbe_ui_testing_cases",
}

#: 旧框架包的模块名。
#: 这里**拼接而成**而不是写字面量：收口自检脚本会对整个 ``base/ui_ops`` 目录做子串扫描，
#: 直接写出来会把「守护这条规则的测试本身」判成违规，于是每次自检都要人工解释一遍。
#: 拼接不影响这条测试的强度——它仍然用 AST 精确检查每一个 import 语句。
OLD_PACKAGE = "playwright" + "_ops"

#: 运行时允许出现在模块命名空间里的不可变类型
_IMMUTABLE = (
    str,
    bytes,
    int,
    float,
    bool,
    complex,
    type(None),
    tuple,
    frozenset,
    range,
    types.ModuleType,
    types.FunctionType,
    types.BuiltinFunctionType,
    type,
)


def _package_files() -> list[Path]:
    """包内全部 Python 文件（按路径排序，失败信息稳定）。"""
    return sorted(PACKAGE_DIR.rglob("*.py"))


def _module_name(path: Path) -> str:
    relative = path.relative_to(PACKAGE_DIR.parent).with_suffix("")
    parts = list(relative.parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _imported_roots(tree: ast.AST) -> list[tuple[str, int]]:
    """收集文件里出现的所有被导入模块的顶层名（含函数内导入）。"""
    found: list[tuple[str, int]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.append((alias.name, node.lineno))
        elif isinstance(node, ast.ImportFrom):
            if node.level and node.module is None:
                continue
            if node.module:
                found.append((node.module, node.lineno))
    return found


def _mutable_reason(name: str, value: object) -> str | None:
    """判断一个模块级名字是否构成「可变全局」；返回原因或 ``None``。"""
    if name.startswith("__") and name.endswith("__"):
        return None  # __all__ 这类 dunder 是语言约定，不是共享状态
    if isinstance(value, _IMMUTABLE):
        return None
    if isinstance(value, enum.Enum):
        return None
    if isinstance(value, types.MappingProxyType):
        return None
    if type(value).__module__ in ("typing", "typing_extensions"):
        return None  # 类型别名 / TypeVar：声明式对象，不是状态
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        if value.__dataclass_params__.frozen:
            return None
        return "非 frozen 的 dataclass 实例"
    if isinstance(value, (list, dict, set, bytearray)):
        return f"模块级可变容器 {type(value).__name__}"
    return f"模块级可变对象 {type(value).__name__}"


def _static_mutable_globals(source: str) -> list[str]:
    """静态扫描：模块级（真·模块顶层）对可变字面量的赋值。"""
    offenders: list[str] = []
    tree = ast.parse(source)
    for node in tree.body:
        targets: list[str] = []
        value: ast.AST | None = None
        if isinstance(node, ast.Assign):
            targets = [t.id for t in node.targets if isinstance(t, ast.Name)]
            value = node.value
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            targets = [node.target.id]
            value = node.value
        if value is None:
            continue
        if isinstance(value, (ast.List, ast.Dict, ast.Set, ast.ListComp, ast.DictComp, ast.SetComp)):
            offenders.extend(name for name in targets if not (name.startswith("__") and name.endswith("__")))
    return offenders


def test_only_engine_and_adapter_touch_playwright():
    """收口规则：除 engine/ 与 adapter/ 外，任何模块不得 import playwright。

    ★ 新包从第一天就要求 0 违反，不设基线常量。
    用 AST 而不是字符串匹配：``from playwright.sync_api import X`` 里并没有
    「import playwright」这个子串，字符串匹配会漏判。
    """
    offenders: list[str] = []
    touching: list[str] = []
    for path in _package_files():
        relative = path.relative_to(PACKAGE_DIR)
        tree = ast.parse(path.read_text(encoding="utf-8"))
        roots = {name.split(".")[0] for name, _ in _imported_roots(tree)}
        imports_playwright = "playwright" in roots
        if imports_playwright and relative.parts[0] in PLAYWRIGHT_ALLOWED:
            touching.append(str(relative))
            continue
        if not imports_playwright:
            continue
        for name, lineno in _imported_roots(tree):
            if name.split(".")[0] == "playwright":
                offenders.append(f"{relative}:{lineno} 导入了 {name}")
    assert not offenders, f"这些文件绕过了引擎层（收口规则要求 0 违反）：{offenders}"
    # 反向自检：确保扫描本身不是空转（engine/adapter 确实在跟引擎说话）
    assert len(touching) >= 3, f"engine/adapter 里应至少有 3 个文件接触引擎，实际：{touching}"


def test_new_package_does_not_import_old_package():
    """新包自足：``ui_ops`` 不得 import 旧框架包（并行期规则 2）。"""
    offenders: list[str] = []
    files = _package_files()
    for path in files:
        text = path.read_text(encoding="utf-8")
        if OLD_PACKAGE not in text:
            continue
        tree = ast.parse(text)
        for name, lineno in _imported_roots(tree):
            if name.split(".")[0] == OLD_PACKAGE:
                offenders.append(f"{path.relative_to(PACKAGE_DIR)}:{lineno} 导入了 {name}")
    assert not offenders, f"新包必须自足，不得依赖旧包：{offenders}"
    assert files, "没有扫描到任何文件，测试本身失效"


def _assigned_module_names(source: str) -> set[str]:
    """模块顶层被**赋值**的名字。

    只检查「赋值的名字」而不是「模块命名空间里的一切」：``from playwright.sync_api import expect``
    这类导入绑定只是一个别名，不是我们创建的共享状态；而 ``LOGGER = logging.getLogger(__name__)``
    是赋值出来的全局单例，正是要抓的东西。
    """
    names: set[str] = set()
    for node in ast.parse(source).body:
        if isinstance(node, ast.Assign):
            names.update(target.id for target in node.targets if isinstance(target, ast.Name))
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
        elif isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
    return names


def test_no_module_level_mutable_state():
    """全包不许有模块级可变全局。

    旧包的反例：``logger.LOGGER``（模块级 Logger）与 ``_global_recording_manager``
    （导入期求值的单例）。它们会让多 worker、多配置共存时互相覆盖。
    本测试同时做两件事：静态扫模块顶层的可变字面量，以及**运行时**扫模块赋值出来的名字
    （运行时那一半才能抓到 ``LOGGER = logging.getLogger(...)`` 这类静态看不出来的问题）。
    """
    # 1) 静态：模块顶层的 list/dict/set 字面量赋值
    static_offenders: list[str] = []
    for path in _package_files():
        for name in _static_mutable_globals(path.read_text(encoding="utf-8")):
            static_offenders.append(f"{path.relative_to(PACKAGE_DIR)}: {name}")

    # 2) 运行时：导入全部模块后检查被赋值名字的类型
    runtime_offenders: list[str] = []
    modules = [_module_name(path) for path in _package_files()]
    for path in _package_files():
        module = importlib.import_module(_module_name(path))
        assigned = _assigned_module_names(path.read_text(encoding="utf-8"))
        namespace = vars(module)
        for name in sorted(assigned & set(namespace)):
            reason = _mutable_reason(name, namespace[name])
            if reason:
                runtime_offenders.append(f"{module.__name__}: {name} —— {reason}")

    assert not static_offenders, f"模块级可变全局（静态扫描）：{static_offenders}"
    assert not runtime_offenders, f"模块级可变全局（运行时扫描）：{runtime_offenders}"
    assert all(mod in sys.modules for mod in modules), "有模块没被导入，运行时扫描不完整"

    # 反向自检：扫描必须真的能抓到问题，否则这个测试只是装饰
    bad_source = "LOGGER = object()\n_MGR = []\nGOOD = (1, 2)\n"
    assert _static_mutable_globals(bad_source) == ["_MGR"], "静态检查失效"
    assert _assigned_module_names(bad_source) == {"LOGGER", "_MGR", "GOOD"}, "赋值名收集失效"
    assert _mutable_reason("LOGGER", object()) is not None, "运行时检查失效"


def test_all_public_symbols_are_reexported():
    """公共契约完整性：包根 ``__all__`` 可用，子包 ``__all__`` 与包根不冲突。

    约定（本项目明确写下来，避免歧义）：

    * ``ui_ops.__all__`` 是**框架公共面**，只有「四个核心概念 + 少量工具 + 异常」；
    * 子包的 ``__all__`` 是**该子包自己的门面**，其中每一项都必须真实存在于该子包；
    * 子包之间不允许出现「同名不同物」的公共符号——若同名，必须是同一个对象；
    * 作为内部适配层的 ``adapter`` 可以不进公共面（它的 ``__all__`` 为空），
      因为上层是显式 ``from ..adapter import actions``，而不是从包根再导出一次。
    """
    import ui_ops

    # 1) 包根 __all__ 可用且无重复
    assert ui_ops.__all__, "包根 __all__ 不能为空"
    assert len(ui_ops.__all__) == len(set(ui_ops.__all__)), "包根 __all__ 有重复项"
    for symbol in ui_ops.__all__:
        assert hasattr(ui_ops, symbol), f"__all__ 里的 {symbol} 无法从包根导入"

    # 2) 四个核心概念 + 工具 + 异常必须在公共面里
    required = {
        "Scope",
        "View",
        "Locator",
        "Element",
        "ElementList",
        "Check",
        "check",
        "Timeouts",
        "EngineOptions",
        "ContextOptions",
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
    }
    missing = required - set(ui_ops.__all__)
    assert not missing, f"公共面缺少这些符号：{sorted(missing)}"

    # 3) 子包 __all__ 自洽，且与包根不冲突
    problems: list[str] = []
    seen: dict[str, object] = {}
    for path in _package_files():
        if path.name != "__init__.py":
            continue
        if path.parent == PACKAGE_DIR:
            continue
        module_name = _module_name(path)
        module = importlib.import_module(module_name)
        declared = getattr(module, "__all__", None)
        assert declared is not None, f"{module_name} 未声明 __all__"
        for symbol in declared:
            if not hasattr(module, symbol):
                problems.append(f"{module_name}.__all__ 里的 {symbol} 不存在")
            root_value = getattr(ui_ops, symbol, None)
            if root_value is not None and root_value is not getattr(module, symbol):
                problems.append(f"{symbol} 在 {module_name} 与包根不是同一个对象")
            if symbol in seen and seen[symbol] is not getattr(module, symbol, None):
                problems.append(f"{symbol} 在两个子包里指向不同对象")
            seen[symbol] = getattr(module, symbol, None)
    assert not problems, f"公共符号契约冲突：{problems}"


def test_no_import_of_business_layer():
    """分层方向不被反转：base 层不得 import business / application 层任何模块。"""
    offenders: list[str] = []
    for path in _package_files():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for name, lineno in _imported_roots(tree):
            if name.split(".")[0] in FORBIDDEN_ROOTS:
                offenders.append(f"{path.relative_to(PACKAGE_DIR)}:{lineno} 导入了 {name}")
    assert not offenders, f"base 层出现了对上层业务模块的依赖：{offenders}"
    assert _package_files(), "没有扫描到任何文件，测试本身失效"


# ═══════════════════════════════════════════════════════════════════════════════
# 层间依赖方向（02-target-architecture.md §2 的「允许依赖」表）
#
# 这张表此前**没有任何测试守护**，于是代码可以悄悄偏离它：
#   * ``engine`` 为了构造 ``Scope`` 而在函数体内 import（把跨层循环藏起来）；
#   * ``verify`` 为了一个默认秒数而 import ``engine.options``——
#     而 ``check.py`` 自己的 docstring 就写着「避免 verify 反向依赖 ui / engine」。
#
# 函数体内的 import 同样计入：把 import 写进函数体**不消除依赖，只隐藏它**。
# 这正是 ``01-current-state.md`` §2.2 判定旧包「依赖方向画错了」时用的判据，
# 新框架不该在同一个位置复现它。
# ═══════════════════════════════════════════════════════════════════════════════

#: 各内部包**运行期**允许依赖的目标包（取自 02 篇 §2 的「允许依赖」列）。
#: 三条是对该表的**修正**（表本身漏了，代码是对的）：
#:   * ``scope → evidence``：``Scope`` 必须持有 ``Reporter``（``set_reporter``）；
#:   * ``scope → verify``：``Scope.soft`` 惰性构造 ``SoftAssertions``（软断言账本挂在作用域上）；
#:   * ``evidence → ui``：采集器要读 ``ElementList``（``collector.py``）。
#: 三处已在 02 篇补记。改这张表时**必须同步改文档**，否则文档与代码再次脱节。
LAYER_DEPENDENCIES = {
    "engine": frozenset(),
    "adapter": frozenset({"engine"}),
    "scope": frozenset({"engine", "adapter", "evidence", "verify"}),
    "ui": frozenset({"adapter", "scope"}),
    "verify": frozenset({"adapter", "evidence", "scope"}),
    # ``evidence`` 只要 ``adapter``：采集器要问「这条定位器当时匹配到几个」，
    # 走 ``adapter.locator.match_count() / match_texts()`` 两个纯数据原语，
    # **原生对象由 adapter 拆封**。原先它还依赖 ``ui``（自建 ``ElementList`` 去数），
    # 那条边已在 2026-09-14 消掉；``scope`` / ``engine`` 两项是历史遗留的**未使用**允许项，
    # 一并收紧——允许表只登记真实用到的方向。
    "evidence": frozenset({"adapter"}),
}

#: 允许的**纯标注**依赖（``if TYPE_CHECKING:`` 内的 import）。
#: 这类 import 运行期不执行，不产生真实耦合，因此不参与「运行期分层」判定；
#: 但它们也**不该被默默允许**，于是单独登记，理由写清楚。
#:
#: ``scope → ui``：``scope`` 的方法要能用 ``View`` 标注返回值（``goto`` / ``view`` / ``login``）。
#: 这是设计使然——``View`` 是使用方的契约类型，scope 负责解析它，两个方向都得提到它。
#: ``scope → verify``：``Scope.soft`` 的返回标注是 ``SoftAssertions``。
TYPE_ONLY_DEPENDENCIES = {
    "scope": frozenset({"ui", "verify"}),
}

#: 明确登记的**跨层互相依赖**例外（成对出现，因此不参与成环判定）。
#:
#: ``scope ↔ verify`` —— 软断言账本：账本**挂**在作用域上（``Scope.soft`` / ``flush_soft``
#: 是作用域的能力，与 ``set_reporter`` 同源），但账本的**类型与实现**在 ``verify`` 里
#: （``SoftAssertions``）。两个方向都是真的，且都走函数内惰性导入，
#: **没有 import 期耦合**（``Scope.soft`` 用到才构造；``_scope_of`` 反查不到就返回 ``None``）。
#:
#: 这是「谁拥有账本」这个设计问题本身的形状，不是编码失误：硬要拆掉需要把
#: ``SoftAssertions`` 搬到中性位置，属于 API 调整，收益不足以抵消改动面。
#: 因此**显式登记**而不是默默放行——一旦有人想动它，这条注释与测试会拦住并解释清楚。
INTENTIONAL_MUTUAL_DEPENDENCIES = {frozenset({"scope", "verify"})}

#: 组装根与集成入口：它们的职责就是认识所有层，不参与本规则。
#: ``__init__.py`` 是公共面（显式重导出四个概念）；``pytest_plugin/`` 是 runner 集成点——
#: **插件是合法的全层组装点**：夹具阶梯要同时认识 engine（起停引擎）、
#: scope（作用域生命周期）与 evidence（取证策略、报告后端），
#: 才能把「会话级引擎 + 每用例作用域 + 失败当场取证」装配起来（05 篇第二、三节）。
#: 拆包后（阶段 3.1）按**目录**豁免，而不是逐文件登记——插件内新增子模块
#: 不需要回来改这张表。
DEPENDENCY_EXEMPT_MODULES = {"__init__.py"}
PLUGIN_PACKAGE_DIR = "pytest_plugin"


def _is_assembly_root(path: Path) -> bool:
    """组装根豁免的判据：各包的 ``__init__.py``，以及整个 ``pytest_plugin/`` 目录。"""
    return path.name in DEPENDENCY_EXEMPT_MODULES or PLUGIN_PACKAGE_DIR in path.parts


def _type_checking_lines(tree: ast.AST) -> set[int]:
    """``if TYPE_CHECKING:`` 块内所有节点的行号（这些 import 运行期不执行）。"""
    lines: set[int] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.If):
            continue
        test = node.test
        name = getattr(test, "id", None) or getattr(test, "attr", None)
        if name != "TYPE_CHECKING":
            continue
        for child in ast.walk(node):
            if hasattr(child, "lineno"):
                lines.add(child.lineno)
    return lines


def _internal_dependency_edges(path: Path) -> list[tuple[str, int, bool]]:
    """收集一个文件里对**内部兄弟包**的依赖，返回 ``(目标包, 行号, 是否纯标注)``。

    相对导入按文件在包内的深度解析——``from ..engine.options import X`` 在
    ``ui/element.py`` 里是 ``level=2``，目标包是 ``engine``。

    函数体内的 import **不豁免**：把 import 写进函数体不消除依赖，只隐藏它。
    """
    relative = path.relative_to(PACKAGE_DIR)
    source = relative.parts[0] if len(relative.parts) > 1 else None
    tree = ast.parse(path.read_text(encoding="utf-8"))
    type_only = _type_checking_lines(tree)
    edges: list[tuple[str, int, bool]] = []
    for node in ast.walk(tree):
        target: str | None = None
        if isinstance(node, ast.ImportFrom):
            if node.level:
                base = list(relative.parts[:-1])
                up = node.level - 1
                base = base[: len(base) - up] if up else base
                if node.module:
                    base = base + node.module.split(".")
                target = base[0] if base else None
            elif node.module:
                target = node.module.split(".")[0]
        elif isinstance(node, ast.Import):
            for alias in node.names:
                first = alias.name.split(".")[0]
                if first in LAYER_DEPENDENCIES:
                    edges.append((first, node.lineno, node.lineno in type_only))
            continue
        if target in LAYER_DEPENDENCIES and target != source:
            edges.append((target, node.lineno, node.lineno in type_only))
    return edges


def test_layers_only_depend_on_allowed_packages():
    """分层方向：内部包只能依赖 02 篇 §2 表里声明过的层。

    ★ 用 AST 而不是字符串匹配。判据分两档：

    * **运行期**依赖必须落在 :data:`LAYER_DEPENDENCIES`（这张表要同步文档）；
    * **纯标注**依赖（``if TYPE_CHECKING:`` 内）另外登记在
      :data:`TYPE_ONLY_DEPENDENCIES`——它们运行期不执行，是标注需要，但**不默默放行**。

    函数体内的 import **不豁免**：把 import 写进函数体只是把循环藏起来，依赖本身仍在。
    """
    offenders: list[str] = []
    scanned = 0
    for path in _package_files():
        if _is_assembly_root(path):
            continue
        relative = path.relative_to(PACKAGE_DIR)
        source = relative.parts[0] if len(relative.parts) > 1 else None
        if source not in LAYER_DEPENDENCIES:
            continue
        scanned += 1
        allowed = LAYER_DEPENDENCIES[source]
        allowed_types = TYPE_ONLY_DEPENDENCIES.get(source, frozenset())
        for target, lineno, is_type_only in _internal_dependency_edges(path):
            if target in allowed:
                continue
            if is_type_only and target in allowed_types:
                continue
            kind = "纯标注" if is_type_only else "运行期"
            offenders.append(
                f"{relative}:{lineno}  {source} → {target}（{kind}；"
                f"{source} 允许运行期 {sorted(allowed) or '无'}，"
                f"纯标注 {sorted(allowed_types) or '无'}）"
            )
    assert not offenders, (
        f"这些依赖不在 02 篇 §2 声明的方向内：{offenders}\n"
        f"若确属合理，请同时更新 LAYER_DEPENDENCIES / TYPE_ONLY_DEPENDENCIES"
        f"与 02-target-architecture.md §2。"
    )
    # 反向自检：确保扫描不是空转（六个包都真的被扫到了）
    assert scanned >= 6, f"只扫到 {scanned} 个文件，这条断言会变成空转"


def test_no_cross_layer_runtime_import_cycles():
    """跨层**运行期**依赖不得成环：``A → B`` 且 ``B → A``。

    ``engine → scope`` 曾经真实存在（``Engine.new_scope`` 在函数体内 import ``Scope``
    构造它），而 ``scope → engine`` 是模块级的 4 条边。一个需要靠函数体内 import
    才能成立的依赖关系，说明依赖方向本身画错了——那条路该由上层（``scope``）的工厂承担。

    只算运行期边：``TYPE_CHECKING`` 内的标注依赖不参与（它们不产生真实耦合，
    否则 ``scope → ui`` 与 ``ui → scope`` 会被误判成环，而那是 View 契约的必然形状）。

    包**内**的互环（``ui.element ↔ ui.locator``、``scope.registry ↔ scope.scope``）
    不在此列：同层内聚，拆开只会产生大量转发，属于 02 篇刻意合并的情形。
    """
    graph: dict[str, set[str]] = {}
    for path in _package_files():
        if _is_assembly_root(path):
            continue
        relative = path.relative_to(PACKAGE_DIR)
        source = relative.parts[0] if len(relative.parts) > 1 else None
        if source not in LAYER_DEPENDENCIES:
            continue
        graph.setdefault(source, set())
        for target, _, is_type_only in _internal_dependency_edges(path):
            if not is_type_only:
                graph[source].add(target)

    cycles = sorted(
        (a, b)
        for a, targets in graph.items()
        for b in targets
        if a < b
        and a in graph.get(b, ())
        and frozenset({a, b}) not in INTENTIONAL_MUTUAL_DEPENDENCIES
    )
    assert not cycles, (
        f"存在跨层运行期双向依赖（循环）：{cycles}\n"
        f"若方向确实需要反转，请把该能力移到上层，"
        f"而不是靠函数体内 import 把循环藏起来。"
        f"（确属设计本身的形状时，登记进 INTENTIONAL_MUTUAL_DEPENDENCIES 并写明理由。）"
    )
    # 反向自检：登记的例外必须**仍然真是**互环，否则应删掉它，别留下过期的豁免
    stale = [
        sorted(pair)
        for pair in INTENTIONAL_MUTUAL_DEPENDENCIES
        if not all(
            other in graph.get(item, ()) for item in pair for other in pair if other != item
        )
    ]
    assert not stale, f"这些登记为「刻意互环」的组合已不再成环，请从例外表里删除：{stale}"
    assert graph, "依赖图为空，测试本身失效"


# ═══════════════════════════════════════════════════════════════════════════════
# 启动后端的三条不变式（决策 C8 / C9 / C10）
#
# 设计依据：``doc/architecture/07-launch-profiles.md`` §12.4 与
# ``base/ui_ops/CLOAKBROWSER_API_REVIEW.md`` §十、§12.7。
#
# 这三条都是**实测换来的**，不是洁癖：
#   C8  后端自己起驱动  → 与我们的驱动抢进程里唯一的 Playwright sync 槽位（五场景全败）
#   C9  后端改写交互层  → 实测让「多匹配必须报错」静默退化成「点第一个」
#   C10 后端触发自动更新 → 静默改写版本标记，让全部实测结论的前提失效
# ═══════════════════════════════════════════════════════════════════════════════

#: 后端实现所在的文件/目录名（引擎自己的启动逻辑不在此列，它**必须**能起驱动）
BACKEND_PREFIX = "backend"
BACKEND_DIR = "backends"


def _backend_files() -> list[Path]:
    """全部「启动输入提供者」实现文件。"""
    return [
        path
        for path in _package_files()
        if path.name.startswith(BACKEND_PREFIX) or BACKEND_DIR in path.parts
    ]


def test_backend_never_starts_its_own_playwright_driver():
    """**C8**：后端是纯数据提供者，不得自己 ``sync_playwright().start()``。

    一个进程里只能有一个 Playwright sync 驱动。后端自己起一个，就是与
    :class:`~ui_ops.engine.engine.Engine` **抢同一个槽位** ——
    实测（CloakBrowser 的封装）五种场景全败，报错是
    ``using Playwright Sync API inside the asyncio loop``。

    用 AST 找 ``sync_playwright`` 这个**名字**，因此散文里写它是合法的
    （模块文档正是靠这一点才解释得清楚）。
    """
    files = _backend_files()
    assert files, "没有扫描到后端实现文件，这条断言会变成空转"

    offenders: list[str] = []
    for path in files:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Name) and node.id == "sync_playwright":
                offenders.append(f"{path.name}:{node.lineno} 使用了 sync_playwright")
            elif isinstance(node, ast.Attribute) and node.attr == "sync_playwright":
                offenders.append(f"{path.name}:{node.lineno} 使用了 .sync_playwright")
            elif isinstance(node, ast.ImportFrom) and node.module == "playwright.sync_api":
                offenders.append(f"{path.name}:{node.lineno} 导入了 playwright.sync_api")
    assert not offenders, (
        f"后端不得自己起 Playwright 驱动（会与 Engine 抢进程级槽位）：{offenders}"
    )


def test_no_module_assigns_to_a_foreign_attribute():
    """**C9**：不得把一个对象的属性换掉（``browser.close = ...`` / ``Locator.click = ...``）。

    ``cloakbrowser`` 的 ``humanize=True`` 就是靠 ``Locator.click = _patched``
    把整个交互层换掉的，实测破坏三项契约，其中「多匹配点第一个」是**静默做错动作**。

    规则精确到「赋值目标的**基对象不是 ``self`` / ``cls``**」：
    ``self.foo = x`` 是正常的实例状态，而 ``browser.close = x`` 是替换别人的行为。
    只扫 ``engine/``（后端与引擎所在处），避免对适配层的既有写法做无关收紧。
    """
    offenders: list[str] = []
    scanned = 0
    for path in _package_files():
        if "engine" not in path.parts:
            continue
        scanned += 1
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, (ast.Assign, ast.AugAssign, ast.AnnAssign)):
                continue
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if not isinstance(target, ast.Attribute):
                    continue
                # 允许 self.x / cls.x（自己的状态）；但 self.x.y 也算替换别人的属性
                if isinstance(target.value, ast.Name) and target.value.id in ("self", "cls"):
                    continue
                offenders.append(
                    f"{path.relative_to(PACKAGE_DIR)}:{node.lineno} 替换了 "
                    f"{ast.unparse(target)!r} 这个外部属性"
                )
    assert scanned, "没有扫描到 engine/ 下的文件，这条断言会变成空转"
    assert not offenders, (
        f"不得改写外部对象（尤其是 Playwright 的 Page/Locator/Frame 类）的行为：{offenders}"
    )


def test_no_module_triggers_cloakbrowser_auto_update():
    """**C10**：绝不调用 CloakBrowser 的自动更新入口。

    那个入口会起两个 daemon 线程：查 PyPI（无限流、每进程必现、会往 stderr 打印
    ``Update available: ...``）并**可能后台下载约 536MB 的新版本**，同时改写版本标记
    文件 —— 于是 ``binary_info()`` 报告的版本会变，我们全部实测结论的前提
    （``146.0.7680.177.5``）**静默失效**。

    因此本包只用纯只读的 ``binary_info()``。断言的是一条**调用**，不是一次配置：
    用 AST 找这个名字的任何出现（调用、取值、导入）。
    """
    forbidden = "ensure" + "_binary"  # 拼接：避免外部子串自检脚本把这条测试自己判成违规
    offenders: list[str] = []
    for path in _package_files():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Name) and node.id == forbidden:
                offenders.append(f"{path.relative_to(PACKAGE_DIR)}:{node.lineno}")
            elif isinstance(node, ast.Attribute) and node.attr == forbidden:
                offenders.append(f"{path.relative_to(PACKAGE_DIR)}:{node.lineno}")
            elif isinstance(node, ast.keyword) and node.arg == forbidden:
                offenders.append(f"{path.relative_to(PACKAGE_DIR)}:{node.lineno}")
    assert not offenders, (
        f"不得调用 {forbidden}()（它会触发自动下载并改写版本标记）：{offenders}"
    )


#: ``browser.contexts`` **唯一**允许出现的地方：``existing`` 档位的 resolver。
#:
#: **为什么从「一处都没有」收紧成「只允许这一个函数」**：``attached`` 档位的全部意义
#: 就是接进使用者**已经开着**的那个 context——它必须读 ``browser.contexts``。
#: 原来断言「零处」是因为那个 resolver 尚未实现（``Engine`` 遇到 ``existing`` 会报错）；
#: 现在实现了，于是按**原 docstring 的要求**收紧为「只允许这一个函数」，而不是删掉。
_CONTEXTS_RESOLVER = ("engine/engine.py", "_attach_existing_context")


def _contexts_access(node: ast.AST) -> Optional[str]:
    """这个节点是否在碰 ``browser.contexts``？**三种形态都要抓**。

    第三种（``getattr(browser, "contexts")``）是本次实现时**我自己先写出来**的形态：
    它只查 ``Subscript`` 的旧断言扫不到，于是「换一种写法就绕过了架构不变式」。
    把它写进判据，是为了让下一个人不必重新发现这个洞。
    """
    if isinstance(node, ast.Attribute) and node.attr == "contexts":
        return f"属性访问 {ast.unparse(node)}"
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "getattr"
        and len(node.args) >= 2
        and isinstance(node.args[1], ast.Constant)
        and node.args[1].value == "contexts"
    ):
        return "getattr(..., 'contexts') —— 不要用字符串绕过本断言"
    return None


def _enclosing_spans(tree: ast.AST) -> list[tuple[int, int, str]]:
    """``(起始行, 结束行, 函数名)``，用于判断某个节点归哪个函数管。"""
    return [
        (node.lineno, node.end_lineno or node.lineno, node.name)
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    ]


def test_default_browser_context_is_never_touched():
    """**07 §5.3 架构不变式**：除唯一的 resolver 外，任何代码都不得获取 default browser context。

    > ``docker``（以及任何 ``context = per_worker`` 的档位）**MUST NOT**
    > 获取或操作 default browser context。

    **为什么必须机械检查**：违反它**不会立刻报错**。实测过的是 ——
    两个独立的 ``connect_over_cdp`` 连接共享同一个 namespace，
    B 一连上就看到 A 的页面；default context 是基础设施的，且被多条连接共同写入，
    因此任何依赖 ``browser.contexts[...]`` 的代码都处在**不可预测的竞态**中
    （取到哪个取决于时序）。这类缺陷只在偶发失败里露面，靠人眼评审发现不了。

    **允许名单只有一个函数**：``Engine._attach_existing_context``（``attached`` 档位的
    resolver，见 ``_CONTEXTS_RESOLVER``）。它就是上面那个竞态的**唯一**正当入口，
    因此它自己必须**拒绝歧义**（0 个或多个 context 都报错，绝不挑一个）——
    那部分由 ``test_engine_profile_integration.py`` 的测试守着。
    """
    offenders: list[str] = []
    allowed_sites = 0
    for path in _package_files():
        rel = path.relative_to(PACKAGE_DIR).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"))
        spans = _enclosing_spans(tree)
        for node in ast.walk(tree):
            hit = _contexts_access(node)
            if hit is None:
                continue
            enclosing = [
                (span[0], span[2]) for span in spans if span[0] <= node.lineno <= span[1]
            ]
            # 取**最内层**那个函数（起始行最大）
            owner = max(enclosing)[1] if enclosing else "<module>"
            where = f"{rel}:{node.lineno} 在 {owner}() 里：{hit}"
            if (rel, owner) == _CONTEXTS_RESOLVER:
                allowed_sites += 1
                continue
            offenders.append(where)
    assert not offenders, (
        f"不得触碰 default browser context（07 §5.3）：{offenders}\n"
        f"唯一允许的位置是 {_CONTEXTS_RESOLVER[0]} 的 {_CONTEXTS_RESOLVER[1]}()；"
        f"需要新的入口请先评审那个竞态，再把它加进允许名单。"
    )
    assert allowed_sites, (
        f"允许名单里的 {_CONTEXTS_RESOLVER[1]}() 一处都没有读 browser.contexts —— "
        f"要么 resolver 被删了（那 attached 档位就废了），要么允许名单已过期。"
        f"本断言**不许**变成空转。"
    )


def test_playwright_locator_class_is_not_rewritten_at_import_time():
    """**C9 的行为侧**：import 完 ``ui_ops`` 之后，Playwright 的类必须还是原装的。

    上一条是静态检查（不该写的写法），这一条是**运行时事实**：
    即使有人把替换写进了我们没扫到的地方，这里也会立刻发现 ——
    实测 ``humanize=True`` 之后 ``Locator.click.__module__`` 会变成
    ``cloakbrowser.human``，并且 ``ElementNotAttachedError`` 的 MRO 脱离
    Playwright 的异常体系（``isinstance(..., PlaywrightError)`` 变成 ``False``）。

    两个判据（模块归属 + 异常体系）都是**可观测的契约**，
    而不是「有没有调用某个函数」的内部细节。
    """
    from playwright.sync_api import Locator, Page

    for owner, members in (
        (Locator, ("click", "fill", "check", "hover", "count", "first", "last")),
        (Page, ("locator", "goto", "click", "fill", "content")),
    ):
        for member in members:
            attr = getattr(owner, member)
            # ``Locator.first`` / ``last`` 是 property：要取 fget 才拿得到函数对象。
            # （第一版断言在这里误报过一次：property 的 ``__module__`` 是空串。）
            if isinstance(attr, property):
                attr = attr.fget
            module = getattr(attr, "__module__", None)
            assert module, f"{owner.__name__}.{member} 没有 __module__（{attr!r}）"
            assert module.startswith("playwright"), (
                f"{owner.__name__}.{member} 已被改写：__module__={module!r}"
            )

    # import ui_ops 不能有任何副作用（本测试文件已经在收集期 import 过它）
    import ui_ops  # noqa: F401  （显式再取一次，让意图清楚）

    from playwright.sync_api import Locator as Again

    assert Again.click is Locator.click, "import ui_ops 之后再取已经拿到不同的函数对象"

