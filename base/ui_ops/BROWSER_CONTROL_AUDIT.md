# 浏览器管控与启动参数配置：核对记录

> 本文核对的是「**管控浏览器 + 启动参数配置**」这条能力线，回答一个问题：
> 使用方能不能在不改 Python 代码的前提下，控制到浏览器的启动方式？
>
> 记录方式遵循本目录既有约定（见 `PHASE1_FINDINGS.md` 起的各篇）：逐条给证据、
> 明确区分「已核对无问题」与「有缺口」，缺口给出优先级，**不写「一切顺利」**。
> 命令都在仓库根目录执行，Python 为 `.venv\Scripts\python.exe`。

---

## 0. 结论速览

| 项 | 结论 |
|---|---|
| **装配层**（`Assembly` / `strategies` / `options`） | **设计良好，不需要改**（第 1 节） |
| **可达性**（CLI / ini 能否配到浏览器） | **有四个缺口**（第 2 节） |
| 最严重的一条 | `--po-args` 不存在 → **容器 / CI 里跑不起来**（缺口 A） |
| 次严重的一条 | 四种连接策略里有三种**在实际使用路径上是死的**（缺口 B） |
| 结论 | 缺口 A 建议补；B/C/D 按需 |

**一句话**：底层的装配做得比旧包好得多，但**上层没有把开关接出来**，
于是「能配什么」在实践上退回了很窄的一小片。

---

## 0.5 与官方 `pytest-playwright` 的对照（补做）

> 本节是**追加核对**。第 2 节的四个缺口是先独立核对出来的，
> 之后才去比对官方插件 —— 比对结果**修正/加强**了若干结论，如实记录差异。

数据来源：本机已安装的 `pytest_playwright` 源码
（`.venv/Lib/site-packages/pytest_playwright/pytest_playwright.py`，
可直接复读）与官方文档
[Pytest Plugin Reference](https://playwright.dev/python/docs/test-runners)。

### 官方 CLI 只有 10 个选项

```
--browser  --headed  --browser-channel  --slowmo  --device
--output   --tracing --video            --screenshot --full-page-screenshot
```

对照本框架的 16 个 `--po-*`：**证据类选项我们反而更全**
（多了 `po-capture` / `po-evidence-dir` / `po-no-pause` / `po-isolated-browser` /
`po-close-extra-tabs`），少了 `--device`（设备模拟）。

### 关键发现 1：官方**也没有** `--browser-args`（**此结论已被后续核对推翻一半**）

官方 `browser_type_launch_args` 这个 fixture 只填三项：

```python
launch_options["headless"] = False          # --headed
launch_options["channel"]  = ...            # --browser-channel
launch_options["slow_mo"]  = ...            # --slowmo
```

**`args` 完全不在其中**。官方 CLI 也没有 `--no-sandbox` 之类的开关。

> ⚠️ **后续修订（见 `THIRD_PARTY_BROWSER_CONFIG.md`）**：本节据此写下的
> 「**业界同样把 `args` 留给 Python 层**」是**错误的推广**。
> SeleniumBase（~13k★）**有** `--chromium-arg` / `--firefox-arg`，
> 还有 `--proxy` 等 4 个代理开关。
> 官方没有 ≠ 业界没有。因此缺口 A **重新回到 P0**，
> 且缺口 D 的 `proxy` **升为 P1**。以 `THIRD_PARTY_BROWSER_CONFIG.md` §7 为准。

### 关键发现 2：官方给的是「fixture 逃生舱」，我们要设计的是「CLI 开关」

官方处理「配置到不了 CLI」的方式是 **fixture 覆盖**：

```python
@pytest.fixture(scope="session")
def browser_type_launch_args(browser_type_launch_args):
    return {**browser_type_launch_args, "args": ["--no-sandbox"]}
```

同一个机制也覆盖 `browser_context_args`（viewport / locale / 设备模拟全走它）。
**这是官方最重要的一个设计**：CLI 只覆盖「高频且笼统」的开关，
长尾参数一律通过同名 fixture 覆盖 —— 用户不必改框架代码，只需在自己的
`conftest.py` 里写几行。

**对照我们的现状**：`tests/conftest.py` 里现在是这样：

```python
candidate = Engine(EngineOptions(headless=True, channel=browser_channel, base_url=site_url))
```

**这条要拆开说，因为它容易被误读**（核对时确认过调用链）：

* **产品路径是通的**：插件自己的夹具链是
  `po_engine` → `create_engine(po_options)` → `po_options.engine_options()`，
  所以 `--po-headed` / `--po-browser` / `--po-channel` / `--po-slow-mo` / `--po-base-url`
  这 5 项**确实从 CLI 生效**（实证：`--help` 里有、`engine_options()` 有映射）；
* **测试 conftest 走的是另一条路**：`base/ui_ops/tests/conftest.py` 为控制探测结果
  而**直接构造** `EngineOptions`，绕过了 `po_options`。这是测试脚手架的刻意选择
  （要固定 `channel`），**不代表产品路径断了**。

因此官方那种「`{**原值, **新值}` 叠加覆盖」的语义，我们**有等价能力但形式不同**：
使用方在自己的 `conftest.py` 里直接构造 `EngineOptions(...)` 即可，
比官方更直接，但**是替换而不是叠加**——`EngineOptions` 的默认值会生效，
而官方是「在框架已算出的值上叠加」。这个差别在「只想改一项、其余沿用 CLI」时是可见的。

**这改变了缺口 A 的优先级论证，但不动它的结论**：

* 现状**已经可用**（改 conftest 即可），因此它不是「完全无法配置」；
* 但 `--po-*` 这套机制存在的意义正是「不改代码就能配」，
  而容器里最需要它的**恰恰是那个不该改 conftest 的场景**（CI 脚本传参 vs 提交代码）；
* 结论：**仍然建议补 `--po-args`，但它是「锦上添花」而非「救命」**——
  降级理由见下方修订表。

### 关键发现 3：官方的 `connect_options` fixture 支持连远程浏览器

```python
@pytest.fixture(scope="session")
def connect_options():
    return {"wsEndpoint": "ws://localhost:8080/ws"}
```

官方把「连远程浏览器」做成 fixture 覆盖，**且支持 launch 选项透传**
（通过 `x-playwright-launch-options` 请求头把 launch 参数发给远端 Playwright Server）。

**这加强了缺口 B**：我们的 `cdp` / `ws` / `persistent` 三种策略，
官方**至少提供了 `connect_options` 这条可达路径**（WebSocket），
而我们三种都只能写 Python。这一条从「我们的策略没接出来」
升级为「**官方有而我们的 CLI 完全没有**」。

### 关键发现 4：官方 CLI 参数**不作用于自建对象**（一处官方明确的坑）

官方文档原文：

> Note that CLI arguments are only applied to the default `browser`, `context`
> and `page` fixtures. If you create a browser, a context or a page with the API
> call like `browser.new_context()`, the CLI arguments are not applied.

这正是本框架「作用域 / 页面权威」设计要消灭的那类分叉——
我们的 `Scope` 是唯一权威，不存在「CLI 参数只作用于默认 fixture」这种半生效状态。
**这是我们的设计优势，记录下来。**

### 修订后的优先级（**再修订：见 `THIRD_PARTY_BROWSER_CONFIG.md` §7**）

| 优先级 | 项 | 修订说明 |
|---|---|---|
| **P0** | `--po-args` + `--po-no-sandbox` | **回到 P0**：SeleniumBase 有直接对照物（`--chromium-arg`），容器场景真实 |
| **P1** | `--po-proxy` | **升级**：SeleniumBase 给了 4 个 proxy 开关，是一等公民 |
| **P1** | `--po-strategy` / `--po-endpoint` / `--po-user-data-dir` | 官方有 `connect_options`，我们完全没有 |
| P2 | `--po-device`（设备模拟） | 官方有 `--device`，SeleniumBase 有 `--mobile`/`--metrics`，我们没有 |
| P2 | `--po-ignore-default-args` | `args` 的配套项 |

**净结论**（**已按 §7 修订，此处为修订后版本**）：
原本以为「我们缺 `args`，业界都有」——第一轮核对官方插件后我**过度修正**成
「业界也没有」，但按 SeleniumBase 的实际证据，**最初的直觉方向是对的**：
SeleniumBase 把启动参数（`--chromium-arg`）与代理（`--proxy`）都暴露到 CLI。
所以结论是「**我们确实缺，且该补**」，而不是「业界都没有，所以可以不补」。
真正值得补的是**缺口 A**（args + proxy 的 CLI 出口）
与**缺口 B**（连接策略可达性，官方有 `connect_options` 对照物）。

---

## 1. 已核对无问题的部分（写下来，避免下次重复核对）

这一节不是凑数：下面每一条都是**旧包的真实痛点**，新框架确实解决了。
记录它们是为了让「要不要回头改装配层」这个问题有一个明确的答案——**不用改**。

### 1.1 显式映射取代反射展开

`Assembly.LAUNCH_MAP` / `CONTEXT_MAP` / `CONNECT_MAP` 三张表逐字段对应引擎参数，
参数**永远**来自映射表。旧包 `get_launch_args()` 用 `dataclasses.fields()` 反射展开，
加一个非 Playwright 字段会在**运行时**抛 `TypeError`。新写法把失败提前到装配期。

### 1.2 双向白名单校验

`Assembly._validated` 两个方向都查：

* 映射表写了配置里不存在的字段 → 报错（映射表笔误）；
* 引擎 API 没有这个参数 → 报错（参数名写错或引擎升级改名）。

旧包在这里会**静默传 `None`**，等价于「配置没生效但没人知道」。

### 1.3 `None` 与空容器的语义分开

* `None` = 不设置（用引擎默认）；
* 空容器（`[]` / `()` / `{}`）= 显式传空，**原样下传，绝不丢弃**。

旧包会静默丢弃空 list/dict，`viewport={}` 会悄悄退回浏览器默认值，
**与配置里写的不符**——这是一种很难查的失效。

### 1.4 「谁开的谁关」被显式建模

`OpenResult.owns_browser` 把四种策略的所有权差异写成数据，而不是散在 `if` 里：

| 策略 | browser | owns_browser |
|---|---|---|
| `launch` | 我们启动的 | `True` |
| `cdp` / `ws` | 别人的（连上去） | `False` |
| `persistent` | `None`（引擎拿不到） | `False` |

`cdp` / `ws` 连上的 browser **不登记**到资源栈（登记即拥有，而它不是我们的），
因此 `shutdown()` 不可能误关用户的浏览器——**判据从代码里消失**，
而不是埋在一处容易被改坏的条件里。旧包只有 `launch` 一种策略，
用 CDP 连到用户自己开的浏览器时，`stop()` 会把用户的浏览器一起关掉。

### 1.5 配置全部 frozen

`Timeouts` / `ContextOptions` / `EngineOptions` 都是 `frozen=True`，只能 `fork` 派生。
旧包 `managed_context` 临时改写 `self.video_config` 再于 `finally` 还原，
在嵌套或并发调用时会串味。

---

## 2. 缺口

**核对方法**：不看字段名在不在 dataclass 里，而是检查**配置能否真的到达浏览器**，
逐字段追 `PluginOptions` → `engine_options()` → `EngineOptions` → `Assembly` → 引擎 API。

### 缺口 A（**P0**）：`--po-args` 不存在，容器 / CI 里跑不起来

**现象**：`EngineOptions.args` 字段存在、`LAUNCH_MAP` 里有映射、`Assembly` 能装配，
但**没有任何 CLI / ini 路径能设到它**。

`PluginOptions.engine_options()` 只传 5 个字段：

```python
return EngineOptions(
    browser=self.browser,
    headless=not self.headed,
    channel=self.channel,
    slow_mo_ms=int(self.slow_mo),
    base_url=self.base_url,
)
```

`EngineOptions().args` 的默认值是 `()`。

**后果**：Docker 与 root 用户下 Chromium 必须 `--no-sandbox` 才能启动。
没有这个开关，使用者只能**改 Python 代码**——而 `--po-*` 这套设计
（一张 `SETTINGS` 表生成 CLI + ini + 按用例标记覆盖）的全部意义就是不用改代码。

`chromium_sandbox` 同样不可达（默认 `None`），且它与 `--no-sandbox`
是引擎里的两条独立路径，**都不能从命令行控制**。

**这是能力退步吗**：相对**旧包**是（旧包 `LaunchOptions.args` 可改且默认带
`--disable-blink-features=AutomationControlled`）。另见 §0.5 与 §7——
SeleniumBase（~13k★）**有** `--chromium-arg` / `--firefox-arg` 这类 CLI 开关，
因此这**确实是**我们相对成熟框架的一处缺口，不是「业界都这样」。

新包的默认值更干净（`()` 而不是替使用者做决定）——这一点是**改进**；
真正的问题是「**CI 传参**」这个具体场景没有 CLI 出口。

**建议**（本次未实施）：加 `--po-args`（`action="append"`）与 `--po-no-sandbox`。
两者都走 `EngineOptions` 的现有字段，**不需要动 `Assembly`**。

**设计细节需要先定**：CLI 上「一次都没给 `--po-args`」与「给了又删掉」是不同意图，
必须保住 `Assembly` 已经实现的 `None` / 空容器语义。用 `default=None` +
`action="append"`，未给时是 `None`（→ 引擎默认），给了 `--po-args=""` 时是 `[""]`
（→ 显式空）。**不能**用 `default=[]`，那会让「没配置」和「配置为空」不可区分——
正是 §1.3 记录的那个失效模式在新代码里重演。

### 缺口 B（**P1**）：四种连接策略里有三种在实际使用路径上是死的

**现象**：`strategies.py` 认真实现了 `launch` / `cdp` / `ws` / `persistent`
（含所有权建模、`endpoint` / `user_data_dir` 的前置校验、独立的失败消息），
但 `PluginOptions` 里**没有** `strategy` / `endpoint` / `user_data_dir` 字段。

**后果**：

* 调试人员想「连到我手动开的 Chrome」（`cdp`）→ 只能写 Python 代码；
* 想连远程浏览器 / Selenium Grid / Browserless（`ws`）→ 同上；
* 想用持久化登录态（`persistent`）→ 同上。

也就是说：**代码里那套设计在实际使用路径上无法触达**。
它目前的「使用者」只有 `EngineOptions` 的 Python 调用方与测试。

**建议**（本次未实施）：加 `--po-strategy`（`choice`）、`--po-endpoint`、`--po-user-data-dir`。
需要注意的连带改动：`pytest_plugin` 的浏览器探测（`pick_channel`）目前假设
「我们自己启动浏览器」，`cdp` / `ws` 下**不该探测**（浏览器已经在那儿了）。

### 缺口 C（P2）：`ignore_default_args` 等 8 个启动参数未映射

实测 `BrowserType.launch` 有 17 个参数，`LAUNCH_MAP` 映射 9 个：

```
未映射：devtools, firefox_user_prefs, handle_sighup, handle_sigint,
        handle_sigterm, ignore_default_args, timeout, traces_dir
```

**这不是疏漏**：`options.py` 第 18-19 行明确写了这是刻意的
（「要么是浏览器专属，要么属于证据层策略，等真有需求再显式加」）。
这个决定**本身合理**——白名单的意义就是「没想清楚的不放进来」。

但结合缺口 A 一起看，值得重新评估的只有 `ignore_default_args`：
它与 `args` 是一对（「加参数」与「去掉默认参数」），
Playwright 在容器里推荐 `--no-sandbox` 时常常同时需要它。

`timeout` 未映射是**正确**的：超时由 `Timeouts.launch` 提供，
`Assembly._with_timeout` 是唯一注入点——多一个入口就是第二个事实源。

### 缺口 D（P2）：代理、下载路径、环境变量不可达

`proxy` / `downloads_path` / `env` 同样只有 Python API 可达。
代理在受限网络环境里是硬需求；下载路径在 CI 里通常需要落在工作区内。

---

## 3. 优先级与理由

| 优先级 | 项 | 理由 |
|---|---|---|
| **P0** | `--po-args`（可重复）+ `--po-no-sandbox` | 容器 / CI 的**阻塞**问题；相对旧包是能力退步 |
| P1 | `--po-strategy` + `--po-endpoint` + `--po-user-data-dir` | 让已实现且经过测试的策略真正可用 |
| P2 | `--po-proxy` / `--po-ignore-default-args` | 真按需；`ignore_default_args` 与 `args` 配套 |

**为什么 P0 是 P0 而不是「顺手加一堆」**：缺口 A 会让**整套 CLI 配置机制在最需要它的
环境（CI/容器）里失效**——那里的使用者恰恰最不可能去改 Python 代码。
其余三项在有人真正需要之前，加了只是增加表面积。

---

## 4. 本次**未改任何代码**

按用户决定，本轮只出核对结论。因此：

* `base/ui_ops/ui_ops/` 下的实现文件**逐字节未变**；
* 本文件是唯一新增产物。

核对过程中创建的临时探针脚本已全部删除（`Remove-Item _probe*.py`，确认无残留）。
核对依据是 **`EngineOptions` / `PluginOptions` 的字段表**、
**`Assembly` 的三张映射表**与**`inspect.signature(BrowserType.launch)` 的实际参数**——
都是可复算的静态事实，不依赖本次会话的运行时状态。

---

## 5. 实施时的注意事项（留给动手那次）

若后续要补缺口 A / B，以下几点是核对中发现的、**容易踩的地方**：

1. **`args` 的 CLI 默认值必须是 `None` 而不是 `[]`**（理由见缺口 A 末尾）。
   这是 §1.3 那条语义纪律在新代码上的直接应用。
2. **`engine_options()` 是唯一的映射点**，`PluginOptions` 的字段名不必与
   `EngineOptions` 一致（`slow_mo` → `slow_mo_ms` 已经是这样）。
   新字段照此办理，不要在别处再开一条注入路径。
3. **按用例覆盖要一起考虑**：`SETTINGS` 表同时驱动
   `@pytest.mark.po(...)` 的键名（`test_pytest_plugin.py` 有断言钉住）。
   加字段会自动获得用例级覆盖能力，但也要同步那条断言。
4. **`cdp` / `ws` 下不该做浏览器探测**（`pick_channel`）：浏览器已经在那儿了，
   探测不仅浪费时间，还会在「连远程浏览器」的场景给出误导性的失败消息。
5. **`--po-no-sandbox` 与 `--po-args=--no-sandbox` 的关系要写明**：
   两者等价时应当明确推荐其一，否则同一条纪律会有两个入口（本包一贯反对这件事，
   见 `ContextOptions` 里 `base_url` / `strict_selectors` 两处刻意的缺席）。
