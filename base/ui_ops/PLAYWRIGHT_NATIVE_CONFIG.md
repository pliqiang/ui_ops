# Playwright 原生生态怎么设计「浏览器配置」——以及我们该抄哪一层

> 本文是 `BROWSER_CONTROL_AUDIT.md` + `THIRD_PARTY_BROWSER_CONFIG.md` 的**第三轮**核对。
>
> **为什么还有这一轮**：前两轮我把 SeleniumBase / Helium / robotframework-browser
> 当参照物，但 `ui_ops` 是**Playwright 原生**框架 —— Selenium 系的
> 「capabilities / options 对象」范式与 Playwright 的
> 「launchOptions / contextOptions / use」范式**不是一回事**。
> 真正的对照物应当是 **Playwright 自己的测试运行器**（Node 版 `@playwright/test`），
> 它是这套配置体系的**定义者**，其余 Python 框架都是它的模仿者。
>
> **证据**：全部来自官方文档当场抓取（URL 见 §6），不依赖回忆。

---

## 0. 一句话结论

**Playwright 给出的答案是「三层配置 + 一个兜底入口」，而我们只实现了两层半。**

它把配置分成：**`use`（高频具名项）→ `projects`（按项目分档）→
`launchOptions`/`contextOptions`/`connectOptions`（全量兜底）**，
并且明确承诺：**`use` 里认不出的参数，一律可以原样放进对应的 `*Options` 里**。

**我们缺的正是最后那个兜底入口。** 这不是「少几个开关」，
而是**少了一整条逃生通道** —— 而这条通道是 Playwright 官方设计的核心部分。

---

## 1. Playwright 的三层配置模型（原文证据）

### 第 1 层：`use` —— 高频具名项

官方 [Configuration (use)](https://playwright.dev/docs/test-use-options) 把 `use` 分成四组：

| 组 | 内容 |
|---|---|
| Basic | `baseURL`、`storageState` |
| Emulation | `colorScheme`、`geolocation`、`locale`、`permissions`、`timezoneId`、`viewport` |
| Network | `acceptDownloads`、`extraHTTPHeaders`、`httpCredentials`、`ignoreHTTPSErrors`、`offline`、**`proxy`** |
| Recording | `screenshot`、`video`、`trace`（含 7 档 trace 模式） |
| Other | `actionTimeout`、`browserName`、`bypassCSP`、`channel`、`headless`、`testIdAttribute` |

**对照我们**：`ContextOptions` 的 26 个字段与这张表**高度重合**
（viewport / locale / timezone_id / permissions / color_scheme / geolocation /
http_credentials / ignore_https_errors / offline / accept_downloads / extra_http_headers
/ record_video_* / storage_state 全都有）。

**结论：第 1 层我们做得不比官方差。** 这一层不需要动。

### 第 2 层：`launchOptions` / `contextOptions` / `connectOptions` —— **全量兜底**

官方原文（这一句是本文的关键证据）：

> Any options accepted by `browserType.launch()`, `browser.newContext()` or
> `browserType.connect()` can be put into `launchOptions`, `contextOptions`
> or `connectOptions` respectively in the `use` section.

```
use: {
  launchOptions: { slowMo: 50 },
}
```

**这就是我前两轮一直在找的「args 出口」的官方答案**：
官方**不是**为每个参数加一个 CLI 开关，而是给一个**按引擎 API 分组的兜底字典**。
新参数出现时，**框架不需要改代码** —— 这正是它的设计目的。

### 第 3 层：`projects` —— 分档

```js
projects: [
  { name: 'chromium',  use: { ...devices['Desktop Chrome'] } },
  { name: 'firefox',   use: { ...devices['Desktop Firefox'] } },
  { name: 'webkit',    use: { ...devices['Desktop Safari'] } },
  { name: 'Mobile Chrome', use: { ...devices['Pixel 5'] } },
  { name: 'Google Chrome', use: { ...devices['Desktop Chrome'], channel: 'chrome' } },
]
```

**注意 `channel: 'chrome'` 出现在 project 层级** —— 说明「同一套用例跑
Chromium / Chrome / Edge / 移动端」是**配置维度**，不是用例代码维度。

### 关键附带承诺：**选项继承**

> While a test or hook runs, **every browser context created through the Playwright
> instance used by the test runner inherits context options from the `use` section.**
> This includes contexts created with the built-in `browser` fixture,
> a separately launched browser, `browserType.launchPersistentContext()`,
> or a direct `playwright-core` import that resolves to the same instance.
> **Explicit context options take precedence.**

**这一条极其重要，而且它正好是官方 Python 插件的反面**：

* 官方 Python 插件说「CLI 参数**只作用于默认 fixture**，你自建 context 就没用了」；
* 官方 Node 运行器说「**任何**自建 context 都继承 `use` 选项，显式传的优先」。

**同一个产品，Python 插件是半生效、Node 运行器是全继承。**
我们是「`Scope` 是唯一页面权威」，天然就是**全继承**语义 ——
**这一点我们站在了更好的那一侧**，应当明确写下来。

---

## 2. 三层配置 vs 我们：逐层对照

| 层 | Playwright | `ui_ops` | 差距 |
|---|---|---|---|
| 高频具名项 | `use: {}` | `ContextOptions` + `--po-*`（5 项） | **`--po-*` 覆盖不足**（见下） |
| 全量兜底 | `launchOptions`/`contextOptions`/`connectOptions` | **无** | **← 核心缺口** |
| 分档 | `projects` | **无** | 无（我们的 `--po-isolated-browser` 是另一个维度） |
| 继承语义 | 全继承（Node） | **全继承**（`Scope` 唯一权威） | **无差距，我们更优** |

### 2.1 核心缺口：没有 `launchOptions` 等价物

我们的 `EngineOptions` 是一个**扁平 dataclass，字段即白名单**：

```python
headless / channel / executable_path / slow_mo_ms / args /
downloads_path / proxy / chromium_sandbox / env
```

`options.py` 的 docstring 明确写了这个选择：

> Playwright 的其余参数（`firefox_user_prefs` / `ignore_default_args` / `record_har_*` …）
> 本阶段**刻意不支持**：它们要么是浏览器专属，要么属于证据层策略，等真有需求再显式加。

**这个决定在「白名单纪律」上是对的**（`Assembly` 的双向校验因此成立），
但它**与 Playwright 官方的设计哲学相反**：

* 我们：**没想清楚的参数 = 不放进配置**（安全，但新参数需要改框架代码）；
* 官方：**认不出的参数 = 原样透传给引擎**（灵活，且引擎自己做类型校验）。

**这正是我前两轮反复纠结「要不要为 8 个未映射参数逐个加开关」的根源** ——
**那个问题问错了**。正确的问法不是「要不要加 `ignore_default_args` 字段」，
而是「**要不要给一条 `launchOptions` 逃生通道**」。
加了通道，`ignore_default_args` / `firefox_user_prefs` / `devtools` 全部自动可达，
而且**引擎升级新增参数时我们不需要改代码**。

### 2.2 次要缺口：`--po-*` 只覆盖了 `use` 的一小部分

官方 `use` 里我们**完全没有 CLI 出口**的项：
`proxy`、`storage_state`、`geolocation`、`color_scheme`、`permissions`、
`offline`、`http_credentials`、`extra_http_headers`、`java_script_enabled`、
`device_scale_factor`、`screen`、`reduced_motion`、`no_viewport`、`service_workers`…

**但注意**：按官方设计，这些**本来也不该逐个加 CLI**（官方自己也没加）。
它们该走兜底入口。所以这条缺口**是 2.1 的推论，不是独立问题**。

### 2.3 值得注意：`--device` / 设备描述符

官方有 `devices['Pixel 5']` 这样**成套的设备描述符**（viewport + UA + DPR + is_mobile + has_touch
一次给全），并通过 `--device` 选。我们现在要模拟移动端得**手填 5 个字段**。
这是一个真实的可用性差距，但属于第 1 层的补充，优先级低于 2.1。

---

## 3. 三轮回合的收敛结论（诚实记录我改过哪些判断）

| 轮次 | 参照物 | 当时的结论 | 现在看 |
|---|---|---|---|
| 1 | 只有自己的代码 | `--po-args` 是 P0 | 方向对，理由不完整 |
| 2 | 官方 Python 插件 | 「业界都没有 args」→ 降为 P1 | **错**，过度推广 |
| 2.5 | SeleniumBase | 「SeleniumBase 有 `--chromium-arg`」→ 回到 P0 | **对，但还是问错了问题** |
| **3（本文）** | **Playwright 官方运行器** | **缺的不是某个开关，是「兜底入口」这一层** | **收敛** |

**为什么前三轮都不够**：我一直在**横向比功能清单**（谁有 `--args`、谁有 `--proxy`），
而没有**纵向看设计层次**。Playwright 官方把「高频项 / 兜底项 / 分档」分成三层，
SeleniumBase 是 Selenium 时代「capabilities 大字典」的产物，
两者的**抽象形状不同** —— 用 SeleniumBase 的清单去量一个 Playwright 框架，
得出的是「缺哪几个开关」；用 Playwright 官方的层次去看，
得出的才是「**缺哪一层**」。

**这是本次核对最有价值的一条元结论**：
**参照物要选「同一抽象形状」的，否则比对结果会系统性偏窄。**

---

## 4. 吸收建议（按吸收「层次」而非「功能」排序）

### 建议 1（核心）：增加 `launch_options` / `context_options` 兜底映射

```python
EngineOptions(
    launch_options={"ignore_default_args": [...], "firefox_user_prefs": {...}},
    context_options={...},
)
```

**为什么它优于「逐个加字段」**：

1. **一条通道覆盖全部未映射参数**（8 个 launch 参数 + 未来新增的）；
2. **引擎升级时框架不需要改代码**（官方设计这个机制的全部理由）；
3. **与 `--po-args` 不冲突**：`args` 是高频项（CI/容器），兜底通道是长尾项；
4. **不破坏白名单纪律** —— 兜底通道**仍然过 `Assembly` 的签名校验**
   （`_validated` 用 `inspect.signature` 查引擎 API），
   只是把「配置字段白名单」换成「引擎签名白名单」。
   这个区别要写清楚，否则会被误读成「放弃了白名单」。

**风险与代价（如实列出）**：
* `Assembly` 现在保证「配置字段名 → 引擎参数名」的显式对应；
  兜底字典是**用户直接写引擎参数名**，跳过了我们的字段名核对层；
* 因此建议：兜底字典**只做引擎签名校验，不做字段名映射**
  （它是「我已知道引擎参数名」的逃生通道），并在 docstring 里写明这个契约。

### 建议 2：保留并强化 `--po-args`（CI/容器高频项）

理由与 `THIRD_PARTY_BROWSER_CONFIG.md` 一致：容器里 `--no-sandbox` 必须能**命令行传**，
而兜底通道是 Python 层的，CI 传参用它不方便。**两者是不同层的工具，都要有。**

### 建议 3：把「全继承」语义写进文档

官方 Node 运行器承诺「任何自建 context 都继承 `use` 选项」，
而官方 Python 插件做不到。我们是**全继承**（`Scope` 唯一权威）。
**这是个可以说出口的差异化优势**，目前只存在于代码结构里，没有写进文档。

### 建议 4（低优先）：`--po-device` 设备描述符

成套给 viewport + UA + DPR + is_mobile + has_touch，避免手填 5 个字段。

### 明确不吸收

| 项 | 理由 |
|---|---|
| `projects` 三层分档 | 我们的 `Scope` + pytest 参数化已覆盖；引入 `projects` 会造出第二个作用域概念 |
| trace/video 的 7 档模式 | 我们已有 `--po-trace` 等选择项；**但值得单独核对**档位是否够用 |
| `testIdAttribute` | 我们走声明式 `Locator.test_id()`，不需要全局开关 |

---

## 5. 对前两份记录的修订

| 文档 | 原结论 | 修订 |
|---|---|---|
| `BROWSER_CONTROL_AUDIT.md` §2 缺口 C | 「`ignore_default_args` 等 8 个参数未映射，P2，按需」 | **问题提法不对**：应改为「缺 `launch_options` 兜底通道」，**升为 P0** |
| `BROWSER_CONTROL_AUDIT.md` §2 缺口 D | 「proxy / downloads_path / env 不可达，P2」 | proxy 仍建议给 CLI（官方 `use` 里 proxy 就是**具名项**）；其余走兜底通道 |
| `THIRD_PARTY_BROWSER_CONFIG.md` §6 | 吸收项 4「分引擎 args」 | 保留，但**降级**：`launchOptions` 可按引擎分档，比 `--chromium-arg`/`--firefox-arg` 更通用 |
| `THIRD_PARTY_BROWSER_CONFIG.md` §0 | 「该吸收的那部分就是逃生舱」 | **方向正确，但逃生舱的形态搞错了**：官方形态是 `launchOptions` 字典，不是 `--chromium-arg` 式开关 |

---

## 6. 证据来源（可复读）

| 证据 | URL |
|---|---|
| Configuration (use) —— 三层配置与兜底入口 | https://playwright.dev/docs/test-use-options |
| Browsers —— channel / projects / 代理 / 环境变量 | https://playwright.dev/docs/browsers |
| Python 插件参考（前两轮已读） | https://playwright.dev/python/docs/test-runners |
| 本机官方插件源码 | `.venv/Lib/site-packages/pytest_playwright/pytest_playwright.py` |

**本轮补核（已完成，结论见上）**：
`https://playwright.dev/python/docs/api/class-testoptions` 返回 404（Python 版无此页），
但我**在本机源码里读到了 Python 侧的等价机制**：
`browser_type_launch_args` / `browser_context_args` 两个 session fixture
**返回的就是「要传给引擎的参数字典」**：

```python
def browser_type_launch_args(pytestconfig) -> Dict:
    launch_options = {}          # ← 这个 dict 直接 **browser_type.launch(**launch_options)
    if ...: launch_options["headless"] = False
    if ...: launch_options["channel"] = ...
    return launch_options

def browser_context_args(...) -> Dict:
    context_args = {}            # ← 同理，直接 **browser.new_context(**context_args, **kwargs)
    if device: context_args.update(playwright.devices[device])
    return context_args
```

**所以结论坐实了**：Python 侧**有**等价的兜底入口 ——
就是「覆盖这个返回 dict 的 fixture」。用户加任意参数
（含 `browser_type.launch` 的全部 17 个参数）都不需要框架改代码：

```python
@pytest.fixture(scope="session")
def browser_type_launch_args(browser_type_launch_args):
    return {**browser_type_launch_args,
            "args": ["--no-sandbox"],
            "ignore_default_args": ["--enable-automation"]}
```

**并且注意 `**kwargs`**（源码 343 行：`browser.new_context(**browser_context_args, **kwargs)`）
—— 自建 context 时传的 kwargs 与 fixture 的字典**合并**，
印证了 §1 的「显式传的优先」的继承语义。

**这对我们的含义**：Python 生态的**事实标准**就是
「**一个按引擎 API 分组的字典作为逃生通道**」。
我们的 `EngineOptions` 是扁平白名单 dataclass，**没有这个通道** ——
这就是 §2.1 那个核心缺口在 Python 侧的直接对照物。
