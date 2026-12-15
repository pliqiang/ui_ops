# ui_ops 构建与迁移 — 分阶段任务清单

**配套设计文档**: [../architecture/README.md](../architecture/README.md)
**当前状态**: 框架轨（Phase 0–5）**已全部完成**；业务迁移轨（Phase 6）**暂缓**
**最后更新**: 2026-09-17

**两个已确认的决策**（见 [../architecture/06-roadmap.md](../architecture/06-roadmap.md) 第七节）：
1. 新框架落在 **`base/ui_ops/`**，从零编写，**不提供旧 API 兼容**
2. 范围到 **框架层 + 业务层分批迁移**（不止于框架层）

---

## 一、两条轨道

本计划由两条并行轨道构成，它们在 Phase 4 之后可以同时推进：

| 轨道 | 范围 | 阶段 |
|---|---|---|
| **框架构建轨** | `base/ui_ops/` 从零到完整 | Phase 0 → 5 |
| **业务迁移轨** | `business/` 与 `application/` 分批切到新包 | Phase 6（Phase 4 后可与 5 并行） |

```mermaid
graph LR
  P0[Phase 0<br/>骨架与公共面] --> P1[Phase 1<br/>纵切验证]
  P1 --> P2[Phase 2<br/>engine 完整化]
  P2 --> P3[Phase 3<br/>adapter 与 scope]
  P3 --> P4[Phase 4<br/>ui 与 verify]
  P4 --> P5[Phase 5<br/>pytest 插件]
  P4 --> P6[Phase 6<br/>业务分批迁移]
  P5 --> P6
  P6 --> DONE[删除旧包]
```

---

## 二、阶段总览

| 阶段 | 目标 | 依赖 | 预估 | 风险 | 状态 |
|---|---|---|---|---|---|
| [Phase 0](phase-0-skeleton.md) | 新包骨架、公共 API 面、测试基建 | — | 1 人日 | 低 | ✅ **已完成** |
| [Phase 1](phase-1-vertical-slice.md) | 纵切验证：跑通一条真实链路，验证核心设计假设 | Phase 0 | 2 人日 | **中**（可能推翻设计） | ✅ **已完成**（5 个假设：4 成立、1 部分成立） |
| [Phase 2](phase-2-engine.md) | engine 完整化：连接策略、资源栈、装配、超时、能力、事件 | Phase 1 | 2~3 人日 | 中 | ✅ **已完成** |
| [Phase 3](phase-3-adapter-scope.md) | adapter 与 scope 完整化：原语、异常层次、导航、多标签 | Phase 2 | 3 人日 | 中 | ✅ **已完成** |
| [Phase 4](phase-4-ui-verify.md) | ui 与 verify：View、描述符、Element、Check、evidence 协议 | Phase 3 | 3~4 人日 | 中 | ✅ **已完成** |
| [Phase 5](phase-5-pytest-plugin.md) | pytest 插件与作用域阶梯 | Phase 4 | 2~3 人日 | 中 | ✅ **已完成**（12/12 任务；5.11 的 `application/` 接入被「只改 `base/ui_ops/`」约束挡住） |
| [Phase 6](phase-6-business-migration.md) | 业务层分批迁移 + 删除旧包 | Phase 4 | 见文档 | **高** | ⏸ **暂缓**（当前只做框架架构，不迁移业务） |

**框架层（Phase 0~5）合计约 13~16 人日，已全部落地**（下列数字为 **2026-09-19 实测**，此前几版里的 13714 / 14251 / 14658 行等口径均已过期）：

| 口径 | 实测值 |
|---|---|
| 包规模 | **15847 行**（53 个 `.py`） |
| 测试文件 | 42 个 `test_*.py`（`tests/` 下另有替身与支持模块） |
| `base/ui_ops/tests` | **687 passed / 2 skipped**（合计 689 条） |
| `base/playwright_ops/tests` | 28 passed（并行期基线） |
| 合计 | **715 passed / 2 skipped** |

> 后续状态与剩余清单见 [`base/ui_ops/REMAINING_WORK.md`](../../base/ui_ops/REMAINING_WORK.md)。

---

## 三、并行期四条规则（全阶段有效）

| # | 规则 | 违反的后果 |
|---|---|---|
| 1 | **旧包冻结**：`base/playwright_ops/` 迁移期间不新增功能、不做重构，只允许修阻塞性 bug | 两边同时演进会产生冲突；旧包的行为基线失效 |
| 2 | **新包自足**：`base/ui_ops/` 不得 import 旧包任何模块 | 分批迁移退化成跨包泥球 |
| 3 | **一次只切一个模块**：Phase 6 中每次只把一个 POM 模块切到新包，切完立刻跑该模块用例 | 失去可验证边界与回滚点 |
| 4 | **替身必须与实测行为一致**：替身的每一条「善意副作用」都要有**真实浏览器用例对照** | 替身会**生产假绿**——它们「看起来对」，于是把只有真浏览器才暴露的缺陷挡住（Phase 3 实测：`Scope._pump` 第一版在替身上全绿，在真实浏览器上完全失效） |

---

## 四、统一验收总则

每个阶段结束时，以下命令必须全绿：

```powershell
# 新框架的测试（从仓库根执行）
.venv\Scripts\python.exe -m pytest base/ui_ops/tests -q

# 旧包的基线测试（并行期必须保持全绿，证明旧包未被破坏）
.venv\Scripts\python.exe -m pytest base/playwright_ops/tests -q

# 语法与导入完整性
.venv\Scripts\python.exe -m compileall -q base/ui_ops/ui_ops
```

**旧包基线**：28 passed（`base/playwright_ops/tests/test_playwright_ops_regressions.py`，2026-09-10 实测）。

**每个阶段的硬性约束**：

1. 阶段结束时**旧包 28 条测试仍全绿**（证明冻结规则未被破坏）
2. 阶段结束时**项目整体可运行**——因为旧包不动，这一点天然成立；若某阶段破坏了它，说明越界了
3. 阶段自带回归测试，不得把测试补写推到下一阶段
4. 阶段可独立回滚（删除 `base/ui_ops/` 或还原单个 POM 模块的 import）
5. 不跨阶段偷做

---

## 五、架构测试即进度度量

Phase 0 引入的 `base/ui_ops/tests/test_architecture.py` 中：

```python
def test_only_engine_and_adapter_touch_playwright():
    """收口规则：除 engine/ 与 adapter/ 外，任何模块不得 import playwright"""
```

**新包从第一天起就要求 0 违反**——这是「新写而非改造」带来的直接好处：不再需要「基线 13 → 递减到 0」的过渡机制，规则从一开始就是硬约束。

在旧的原地改造方案中，这条测试的违反数是 13（旧包实测值，见 [../architecture/01-current-state.md](../architecture/01-current-state.md) 第 2.1 节）。新包不需要经历这个过渡。

---

## 六、环境与前置事实

| 事项 | 事实 |
|---|---|
| 测试运行 | 从仓库根执行 `.venv\Scripts\python.exe -m pytest <路径> -q`（已实测可用） |
| 包未安装 | `playwright_ops` 与 `ui_ops` 均未安装进 `.venv`，测试文件内需用显式 `sys.path` 引导 |
| 业务层不可导入 | `web_ops`、`elbe_api`、`shared_utils`、`db_orm` 均未安装；`db_orm` 来自内部包 `db-orm`。**测试必须自带测试替身，不得依赖业务层** |
| 非 git 仓库 | 仓库根无 `.git`，回滚依赖文件级快照（`base/ui_ops.bak-phaseN/`），不能用 `git revert` |
| 代码注释语言 | 中文 |
| Playwright 版本 | `pyproject.toml` 锁定 **`playwright==1.62.0`**（2026-09-14 从 `1.48.0` 升级，零行为回归的记录见 [../architecture/07-launch-profiles.md](../architecture/07-launch-profiles.md) §14.7 与 [../../base/ui_ops/REMAINING_WORK.md](../../base/ui_ops/REMAINING_WORK.md) §八）。**本文此行原文写 `1.48.0`，已过期** |
| **浏览器二进制（Phase 1 实测，带版本前提）** | 在 `1.48.0` 时代本机缺它要求的 `chromium-1140` → bundled 不可用；测试改用系统 Chrome（`channel="chrome"`），**需在子进程里探测**（bundled → chrome → msedge，都不可用则 `pytest.skip`）。**不要为此下载安装浏览器**。⚠️ **升级到 1.62 后"缺哪个版本"这个结论需要重新核对**——探测机制本身仍然有效 |
| **同步 API 进程级陷阱（Phase 1 实测）** | 一次失败的 `sync_playwright()` 会把事件循环状态留在进程里，同进程第二次 `start()` 报 `It looks like you are using Playwright Sync API inside the asyncio loop`。**任何「试错式启动」必须放子进程**；Phase 5 的 pytest 插件（session 级 fixture）尤其要遵守 |
| **子进程输出编码** | Windows 下子进程读取须显式 `encoding="utf-8"`，否则中文输出触发 GBK `UnicodeDecodeError` |
| 旧包基线 | 28 条回归测试全绿，作为并行期的行为基线 |

---

## 七、任务状态维护约定

- 各 phase 文档的任务表 `状态` 列取值：`待开始` / `进行中` / `已完成` / `已阻塞`
- 完成一项任务时同步更新该行状态与「产出物」列的实际路径
- 阶段整体完成时更新本文档第二节的状态列
- **若 Phase 1 的任一条设计假设被证伪**，必须在此处与 [../architecture/06-roadmap.md](../architecture/06-roadmap.md) 同步记录，并按停止条件第 1 条回到设计阶段
