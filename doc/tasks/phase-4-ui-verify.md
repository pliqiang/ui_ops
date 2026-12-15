# Phase 4 · ui 与 verify

**目标**: 交付使用方直接接触的三个概念——`View`、`Element` / `ElementList`、`Check`，并建立 `evidence` 的协议与采集能力。

**前置依赖**: [Phase 3](phase-3-adapter-scope.md)
**预估工作量**: 3~4 人日
**风险等级**: **中** —— 新增面最大，但接口形状已在 Phase 1 纵切中验证过

**背景**: 见 [../architecture/03-core-concepts.md](../architecture/03-core-concepts.md)（完整用法手册，含链式契约与 element/elements 统一模型）。

**完成后业务迁移即可开始**（Phase 6 与本阶段之后的 Phase 5 可并行）。

---

## 一、任务清单

### 4A · ui

| # | 任务 | 产出物 | 验收标准 | 状态 |
|---|---|---|---|---|
| 4.1 | `Locator` 描述符 | `ui_ops/ui/locator.py` | 构造器 `css` / `xpath` / `text` / `role` / `placeholder` / `label` / `test_id` / `or_`；修饰器 `desc` / `source` / `many` / `first` / `nth` / `frame`；**`__get__` 每次访问重新构造，绝不缓存** | 已完成 |
| 4.2 | 双视图模型 | `ui_ops/ui/element.py` | `Target` 基类 + `Element` + `ElementList`；R1 默认严格、R2 显式转换（`.all` / `.first` / `.nth`）、R3 下钻即组合 resolver（`find` / `find_all` / `frame`） | 已完成 |
| 4.2b | **`ElementList` 的取值次数控制** | `ui_ops/ui/element.py` | **Phase 1 实测**：`count` / `__iter__` 每次调用都触发一次 IPC，`len(el_list)` + 逐个取值 = N+1 次往返。本任务确定缓存与失效策略（缓存到下一次动作前失效 / 或提供显式 `snapshot()`），并加测试断言**一次遍历只发生 1 次解析** | 已完成 |
| 4.3 | 链式契约 | 同上 | 交互类与等待类 `return self`；下钻类返回元素；取值类返回值；判定类返回 `bool` 且**不等待**。契约表见设计文档第五节 | 已完成 |
| 4.4 | `View` 基类 | `ui_ops/ui/view.py` | `route`；`__init_subclass__` 收集 `__locators__`；`scope` 注入；`next(view_cls, **params)` | 已完成 |
| 4.5 | View 注册与解析 | `ui_ops/scope/registry.py`（扩展） | 支持按类解析 View 实例，**打破 View 之间的循环 import** | 已完成 |
| 4.6 | 自动记步骤 | `ui_ops/ui/view.py` | 调用意图方法时自动开启报告步骤（替代手工 `with step(...)`） | 已完成 |
| 4.7 | 契约自检 | `ui_ops/ui/view.py` | `__locators__` 可枚举；提供重复 key、未使用定位器、路由冲突的检查函数。**Phase 4 补充（职责落点）**：**单类契约**在 `View.contract_problems()`（重复 key / 未使用定位器）；**路由冲突在 `ViewRegistry.route_conflicts()`**——它是 View **之间**的关系（两个 View 声明同一条 `route`），不属于任何单个类。契约自检保持**显式调用**，不做 import 期 / 收集期自动执行：定位器常由用例层直接使用，自动执行会大量误报 | 已完成 |

### 4B · verify

| # | 任务 | 产出物 | 验收标准 | 状态 |
|---|---|---|---|---|
| 4.8 | `Reporter` 协议与空实现 | `ui_ops/evidence/reporter.py` | `step` / `attach` / `fail` 三方法；`NullReporter` 为默认实现，**零依赖** | 已完成 |
| 4.9 | 证据包结构 | `ui_ops/evidence/bundle.py` | 字段见 [../architecture/05-lifecycle-and-scope.md](../architecture/05-lifecycle-and-scope.md) 第三节 | 已完成 |
| 4.10 | 证据采集器 | `ui_ops/evidence/collector.py` | 采集失败页截图 + DOM + 定位器解析结果 + 活动页信息 + 最近网络尾部 + 步骤栈；**任何单项失败不得中断测试** | 已完成 |
| 4.11 | `check()` | `ui_ops/verify/check.py` | 方法名与 Playwright `expect` **完全一致**；`desc=` 业务描述；`check.soft()` 软断言；失败抛 `ExpectationError` 并携带 `EvidenceBundle` | 已完成 |
| 4.12 | Allure 适配器 | `ui_ops/evidence/adapters/allure.py` | 延迟 import `allure`；未安装时降级为 `NullReporter` 且不报错 | 已完成 |
| 4.13 | 公共面收口 | `ui_ops/__init__.py` | `__all__` 与实现一致；`from ui_ops import Scope, View, Locator, Element, check` 全部可用 | 已完成 |
| 4.14 | 回归测试 | `base/ui_ops/tests/test_target_model.py`、`test_check.py`、`test_view.py` | 见下节 | 已完成 |

---

## 二、验收标准（本阶段整体）

- [ ] `.venv\Scripts\python.exe -m pytest base/ui_ops/tests -q` 全绿
- [ ] `.venv\Scripts\python.exe -m pytest base/playwright_ops/tests -q` → 28 passed
- [ ] 架构测试全绿（收口 0 违反、新包不 import 旧包）
- [ ] **链式契约可执行**：交互链、等待链、下钻链、集合遍历四类各有测试
- [ ] **默认严格生效**：多匹配抛 `TargetAmbiguous` 并携带 `matches`
- [ ] **描述符不缓存**：切页前后同一定位器解析到不同页面
- [ ] `Element.all` 可升级为集合；`ElementList.nth/first` 可降为单个
- [ ] `ElementList` **不提供** `click` / `fill`（集合语义不混入单元素动作）
- [ ] 「属性即取值、方法即状态」约定成立：属性访问等待，`exists()` / `is_visible()` 立即返回
- [ ] `Element` **不实现** `__call__`（`view.x()` 是明确错误）
- [ ] `check()` 失败产生 `EvidenceBundle`，且证据来自失败发生的那一页
- [ ] 未安装 `allure` 时包可正常导入
- [ ] **旧包与业务层零改动**

---

## 三、回归测试清单

### 描述符与 View（`test_view.py`）

| # | 测试 | 守护的语义 |
|---|---|---|
| 1 | `test_descriptor_is_real_class_attribute` | 描述符是真类属性（IDE 可补全、可枚举） |
| 2 | `test_locators_collected_into_dunder_locators` | `__init_subclass__` 收集 |
| 3 | `test_descriptor_reresolves_after_page_switch` | **每次访问重新解析** |
| 4 | `test_descriptor_does_not_cache_element` | 不在 `View.__init__` 缓存 Element |
| 5 | `test_view_route_params_formatted` | `route` 参数格式化 |
| 6 | `test_view_next_navigates_and_returns` | `next()` 导航并返回新 View |
| 7 | `test_view_registry_breaks_circular_import` | 按类解析打破循环 import |
| 8 | `test_contract_check_detects_duplicate_key` | 契约自检：重复定位器 key |
| 9 | `test_contract_check_detects_unused_locator` | 契约自检：未使用定位器 |

### Target 语义（`test_target_model.py`）

| # | 测试 | 守护的语义 |
|---|---|---|
| 10 | `test_single_target_strict_raises_on_multi_match` | R1 默认严格 |
| 11 | `test_single_target_raises_on_zero_match` | 0 匹配 |
| 12 | `test_explicit_first_takes_first` | 显式 `.first` |
| 13 | `test_many_declaration_returns_element_list` | `.many()` |
| 14 | `test_element_all_upgrades_to_list` | R2 单个→集合 |
| 15 | `test_list_nth_returns_element` | R2 集合→单个 |
| 16 | `test_find_composes_resolver` | R3 下钻组合 |
| 17 | `test_frame_narrows_scope_chain` | frame 链 |
| 18 | `test_where_narrows_by_text` | 语义收窄 |
| 19 | `test_element_list_has_no_click` | 集合不混入单元素动作 |
| 20 | `test_element_list_each_applies_action` | `each()` 批量 |
| 21 | `test_element_list_iteration_and_index` | 迭代与索引 |
| 22 | `test_property_read_waits` | 属性即取值（等待） |
| 23 | `test_boolean_query_does_not_wait` | 方法即状态（不等待） |
| 24 | `test_element_is_not_callable` | 刻意不提供 `__call__` |
| 25 | `test_parameterized_locator_returns_narrowed_element` | 参数化收窄（一行写法） |

### 链式契约（同文件）

| # | 测试 | 守护的语义 |
|---|---|---|
| 26 | `test_interaction_chain_returns_self` | `click().press()` |
| 27 | `test_wait_chain_returns_self` | `wait_until_visible().click()` |
| 28 | `test_drill_chain_composes` | `panel.find().nth().find().click()` |
| 29 | `test_value_access_terminates_chain` | 取值类返回值 |
| 30 | `test_collection_iteration_chain` | `for row in view.rows: row.click()` |

### Check 与证据（`test_check.py`）

| # | 测试 | 守护的语义 |
|---|---|---|
| 31 | `test_check_methods_match_playwright_names` | 方法名与 `expect` 一致 |
| 32 | `test_check_failure_raises_expectation_error` | 失败抛 `ExpectationError` |
| 33 | `test_check_failure_carries_evidence` | 失败携带证据包 |
| 34 | `test_evidence_uses_failing_page` | 证据取自失败页 |
| 35 | `test_evidence_collection_failure_does_not_mask_assertion` | 采集失败不掩盖原始断言 |
| 36 | `test_soft_check_collects_and_continues` | 软断言收集后继续 |
| 37 | `test_null_reporter_is_default` | 零依赖默认实现 |
| 38 | `test_allure_adapter_degrades_when_missing` | 未装 allure 时降级 |
| 39 | `test_check_desc_included_in_report` | 业务描述进报告 |
| 40 | `test_view_intent_method_records_step` | 意图方法自动记步骤 |

### 证据层本身（`test_evidence.py`，Phase 4 补充）

上表把证据当作 `check` 的附属来测；**证据层自己的四项语义另有独立的 `test_evidence.py`**，不靠断言失败顺带覆盖：

| # | 测试 | 守护的语义 |
|---|---|---|
| 41 | 证据包**物化** | `EvidenceBundle` 真的落地（截图 / DOM / 定位器解析结果 / 网络尾部），不是只造了个对象 |
| 42 | **采集器单项失败** | 某一项采集失败（如截图超时）不中断其余项，且如实记进 `warnings` |
| 43 | **网络尾部** | 取到的是「最近 N 条」而不是全量；URL / method / 状态如实 |
| 44 | **基集合匹配数** | 每个定位器记下「解析时匹配到几个」——这是「定位器悄悄匹配错元素」的唯一线索 |

运行命令：

```powershell
.venv\Scripts\python.exe -m pytest base/ui_ops/tests -q
.venv\Scripts\python.exe -m pytest base/ui_ops/tests/test_target_model.py -v
.venv\Scripts\python.exe -m pytest base/ui_ops/tests/test_check.py -v
```

---

## 四、回滚方案

删除 `ui/`、`verify/`、`evidence/` 三个目录，回退到 Phase 3 状态（此时新包只有 engine + adapter + scope，可用但不能写 View）。阶段开始时备份为 `base/ui_ops.bak-phase4/`。

---

## 五、风险与应对

| 风险 | 影响 | 应对 |
|---|---|---|
| 描述符的 `__get__` 被误写成缓存 | 切页后静默失效（**最危险的回归**） | 专项测试 3 + 在 `Locator` 源码处加醒目注释 |
| 「默认严格」在真实页面大面积误报 | Phase 6 迁移阻塞 | Phase 1 的 H3 已验证过；若 Phase 1 结论是「误报偏高」，此处按结论调整默认策略 |
| 链式契约在实现中破功（某个方法忘了 `return self`） | 使用者链条断裂，体验退化 | 测试 26~30 覆盖四类链；新增方法时对照契约表 |
| 证据采集本身出错掩盖真实失败 | 排查困难 | `collector` 全程 try/except，单项失败只记 warning；测试 35 守护 |
| `check()` 与 Playwright `expect` 命名漂移 | 失去「零学习成本」优势 | 测试 31 直接对照 `expect` 的方法名 |
| View 注册表引入全局状态 | 违背无全局可变状态约束 | 注册表按 `Scope` 或按类持有，不做模块级 dict；架构测试第 3 条守护 |

---

## 六、本阶段完成后可以兑现的能力

| 能力 | 量化收益（基于 Phase 6 的实测耦合面） |
|---|---|
| 定位器声明化 | Phase 6 中 426 处 `self.element()` 从「13 行 getter」变「1 行声明」 |
| 描述符每次重新解析 | 多标签场景定位器自动生效，无需重建对象 |
| 默认严格 | 426 处定位器迁移时暴露出的松定位器问题可被立即发现 |
| `check()` | 为 `application/` 层补断言提供低成本手段 |
| 框架自动记步骤 | Phase 6 中 387 处 `attach_allure` 可直接删除 |
| Reporter 协议 | Allure 变成可替换适配器；包可在无 pytest / 无 allure 环境使用 |
