# ui_ops 架构设计

**状态**: Phase 0–5 已实施（`base/ui_ops/`，14506 行；2026-09-17 实测 `tests` → 596 passed / 2 skipped）；Phase 6（业务层迁移）暂缓
**适用范围**: `base/ui_ops/`（旧包 `base/playwright_ops/` 只作为现状诊断对象，见 01 篇）
**最后更新**: 2026-09-17

> **本文档集的历史**：它最初是**为改造旧包 `playwright_ops` 而写**的设计稿（标题与「适用范围」当时写的就是旧包）。推导的结论是「形状不对，应当从零重写」，于是产出物是**新包 `base/ui_ops/`**。
> 因此：**文档内容描述的是 `ui_ops`，不是 `playwright_ops`**（01 篇例外，它是旧包的诊断）。

---

## 这是什么

`playwright_ops` 当前的定位是「与业务无关的 Playwright 二次封装」。本套文档不是对这个定位的修补，而是**从第一性原理重新推导它的形状**：一个 UI 自动化基础库到底该由哪几块构成、每块的边界在哪、可变状态归谁所有。

结论先写在前面：**当前包不缺能力，缺的是两样东西——「每个模块只因为一个原因而变化」，以及「共享可变状态有唯一归属」。**

---

## 文档导航

| 文档 | 内容 | 适合谁读 |
|---|---|---|
| [01-current-state.md](01-current-state.md) | 现状实测诊断：19 个文件 4437 行的真实分布、12 项问题清单、2 项探针实测的行为缺陷 | 想先看证据的人 |
| [02-target-architecture.md](02-target-architecture.md) | 目标架构：六个设计前提、五层分层、八个包、模块清单、边界与不做清单 | 评审者 |
| [03-core-concepts.md](03-core-concepts.md) | 四个核心概念的使用手册：Scope / View / Element / Check，含链式契约与完整示例 | 使用方（写用例的人） |
| [04-engine-layer.md](04-engine-layer.md) | 引擎适配层完整设计：engine 与 adapter 两个包、八个关键决策、接口契约 | 框架维护者 |
| [05-lifecycle-and-scope.md](05-lifecycle-and-scope.md) | 生命周期与作用域：作用域阶梯、pytest 集成、释放时序、失败当场取证 | 框架维护者 + 测试基建 |
| [06-roadmap.md](06-roadmap.md) | 演进路线：新包并行构建、业务层分批迁移、阶段划分、停止条件 | 决策者 |
| [07-launch-profiles.md](07-launch-profiles.md) | 启动档位与外部浏览器接入：五种档位（自带/系统/反爬/容器/接管已开启的浏览器）、`stealth` 走 launch 的实证、`BrowserBackend` 的形状、`attached` 的语义边界、档位带来的并发约束 | 框架维护者 + 使用方 |
| [diagrams/uiops-call-chain.html](diagrams/uiops-call-chain.html) | **一张图看懂调用链**：一次交互从用例到 Playwright 的下行、匹配数判定分岔、失败路径（翻译 + 取证）。用浏览器打开 | 想先建立整体印象的人 |
| [../tasks/README.md](../tasks/README.md) | 分阶段执行任务清单 | 执行者 |

**建议阅读顺序**: README → 01 → 02 → 03（使用方到此为止）→ 04 → 05 → 06（维护者继续）→ 07（需要反爬/容器/接管已有浏览器时）

---

## 一页速览

### 现状：六组实测数据

数据来自对当前代码的 AST 审计与运行时探针，非估计值。

| 指标 | 实测值 | 含义 |
|---|---|---|
| 包规模 | 19 个文件 / 4437 行 | `browser_launcher`(635) + `recording_manager`(698) + `element_action`(645) + `page_ops`(576) 四个文件占 58% |
| 引擎依赖散布 | `playwright.sync_api` 被 **13 个文件**导入 | 任何一次 Playwright 升级，排查面是整包 |
| 职责重叠 | 交互能力被 `page_ops` 与 `element_action` 各实现一遍 | 截图、Cookie、JS 求值两处都有，参数与语义还不一致 |
| 测试框架侵入 | `allure_tools.py` 顶层 `import pytest` + `allure`；`recording_manager.py` 顶层 `import allure` | 导入这个「与业务无关的封装」时，就要求 pytest 和 allure 存在 |
| 单位混用 | `ElementAction/PageWait/PageOps/PageApi` 四处重复秒→毫秒转换；`PageIframe.wait_for_frame` 直接用毫秒 | 同一语义两种单位，调用方按秒传参会得到 15 毫秒 |
| 全局可变状态 | 模块级 `LOGGER`、`_global_recording_manager` | 多配置共存与并发场景下会互相覆盖 |

### 两项探针实测的行为缺陷

| 缺陷 | 复现结果 |
|---|---|
| 门面状态分叉 | `pom.ops.switch_to_page(1)` 后，`pom.page` 仍指向旧页，`pom.wait` / `pom.api` 也都用旧页——同一个对象里存在两个「当前页」 |
| 资源所有权模糊 | 无 id 连续 `create_context()` 两次：浏览器真的造了 2 个 context，`_contexts` 记录 0 个，第二个无人持有，仅靠 `browser.close()` 兜底回收 |

### 六条设计原则

| 原则 | 落地方式 |
|---|---|
| **收口** | `import playwright` 只允许出现在 `engine/` 与 `adapter/` 两个目录，可用测试守护 |
| **所有权** | 每个资源只有一个 owner，释放按层逆序、幂等、异常隔离，不跨层代管 |
| **数据与代码分离** | 定位器是声明式数据，交互是代码；改版适配改数据，不改逻辑 |
| **状态有主** | 「当前页」由 Scope 独占权威，其余对象只读解析，不再各存快照 |
| **策略与机械分离** | 引擎层只做机械动作；任何「什么时候做」的问题都属于上层 |
| **依赖倒置** | 报告后端是可选适配器，框架不依赖 pytest 与 allure |

### 分层总览

```mermaid
graph TB
  CASE["用例层<br/>编排 + check 断言"]
  VIEW["View 契约层（使用方编写）<br/>route + locators 声明 + 意图方法"]

  subgraph PKG["playwright_ops"]
    UIV["ui<br/>View 基类 / Target 描述符 / Element"]
    SC["scope<br/>页面权威 / 身份 / 导航 / 事件"]
    VF["verify<br/>Check / 软断言"]
    EV["evidence<br/>采集器 / Reporter 协议"]
    AD["adapter<br/>定位 / 操作 / 等待 / 断言原语"]
    EN["engine<br/>引擎与浏览器生命周期"]
  end

  CASE --> VIEW
  VIEW --> UIV
  VIEW --> SC
  CASE --> VF
  UIV --> AD
  VF --> AD
  VF --> EV
  SC --> EN
  EN --> PW[("Playwright")]
  AD --> PW
  EV --> SC
```

### 四个核心概念

对使用方的全部心智负担就是这四个：

| 概念 | 谁创建 | 一句话职责 |
|---|---|---|
| **Scope** | 框架（每个 BrowserContext 一个） | 页面与身份的唯一权威；导航与业务事件等待的入口 |
| **View** | 使用方 | 一个页面/区域的契约：route + 定位器声明 + 意图方法 |
| **Element / ElementList** | 框架（由 View 的声明解析） | 可交互、可取值、可收窄、可遍历的页面对象 |
| **Check** | 使用方调用 | 断言；语义与 Playwright `expect` 一致，失败自动取证 |

### 包结构（目标形态）

新框架落在 **`base/ui_ops/`**，与旧包 `base/playwright_ops/` 并列存在；新框架不提供旧 API 兼容，业务层按模块分批迁移，全部迁移完成后删除旧包。

```
base/
├── playwright_ops/                旧包（迁移期间冻结）
└── ui_ops/                        新框架
    ├── ui_ops/
    │   ├── __init__.py            公共面：Scope, View, Locator, check, Timeouts…
    │   ├── errors.py              公共异常层次
    │   ├── engine/                引擎与浏览器生命周期（唯一 import playwright 的目录之一）
    │   ├── adapter/               引擎交互适配（唯一 import playwright 的目录之二）
    │   ├── scope/                 作用域：页面权威、身份、导航、事件
    │   ├── ui/                    使用方模型：View 基类、Target 描述符、Element / ElementList
    │   ├── verify/                检查：Check、软断言
    │   ├── evidence/              取证与报告：采集器、Reporter 协议、Allure 适配器
    │   └── pytest_plugin.py       pytest 集成（可选依赖，import 时才需要 pytest）
    └── tests/
```

**注意**：目标形态里没有 `Page` 这个概念。旧包的 `Page` 门面被拆成了 `View`（契约）+ `Scope`（运行时权威）——这也是新框架不需要兼容层的原因之一：概念本身就换了。

### 关键决策索引

| 决策 | 详细位置 |
|---|---|
| 为什么拆成 engine 与 adapter 两个包 | [04-engine-layer.md](04-engine-layer.md#二拆成两个包engine-与-adapter) |
| 连接策略（launch / cdp / ws / persistent）与所有权 | [04-engine-layer.md](04-engine-layer.md#决策-1连接策略必须显式建模因为它有真实的不对称) |
| **启动档位**（反爬 / 容器 / 接管已开启的浏览器）与并发约束 | [07-launch-profiles.md](07-launch-profiles.md) |
| **`BrowserBackend` 为什么是「启动输入提供者」而不是启动器** | [07-launch-profiles.md](07-launch-profiles.md#31-路线-a我们的驱动--它的二进制c8) |
| **为什么不能用会改写 `Locator` 的第三方交互层（`humanize`）** | [07-launch-profiles.md](07-launch-profiles.md#33-humanize显式非目标c9) |
| **为什么二进制是「会自己变」的外部资产（禁用它的自动更新入口）** | [07-launch-profiles.md](07-launch-profiles.md#34-外部资产生命周期二进制不是一个路径是一个会自己变的资产) |
| **为什么 Playwright 版本从「只发 warning」改成硬铆钉（实测组合）** | [07-launch-profiles.md](07-launch-profiles.md#136-r8-反向铆钉把-playwright-那一端也钉住) |
| **stealth 收益来自哪里（四组对照：二进制 vs 参数）** | [07-launch-profiles.md](07-launch-profiles.md#32-seed-与参数级伪装四组对照实测c2-修订) |
| 资源所有权分层释放 | [04-engine-layer.md](04-engine-layer.md#决策-2释放责任按所有权分层绝不跨层代管) |
| 参数装配的白名单校验 | [04-engine-layer.md](04-engine-layer.md#决策-3参数装配--显式映射--白名单校验--空值语义) |
| 超时统一为秒与唯一换算点 | [04-engine-layer.md](04-engine-layer.md#决策-4超时与单位必须有单一事实源) |
| Target 与 element / elements 的统一模型 | [03-core-concepts.md](03-core-concepts.md#四element-与-elementlist) |
| **`L` / `_to_locator` / `Locator` 的职责切分**（各自不知道什么） | [03-core-concepts.md](03-core-concepts.md#职责切分l--_to_locator--locator-各自不知道什么) |
| **为什么 `TargetSpec` 是 frozen 值；派生状态跟着谁走** | [03-core-concepts.md](03-core-concepts.md#值派生与共享为什么-targetspec-是-frozen) |
| 链式契约（谁 return self、谁终止链） | [03-core-concepts.md](03-core-concepts.md#五链式契约) |
| 单元素默认严格（多匹配报错） | [03-core-concepts.md](03-core-concepts.md#四element-与-elementlist) |
| 等待的四个出口、`pause` 例外与 `retry` 重试 | [03-core-concepts.md](03-core-concepts.md#关于等待四个出口一个例外以及点了没生效怎么办) |
| 为什么「点击未生效」是 Playwright 覆盖不到的一类失败 | [04-engine-layer.md](04-engine-layer.md#修正说明第-4-条曾经是错的) |
| 作用域阶梯与释放时序 | [05-lifecycle-and-scope.md](05-lifecycle-and-scope.md#一作用域阶梯) |
| 失败当场取证为什么必须在 call 阶段 | [05-lifecycle-and-scope.md](05-lifecycle-and-scope.md#三失败取证时序) |
| 不做清单 | [02-target-architecture.md](02-target-architecture.md#六边界与不做清单) |

---

## 术语表

| 术语 | 含义 |
|---|---|
| **引擎（engine）** | Playwright 本体。文档中的「引擎层」特指与之对话的那两个包 |
| **作用域（Scope）** | 一个 BrowserContext 内的页面与身份上下文；「当前页」的唯一权威 |
| **目标（Target）** | 定位结果的抽象，有 Element（单个）与 ElementList（集合）两种视图 |
| **固定位 / 严格模式** | 单元素视图在多匹配时报错而非静默取第一个 |
| **证据包（EvidenceBundle）** | 失败现场采集到的一组材料：截图 + DOM + 定位器解析结果 + 最近网络 + 版本事实 |
| **收口** | 把对引擎的直接依赖限制在指定目录内，使升级排查面可控 |

---

## 与仓库其他文档的关系

- [README.md](../../README.md)：平台整体说明、命令与 MCP 配置，不涉及框架内部设计
- [migration-guide.md](../../migration-guide.md)：历史迁移说明（Robot Framework → Pytest + playwright_ops）
- 本套文档描述新框架 `base/ui_ops` 的设计；对旧包 `base/playwright_ops` 只做现状诊断（01 篇），不涉及 `business/` 与 `application/` 的落地细节

---

## 阅读提示

**文档与实现的关系**（2026-09-17 订正）。Phase 0–5 完成后，本套文档描述的就是**已落地的形态**，不再是"未实施的设计稿"：

* `base/ui_ops/` 下的**实现是权威事实源**；文档与代码不一致时以代码为准，并请把文档改回来。本套文档已经漂移过多次（模块清单漏登记 6 个模块 / 2182 行、阶段状态表七行全写"待开始"、`03` 篇的 `rows.count` 与集合取值等待语义自相矛盾、`where(visible=)` 的 1.48 结论过期），每次都是人工核对才发现——见 `base/ui_ops/REMAINING_WORK.md` §6.2 / §6.3 与 §七末尾提议的机械化守护。
* 文档中的代码片段已与实现对齐（例如 §三 的 `Locator.__get__`、§四 的 `Element` / `ElementList` API 表）；仍属"设计示意、尚未实现"的地方会在该处显式标注。
* 第 06 篇的演进路线已完成到 Phase 5；**Phase 6（业务层分批迁移）暂缓**，框架侧剩余清单见 `base/ui_ops/REMAINING_WORK.md`（真缺口只剩 `docker` 档位的 worker 端口隔离一项）。
