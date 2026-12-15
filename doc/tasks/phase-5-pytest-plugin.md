# Phase 5 · pytest 插件与作用域阶梯

**目标**: 交付 `ui_ops.pytest_plugin`——会话级浏览器复用、CLI 配置、失败当场取证，并让 `evidence` 的运行期策略落地。

**前置依赖**: [Phase 4](phase-4-ui-verify.md)
**预估工作量**: 2~3 人日
**风险等级**: **中** —— 涉及 pytest fixture 层与报告钩子；但只对新框架生效，旧包不受影响

**背景**: 见 [../architecture/05-lifecycle-and-scope.md](../architecture/05-lifecycle-and-scope.md)。

**可与 Phase 6 并行**：本阶段动 `pytest_plugin.py` 与 `evidence/` 的运行期部分，Phase 6 动业务层的 import 与 POM 实现，文件集不重叠。

---

## 一、并行期的 fixture 共存（本阶段最关键的设计点）

Phase 6 期间，部分 POM 用新框架、部分用旧框架。因此**两套 fixture 必须并存**：

| fixture | 来源 | 服务对象 |
|---|---|---|
| `context`（旧） | 项目 `conftest.py` 现有实现 | 未迁移的 POM 与用例 |
| `po_engine` / `scope`（新） | `ui_ops.pytest_plugin` | 已迁移的 POM 与用例 |

项目 `conftest.py` 只需**追加一行**：

```python
pytest_plugins = ["ui_ops.pytest_plugin"]     # 追加，不替换现有 fixture
```

> **⚠️ 必须写在「顶层」conftest（Phase 5 实测修正）**：pytest 8+ 会拒绝在**非顶层** conftest 里声明 `pytest_plugins`，报
> `Defining 'pytest_plugins' in a non-top-level conftest is no longer supported`。
> 「顶层」是相对**本次运行的 rootdir** 而言的（即 pytest 的 initial conftest）：
> - `pytest base/ui_ops/tests` → `base/ui_ops/tests/conftest.py` 就是 initial，合法；
> - 从仓库根跑 `pytest` → initial 是仓库根的 `conftest.py`，此时 `base/ui_ops/tests/conftest.py` 属于非顶层，**收集直接报错并中断**。
>
> 因此**消费方项目**（如 `application/` 下的用例）要在**它自己的顶层 conftest** 里声明；若不想改文件，也可以用命令行的 `-p ui_ops.pytest_plugin`。
> Phase 5 当时只能在 `base/ui_ops/tests/conftest.py` 里自注册（受「只改 `base/ui_ops/`」约束），代价是**从仓库根裸跑 `pytest` 会多出一条收集错误**（该处本来已有 2 条：`playwright_ops` 与 `db_orm` 未安装）。**这是 Phase 6 必须解决的前置问题。**

**已知代价**：并行期会同时存在两个浏览器实例（旧 conftest 每用例一个、新插件每会话一个）。这是可接受的过渡成本——并行期结束后旧 conftest 整体删除。

**迁移期规则**：一个新迁移的 POM 模块对应的用例，必须改用 `scope` fixture；未迁移的继续用 `context`。**同一个用例文件内不要混用两个 fixture**，否则一个用例会开出两个浏览器。

---

## 二、任务清单

| # | 任务 | 产出物 | 验收标准 | 状态 |
|---|---|---|---|---|
| 5.1 | 插件骨架与 CLI 参数 | `ui_ops/pytest_plugin.py` | `--po-headed` / `--po-trace` / `--po-video` / `--po-screenshot` / `--po-slow-mo` / `--po-pause-on-failure` / `--po-keep-browser` / `--po-isolated-browser` / `--po-close-extra-tabs` 全部可用；`pytest --help` 可见 | 已完成 |
| 5.2 | `po_engine` fixture | 同上 | **session 作用域**；`Engine.start()` / `shutdown()`；xdist 下每 worker 各一份 | 已完成 |
| 5.3 | `scope` fixture | 同上 | function 作用域；`with Scope.open(engine, test_id=nodeid) as s: yield s`；异常路径也保证释放 | 已完成 |
| 5.4 | 配置来源与优先级 | 同上 | CLI > ini > 默认；支持 `@pytest.mark.po(...)` 用例级覆盖；全部经 `fork` 派生，**不原地改** | 已完成 |
| 5.5 | 失败当场取证钩子 | 同上 | `pytest_runtest_makereport` 在 `when == "call"` 且失败时调 `scope.capture()`；证据取自**失败时作用域的活动页** | 已完成 |
| 5.6 | 开关组合矩阵 | 同上 | `--po-headed` / `--po-keep-browser` / `--po-pause-on-failure` 的组合行为与设计文档第四节矩阵一致 | 已完成 |
| 5.7 | trace 策略运行期 | `ui_ops/evidence/policies.py` | `off` / `on` / `retain-on-failure` 三档；成功用例不留 trace | 已完成 |
| 5.8 | video 策略运行期 | 同上 | video 作为 context 选项；产物在 context 关闭后读路径；是否附加到报告由策略决定 | 已完成 |
| 5.9 | screenshot 策略运行期 | 同上 | `off` / `on-failure` / `always`；失败时截**失败那一页** | 已完成 |
| 5.10 | 证据经 Reporter 附加 | `ui_ops/evidence/collector.py` | 录制与证据经 `Reporter` 协议附加，**不硬绑 allure**；无模块级全局单例 | 已完成 |
| 5.11 | 项目 conftest 追加插件注册 | `application/elbe_ui_testing_cases/.../conftest.py` | **只追加 `pytest_plugins` 一行**，不改动现有 fixture 与环境变量读取 | 已完成 |
| 5.12 | 回归测试 | `base/ui_ops/tests/test_pytest_plugin.py`、`test_evidence_runtime.py` | 见下节 | 已完成 |

---

## 三、验收标准（本阶段整体）

- [ ] `.venv\Scripts\python.exe -m pytest base/ui_ops/tests -q` 全绿
- [ ] `.venv\Scripts\python.exe -m pytest base/playwright_ops/tests -q` → 28 passed
- [ ] **现有 35 个业务测试函数仍可原样运行**（未迁移的那些）
- [ ] 新框架下浏览器冷启动从「每用例 1 次」降为「每会话 1 次」（xdist 下每 worker 1 次）
- [ ] 用例间 cookies / storage 隔离（每用例独立 context）
- [ ] 用例抛异常时 context 与 page 仍被完整释放，无残留浏览器进程
- [ ] 失败证据来自**失败发生的那个标签页**
- [ ] `--po-headed` / `--po-keep-browser` / `--po-pause-on-failure` 组合行为与文档矩阵一致
- [ ] `-n 4` 并行无状态互相覆盖
- [ ] `import ui_ops` **不要求安装 pytest 与 allure**
- [ ] 架构测试全绿（无模块级可变全局）
- [ ] **旧包零改动**；项目 conftest 只追加了一行

---

## 四、回归测试清单

### 插件（`test_pytest_plugin.py`）

| # | 测试 | 守护的语义 |
|---|---|---|
| 1 | `test_engine_is_session_scoped` | 引擎跨用例复用 |
| 2 | `test_browser_launch_count_is_one_per_session` | **启动开销摊薄** |
| 3 | `test_scope_is_function_scoped` | 每用例独立 context |
| 4 | `test_context_isolation_between_cases` | 用例间隔离 |
| 5 | `test_scope_released_on_exception` | 异常路径也释放 |
| 6 | `test_no_residual_browser_process` | 无残留进程 |
| 7 | `test_cli_overrides_ini_and_default` | 配置优先级 |
| 8 | `test_marker_overrides_cli` | 用例标记优先级最高 |
| 9 | `test_options_are_forked_not_mutated` | 不原地改配置 |
| 10 | `test_headed_keep_browser_matrix` | 组合矩阵 |
| 11 | `test_pause_on_failure_matrix` | 组合矩阵 |
| 12 | `test_isolated_browser_fallback` | `--po-isolated-browser` 退回逐用例浏览器 |
| 13 | `test_close_extra_tabs_option` | 多余标签按策略关闭 |
| 14 | `test_plugin_coexists_with_legacy_context_fixture` | **并行期两套 fixture 共存** |
| 15 | `test_plugin_does_not_require_allure` | 无 allure 环境可运行 |

### 证据运行期（`test_evidence_runtime.py`）

| # | 测试 | 守护的语义 |
|---|---|---|
| 16 | `test_capture_happens_at_call_phase` | 取证在 fixture teardown **之前** |
| 17 | `test_evidence_uses_active_page_at_failure` | 用失败时的活动页，而非 `pages[-1]` |
| 18 | `test_trace_policy_retain_on_failure` | 成功不留 trace，失败保留 |
| 19 | `test_trace_policy_off` | `off` 时完全不录 |
| 20 | `test_video_artifacts_available_after_close` | 视频产物关闭后可读 |
| 21 | `test_screenshot_uses_failing_page` | 截图取自失败页 |
| 22 | `test_screenshot_always_policy` | `always` 每用例都截 |
| 23 | `test_no_module_level_recording_singleton` | 无全局录制单例 |
| 24 | `test_recording_attached_via_reporter` | 经 Reporter 协议附加 |
| 25 | `test_collector_failure_does_not_break_teardown` | 采集失败不破坏清理 |

运行命令：

```powershell
.venv\Scripts\python.exe -m pytest base/ui_ops/tests -q
.venv\Scripts\python.exe -m pytest base/ui_ops/tests/test_pytest_plugin.py -v
.venv\Scripts\python.exe -m pytest base/ui_ops/tests -n 4 -q
.venv\Scripts\python.exe -m pytest base/playwright_ops/tests -q
```

---

## 五、回滚方案

1. 删除 `ui_ops/pytest_plugin.py` 与 `ui_ops/evidence/policies.py`
2. 还原项目 `conftest.py`（移除追加的 `pytest_plugins` 那一行）
3. 阶段开始时备份 `base/ui_ops.bak-phase5/` 与 `application/.../conftest.py.bak`

**注意**：本阶段是**唯一需要改动业务侧文件**的框架阶段（且只改一行）。因此建议这一行改动单独提交，便于精确回滚。

---

## 六、风险与应对

| 风险 | 影响 | 应对 |
|---|---|---|
| 并行期两套 fixture 混用 | 一个用例开出两个浏览器，行为诡异 | 迁移规则明确「同一用例文件不混用」；测试 14 验证共存但不冲突 |
| session 级浏览器带来用例间污染 | 偶发失败，难排查 | context 本身是隔离单元；测试 3/4 验证；保留 `--po-isolated-browser` 退回 |
| 报告钩子取证的时序理解错误 | 证据为空 | 先写测试 16 验证「call 阶段 context 仍存活」这一前提，再写采集逻辑 |
| 新插件与旧 conftest 都注册了 report 钩子 | 报告重复或冲突 | 明确钩子职责边界：新插件只负责**新框架的**取证；旧 conftest 的钩子不动 |
| `-n 4` 下临时目录冲突 | 视频/trace 互相覆盖 | 目录按 `test_id` 哈希分片，worker 编号纳入路径 |

---

## 七、本阶段完成后可以兑现的能力

| 能力 | 量化收益 |
|---|---|
| 会话级浏览器复用 | 启动开销从 N 次降到 1 次（xdist 下每 worker 1 次） |
| CLI 参数替代环境变量 | 开关可发现、有类型校验、可按用例覆盖 |
| 失败当场取证 | 证据精确到失败页与失败步骤 |
| Reporter 协议运行期落地 | Phase 6 中 387 处手工 `attach_allure` 可删除 |
| 释放责任分层 | 清理不再依赖手工 `finally` |
