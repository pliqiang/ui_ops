# Phase 6 · 业务层分批迁移与切换

**目标**: 把 `business/` 与 `application/` 从旧包迁到 `ui_ops`，最终删除旧包。

**前置依赖**: [Phase 4](phase-4-ui-verify.md)（可与 [Phase 5](phase-5-pytest-plugin.md) 并行）
**预估工作量**: 按批次计，见第四节
**风险等级**: **高** —— 唯一会改动大量现有代码的阶段

**背景**: 见 [../architecture/06-roadmap.md](../architecture/06-roadmap.md) 第三节（实测工作量）、第二节（并行期规则）、第四节（迁移顺序）。

---

## 零、本阶段开始前必须解决的三件事（Phase 5 遗留）

| # | 问题 | 为什么必须在 Phase 6 解决 |
|---|---|---|
| 1 | **pytest 插件还没有真正的接入点** | Phase 5 只能在 `base/ui_ops/tests/conftest.py` 里自注册（受「只改 `base/ui_ops/`」约束）。消费方用例（`application/`）要用上 `po_scope`，必须在**它自己的顶层 conftest** 里声明 `pytest_plugins`，或用 `-p ui_ops.pytest_plugin`。非顶层 conftest 声明会被 pytest 8+ 直接拒绝 |
| 2 | **从仓库根裸跑 `pytest` 是坏的** | 现有 3 条收集错误：`playwright_ops` 未安装、`db_orm` 未安装、以及 `pytest_plugins` 放在非顶层 conftest。前两条是历史遗留，第三条是 Phase 5 引入。**这是「迁移后能不能跑起来」的第一个验收面** |
| 3 | **业务层无法在本机运行验证** | `web_ops` / `elbe_api` / `shared_orm` 均未安装，业务用例需要测试账号与真实环境。**这意味着 Phase 6 的「验收」不能依赖业务测试全绿**，必须在开始前先确定替代验证手段（见下方） |

**第 3 条是最需要先想清楚的**：本系列前五个阶段的每一步都有可执行的验收命令（`pytest base/ui_ops/tests` 全绿 + 旧包 28 passed + 收口自检）。Phase 6 改动的是**跑不起来的业务代码**，这个安全网不存在。可选替代：

- **静态验收**：迁移后的 POM 模块必须能 `import`（语法与符号层面），且不残留旧包 API（`self.element(` / `wait.timeout(` / `attach_allure` 的计数归零）
- **签名冻结验收**：Phase 6.0.5 预处理后，业务 POM 的公开签名逐条比对迁移前后一致
- **可逆性验收**：目录快照（仓库非 git）能在任一批次后整体回滚，且回滚后静态验收仍通过

**在确定替代验证手段之前，不要开始批次 6.1 的批量改写。**

---

## 一、迁移期硬约束

| # | 约束 | 违反的后果 |
|---|---|---|
| 1 | **POM 的方法名与签名不得改动** | 用例通过 POM 方法驱动界面，签名一变用例就要跟着改，分批迁移退化为大爆炸 |
| 2 | **用例层不得直接访问框架属性**（`xxx_page.wait.*` / `xxx_page.ops.*`） | 实测 99 处、分布在 25/26 个用例文件里；POM 一迁移这些用例就必须同批改，批次边界失效。**这是 6.0.5 预处理要消除的东西** |
| 3 | **一次只切一个 POM 模块** | 失去可验证边界与回滚点 |
| 4 | **同一用例文件内不混用新旧 fixture** | 一个用例会开出两个浏览器 |
| 5 | **旧包冻结** | 两边同时演进会产生冲突，旧包行为基线失效 |
| 6 | **每批切换后立刻跑该模块的相关用例** | 否则问题累积到最后一起爆发 |
| 7 | **`attach_allure` 最后删** | 它的描述文字是重判 `wait.*` 意图的关键信息源（见第三节末） |

### 约束 1 与约束 2 的关系（本阶段最关键的一点）

约束 1（签名冻结）是分批迁移的**技术前提**。但实测表明这个前提**目前不成立**：用例层有 99 处直接访问框架属性，一旦对应 POM 迁移，这些用例就必须同批修改。扇入实测：

| POM 对象 | 出现在多少用例文件 |
|---|---:|
| `login_page` | **25 / 26** |
| `file_space` | 7 |
| `home_page` | 5 |
| 其余 7 个 | ≤3 |

`login_page` 是全部 35 个测试函数的入口，绕不过去——切它的那一刻就等于全量修改。

**所以 6.0.5 预处理是本阶段的必做前置，不是可选项。** 它把这 99 处收进 POM，恢复约束 1 的前提。

---

## 二、实测耦合面（迁移的工作量清单）

全仓实测：`business/` 113 个 .py + `application/` 52 个 .py，共 **约 1346 处**框架耦合点。

| 耦合项 | 数量 | 迁移性质 | 处理方式 |
|---|---:|---|---|
| `attach_allure` | 387 | **纯删除** | 新框架按 View 意图方法自动记步骤；脚本批量删除 |
| `self.element()` | 426 | 半机械 | `def x(self): return self.element(...)` → `x = L.css(...)` |
| 继承 / 导入 `Page` | 60 | 机械 | `from playwright_ops import Page` → `from ui_ops import View`；`class X(Page)` → `class X(View)` |
| `page.ops.` | 61 | 机械 | `goto` → `scope.goto`；`reload` / `go_back` → 对应原语 |
| `self.elements()` / `page.iframe.` | 7 | 机械 | `.many()` 声明 / `el.frame(sel)` |
| `wait.timeout(N)` | **348** | **需逐处重判语义** | 见第三节。**不能简单删**：40% 的下一行是另一个交互动作，需用 `scope.retry(action, until=...)` 替代 |
| 业务层手写重试循环 | **8 处** | 收敛到框架原语 | `for _ in range(N)` / `while time.time()-start<T` / `for attempt in range(N)` 三种写法 → `scope.retry(...)` |
| `wait.network_idle()` | 52 | 语义重判 | `scope.idle()` 或 `check` |
| `wait.api_route(...)` | 5 | 低 | `scope.track()` |
| **合计** | **≈1346** | 其中约 405 处需人工判断 | |

**不受影响的部分**：用例层的 294 处 `self.api.*` 是业务 `AdminApiService` 调用，与框架无关，**完全不动**。

---

## 三、`wait.timeout(N)` 的重判规则（348 处）

这是迁移中唯一无法机械化、也最有价值的部分。每一处必须回答「这里究竟在等什么」，按以下决策表处理：

| 这一处在等什么 | 改成 | 判据 |
|---|---|---|
| 等元素出现 / 可点击 | **删掉**，直接操作 | Playwright 的 actionability + auto-wait 已覆盖 |
| 等接口返回 | `with scope.track("POST", "/api/...") as resp:` | 该步骤前有一个明确的网络动作 |
| 等业务状态收敛（列表出现 N 行、状态变为已完成） | `scope.settle(lambda: ..., desc="...")` | 条件可写成布尔表达式且需要轮询 |
| 等页面加载完成 | `scope.idle()` 或 `scope.goto(...)` 自带等待 | 是整页导航后的等待 |
| 等异步渲染稳定（**无法表达明确条件**） | **保留延迟，但显式化** | 见下方说明 |

### 关于「无法表达明确条件」的残留

旧包里有些 `wait.timeout(N)` 确实没有任何可表达的条件——例如等一个动画结束、等一个后端异步任务开始生效但前端无状态可查。

对这些情况，**不要假装它们不存在，也不要用空转的 `settle` 伪装**，而是用专门的显式延迟出口：

```python
scope.pause(2.0, reason="等动画结束（原文 wait.timeout(2)）")
```

**为什么单独给一个 `pause` 而不是复用 `settle`**：`settle(lambda: True, ...)` 是一个恒真的空转条件，读起来像「有条件的等待」，实际是 sleep——这会掩盖问题。`pause` 直白承认「这里就是需要睡眠」，并用必填的 `reason` 逼迫写下原因。

要求：

1. `reason` 必填——每个残留睡眠都在代码里留下「为什么必须睡」的说明
2. 数量必须记录在迁移报告里，作为「技术债清单」
3. 可用 `--po-fail-on-pause` 在 CI 中禁止或预警

目标是让这类残留**可被审计**：知道有多少、分别在哪、为什么。

### 一个重要的迁移杠杆

实测 348 处 `wait.timeout` 的**前一行**分布：点击 257 处（74%）、输入 29 处（8%）、悬停/拖拽 7 处（2%）、导航 10 处、其他 45 处。

但**不能据此说「86% 可以直接删」**。还要看 sleep **之后**紧接着是什么：

| sleep 之后是 | 数量 | 占比 | 替换方式 |
|---|---:|---:|---|
| 点击 / 右键 / 双击 | 123 | 35% | **不能简单删** → `scope.retry(action, until=...)` |
| 控制语句（if / for / with / return） | 63 | 18% | 逐处判断 |
| 报告（`attach_allure`） | 57 | 16% | 报告描述常已写出意图 → `check(...)` |
| 其他 | 57 | 16% | 逐处判断 |
| 读取 / 判定 | 29 | 8% | `check(...)` 或 `scope.settle(...)` |
| 输入 / 按键 | 16 | 5% | 同「点击」 |
| 导航 | 3 | 1% | `scope.idle()` |

**约 40%（139 处）的 sleep 后面紧跟另一个交互动作**，最典型的是 `点击 → sleep → 点击`，共 **94 处（27%）**：

```python
self.file_space.fav_icon_by_name(name).click()
self.file_space.wait.timeout(1)                 # ← 保护下面这次点击
self.file_space.default_group_item().click()    # ← 没有这个 sleep 就会点空
```

这些 sleep 的作用是**保护紧接着的点击不落空**——原因是页面有 JS 加载动画/遮罩时会出现 Playwright 检测不到的失败：元素可见可点、点击成功派发，但**应用静默无反应**（JS 未就绪 / 节点被重渲染替换 / mask 吞事件 / 异步未返回）。Playwright 的 actionability 只管**动作前能不能点**，管不了**动作后有没有生效**。

**业务层已为此手写了 8 处重试**（3 种写法，4 个 POM 文件）：`exchange_dialog_page.py:156` 点确定直到弹窗关闭、`:95`/`:134` 填接收者直到值生效、`file_space.py:758` 整段搜索流程重试、`create_link_dialog_page.py:340`/`:654`、`mixshare_page.py:289`、`file_space.py:916`。

**所以新框架必须先落地 `scope.retry(...)`，才能开始重判 `wait.timeout`。** 这是 Phase 3 的任务 3.10c，也是本阶段的前置依赖。实际写法：

```python
scope.retry(confirm.click, until=dialog.is_hidden, attempts=6)          # 点确定直到弹窗关闭
scope.retry(lambda: receiver.fill(email),
            until=lambda: receiver.input_value() == email,
            attempts=7, interval=2.0)                                    # 带参动作仍需 lambda
```

#### 关于报告描述这个信息源

sleep 之后是报告的那 57 处，意图往往直接写在描述里：

```python
self.file_space.button_create_file().click()
self.file_space.wait.timeout(1)
attach_allure(self.playwright_page, "步骤2完成 - 新建菜单已展开")   # ← 意图在这里
```

**迁移时要利用这一点**：把 `attach_allure` 的描述文字当作 sleep 的意图注释来读，能直接得出该改成什么断言。这也顺便说明为什么 387 处 `attach_allure` 应该**最后删**——在重判 `wait.*` 之前，它们是有价值的信息源。

---

## 四、任务清单

### 6.0 准备

| # | 任务 | 产出物 | 验收标准 | 状态 |
|---|---|---|---|---|
| 6.0.1 | 建立迁移台账 | `doc/tasks/migration-ledger.md` | 31 个 POM 模块逐个登记：耦合点数量、批次归属、状态、负责人 |
| 6.0.2 | 生成耦合点清单 | 同上（附表） | 逐文件列出 1346 处耦合点及其行号，作为迁移的勾选清单 |
| 6.0.3 | 双跑对照骨架 | `base/ui_ops/tests/test_dual_run.py` | 登录、文件列表、分享外链三条主链路各有新旧对照用例 | 待开始 |
| 6.0.4 | 在项目 conftest 追加插件注册 | `application/.../conftest.py` | 若 Phase 5 已完成则跳过 | 待开始 |
| **6.0.5** | **预处理：把用例层的框架属性访问收进 POM** | 业务 POM 基类 + `application/` 下 25 个用例文件 | **见下方专节**。这是恢复「签名冻结」前提的必做前置 | 待开始 |

#### 6.0.5 预处理专节（必做前置，约 0.5~1 人日）

**要解决的问题**：用例层 99 处直接访问框架属性（`wait.timeout` 57 + `wait.network_idle` 15 + `ops.` 27），分布在 25 个用例文件里。这些不是 POM 方法，POM 一迁移就消失。

**做法**：在业务 POM 基类上加薄转发方法，然后机械改写这 99 处。

```python
# ① 业务 POM 基类（旧包之上，追加式改动，不影响旧包本身）
class BasePage(Page):
    def pause(self, seconds: float) -> "BasePage":
        self.wait.timeout(seconds)
        return self

    def idle(self) -> "BasePage":
        self.wait.network_idle()
        return self

    def goto_route(self, route: str, **kw) -> "BasePage":
        self.ops.goto_route(route, **kw)
        return self

# ② 用例层机械改写
self.login_page.wait.timeout(1)              →  self.login_page.pause(1)
self.file_space.wait.network_idle()          →  self.file_space.idle()
self.file_space.ops.goto_route("/v/list/ent")→  self.file_space.goto_route("/v/list/ent")
```

**注意**：这是**唯一一处需要放宽「旧包冻结」约束**的地方——但它改的是业务层的 POM 基类，**不改旧包**，因此不违反并行期规则 1。

**验收标准**：

- [ ] `application/` 下 `.wait.` 与 `.ops.` 的命中数降为 **0**（`playwright_page.reload()` 这类直接操作可以保留到 6.4）
- [ ] 全部 35 个测试函数仍通过
- [ ] 预处理**单独提交**，便于回滚

**收益**：

| 效果 | 说明 |
|---|---|
| 用例层对框架的直接耦合 → 0 | 「签名冻结」前提恢复，分批策略重新成立 |
| 切 `login_page` 时用例无需改 | 25 个文件的波及面消失 |
| sleep 意图提升到 POM 层 | 迁移时在 POM 内部把 `pause(1)` 换成 `settle(...)` 或删除，用例完全不知情 |
| 得到可统计的技术债清单 | `pause(` 在业务层可 grep、可计数 |

**完成后第 6.1~6.4 批次的顺序才成立**——在此之前，任何 POM 迁移都会牵动大量用例文件。

### 6.1 第一批：无 `wait.*` 耦合的 POM 模块

| # | 任务 | 验收标准 |
|---|---|---|
| 6.1.1 | 切换该批模块的 import 与基类 | `class X(View)`；不再 import 旧包 |
| 6.1.2 | 把 `self.element()` 改为描述符声明 | 每处 13 行 → 1 行；方法名保持不变 |
| 6.1.3 | 重判该批模块内的 `pause(...)` / `idle()` | 按第三节决策表处理；能删的删，能改真实等待的改 |
| 6.1.4 | **把手写重试循环收敛到 `scope.retry(...)`** | 该批模块内若有 `for _ in range(N)` / `while time.time()-start<T` 形态的重试，一律替换。**三条判据**：① 后置条件必须瞬时可判定；② **只包单个动作**——整段流程重试要拆成单步条件（如 `file_space.py:758`）；③ **先判断它是不是 `settle`**——只等不做动作的轮询不是重试 |
| 6.1.5 | 跑该批模块的相关用例 | 全绿 |
| 6.1.6 | 更新迁移台账 | 状态改为「已完成迁移」 |

> **`attach_allure` 不在本批删除**（见约束 7）——它的描述文字是重判 `wait.*` 意图的信息源，留到 6.4 统一处理。

### 6.2 第二批：`wait.timeout` 占比低的模块

同 6.1 五项，另加：

| # | 任务 | 验收标准 |
|---|---|---|
| 6.2.6 | 逐处记录 `pause` 的重判依据 | 每处都有明确处理方式并记录（删 / 改 `check` / 改 `settle` / 保留 `pause`） |
| 6.2.7 | 无法表达条件的残留 | 进技术债清单，`pause` 带 `reason` |

### 6.3 第三批：`file/file_space.py`（耦合最密：`self.element()` 与 `pause` 都最多）

同上，且因为风险最高，要求：

| # | 任务 | 验收标准 |
|---|---|---|
| 6.3.1 | 切换前先用双跑对照验证该模块主链路 | 新旧结果一致 |
| 6.3.2 | 切换后重跑该模块的全部相关用例 | 全绿 |
| 6.3.3 | 多标签场景专项验证 | 使用 `scope.expect_view` 后无分叉 |

### 6.4 第四批：`application/` 用例层

| # | 任务 | 验收标准 |
|---|---|---|
| 6.4.1 | 用例 fixture 从 `context` 切到 `scope` | 同一文件不混用 |
| 6.4.2 | 删除该层 `attach_allure`（实测 281 处）与 `business/` 中的 106 处 | 无残留；报告步骤由框架自动产生。**此时才删——在此之前它是重判 `wait.*` 的信息源** |
| 6.4.3 | 处理用例层残留的 `pause` / `idle` | 按第三节决策表；能删的删，其余保留 `pause` 并带 `reason` |
| 6.4.4 | 按新框架约定补断言（可选但强烈建议） | 至少关键路径不再零断言（当前 35 个测试函数中有 21 个位于零断言文件） |

### 6.5 删除旧包

| # | 任务 | 验收标准 | 状态 |
|---|---|---|---|
| 6.5.1 | 全仓检索确认无旧包引用 | `playwright_ops` 在 `business/` 与 `application/` 中零命中 | 待开始 |
| 6.5.2 | 更新 `pyproject.toml` | `[tool.setuptools.packages.find]` 移除 `base/playwright_ops` | 待开始 |
| 6.5.3 | 更新根 `README.md` | 技术栈与目录说明改为 `ui_ops` | 待开始 |
| 6.5.4 | 决定旧包 28 条测试的处置 | 新包有等价覆盖则删除；否则先迁移 | 待开始 |
| 6.5.5 | 删除 `base/playwright_ops/` | 删除前整体备份到 `base/playwright_ops.retired/` 或压缩包 | 待开始 |
| 6.5.6 | 跑全量用例 | 全绿 | 待开始 |

---

## 五、验收标准（本阶段整体）

- [ ] **6.0.5 预处理已完成**：`application/` 下 `.wait.` 与 `.ops.` 命中数为 0（这是本阶段其余步骤成立的前提）
- [ ] 全部 31 个 POM 模块迁移完成，迁移台账状态全为「已完成」
- [ ] `business/` 与 `application/` 中 `playwright_ops` 零引用
- [ ] 三条主链路的双跑对照结果一致
- [ ] 全部现有用例通过（35 个测试函数）
- [ ] 技术债清单已记录（无法表达条件的残留 `pause`，每条带 `reason`）
- [ ] 旧包已删除，`pyproject.toml` 与 `README.md` 已更新
- [ ] `.venv\Scripts\python.exe -m pytest base/ui_ops/tests -q` 全绿
- [ ] 架构测试全绿

---

## 六、回滚方案

| 范围 | 方式 | 粒度 |
|---|---|---|
| 单个 POM 模块 | import 与基类改回旧包；该模块的旧实现若已删则从备份取回 | 分钟级 |
| 单一批次 | 该批全部模块改回旧包 | 小时级 |
| 整个 Phase 6 | 全部 import 改回旧包；旧包在 6.5 之前从未被修改，天然可用 | 小时级 |

**关键前提**：**6.5 之前不删除旧包**。这是整个 Phase 6 可回滚的基础。

---

## 七、风险与应对

| 风险 | 影响 | 应对 |
|---|---|---|
| 迁移中发现必须改 POM 方法签名 | 分批迁移退化成大爆炸 | 这是 [../architecture/06-roadmap.md](../architecture/06-roadmap.md) 停止条件第 6 条——**停下来重新评估，不要硬推** |
| 描述符的默认严格导致大量定位器报错 | 单模块迁移卡住 | Phase 1 的 H3 已给出误报率预估；对确有必要的定位器用 `.first` / `.nth()` **在声明层面**收窄 |
| 405 处 `wait.*` 的重判质量参差 | 迁移后仍不稳定，且更难看懂 | 按第三节决策表统一处理；双跑对照兜底；残留进技术债清单 |
| 两套 fixture 并行期的资源开销 | 并行期变慢 | 可接受；并行期结束后旧 conftest 删除即恢复 |
| 无断言基线，改错了不知道 | 静默回归 | **双跑对照是唯一可靠手段**，三条主链路必做；建议同步用 `check()` 给关键路径补断言 |
| 一次性改文件过多导致评审困难 | 问题漏过 | 严格按批次提交；每批一个大致的规模上限（如 5~8 个 POM 模块） |

---

## 八、本阶段完成后项目达到的状态

| 维度 | 迁移前 | 迁移后 |
|---|---|---|
| 框架包 | `base/playwright_ops`（19 文件 4437 行，13 文件直接依赖 Playwright） | `base/ui_ops`（engine 与 adapter 收口，其他层零 Playwright 依赖） |
| 定位器写法 | 426 个 13 行 getter（含 33% 行数的溯源 docstring） | 426 行声明 + 结构化元数据字段 |
| 多标签 | 手工 `expect_page` + 造新 POM + 手工关标签 | `scope.expect_view(...)` / `scope.close_others()` |
| 等待 | 348 处 `wait.timeout()` + 52 处 `network_idle()` | 元素等待交给 Playwright；业务事件 `scope.track`；收敛 `scope.settle`；残留进技术债清单 |
| 断言 | 关键路径零断言；`attach_allure` 手工标记 | `check()` 写在用例层，失败自动带证据 |
| 报告 | 387 处手工 `attach_allure`，硬绑 Allure | 框架自动记步骤；Reporter 协议可替换 |
| 启动开销 | 每用例一个浏览器 | 每会话一个浏览器（xdist 下每 worker 一个） |
