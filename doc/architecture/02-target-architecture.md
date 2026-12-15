# 02 · 目标架构

**目的**: 给出 `playwright_ops` 的目标形态——分层、包划分、每个包的契约，以及明确的边界与不做清单。

**前提**: 本文档描述设计目标，不考虑既有实现的兼容约束。兼容与迁移策略见 [06-roadmap.md](06-roadmap.md)。

---

## 一、设计前提：六个「力」

一个 UI 自动化基础库的形状，不应由「模仿 Page Object 模式」决定，而应由它承受的变化压力决定。以下六条是全部设计的推导起点。

| 力 | 内容 | 推论 |
|---|---|---|
| **F1** | Playwright API 每几周变化一次 | 引擎调用必须收敛到**唯一一层**，否则每次升级的排查面是整包 |
| **F2** | 定位器是数据（数量大、变更频繁、改动机械），交互是代码（数量少、稳定） | 定位器必须**声明化**，且能被工具批量写回 |
| **F3** | 等待有四类语义完全不同的情形：元素状态、页面导航、业务事件、流程收敛 | 必须**分类**，且流程收敛要有唯一出口，不能散落成 `sleep` |
| **F4** | 一个用例可能同时持有多个页面、多个身份、多个上下文 | 「当前页」必须是**显式作用域**，不能是隐式全局 |
| **F5** | 失败必须能自证，且证据要在失败那一刻采集 | 取证是**横切能力**，且触发点在断言失败处，而非测试结束处 |
| **F6** | 报告工具与 runner 是可替换的 | 必须**依赖倒置**：框架不依赖 pytest 与 allure |

---

## 二、分层

```mermaid
graph TB
  CASE["用例层<br/>编排 + check 断言"]
  VIEW["View 契约层（使用方编写）<br/>route + locators 声明 + 意图方法"]

  subgraph PKG["playwright_ops"]
    UIV["ui<br/>View 基类 / Target 描述符 / Element / ElementList"]
    SC["scope<br/>页面权威 / 身份 / 导航 / 业务事件"]
    VF["verify<br/>Check / 软断言"]
    EV["evidence<br/>采集器 / Reporter 协议 / Allure 适配器"]
    AD["adapter<br/>定位 / 操作 / 等待 / 断言原语 / 异常翻译"]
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

### 每层的契约

| 层 | 一句话职责 | 允许依赖（运行期） | 明确不做 |
|---|---|---|---|
| **用例层** | 编排业务流程 + 表达断言 | 全部下层 | 存放定位器细节 |
| **View 契约层** | 声明「这个页面有什么、能做什么」 | ui、scope、adapter | 放断言、放报告调用 |
| **ui** | 提供 View 基类、目标描述符、元素模型 | adapter、scope | 与引擎直接对话 |
| **scope** | 页面与身份的唯一权威；导航与事件入口 | engine、adapter、evidence、verify | 决定录制策略 |
| **verify** | 断言原语 + 软断言 + 触发取证 | adapter、evidence、scope | 感知引擎类型 |
| **evidence** | 采集与呈现证据；报告后端可替换 | adapter（只读原语） | 决定业务流程 |
| **adapter** | 把引擎 API 变成本框架的语义原语 | engine | 做策略判断 |
| **engine** | 引擎/浏览器/上下文/页面的生命周期 | Playwright | 知道「当前页」、知道测试用例、认识 scope |

**这张表在代码里有机器守护**：`base/ui_ops/tests/test_architecture.py` 的
`test_layers_only_depend_on_allowed_packages`（逐条比对）与
`test_no_cross_layer_runtime_import_cycles`（禁止跨层成环）。
改这张表必须同步改那两处的常量，否则测试会失败——文档与代码不会再各说各话。

**本表相对初版的修正**（初版漏列，代码是对的）：

| 补充的依赖 | 为什么是必需的 |
|---|---|
| `scope → evidence` | `Scope` 必须持有 `Reporter`（`set_reporter` / `reporter`） |
| `scope → verify` | `Scope.soft` 惰性构造 `SoftAssertions`——软断言账本**挂**在作用域上 |
| `evidence → adapter` | 采集器要问「这条定位器当时匹配到几个」——走 `adapter.locator.match_count()` / `match_texts()` 两个**纯数据原语**（原生对象由 adapter 拆封） |
| `verify → scope` | 断言要反查作用域来登记软断言失败与取证（`_scope_of`） |

**`evidence` 的允许表在 2026-09-14 被收紧过一次**，记录在这里以免被当成回退：

* 原先写的是「`scope`、`engine`（只读能力）、`ui`」，但**实际只用到 `ui` 一项**：
  采集器读 `scope.alive_pages` / `scope.network_log` 全是**鸭子类型**（不 import），
  `engine` 更是一次都没用到 —— 那两项是「以为要用」的历史遗留。
* 而 `ui` 那一项本身是**可以消掉的**：采集器为了数一个匹配数而自建 `ElementList`，
  等于让「证据层只认纯数据」这条边界失效（记录见 `PHASE4_FINDINGS.md` §三 第 4 条）。
  现在改走 `adapter.locator` 的两个纯数据原语，于是 `evidence` **只依赖 `adapter`**。

> **诚实说明**：这次改动**没有减少引擎往返**——要回答「匹配到几个」就必须问引擎，
> `match_count` / `match_texts` 各发一次。改的是**代码归属**：
> 「谁来拆原生对象」「谁来发起往返」都收在 adapter，证据层留在框架类型上。
> 采集器仍然把这些调用包在自己的 `_safe` 里，那是**采集策略**
> （采集失败不许掩盖原始断言），与 adapter 不吞异常的分工是两件事。

**刻意登记的互环**：`scope ↔ verify`（软断言账本）。账本的能力属于作用域，
类型与实现属于 `verify`，两个方向都是真的，且都走函数内惰性导入、**没有 import 期耦合**。
它登记在 `INTENTIONAL_MUTUAL_DEPENDENCIES` 里并附理由——**显式登记，而不是默默放行**。

**曾经存在、已消除的循环**：`engine → scope`。工厂原先叫 `Engine.new_scope`，
只能靠函数体内 `from ..scope.scope import Scope` 成立——那不是「依赖方向没有反转」，
而是循环被藏起来了（本节初版 docstring 正是这样辩解的）。已移到
`Scope.open(engine, ...)`：循环消失，返回类型也从 `Any` 变成真实的 `Scope`。
判据同 [01-current-state.md](01-current-state.md) §2.2 对旧包的批评：
**需要靠「把 import 写进函数体」才能成立的依赖关系，说明依赖方向本身画错了。**

---

## 三、包划分与理由

### 新包名与目录

新框架落在 **`base/ui_ops/`**，与旧包 `base/playwright_ops/` 并列存在：

```
base/
├── playwright_ops/                旧包（迁移期间冻结，继续服务未迁移的 POM）
│   └── playwright_ops/
└── ui_ops/                        新框架
    ├── ui_ops/
    │   ├── __init__.py            公共面：Scope, L, Locator, Element, check, Timeouts…
    │   ├── errors.py              公共异常层次
    │   ├── units.py               中立叶子：秒→毫秒的唯一换算点（engine / adapter 共用）
    │   ├── polling.py             中立叶子：全包唯一的轮询实现（settle / check.eventually 共用）
    │   ├── engine/                引擎与浏览器生命周期
    │   ├── adapter/               引擎交互适配
    │   ├── scope/                 作用域
    │   ├── ui/                    使用方模型
    │   ├── verify/                检查
    │   ├── evidence/              取证与报告
    │   └── pytest_plugin/          pytest 集成（可选依赖；_settings/_engine/_fixtures/_reporting/_stash/_xdist）
    └── tests/
```

**为什么用新包名而不是原地改造**：新框架不提供任何旧 API 兼容，因此不可能在同一个包内完成切换。两个包并列，业务层可以按 POM 模块逐个把 `from playwright_ops import Page` 换成 `from ui_ops import View`，未迁移的模块继续用旧包正常工作。全部迁移完成后删除旧包，切换即完成。

**命名理由**：`ui_ops` 语义直白（UI 操作），与旧包没有任何命名纠缠，也避免了「新包沿用旧名、旧包改叫 legacy」导致的业务层 import 大面积报错。

### 为什么是这八个，而不是更多或更少

划分依据是**变化原因的数量**，不是功能的数量：

| 包 | 因为什么而变 | 什么情况下不需要改它 |
|---|---|---|
| `engine` | Playwright 大版本；部署方式（本地 / CDP / 远程 / 持久化目录） | 产品交互方式变化时 |
| `adapter` | locator / expect 等高频小改动的 API 细节 | 部署方式变化时 |
| `scope` | 多标签、多身份、会话模型 | 页面元素变化时 |
| `ui` | 使用方的建模方式（View / 定位器声明形态） | 引擎升级时 |
| `verify` | 断言语义与报告字段 | 页面元素变化时 |
| `evidence` | 报告后端（Allure 换成别的）、取证内容 | 业务流程变化时 |
| `errors.py` | 对外异常契约 | — |

**被刻意合并的**：定位 / 交互 / 等待三者内聚度很高（一个 Element 同时是定位结果、交互对象、取值来源），强制拆成三个顶层包只会产生大量 `__init__` 转发与过深导入路径。它们在 `ui/` 与 `adapter/` 内部作为文件存在即可。

**被刻意拆开的**：`engine` 与 `adapter`。二者变化原因不同、依赖者不同（只有 scope 用生命周期；只有 ui/verify 用操作与断言），升级排查时能只看其中一面。

---

## 四、模块清单

> **本清单是权威清单**（`04-engine-layer.md` 第三节是设计期的划分与预估，已声明以本文为准）。
> 由 `base/ui_ops/tests/test_docs_contract.py` 守护：**`ui_ops/` 下每个 `.py` 都必须在这里出现**
> （`__init__.py` 按约定豁免）。新增模块而忘记登记时，测试会在那一刻变红，
> 而不是等几轮之后被人偶然发现——此前已经漏登记过两次（6 个模块 / 2182 行，以及顶层这 4 个）。

### 顶层模块

| 模块 | 职责 |
|---|---|
| `__init__.py` | 公共 API 面：四个核心概念 + 配置 + 异常（`__all__` 分组列出） |
| `errors.py` | 公共异常层次：`FrameworkError` 为根；`TargetError` 携带 `selector` / `matches` / `url` / `frame_chain` |
| `units.py` | 中立叶子：`ms()` 是全包**唯一**的秒→毫秒换算点（engine 与 adapter 各自导入） |
| `ocr.py` | 中立叶子：验证码识别（`Captcha` / `captcha_available()`）。**可选依赖 + 延迟导入**（与 `backend.py` 对 `cloakbrowser` 同型）；只做**图像识别**，明确不做风控对抗（见模块 docstring） |
| `polling.py` | 中立叶子：全包**唯一**的轮询实现（`settle` / `check.eventually` 共用，并统一补「真实往返」的泵） |

### pytest_plugin/ — pytest 集成（可选依赖）

> **插件是合法的全层组装点**：runner 集成要同时认识 `engine`（起停引擎）、`scope`（作用域生命周期）与 `evidence`（取证策略、报告后端），才能把「会话级引擎 + 每用例作用域 + 失败当场取证」装配起来（05 篇第二、三节），因此它豁免于层间依赖方向表（`test_architecture.py` 的 `_is_assembly_root`）。
> 阶段 3.1 由单文件拆为包：`__init__.py` 纯再导出（导入路径、名字、签名、时序零变化），子模块按职责分层如下。

| 模块 | 职责 |
|---|---|
| `pytest_plugin.py` | 兼容外观占位：同名**包**的再导出一行（regular package 导入优先，本文件被遮蔽不会被 import）；它只为「按路径读取插件源码」的静态守护测试存在 |
| `_settings.py` | 可选导入守卫（`IMPLEMENTED` / `_fixture` / `_hookimpl`）+ 配置表（`Setting` / `SETTINGS`）+ `PluginOptions` 与三级解析（`resolve_options` 等）+ 会话钩子（`pytest_addoption` / `pytest_configure` / `pytest_report_header`） |
| `_engine.py` | 引擎接缝（模块级函数 = 可替换接缝）：`pick_channel` / `create_engine` / `stop_engine` |
| `_fixtures.py` | 夹具阶梯：`po_options` / `po_engine` / `po_current` / `scope` / `po_scope`；作用域装配 `_open_scope`（含 `--po-report` 的 Reporter 接线）与「关之前 / 关之后」收尾 |
| `_reporting.py` | 失败**当场**取证钩子：`pytest_runtest_makereport`（call 阶段，teardown 之前）与 `_capture_on_report` / `_pause` / `_message_of` / `_active_page` |
| `_stash.py` | `item.stash` 状态键（`_Keys` 惰性建键）与读写族；公开入口 `get_evidence` |
| `_xdist.py` | xdist 事实：`_worker_id`（产物路径分片）与 `worker_count`（单 worker 档位校验） |

### engine/ — 引擎与浏览器生命周期

| 模块 | 职责 |
|---|---|
| `options.py` | 纯数据配置：`EngineOptions`、`ContextOptions`、`Timeouts`（全部 frozen dataclass） |
| `assembly.py` | 配置 → 引擎参数：显式映射 + `inspect.signature` 白名单校验 + 空值语义 |
| `profile.py` | **启动档位**：把「怎么起浏览器」命名化，并展开成完整、无歧义的配置（`Profile` / `Profiles`）。见 [07-launch-profiles.md](07-launch-profiles.md) §2 |
| `policy.py` | 档位的**运行语义**：`Ownership` / `Mutability` / `IsolationPolicy` / `LifecyclePolicy` / `ProfilePolicy`。把「谁拥有、能动多狠、隔离到哪、谁负责清理」建模成数据，而不是散文 |
| `stack.py` | `ResourceStack`：登记即拥有，按 owner 分层释放，逆序、幂等、异常隔离 |
| `strategies.py` | 四种连接策略：`LocalLaunch` / `CdpConnect` / `WsConnect` / `PersistentLaunch`，带 `owns_browser` 所有权标记 |
| `backend.py` | 浏览器后端：**启动输入提供者，不是启动器**（`BrowserBackend` / `PlaywrightBackend` / `CloakBrowserBackend`）。只回答「用哪个二进制、带什么参数、版本可不可信」，启动权仍在我们手里。见 07 篇 §3.1 / §3.4（决策 **C8**） |
| `screen.py` | 屏幕适应预设：窗口参数与视口参数**必须成对且互斥**（`ScreenPreset` / `Screens`）。见 07 篇 §十五（决策 **C12**） |
| `probe.py` | 浏览器可用性探测：**在子进程里**真实启动一次，回答「这台机器能不能跑」（`probe_browser` / `pick_browser`）。子进程是硬要求，见 [tasks/README.md](../tasks/README.md) 第六节 |
| `engine.py` | `Engine` 门面：策略选择、启动重试、版本检查、浏览器生命周期 |
| `context.py` | `Context` 句柄：创建/关闭、能力挂载点、事件源、视频产物读取（订阅/派发与网络记录的机械面分别委托给 `event_hub.py` / `network_ring.py` 两个协作对象） |
| `page.py` | `PageHandle`：创建/关闭/激活、frame 作用域链、截图原语、`storage` / `clear_storage` |
| `event_hub.py` | `EventHub`：Context 的订阅/派发协作对象——处理器表、原生监听登记（同一 `(event_type, page)` 只挂一个 dispatch）、投递隔离异常、引用计数归零即摘除 |
| `network_ring.py` | `NetworkRing` + `NetworkRecord`：Context 的网络环形记录协作对象——`response`/`requestfailed` 监听挂载与环形缓冲，事件当场抄成纯数据 |
| `events.py` | 框架事件类型：`PageOpened` / `DownloadStarted` / `DialogOpened` / `RequestFailed` |
| `capabilities.py` | 引擎能力薄包装：`Tracing` / `CdpSession` / `Clock`。**不含「何时录」的策略判断**（那属 evidence 层）；`Clock` 是唯一带守卫的一个 —— 反检测档位下直接拒绝（实测依据见 `probes/_probe_clock_stealth.py`） |
| `handles.py` | `DownloadHandle` / `DialogHandle`：下载与对话框的框架句柄 |
| `compat.py` | 验证过的 Playwright 版本区间 + 差异垫片（默认为空） |
| `endpoint.py` | **per-worker 端点分配**：把 xdist 的 worker 序号映射成浏览器调试端口（`gw0→9222` / `gw1→9223` …）。纯函数、不依赖 pytest——因此由 pytest 层调用后经 `EngineOptions.endpoint` 传入，引擎对 pytest 保持无知。见 [07-launch-profiles.md](07-launch-profiles.md) §5.5（缺口 **G2**） |

> `profile` / `policy` / `backend` / `screen` / `probe` / `endpoint` 是**启动与并发**这一条线：前五个来自 09-13/09-14 的两轮调研（完整论证见 [07-launch-profiles.md](07-launch-profiles.md)，决策 C1–C12），`endpoint` 来自 §5.5 的 per-worker 隔离要求。它们只服务「把浏览器起成什么样、连到哪一个」，**不含任何页面交互逻辑**。

### adapter/ — 引擎交互适配

| 模块 | 职责 |
|---|---|
| `locator.py` | 定位表达式 → 引擎 Locator：strict 策略、frame 链解析、元数据 |
| `actions.py` | 操作原语：全包唯一调用 `click` / `fill` / `press` / … 的地方 |
| `waits.py` | 等待原语：唯一调用 `wait_for_*` / `expect_*` 的地方 |
| `expectations.py` | 断言原语：唯一调用 Playwright `expect()` 的地方 |
| `translate.py` | 异常翻译、上下文富化、耗时计量、`ms()` 唯一换算点 |

### 其余包

| 包 | 模块 | 职责 |
|---|---|---|
| `scope/` | `scope.py` | `Scope`：页面权威、身份、`new_page` / `activate` / `close_*`、`__enter__` / `__exit__`。**本身几乎不含能力，靠 mixin 组合** |
| | `nav.py` | `NavMixin`：路由解析、`goto`、`view` / `expect_view`、浏览器历史动作、`absolute` |
| | `waits.py` | `WaitsMixin`：五个等待出口、事件订阅、`track` / `settle` / `idle` / `pause` / `retry`、`expect_download` |
| | `storage.py` | `StorageMixin`：`local_storage` / `session_storage` / `clear_storage`（旧包 `set/get_local_storage` 的对应原语） |
| | `keyboard.py` | `KeyboardMixin`：**全局键盘**（`press` / `press_keys` / `hold` / `release`）。与 `Element.press` 的分工是「发给页面 vs 发给元素」——快捷键、Tab 顺序、按住 Shift 都没有目标元素 |
| | `captcha.py` | `CaptchaMixin`：验证码的**粘合层**（`read_captcha` / `solve_captcha`）——取图 → 交给 `ui_ops.ocr` 识别 → 填入。**识别算法不在这一层**；重试在这里，但「判断验证码对不对」留给用例层（框架不知道业务上的失败标志） |
| | `evidence.py` | `EvidenceMixin`：`capture` / `reporter`，把证据层接进作用域 |
| | `retry.py` | `retry` 的语义实现、`RetryTrace` / `AttemptRecord`、瞬时异常白名单 |
| | `registry.py` | `PageRegistry` / `ViewRegistry` + `scope_for` / `to_scope`；View 注册与解析，打破 View 之间的循环 import |
| `ui/` | `view.py` | `View` 基类：`route`、`__locators__` 收集、`next()` |
| | `locator.py` | 三层：`L`（`_TargetBuilder`，DSL 构造器，唯一知道 spec schema）、`_to_locator()`（唯一 Locator 构造点）、`Locator`（描述符，只持有与派生）+ `Frame` |
| | `element.py` | `Element` / `ElementList`：交互、取值、判定、收窄、遍历 |
| `verify/` | `check.py` | `check()` / `check.soft()`，语义与 Playwright `expect` 一致 |
| `evidence/` | `reporter.py` | `Reporter` 协议 + `NullReporter` 默认实现 |
| | `collector.py` | 证据采集：截图 + DOM + 定位器解析结果 + 最近网络尾部 + 版本事实 |
| | `bundle.py` | `EvidenceBundle` 数据结构 |
| | `policies.py` | 证据的**运行期策略**：什么时候开录、什么情况下留下痕迹、失败现场怎么落地（`EvidencePolicies` / `ScopeRecording`）。**「长什么样」（bundle）/「怎么采」（collector）/「何时采」（这里）三件事分家** |
| | `adapters/allure.py` | Allure 适配器（可选依赖，延迟 import） |

---

## 五、三条边界规则

这三条可以用测试机械守护，详见 [06-roadmap.md](06-roadmap.md) 中的架构测试章节。

### 规则 1：收口

> `import playwright` 只允许出现在 `engine/` 与 `adapter/` 两个目录内。

现状是 13 个文件违反。收口的价值不在于「少写代码」，而在于**升级排查面从 4437 行缩减到约 1900 行的两个目录**。

### 规则 2：所有权

> 每个资源只有一个 owner；释放按层逆序、幂等、异常隔离；不跨层代管。

| 资源 | owner | 释放时机 |
|---|---|---|
| Playwright 引擎、Browser 进程 | `Engine` | 会话结束（`Engine.shutdown()`） |
| BrowserContext、Page、额外 page | `Scope` | 用例结束（`Scope.__exit__`） |
| tracing、CDP session | `Scope` 或 `Evidence` | 各自的 `with` 块结束 |

**连上去的浏览器不属于我们**：`CdpConnect` 策略标记 `owns_browser=False`，`Engine.shutdown()` 不会关闭它。

### 规则 3：策略与机械分离

> 引擎层只做机械动作；任何「什么时候做」的问题都属于上层。

| 问题 | 归属 |
|---|---|
| 怎么启动浏览器、怎么建上下文 | engine |
| 什么时候启动、启动几次、失败重试几次 | scope / pytest 插件 |
| 怎么开始 trace、怎么停止 | engine（能力包装） |
| 什么时候录、录多久、失败时是否保留 | evidence |
| 怎么截图 | engine（page 原语） |
| 失败时截哪一页 | evidence |

---

## 六、边界与不做清单

同样重要的是**明确不做什么**。以下九条都是经过权衡后主动放弃的，不是遗漏。

| # | 不做 | 理由 |
|---|---|---|
| 1 | **多引擎抽象**（`IEngine` 接口，为将来换 Selenium / async 做准备） | 当前只有一个引擎，抽象成本立刻付、收益是想象的。收口已足够：真要换，改动面限定在约 1900 行内 |
| 2 | **async 双实现** | 同步一份足够。双实现意味着每个原语维护两套语义，维护成本翻倍，而 UI 自动化的并发收益远小于进程级并行（xdist） |
| 3 | **通用操作管线 / 中间件链** | `adapter/translate.py` 是薄的翻译+计量函数集，不是可插拔策略引擎。管线会隐藏控制流、加深调用栈，而收益可用更简单的方式获得 |
| 4 | **无后置条件的盲目重试** | 「点了没反应就再点一次」是 sleep 的变体。**但「带后置条件的动作重试」（`scope.retry(action, until=...)`）是必须做的**——业务层已手写 8 处、3 种写法 |
| 4b | 自己实现「动作前可点性」重试 | Playwright 的 actionability 已覆盖「元素能不能点」。缺的是它不覆盖的另一半：「点了有没有生效」——JS 未就绪、节点被重渲染、loading mask 吞事件时，点击会**静默失败**（Playwright 报告成功） |
| 5 | **把录制、报告、目录管理放进 engine** | 那是 evidence 的职责，也是当前 698 行 `RecordingManager` 的病根 |
| 6 | **在引擎层引入「当前页」概念** | 谁是当前页是 scope 的语义。引擎只提供「创建页 / 关闭页 / 激活页」三个原语；很多框架就是在此处混淆，被迫在引擎层维护全局状态 |
| 7 | **base 层提供业务断言 DSL**（如「断言文件存在」） | base 只提供断言原语与条件轮询；业务语义属于使用方 |
| 8 | **追求消灭全部 `sleep`** | 应用自身的竞态无法通过框架消除。保留一个显式、可审计的延迟出口 `scope.pause(N, reason=...)`（`reason` 必填），比假装纯洁更实用 |
| 9 | **为了「代码整齐」做全量重写** | 在没有断言基线的现状下重写风险大于收益。演进策略见 [06-roadmap.md](06-roadmap.md) |

---

## 七、旧代码的处置方式

新框架不从旧代码搬迁，而是重写。下表说明**旧模块的职责在新框架里由谁承接**，供迁移时判断「这个旧文件还有没有人用」。

注意这不是一对一搬运——多数旧模块的职责会被拆到多个新模块，这正是「划分轴改变」的体现。

| 旧模块 | 职责由谁承接 |
|---|---|
| `browser_core/browser_config.py` | `engine/options.py`（`TimeoutConfig` 拆入 `Timeouts`，其余归为 `EngineOptions` / `ContextOptions`） |
| `browser_core/browser_launcher.py` | `engine/engine.py`、`engine/context.py`、`engine/page.py`、`engine/strategies.py`、`engine/assembly.py`、`engine/stack.py` |
| `element_core/page.py` | `ui/view.py`（View 基类）+ `scope/scope.py`（页面权威入口）；`Page` 这个概念本身消失 |
| `element_core/page_ops.py` | `adapter/actions.py`（页面级操作）+ `scope/`（导航与标签管理） |
| `element_core/page_wait.py` | `adapter/waits.py`（导航与加载态原语）+ `scope/`（对外等待入口） |
| `element_core/page_api.py` | `adapter/waits.py`（事件等待原语）+ `scope/`（`track` / `settle`） |
| `element_core/context_managers.py` | `adapter/waits.py`（响应与下载事件）+ `scope/`（`track` / `expect_download`） |
| `element_core/page_iframe.py` | `adapter/locator.py`（frame 作用域链） |
| `element_core/page_elements.py` | `ui/element.py`（`Element` / `ElementList`；`from_locator` 的 `__new__` 手法消失，改为 resolver 组合） |
| `element_core/element_action.py` | `adapter/actions.py`（操作原语）+ `ui/element.py`（对外方法面） |
| `element_core/locator_builder.py` | `adapter/locator.py` |
| `playwright_utils/logger.py` | 保留，但去掉模块级全局单例；日志配置显式传入 |
| `playwright_utils/recording_manager.py` | 拆入 `engine/context.py`（tracing / video 能力）、`evidence/collector.py`、`evidence/reporter.py`、`evidence/adapters/allure.py` |
| `playwright_utils/allure_tools.py` | `evidence/adapters/allure.py` + `evidence/reporter.py`（协议） |
| `playwright_utils/auth_cleaner.py` | `adapter/actions.py`（context 级清理原语），由 `scope` 在会话边界调用 |

### 规模预期

| 层 | 预估行数 |
|---|---:|
| `engine/` | ~1100 |
| `adapter/` | ~790 |
| `scope/` | ~350 |
| `ui/` | ~450 |
| `verify/` | ~250 |
| `evidence/` | ~450 |
| `pytest_plugin/`（六个子模块 + 兼容外观 `pytest_plugin.py`） | ~1300 |
| `errors.py` + `__init__.py` | ~120 |
| **合计** | **~3700** |

**注意这个数字的含义**：当前是 4437 行，目标约 3700 行——**减少有限**。因为当前有 13 个文件在绕过引擎层直接碰 Playwright，那些代码本来就存在，只是散落着。收口不是消灭代码，是让代码各归其位。真正被显著压缩的是业务层的定位器 getter 与 docstring（见 [03-core-concepts.md](03-core-concepts.md)），那部分不在本包内。

---

## 八、这套设计解决了什么

对照 [01-current-state.md](01-current-state.md) 的 12 项问题：

| 问题 | 对应机制 | 是否彻底 |
|---|---|---|
| A1 划分轴错位 | 八个包按变化原因划分（第三节） | 彻底 |
| A2 循环依赖 | Page 摘掉 `attach_allure`；报告走 evidence 协议 | 彻底 |
| A3 API 面参差 | `__init__.py` 显式声明四个概念 + 协议 | 彻底 |
| B1 current page 无权威 | Scope 独占权威，其余只读解析 | 彻底 |
| B2 资源所有权模糊 | ResourceStack + 三条边界规则之二 | 彻底 |
| B3 模块级全局状态 | 状态全部挂 Scope / Engine；配置显式传参 | 彻底 |
| B4 生命周期管理器改写实例状态 | frozen dataclass + `fork(**overrides)` | 彻底 |
| C1 顶层依赖 pytest / allure | evidence 定义 Reporter 协议，Allure 为适配器 | 彻底 |
| C2 页面对象知道报告系统 | 断言与取证归 verify / evidence | 彻底 |
| C3 引擎依赖未收口 | 规则 1：收口到 engine + adapter | 彻底 |
| C4 配置反射盲喂 | Assembly 显式映射 + 白名单校验 + 空值语义 | 彻底 |
| D1 无执行钩子 | Check 失败触发证据采集（**不做通用管线**） | 有意部分 |
| D2 等待未分类 | 元素等待交给 Playwright auto-wait；业务事件走 `track`；流程收敛走 `settle`；单位统一为秒 | 大部分（应用竞态无法消除） |
| D3 录制三件套归属混淆 | trace / video / screenshot 三种不同归属（见 [04-engine-layer.md](04-engine-layer.md)） | 彻底 |
| D4 元素模型单形态 | Target 描述符 + Element / ElementList 双视图 + 默认严格 | 彻底 |

**关于 D1（无执行钩子）**：曾考虑设计通用执行管线（before / after / on_error 钩子链），最终判定不需要——真正缺失的只有「失败当场取证」，由 `verify` + `evidence` 各司其职即可完成。

**但重试能力必须补**：早期版本误判为「Playwright 的 actionability 已覆盖操作级重试」，实测证明不成立——业务层已手写 8 处重试循环，且 348 处 `wait.timeout` 中有 40% 的下一行就是另一个交互动作，说明「点击后未生效」是真实且高频的问题。详见 [04-engine-layer.md](04-engine-layer.md#修正说明第-4-条曾经是错的)。
