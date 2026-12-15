# Phase 0 · 新包骨架与公共 API 面

**目标**: 建立 `base/ui_ops/` 的目录结构、公共 API 契约、异常层次、测试替身库，并让架构收口规则**从第一天起就是硬约束（0 违反）**。

**前置依赖**: 无
**预估工作量**: 1 人日
**风险等级**: **低** —— 只做新增，不触碰旧包与业务层

**背景**: 见 [../architecture/02-target-architecture.md](../architecture/02-target-architecture.md) 第三节（新包名与目录、内部结构）与 [../architecture/06-roadmap.md](../architecture/06-roadmap.md) 第二节（并行期规则）。

**本阶段刻意不做的事**: 不实现任何运行时能力。Phase 1 才做纵切。本阶段的产出是「契约 + 基建」，让后续阶段有可遵循的形状与可执行的守护。

---

## 任务清单

| # | 任务 | 产出物 | 验收标准 | 状态 |
|---|---|---|---|---|
| 0.1 | 建立新包目录骨架 | `base/ui_ops/ui_ops/` 下：`__init__.py`、`errors.py`、`engine/`、`adapter/`、`scope/`、`ui/`、`verify/`、`evidence/` | 每个子包有 `__init__.py` 与中文模块 docstring 说明职责；`import ui_ops` 成功 | ✅ 已完成 |
| 0.2 | 定义公共 API 面 | `base/ui_ops/ui_ops/__init__.py` | `__all__` 按「四个核心概念 + 工具」分组，目标内容：`Scope` / `View` / `Locator` / `Element` / `ElementList` / `check` / `Timeouts` / `EngineOptions` / `ContextOptions` + 全部异常类 | ✅ 已完成 |
| 0.3 | 建立公共异常层次 | `base/ui_ops/ui_ops/errors.py` | 按 [../architecture/04-engine-layer.md](../architecture/04-engine-layer.md) 决策 5 定义全部异常；`TargetError` 携带 `selector` / `matches` / `url` / `frame_chain`；每个类有中文 docstring 说明触发场景 | ✅ 已完成 |
| 0.4 | 建立测试替身库 | `base/ui_ops/tests/_doubles.py` | `FakePage` / `FakeContext` / `FakeBrowser` / `FakeLocator`；支持记录调用序列、注入异常、模拟多页、模拟已关闭页、模拟 `context.pages` | ✅ 已完成 |
| 0.5 | 测试引导与 pytest 配置 | `base/ui_ops/tests/conftest.py` | 显式 `sys.path.insert` 引导（包未安装进 `.venv`）；提供替身 fixture | ✅ 已完成 |
| 0.6 | 架构测试 | `base/ui_ops/tests/test_architecture.py` | 5 条测试落地（见下节）；**收口规则直接断言 0 违反，不设基线常量** | ✅ 已完成（该文件现已扩到 12 条，另加 `test_docs_contract.py` 4 条文档契约） |
| 0.7 | 新包 README | `base/ui_ops/README.md` | 一段话说明定位；指明新框架不兼容旧包；指向 `doc/architecture/README.md` | ✅ 已完成 |
| 0.8 | 在根 README 登记新包 | `README.md` | 技术栈与目录说明中提到 `ui_ops` 与两个包并存的现状 | ✅ 已完成 |
| 0.9 | 确认旧包基线仍全绿 | — | `pytest base/playwright_ops/tests -q` → 28 passed | ✅ 已完成（2026-09-17 复测仍为 28 passed） |

---

## 任务 0.6 的五条架构测试

```python
# base/ui_ops/tests/test_architecture.py

def test_only_engine_and_adapter_touch_playwright():
    """收口规则：除 engine/ 与 adapter/ 外，任何模块不得 import playwright
    ★ 新包从第一天就要求 0 违反，不设基线常量"""

def test_new_package_does_not_import_old_package():
    """新包自足：ui_ops 不得 import playwright_ops（并行期规则 2）"""

def test_no_module_level_mutable_state():
    """全包不许有模块级可变全局（旧包的 LOGGER 与录制单例就是反例）"""

def test_all_public_symbols_are_reexported():
    """子包 __all__ 中的符号必须能从包根导入"""

def test_no_import_of_business_layer():
    """base 层不得 import business / application 层任何模块"""
```

**为什么第 1、2 条是本阶段最重要的产出**：它们把「新框架的边界」从文档约定变成可执行约束。在后续所有阶段中，任何人（或任何 AI）不小心引入越界依赖，测试立刻失败——这比在代码评审时靠人眼发现可靠得多。

---

## 验收标准（本阶段整体）—— ✅ 全部达成

- [x] `.venv\Scripts\python.exe -m pytest base/ui_ops/tests -q` 全绿（5 条架构测试 + 基础冒烟）
- [x] `.venv\Scripts\python.exe -m pytest base/playwright_ops/tests -q` → 28 passed（旧包未受影响）
- [x] `.venv\Scripts\python.exe -m compileall -q base/ui_ops/ui_ops` 无输出
- [x] `import ui_ops` 成功，且 `from ui_ops import <__all__ 中每个符号>` 全部可用
- [x] `errors.py` 的异常类可实例化并携带上下文字段
- [x] **旧包与业务层零改动**

> **收口时补记（2026-09-17）**：上列六项在收口复核时逐条重跑，全部仍然成立；
> 测试规模已从「5 条架构测试 + 冒烟」增长到 **35 个测试文件 / 598 条用例**。

---

## 回归测试清单

| 测试 | 守护的语义 |
|---|---|
| `test_only_engine_and_adapter_touch_playwright` | 收口规则（从第一天生效） |
| `test_new_package_does_not_import_old_package` | 并行期规则 2 |
| `test_no_module_level_mutable_state` | 不引入模块级可变全局 |
| `test_all_public_symbols_are_reexported` | 公共契约完整性 |
| `test_no_import_of_business_layer` | 分层方向不被反转 |
| `test_errors_carry_context_fields` | `TargetError` 上下文字段可读 |
| `test_doubles_multiple_pages` | 替身支持多页（Phase 1/3 必需） |
| `test_doubles_closed_page` | 替身支持已关闭页（Phase 1/3 必需） |

运行命令：

```powershell
.venv\Scripts\python.exe -m pytest base/ui_ops/tests -q
.venv\Scripts\python.exe -m pytest base/playwright_ops/tests -q
```

---

## 回滚方案

删除 `base/ui_ops/` 整个目录，并还原 `README.md`。新包此刻尚无任何消费者，回滚是零风险的。

---

## 风险与应对

| 风险 | 影响 | 应对 |
|---|---|---|
| `__init__.py` 提前导出尚不存在的符号 | 包无法导入 | 0.2 先建立「符号清单」文档或 `__all__` 注释，实现按阶段逐个补齐；可先用 `TYPE_CHECKING` + 延迟导入过渡 |
| 目录骨架定得过细，后续被推翻 | 返工 | 骨架只定到「八个子包」这一层，各子包的内部文件留到对应阶段再定 |
| 替身库设计不足，后续阶段反复改 | 拖慢 Phase 1~5 | 0.4 的替身按「能驱动 scope / locator / action 三类代码」为目标设计，而不是只满足当前测试 |

---

## 阶段产出的评审点

本阶段完成后建议先评审再进入 Phase 1：

1. `__all__` 是否符合「四个核心概念 + 少量工具」的目标形态
2. `errors.py` 的异常层次是否覆盖了使用方需要捕获的类别
3. 五条架构测试的规则是否足够——例如是否也要限制「任何模块不得直接 import `playwright.sync_api` 的具体类型」
