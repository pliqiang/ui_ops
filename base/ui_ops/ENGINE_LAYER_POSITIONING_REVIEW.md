# 对「Engine 层定位与市场方案对比」意见的评审

> 用户提交了一份针对 `07-launch-profiles.md` 的市场定位意见。
> 核心主张：**我们做的不是「Playwright Framework」，而是官方没提供的 Browser Runtime 层**，
> 并给出四名市场方案排名。
>
> **本文件是逐条裁定**：认可的吸收，不认可的给出否决理由与证据。
> **本文件不改变任何实现** —— 仍处设计阶段。

---

## 零、总评

**核心判断我完全同意，而且它给这件事找到了正确的名字。**

> 你现在做的东西并不是在重复造一个「Playwright Framework」，
> 而是在补官方 `pytest-playwright` 没有提供的 **Browser Runtime** 层。

**这是本次意见最有价值的一句。** 它解释了我前几轮一直感觉别扭的地方 ——
为什么找一个「Playwright 二次封装框架」来对标总是对不上：
**因为我们要对标的东西根本不在那个类别里。**

**但它有两处事实错误**（§2），**一处推荐我要明确否决**（§3），
以及**一条它没说透的关键证据**（§4）。

| # | 意见主张 | 裁定 |
|---|---|---|
| 1 | 我们做的是 Browser Runtime 层，不是 Framework | **✅ 完全接受，且这是本轮最重要的结论** |
| 2 | `pytest-playwright` 成熟但不能替代 Profile | **✅ 接受，但论证要换**（§4） |
| 3 | 排名：`pytest-playwright` + 我们的 Engine | **❌ 否决**（§3） |
| 4 | Patchright 值得作为 backend 研究 | **✅ 接受，但引用错了**（§2.1） |
| 5 | `playwright-stealth` 太低层不推荐 | **✅ 接受，与我们的判断一致** |
| 6 | Stagehand 不是同一层 | **✅ 接受** |
| 7 | 不建议继续叫「Playwright Framework」 | **✅ 接受** |
| 8 | 暂不急着对外抽象成独立库 | **✅ 接受** |
| 9 | 目录结构建议（`engine/profile.py`、`policy.py`、`workflows/`） | **⚠️ 部分接受**（§5） |

---

## 一、接受：这是「Browser Runtime 层」，不是 Framework

### 1.1 这个定位解决了我的一个真实困惑

我在 R1–R3 三轮评审里反复找一个「Playwright 二次封装框架」来对标，
**但总是对不上**（`PLAYWRIGHT_WRAPPER_COMPARISON.md` 的结论：
这个类别在 GitHub 上极其稀疏，唯一形态对应物 `automician/playright` 是个
2021 年后未更新的早期草稿）。

**这份意见解释了原因**：

```
Playwright 官方生态的分工是：
    官方 runner（pytest-playwright / @playwright/test）
        → 解决「测试怎么拿到 Browser / Context / Page」
    第三方（Selenide 系 / CodeceptJS / Serenity）
        → 解决「怎么写业务用例」（POM、BDD、断言 DSL）
```

**而「Browser 到底从哪里来、是谁的、怎么连、谁销毁、worker 怎么隔离」——
官方 runner 只给了 `--browser` / `--headed` 几个开关，第三方框架基本不碰。**

所以「Playwright 二次封装框架」这个类别**之所以稀疏**：
因为**生态把「用例怎么写」和「浏览器怎么来」分开了**，
而绝大多数框架只做前者。

**我们做的是后者，而后者在开源生态里没有成熟对应物。**
这不是「我们造轮子」，是**那个位置本来就空着**。

### 1.2 采纳这个定位，并落到文档命名上

**采纳意见的第 10 条**：不再把它叫「Playwright Framework」，而是：

```
ui_ops/
├── engine/          ← Browser Runtime Layer：怎么得到一个可用 Browser
│   ├── options.py     纯数据配置
│   ├── profile.py     启动档位（新增）
│   ├── policy.py      运行语义（新增）
│   ├── strategies.py  四种连接策略
│   ├── assembly.py    显式映射 + 签名校验
│   └── stack.py       资源栈
├── pytest_plugin.py  ← 把 Engine 注入 pytest
├── scope/            ← 运行时权威
├── ui/               ← 使用方模型（View / Locator / Element）
├── verify/           ← 断言
└── evidence/         ← 取证
```

**`engine/` 只回答一个问题：怎么得到一个可用的 Browser Runtime。**
这个边界与 `04-engine-layer.md` 既有的定位一致，**只是现在有了更清晰的对外说法**。

**注意意见里提到的 `workflows/`** —— 我**不采纳这个目录名**（§5.2）。

---

## 二、两处事实错误

### 2.1 **引用错了仓库：`oyeaono/patchright` 不是 Patchright**

意见在 §7 和参考链接 `[4]` 用的是：

```
https://github.com/oyeaono/patchright
"GitHub - oyeaono/patchright: Undetected version of the Playwright testing and automation library."
```

**实测该仓库的真实身份**：

| 字段 | 实测值 |
|---|---|
| `full_name` | `oyeaono/patchright` |
| **`fork`** | **`true`** |
| **`parent`** | **`microsoft/playwright-python`** |
| `stargazers_count` | **`0`** |
| `pushed_at` | **2024-11-03**（近 2 年未动） |
| `has_issues` | `false` |

**它不是一个 Patchright 仓库，而是 `playwright-python` 的一个 0★ 废弃 fork**
（改了描述文字但没实现任何东西），最后推送于 2024-11。

**真正的 Patchright**：

| 仓库 | 语言 | ★ | 最近推送 |
|---|---|---|---|
| `Kaliiiiiiiiii-Vinyzu/patchright` | TypeScript（driver） | **4,562** | 2026-09-09 |
| `Kaliiiiiiiiii-Vinyzu/patchright-python` | Python（包） | **1,516** | 2026-09-09 |

**这个错误必须纠正**，否则有人照链接去看会发现「什么都没有」。

### 2.2 意见对 Patchright 能力的描述**基本准确**（我核对了）

意见说 Patchright 修的是：默认 Chromium 参数、`Runtime.enable`、`Console.enable`、
`navigator.webdriver`、command flag leaks、Closed Shadow Roots。

**官方 README 逐条核对，全部属实**：

```
### Runtime.enable Leak
    patchright avoids using Runtime.enable by executing Javascript in (isolated) ExecutionContexts
### Console.enable Leak
    Patchright patches this leak by disabling the Console API all together
    ← 附带代价：console 功能不可用
### Command Flags Leaks
    --disable-blink-features=AutomationControlled (added)
    --enable-automation (removed)
    --disable-component-update (removed)
    ...
### Closed Shadow Roots
    Patchright is able to interact with elements in Closed Shadow Roots
```

**并且它确实是 drop-in replacement**：

> Just change the import and use it like playwright. Patchright is a drop-in-replacement for Playwright!

**但有三条 README 明示的限制，意见没提，而它们直接影响我们的 `stealth` 档位设计**：

| 限制 | 原文 | 对我们的影响 |
|---|---|---|
| **只支持 Chromium** | 「Patchright only patches **CHROMIUM** based browsers. Firefox and Webkit are **not supported**.」 | `profile="stealth"` 若走 patchright，**就不能切 firefox** |
| **推荐用真 Chrome 而非 bundled** | 「We recommend using **Google Chrome** instead of Chromium... use it with `channel="chrome"`」 | 与我们的 `channel` 字段天然契合 |
| **推荐 `launch_persistent_context` + 不注入指纹** | 「use the following configuration: **launch_persistent_context**(user_data_dir=..., channel="chrome", headless=False, no_viewport=True, **do NOT add custom browser headers or user_agent**)」 | **与我们的 `stealth`（走 `launch` + `--fingerprint`）路线不同** |

**第 3 条最值得注意**：Patchright 的官方最佳实践是
**「持久化 context + 真实 Chrome + 不注入任何指纹」** ——
即**让浏览器就是它自己**，而不是伪造指纹。

**这与我 R1 定的 `stealth` 路线（CloakBrowser + `--fingerprint=<seed>`）是两个相反思路**：

```
CloakBrowser:  用打了源码级补丁的 Chromium + 主动伪造指纹
Patchright:    用真实 Chrome + 持久化 profile + 不伪造（让指纹自然为真）
```

**当前不冲突**（我们选 CloakBrowser 有实测依据），
但**这是 `BrowserBackend` 抽象值得存在的真实理由**（§4.2）。

---

## 三、否决：不建议「`pytest-playwright` + 我们的 Engine」

### 3.1 意见的建议

> **第一名：`pytest-playwright` + 你自己的 Engine`** —— 最推荐。
> 这实际上是「最少造轮子」。

### 3.2 为什么否决

**因为我们与 `pytest-playwright` 在职责上完全重叠，且我们已有的更贴合需求。**

实测我们的现状：

| 项 | 我们已有 | `pytest-playwright` 提供 |
|---|---|---|
| pytest 集成 | **`pytest_plugin.py` 752 行** | ✅ |
| 会话级 browser fixture | `po_engine`（**会话级，xdist 每 worker 一个**） | `browser`（session 级） |
| 用例级 context 隔离 | `po_scope`（每用例一个 context） | `context` / `page`（function 级） |
| CLI 选项 | **16 个 `--po-*`**（含 trace/video/screenshot/capture/evidence-dir/pause） | 10 个（`--browser` / `--headed` / `--tracing` …） |
| 产物目录分片 | **`<worker>/<哈希>/`** | `--output`（**不按 worker 分片**） |
| 暂停/调试 | `--po-pause-on-failure` + `--po-no-pause`（CI 安全阀） | 无 |
| 引擎配置 | 我们正在做的 Profile/Policy 层 | **只有 3 个 launch 参数** |

**关键：引入 `pytest-playwright` 不会「少造轮子」，而是「多一层要适配的轮子」**，因为：

1. **它的 fixture 是 `browser` / `context` / `page`，而我们的模型是 `Engine` / `Scope` / `View`** ——
   两套概念并存会立刻造出**第二个「当前页」事实源**，而这正是我们整个设计的核心要消灭的东西
   （`01-current-state.md` 诊断的「门面状态分叉」）；
2. **它的 `--browser` / `--headed` 与我们的 `--po-browser` / `--po-headed` 会打架** ——
   同一件事两个开关（我们在 `ContextOptions` 的 docstring 里明确反对过这个模式）；
3. **它不做 worker 分片产物、不做 CI 安全阀、不做 pause 门禁** —— 这些我们已经做完并测试过。

### 3.3 但要**保留**它作为参照物（意见这部分的意图是对的）

**接受的部分**：把它当作**行为基准**，而不是依赖。

**具体做法**：核对我们的 CLI 与它的一致性 ——
这我在 `BROWSER_CONTROL_AUDIT.md` §0.5 已经做过（对比了 10 项 vs 16 项），
**结论是我们更全**。这条继续保留为对照。

**修订后的第一名**：

> **第一名：我们自己已有的 pytest 集成 + 正在做的 Engine/Policy 层。**
> `pytest-playwright` 是**对照基准**，不是依赖。

---

## 四、意见没说透的关键证据：为什么「Profile 比 projects 强」

### 4.1 意见的论证是「语义上更多」

意见说：

> `projects` 更像「我要测试哪些环境」
> 而 `stealth` / `docker` / `attached` 已经涉及 resource ownership / lifecycle / worker isolation

**这在语义层面是对的，但不够硬。** 我们有一份**硬得多的证据**：

### 4.2 硬证据：`projects` 是**配置维度**，我们的 Profile 是**资源维度**

回看 `PLAYWRIGHT_NATIVE_CONFIG.md` §1 的官方原文：

```js
projects: [
  { name: 'chromium', use: { ...devices['Desktop Chrome'] } },
  { name: 'Google Chrome', use: { ...devices['Desktop Chrome'], channel: 'chrome' } },
]
```

**`projects` 的每个条目最终都归约成同一个东西：一份 `use: {}` 配置。**
它**不能表达**：

* 「这个浏览器**不是我起的**」（`attached`）
* 「这个浏览器**我不许关**」（`Mutability.READ_ONLY`）
* 「它的 default context **我不能碰**」（`docker`）
* 「它**只能单 worker**」（`IsolationPolicy`）

**`projects` 的全部表达能力 = 「同一套用例跑 N 份不同配置」。**
而我们要的是「**同一套用例，接进 N 种不同归属的浏览器资源**」。

**这个差别不是「更丰富」，是「不同维度」** ——
`projects` 是**笛卡尔积的一个维度**，Profile 是**资源生命周期的一个状态**。

**这条证据要写进 `07`**，因为它比我原来的论证硬得多。

### 4.3 而 `attached` 是压死这个对比的最后一根稻草

意见举的例子很准：

```
attached 需要：
    Ownership = EXTERNAL
    Mutability = READ_ONLY
    close_browser = false
    cleanup_context = false
    Isolation.worker = single
    context = existing
```

**这六条没有一条能写进 `use: {}`** ——
因为 `use` 是**给 Playwright 的启动参数**，而这六条是**我们与那个浏览器之间的契约**。

---

## 五、部分接受：目录结构建议

### 5.1 接受：`engine/profile.py` + `engine/policy.py`

**采纳**。理由：它们与 `options.py` / `assembly.py` / `strategies.py` 同级，
都是「Browser Runtime」的一部分，且**变化原因不同**（Profile 会因为「新的浏览器来源」而变，
Policy 会因为「新的资源语义」而变）。

**但注意一条实施约束**（意见不知道）：
`test_architecture.py` 只允许 `engine/` 与 `adapter/` import playwright ——
`profile.py` / `policy.py` **是纯数据，不 import playwright**，符合。

### 5.2 不接受：`workflows/`

意见建议加一个 `workflows/` 目录「负责怎么完成业务」。

**否决，两个理由**：

1. **这是业务层的东西，不属于框架**。我们的定位是「与业务无关的二次封装」
   （README 第一篇原话）。业务编排属于 `business/` 与 `application/`，
   **加进 `ui_ops/` 会让框架开始承载业务**；
2. **`View` 的意图方法已经在做这件事**。`03-core-concepts.md` 定义的
   `View` = 「route + 定位器声明 + **意图方法**」——
   意图方法就是「怎么完成这个页面上的业务动作」。
   **再加一层 `workflows/` 会造出「业务动作写在哪」的第二个答案。**

**这与我们拒绝 `Cast`（Serenity/JS）、拒绝 `projects` 分档是同一条纪律**：
**不造第二个事实源。**

### 5.3 意见漏了一个真实的目录问题：`__init__.py` 的公共面会膨胀

**我们现在的 `ui_ops/__init__.py` 是 29 个符号**（有测试钉住）。

加了 Profile/Policy 之后，**公共面要不要暴露 `Profile` / `ProfilePolicy` / `Ownership` /
`Mutability` / `IsolationPolicy` / `LifecyclePolicy`？**

* **若全暴露** → 29 → 35+，且把「实现细节」变成「公共契约」；
* **若全不暴露** → 使用者无法构造自定义 Profile（但当前也不需要）。

**我的建议**：**只暴露 `Profile`**（使用者要写 `profile="stealth"` 或注册自定义档位），
**五个 Policy 类不暴露** —— 它们是 Engine 内部语义，不是使用方的接口。

**这条要写进 `07`**，否则实施时会顺手全加到 `__all__` 里。

---

## 六、接受：暂不对外抽象成独立库

意见最后一句：

> 已经有这个架构潜力了，但暂时不要急着对外抽象；先把 Engine/Policy/Fixture 三层真正跑通。

**完全接受**，并补一条本包的既有纪律作为理由：

**`business/` 目前只有 1 处 `ui_ops` 引用**（实测：
`business/elbe_ui_testing_web_ops/web_ops/login_view.py`，
是一个**与旧 `login_page.py` 对照的试点文件**，自述「新框架 `ui_ops` 写法（试点）」）。

**在一个只有 1 个试点文件的框架上做对外抽象，等于在没有需求的情况下冻结 API。**

**这与 `06-roadmap.md` 的「新包并行构建、业务层分批迁移」一致** ——
等 Phase 6 至少迁完一个**真实模块**（而非试点片段），再谈对外抽象。

---

## 七、本轮裁定汇总

### 接受（6 条）

| # | 内容 | 落点 |
|---|---|---|
| 1 | **定位为 Browser Runtime 层**，不是 Framework | `07` 新增一节；`04` 篇的定位说法同步 |
| 2 | Patchright 作为**候选 backend** 研究（不是现在替换） | `07` 新增 `BrowserBackend` 设计点 |
| 3 | `playwright-stealth` 太低层，不采 | 与既有判断一致 |
| 4 | Stagehand 不是同一层 | 与既有判断一致 |
| 5 | **不建议继续叫「Playwright Framework」** | 文档措辞统一 |
| 6 | 暂不对外抽象成独立库 | `06-roadmap.md` 已有位置 |

### 部分接受（1 条）

| # | 内容 | 修订 |
|---|---|---|
| 7 | 目录结构：加 `engine/profile.py` / `engine/policy.py` | **接受**；但**不加 `workflows/`**（业务层不属于框架） |

### 否决（1 条）

| # | 内容 | 理由 |
|---|---|---|
| 8 | 「`pytest-playwright` + 我们的 Engine」作为第一名 | **职责完全重叠**，且我们有 **752 行 pytest 集成 + 16 个 CLI 选项 + worker 分片**；引入它会造出第二个「当前页」事实源。**它是参照基准，不是依赖。** |

### 纠正（2 处事实错误）

| # | 错误 | 事实 |
|---|---|---|
| 9 | 引用 `oyeaono/patchright` | 它是 **`playwright-python` 的 0★ 废弃 fork**，2024-11 后未动。真仓库是 `Kaliiiiiiiiii-Vinyzu/patchright`（4,562★）/ `-python`（1,516★） |
| 10 | 未提 Patchright 的三条限制 | **只支持 Chromium** / 推荐真 Chrome / 推荐 **持久化 context + 不注入指纹**（与我们的 CloakBrowser 路线**相反**） |

### 新增（意见没说透的）

| # | 内容 |
|---|---|
| 11 | **硬证据**：`projects` 是「配置维度」，Profile 是「资源维度」——六条 `attached` 语义**没有一条能写进 `use: {}`** |
| 12 | **公共面问题**：只暴露 `Profile`，五个 Policy 类不暴露 |

---

## 八、下一轮优化意见（基于本轮结论）

按重要性排序，**前两条建议纳入 `07`，后三条是后续议题**：

### P1：在 `07` 里加「`BrowserBackend`」这一层的设计位置

**理由是实测的**：Patchright 与 CloakBrowser 是**两个相反的反检测思路**
（伪造指纹 vs 让指纹自然为真），而**它们对我们只是「换一个 backend」**：

```
Profile("stealth")
      ↓
BrowserBackend  ← 现在只有 cloakbrowser，未来可加 patchright
      ↓
launch / launch_persistent_context
```

**现在不实现，但要在 `07` 里写明这个接缝** —— 否则将来加 backend
会又要动 `Profile`（重复今天这轮评审的成本）。

**并且要注意两条已实测的约束**：patchright **只支持 Chromium**；
它的最佳实践是 **`launch_persistent_context`**（而我们 `stealth` 走 `launch`）——
**这意味着 backend 抽象要能表达「这个 backend 要求哪种 launch 方式」**。

### P2：在 `07` 里加「公共面边界」一节

见 §5.3：`Profile` 暴露，五个 Policy 类不暴露。**不写下来实施时会全加进 `__all__`。**

### P3（后续议题）：Playwright 1.48 → 1.60+ 的升级评估

**已有三条累积证据**：

* `no_defaults`（1.60）—— `attached` 直接相关（`07` §9.1）
* `is_local`（1.58）—— CDP 同主机优化
* `artifacts_dir`（1.61）—— 产物目录

**但升级本身有风险**（我们是 `sync_api`），**应作为独立议题**，不混在档位实施里。

### P4（后续议题）：`playwright-stealth` 之外的 stealth 路线对比

我们现在有**两条候选路线**且**思路相反**：

| 路线 | 做法 | 实测状态 |
|---|---|---|
| CloakBrowser（当前选择） | 源码级补丁 Chromium + `--fingerprint` 主动伪造 | `navigator.webdriver=False` ✅ |
| Patchright | 真实 Chrome + 持久化 profile + **不注入指纹** | 官方称通过 13 项检测（**我们未独立验证**） |

**建议**：**在真实反爬站上做 A/B**（这本就是 `07` §9 的待验证项），
用数据决定，而不是靠「谁宣称通过了更多检测」。

### P5（后续议题）：`workflows/` 的需求真伪

意见提的 `workflows/` 我否决了，但**它的直觉可能指向一个真实缺口**：

> `View` 的意图方法解决「单页面内的业务动作」，
> 但**跨页面的业务流**（登录 → 下单 → 支付）现在靠什么表达？

**当前答案是「用例自己编排」**（pytest 函数里顺序调用各 View 的意图方法），
**这在我们看是够的**。但如果 Phase 6 迁移时发现业务流重复度高，
**那才是有真实需求的信号** —— 那时再评估，现在不做。

---

## 九、证据来源

| 证据 | 位置 |
|---|---|
| `oyeaono/patchright` 是 `playwright-python` 的 0★废弃 fork | `https://api.github.com/repos/oyeaono/patchright`（`fork: true`, `parent: microsoft/playwright-python`, `stargazers_count: 0`, `pushed_at: 2024-11-03`） |
| 真 Patchright 仓库 | `https://api.github.com/repos/Kaliiiiiiiiii-Vinyzu/patchright`（4,562★）/ `-python`（1,516★） |
| Patchright 的 patches 与三条限制 | `https://raw.githubusercontent.com/Kaliiiiiiiiii-Vinyzu/patchright-python/main/README.md` |
| 我们已有 752 行 pytest 集成、16 个 CLI 选项 | 本机：`base/ui_ops/ui_ops/pytest_plugin.py` |
| `projects` 只是配置维度 | `PLAYWRIGHT_NATIVE_CONFIG.md` §1（官方 `test-use-options` 原文） |
| 公共面 29 符号有测试钉住 | `base/ui_ops/tests/` |
| `business/` 仅 1 处引用（试点文件 `login_view.py`） | 本机实测：`business/**/*.py` 搜 `ui_ops` |
