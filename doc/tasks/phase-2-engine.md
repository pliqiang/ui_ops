# Phase 2 · engine 完整化

**目标**: 把 Phase 1 的最小 engine 补成完整实现——四种连接策略、资源所有权、参数装配校验、超时统一、引擎能力挂载、事件归一化。

**前置依赖**: [Phase 1](phase-1-vertical-slice.md)
**预估工作量**: 2~3 人日
**风险等级**: **中** —— 范围清晰、可用替身单测，但连接策略与资源所有权是新概念，需要仔细落地

**背景**: 见 [../architecture/04-engine-layer.md](../architecture/04-engine-layer.md)（本阶段的完整设计依据）。

**本阶段不涉及**: `adapter/` 的交互原语完善（Phase 3）、`scope/` 的导航与身份（Phase 3）、录制与取证策略（Phase 4/5）。engine 只提供 tracing / video 的**能力包装**，不决定何时使用。

---

## 任务清单

| # | 任务 | 产出物 | 验收标准 | 状态 |
|---|---|---|---|---|
| 2.1 | 纯数据配置完整化 | `ui_ops/engine/options.py` | `EngineOptions` / `ContextOptions` / `Timeouts` 全部 `frozen=True`；支持 `fork(**overrides)` 派生；**单位统一为秒**；`Timeouts` 覆盖 launch/connect/context/navigation/action/expectation/event/download/shutdown_grace | 已完成 |
| 2.1b | `ms()` 提到中立叶子 | `ui_ops/units.py` | 秒→毫秒的**唯一**换算点；不依赖任何内部模块；engine 与 adapter 各自导入它，**engine 不得 import adapter**（见 [../architecture/04-engine-layer.md](../architecture/04-engine-layer.md) 第二节「Phase 1 实测后的两处调整」） | 已完成 |
| 2.2 | 参数装配器完整化 | `ui_ops/engine/assembly.py` | 显式映射表（launch / context 两张）；`inspect.signature` 白名单校验，未知字段抛 `ConfigError`；`None` = 不设置，**空容器不丢弃** | 已完成 |
| 2.3 | 资源栈完整化 | `ui_ops/engine/stack.py` | 登记即拥有；`close_own(owner)` **按 owner 过滤后逆序释放**——不能写成「只弹栈顶连续段」，交错场景会静默空释放（见 [../architecture/04-engine-layer.md](../architecture/04-engine-layer.md) 决策 2）；幂等、单个失败不中断其余并记 warning | 已完成 |
| 2.4 | 四种连接策略 | `ui_ops/engine/strategies.py` | `LocalLaunch` / `CdpConnect` / `WsConnect` / `PersistentLaunch`；统一返回 `OpenResult(browser, context, owns_browser)`；持久化模式 `browser is None` | 已完成 |
| 2.5 | `Engine` 门面完整化 | `ui_ops/engine/engine.py` | 策略选择；启动重试（沿用旧包 3 次 + 退避语义）；`shutdown()` 只 `close_own(self._owner)`（**owner 用实例唯一标识如 `engine#1`，不用层名**）；`owns_browser=False` 时不关浏览器。**Phase 2 实测补充**：驱动只启动一次、**不随重试重启**——一次失败的 `sync_playwright()` 会把事件循环状态留在进程里，同进程第二次 `start()` 必然报 asyncio 错误，所以旧包「每次尝试都重新 `start()`」照抄不得；重试只包住策略的开启动作，回归断言「3 次尝试、退避 `[0.5, 1.0]`、`start` 只出现 1 次」 | 已完成 |
| 2.6 | `Context` 句柄完整化 | `ui_ops/engine/context.py` | 创建/关闭；能力挂载点（tracing、CDP）；事件源；`video_artifacts()` 在关闭后可读 | 已完成 |
| 2.7 | `PageHandle` 完整化 | `ui_ops/engine/page.py` | 创建/关闭/激活；frame 作用域链的**起点**（链的**拼接与解析在适配层**——engine 认识 Locator 会违反接口契约，见 [../architecture/04-engine-layer.md](../architecture/04-engine-layer.md) 决策 7）；`screenshot()` 原语；`storage(kind, key, value)` / `clear_storage(kind)` | 已完成 |
| 2.8 | 框架事件类型 | `ui_ops/engine/events.py` | `PageOpened` / `DownloadStarted` / `DialogOpened` / `RequestFailed` 全为 frozen dataclass，**字段不含 Playwright 类型** | 已完成 |
| 2.9 | 引擎能力包装 | `ui_ops/engine/capabilities.py` | tracing start/stop 薄包装；CDP session；**不含任何「何时录」的策略** | 已完成 |
| 2.10 | 版本垫片 | `ui_ops/engine/compat.py` | 声明验证过的 Playwright 版本区间；低于最低版本抛 `EngineError`，高于已知版本发 warning；记录本项目依赖 1.48.0 | 已完成 |
| 2.11 | 收口检查 | `ui_ops/engine/` 全部文件 | 架构测试第 1 条保持绿灯（`playwright` 只出现在 engine 与 adapter） | 已完成 |
| 2.12 | 回归测试 | `base/ui_ops/tests/test_engine_*.py` | 见下节 | 已完成 |

---

## 验收标准（本阶段整体）

- [ ] `.venv\Scripts\python.exe -m pytest base/ui_ops/tests -q` 全绿
- [ ] `.venv\Scripts\python.exe -m pytest base/playwright_ops/tests -q` → 28 passed
- [ ] 架构测试全绿：收口 0 违反、新包不 import 旧包、无模块级可变全局
- [ ] **引擎层可在无真实浏览器下单测**（用 Phase 0 的替身替换 Playwright 对象）
- [ ] 四种连接策略各有测试；`owns_browser=False` 时 `shutdown()` 不关浏览器
- [ ] 资源释放顺序为创建顺序逆序，且单个失败不影响其余
- [ ] 装配期即拒绝未知字段（而非运行时 `TypeError`）
- [ ] 空容器参数不被静默丢弃
- [ ] 全部超时以秒表达
- [ ] **旧包与业务层零改动**

---

## 回归测试清单

| # | 测试 | 守护的语义 |
|---|---|---|
| 1 | `test_options_are_immutable_and_forkable` | 配置不可变，覆盖走 `fork` 不原地改 |
| 2 | `test_timeouts_are_seconds_everywhere` | 单位统一为秒（旧包 `PageIframe` 的毫秒是反例） |
| 3 | `test_assembly_rejects_unknown_field` | 白名单校验在装配期生效 |
| 4 | `test_assembly_keeps_empty_container` | 空 list/dict 不丢弃 |
| 5 | `test_assembly_drops_none_only` | `None` 表示用引擎默认 |
| 6 | `test_assembly_launch_and_context_maps_are_explicit` | 映射表显式，不靠反射 |
| 7 | `test_resource_stack_closes_in_reverse_order` | 逆序释放 |
| 8 | `test_resource_stack_close_own_isolated` | 分层释放不代管他人资源 |
| 9 | `test_resource_stack_survives_one_failing_close` | 单个失败不中断其余 |
| 10 | `test_local_strategy_owns_browser` | 本地启动拥有浏览器 |
| 11 | `test_cdp_strategy_does_not_own_browser` | 连上去的浏览器不被我们关 |
| 12 | `test_persistent_strategy_returns_context_only` | 持久化模式 `browser is None` |
| 13 | `test_ws_strategy_connects_endpoint` | WebSocket 连接 |
| 14 | `test_engine_shutdown_skips_non_owned_browser` | `owns_browser=False` 时不调 `close()` |
| 15 | `test_duplicate_create_context_is_tracked` | 重复建 context 全部被登记（**旧包此处会泄漏**） |
| 16 | `test_engine_retries_launch_with_backoff` | 启动重试语义与旧包一致 |
| 17 | `test_engine_public_api_is_mockable` | 公开方法只收发框架类型 |
| 18 | `test_events_use_framework_types_only` | 事件字段不含 Playwright 类型 |
| 19 | `test_context_video_artifacts_after_close` | 视频产物关闭后可读 |
| 20 | `test_tracing_capability_has_no_policy` | tracing 包装不含策略判断 |
| 21 | `test_compat_warns_on_untested_version` | 高于已知版本发 warning |
| 22 | `test_compat_rejects_too_old_version` | 低于最低版本抛 `EngineError` |

运行命令：

```powershell
.venv\Scripts\python.exe -m pytest base/ui_ops/tests -q
.venv\Scripts\python.exe -m pytest base/ui_ops/tests -k engine -v
```

---

## 回滚方案

删除 `base/ui_ops/ui_ops/engine/` 中本阶段新增的文件，回退到 Phase 1 的最小 engine 版本。

**建议做法**：Phase 开始时把 `base/ui_ops/` 复制为 `base/ui_ops.bak-phase2/`。

---

## 风险与应对

| 风险 | 影响 | 应对 |
|---|---|---|
| 连接策略引入后资源释放语义混乱 | 泄漏或误关用户浏览器 | `owns_browser` 是唯一判据 + 专项测试 11/14；在 `OpenResult` docstring 中写明所有权约定 |
| `CdpConnect` / `WsConnect` 无真实验证环境 | 写了但没跑过 | 本阶段至少用替身验证参数装配与释放路径；真实连接测试标记为 `@pytest.mark.manual`，在 Phase 6 前补做 |
| 引擎能力包装里悄悄混入策略 | 重蹈旧包 `RecordingManager` 覆辙 | 测试 20 守护；代码评审时对 `capabilities.py` 逐行问「这是机械动作还是策略判断」 |
| 版本区间定得过紧 | 换环境即报错 | `compat.py` 只对「已知不兼容」的低版本硬失败，其余 warning |
| 为通过架构测试而把代码塞进 `adapter/` | 边界形同虚设 | 架构测试只保证「不越界」，不保证「放对位置」；需靠评审 + Phase 3 的接口契约表约束 |

---

## 本阶段完成后可以兑现的能力

| 能力 | 收益 |
|---|---|
| 引擎层可无浏览器单测 | 这一层自身的回归速度从「分钟级」降到「毫秒级」 |
| 装配期校验 | 配置写错立刻报错，不再有运行时 `TypeError` 惊喜 |
| 连接策略可扩展 | 支持调试用 CDP 连接、远程浏览器、持久化目录三种真实场景 |
| 资源登记制 | 泄漏从结构上消除，不再依赖 `browser.close()` 兜底 |
| 超时单一事实源 | 消除旧包「四处 `rtime` + 一处毫秒」的单位陷阱 |
