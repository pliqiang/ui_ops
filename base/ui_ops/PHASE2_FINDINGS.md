# Phase 2 结论：engine 完整化的实测发现、文档矛盾与未实现清单

**范围**：`base/ui_ops` 的 Phase 2（engine 完整化：四种连接策略、资源所有权、装配校验、超时统一、能力包装、事件归一化、版本垫片）
**验收基线**：`base/ui_ops/tests` **105 passed, 3 skipped**；旧包 `base/playwright_ops/tests` **28 passed**（未碰）
**测试夹具**：Phase 1 的本地站点（`tests/fixtures/slice.html` / `slice2.html`）+ Phase 2 扩展后的替身（`tests/_doubles.py`）

> **为什么这份文件在这里而不是 `doc/architecture/notes/`**：本次任务的硬约束是「新建/修改文件只允许在 `base/ui_ops/` 下」，因此任务表里要求的文档修订**没有执行**，全部结论落在这里，等评审后再决定回写方式。文末附「建议回写到哪一段」。

---

## 零、最重的一条（先看这个）

### ★ 同步 API 只在「引擎调用」期间派发事件——纯 `time.sleep` 轮询里引擎事件不会到达

这是本阶段最有价值的实测发现，它直接决定了上层怎么等事件。

三个探针（都在本机真实 Chrome 上跑，脚本见「附：复现方式」）：

| 探针 | 做法 | 结果 |
|---|---|---|
| 1 | 页面里 `setTimeout(() => console.log('hello'), 200)`，然后 `time.sleep(2)` | **console 事件 0 条**；随后 `page.wait_for_timeout(200)` → **1 条** |
| 2 | 同上，并打印线程 | 只有 `MainThread`——**不是后台线程问题**，是同步 API 的消息泵只在引擎调用里跑 |
| 3 | 真实点击 `target=_blank` 链接，然后纯 `time.sleep` 轮询 20s | 事件 0 条、`context.pages` **一直是 1** |
| 3b | 同样点击，但轮询里做一次 `page.wait_for_timeout(3000)` | 事件 1 条、`context.pages` **变成 2** |
| 3c | 同样的点击放进 `context.expect_page(...)` | **0.06s** 拿到新页面 |

结论（两条，都是「事实」而不是「引擎 bug」）：

1. **`context.on(event, handler)` 注册的处理器，只有在调用方进入一次引擎调用时才会被派发**；
2. **`context.pages` 是客户端侧由事件维护的列表**，因此事件不派发时它也会保持陈旧值——
   「没有新页面」与「没有新页面事件」是同一个原因，不是两件事。

对本框架的直接影响（**属于 Phase 3 必须先决策的事**）：

* `scope.settle(predicate)` 是**纯 Python 轮询**（`time.sleep(poll)`），因此它
  **看不见任何引擎事件**：「等新标签出现」「等下载开始」这类条件用 `settle` 写会必然超时；
* 正确原语是 `Context.expect(event_type, action=...)`——等待发生在引擎调用内部
  （`expect_page` / `expect_event` 本身就是阻塞等待），本实现即按此设计；
* Phase 3 需要二选一：要么给 `settle` 的轮询夹一次引擎调用（例如 `page.wait_for_timeout`），
  要么在文档里明确「事件只能用 `expect` 等，`settle` 只用于可观测的 DOM/状态条件」。
  **本次没有偷偷改 `settle`**（那属于 Phase 3），但在 `test_engine_events.py` 里
  把这条事实写进了真实浏览器用例的辅助函数注释（`_pump_until`：每次轮询前先进入一次引擎调用）。

---

## 一、实测到的真实缺陷（已修，且都有回归测试）

### 1. ★ `Engine.shutdown()` 从来没有停掉过驱动进程（Phase 1 遗留的真 bug）

**事实**：引擎驱动的释放方法是 `stop()`，**没有** `close()`（实测 `dir(Playwright)` 里只有 `stop`）。
而 `ResourceStack._release` 用 `getattr(obj, "close", None)` 取释放方法——取到 `None` 就**静默跳过**。

于是 Phase 1 的「登记即拥有」在驱动这一项上是空话：`shutdown()` 关了浏览器、却没停驱动进程。
51 条测试全绿是因为**替身和真实实现都没有 `close()`**：同一个盲点。

**修复**（三处，缺一不可）：

1. `engine/engine.py` 新增 `Driver` 适配器：`close()` → `playwright.stop()`，栈里登记它；
2. `ResourceStack._release`：对象没有 `close()` 时**记 warning**（不再静默跳过）；
3. 回归断言：`test_engine_shutdown_skips_non_owned_browser` 里显式断言 `fake.stopped is True`
   （「我们自己的驱动要停」），`test_local_engine_owns_real_browser` 验证真实侧的所有权标记。

> **教训（写给后续阶段）**：替身的保真度决定了单测能发现什么。这一条 bug 无法靠「多加断言」发现，
> 只能靠「注册的资源必须真的被释放调用」这类**结构性**断言 + 让静默路径出声。
> Phase 2 的 `_doubles.py` 因此补齐了 `connect` / `connect_over_cdp` /
> `launch_persistent_context` / `on` / `emit` / `expect_event` / `tracing` / `new_cdp_session` 等入口。

### 2. 架构测试把编译好的正则判成「模块级可变全局」

`compat.py` 里最自然的写法 `_VERSION_RE = re.compile(...)` 直接让
`test_no_module_level_mutable_state` 变红：`re.Pattern` 不在该测试的不可变白名单里
（白名单只覆盖 str/tuple/frozenset/MappingProxyType/frozen dataclass/typing 等）。

**处理**：改成模块级**字符串模式** `_VERSION_PATTERN = r"..."` + `re.match(...)`
（`re` 模块自带编译缓存，没有性能损失）。**没有改测试**——把 `re.Pattern` 加进白名单
是更宽松的选择，本阶段选了「不改规则」。

> 这条同时暴露一个模式：Phase 1 findings 第 9 条（子串扫描惩罚散文）与本条（白名单漏掉
> 事实上不可变的类型）是同一类问题——**收口规则本身也会误伤**，发现时要单独记账。

### 3. 同一个「子串扫描」问题：engine 目录里连散文都不能出现适配层的名字

验收命令第 7 条（`engine -> adapter: []`）是子串扫描，因此 `context.py` / `page.py` /
`engine/__init__.py` 里原本那些「仅供 adapter 使用」「engine 与 adapter 之间的唯一毛细管」
**文档字符串**会把自己判成依赖。已全部改写为「上层适配层」等中文表述，
并在 `engine/__init__.py` 里用一段说明记下这件事（避免下一个人又写回去）。

---

## 二、文档矛盾与设计缺陷

### 1. `owns_browser` 在持久化模式下的语义，文档没有写完整 ★

文档决策 1 的 `PersistentLaunch` 返回 `OpenResult(browser=None, context=ctx, owns_browser=False)`。
`browser=None` 好理解，但 `owns_browser=False` 容易被读成「浏览器不是我们起的」——
**其实浏览器进程就是我们启动的**。如果按「不拥有就不关」的字面意思执行，
持久化模式会留下一个孤儿浏览器进程。

本实现的写法（并在 `OpenResult` 的 docstring 里写明）：

> 持久化模式下 `owns_browser=False` 表达的不是「浏览器不是我们起的」，而是
> **「没有独立的 browser 可以关」**——所有权由 context 承担，`context.close()` 会连浏览器进程一起收掉。

且 `Engine.shutdown()` 对「我们启动过进程」的判定包含持久化模式（因此宽限期照等）。

**建议文档补一句**：「`owns_browser` 的语义是『是否存在一个我们拥有的 browser 对象』，不是『是否由我们启动进程』」。

### 2. 持久化模式与「一个 Engine 下多个 Scope」直接冲突，文档没提

决策 2 把「一个 Engine 下可以有多个 Scope（多身份 / 多 context）」当常态，
但 `launch_persistent_context` **只能产出一个 context**（持久化上下文就是浏览器本身）。
本实现让第二次 `new_context()` 明确报错（而不是让两个 scope 悄悄共享一个 context —— 那会静默丢掉隔离），
带覆盖参数调用也报错（context 已经建好了，改配置等于假装生效）。

**建议文档在策略表里加一列**「能否多 context」，并把 `persistent` 标成「否（引擎限制）」。

### 3. `Context.expect` 对页面级事件「等哪一页」没有定义

文档只给了 `Context.expect(PageOpened, action=lambda: ...)`。
但 `DownloadStarted` / `DialogOpened` / `RequestFailed` 是**页面级**事件，必须有一页作为监听对象；
而文档第七节第 6 条又明确「引擎层不许引入『当前页』概念」。

本实现的取舍（需要评审）：

* 只有一个存活页面时，可以省略 `page`；
* 有多个存活页面时**必须显式指定** `page`，否则报 `EngineError`（消息里写明理由）；
* 一个页面都没有时是另一种明确的失败。

「只有一个页面就自动用它」是这条规则里的一个折中：它不维护状态，只是消歧，
但如果评审认为连这个都不该有，改成「永远必须显式指定」只有一行代码的距离。

### 4. 任务 2.7「`PageHandle` 的 frame 作用域链」与决策 7 的分工不一致

任务 2.7 要求 `PageHandle` 实现「frame 作用域链」；决策 7 则把链的**组装**交给上层适配层
（`resolve(page, chain, selector)` 逐段下钻），理由是「一条链、一个概念」。
两者其实不矛盾，只是分工：engine 提供链的**起点**。

本实现：`PageHandle.frame_chain` 返回空链（页面是链的根），`PageHandle.raw` 是链的根对象，
链的拼接与解析留在适配层——因为 engine 认识 Locator 就违反了第五节的接口契约。

**建议任务表改述为**：「`PageHandle` 承担 frame 作用域链的**起点**（空链 + 原生页面）」。

### 5. 文档的 engine 模块清单少了 `handles.py`

`DownloadHandle` / `DialogHandle` 既不属于 `PageHandle`（它们是**一次事件**的载体，
生命周期比页面短得多），也不属于 `events.py`（那里只声明「发生了什么」，不实现「怎么操作它」），
因此新增了 `engine/handles.py`（约 160 行）并在 `engine/__init__.py` 导出。

**建议模块表补一行**：`handles.py` — 事件携带的框架句柄（下载 / 对话框）。

### 6. `Engine.OWNER`（层名）与「owner 必须实例唯一」是两件事，文档混用了

Phase 1 用字面量 `"engine"` 当 owner；任务 2.5 要求 owner 用实例唯一标识（如 `engine#1`）。
本实现：`Engine.LAYER = "engine"`（层名）+ `Engine.owner == "engine#1"`（实例 id，类属性计数器生成）。

**代价**：Phase 1 的 4 条断言（`("engine",)` / `"engine" in owners`）随之改成
`(engine.owner,)` / `engine.owner in owners`。**强度没有下降**（仍是等值/成员断言），
其中一条还顺带变强了：从「栈里剩 3 个对象」改成「栈里剩下的恰好是 Driver + FakeBrowser」，
直接断言「关闭过的 context 不再留在栈里」。

**建议文档**：owner 一栏统一写成「`engine#N` / `scope#N`」，并说明「层名只用于日志与告警文案」。

### 7. 「启动重试沿用旧包语义」在同步 API 下不能照抄

旧包的写法是**每次尝试都重新 `sync_playwright().start()`**。
但 Phase 1 findings 第 10 条已经实测：一次失败的 `sync_playwright()` 会把事件循环状态留在进程里，
同进程第二次 `start()` 报 `It looks like you are using Playwright Sync API inside the asyncio loop`。
**照抄旧包 = 重试必然失败，而且失败原因会被更晚的、看起来毫不相干的报错盖掉。**

本实现：重试**只包住策略的开启动作**（本地启动 / 连接 / 持久化），驱动只启动一次，
并在 `Engine._start_playwright` 的文档里写清理由。
回归断言：3 次尝试、退避 `[0.5, 1.0]`、`start` 只出现 1 次、失败后栈为空、原始异常进 `__cause__`。

### 8. `shutdown_grace` 的默认 2 秒是一笔隐藏税

文档把旧包 `stop()` 里硬编码的 2 秒 sleep 提成了 `Timeouts.shutdown_grace=2.0`。
它是真实行为（等句柄释放），但**每一次 `shutdown()` 都要付**：
Phase 1 的 2 条替身用例 + 本阶段 `make_engine` 工厂造的引擎都得把它 fork 成 0 才不会让单测变慢。

本实现额外的界定：**只有「我们真的启动过浏览器进程」时才等**（连别人的浏览器白等没意义）。

**建议**：(a) Phase 5 的 pytest 插件把单测场景默认置 0；(b) 评审确认 2 秒是否该降（比如 0.5s）。

### 9. 事件处理器抛异常时怎么办，文档没有定义

本实现的取舍（需要评审）：**记 warning（带完整堆栈）并继续投递给其余处理器**。
理由：处理器是在引擎的事件派发路径上被调用的，让异常穿出去会打断引擎的派发
（后续事件全部丢失，而且报错点离真正原因很远）。

另一种可能的设计是「缓存起来，在下一次引擎调用时抛出」。本阶段选了前者并写明；
回归测试：`test_context_event_handler_exception_does_not_break_engine`。

### 10. `ResourceStack._release` 的静默跳过（第零节第 1 条的根因）已改成告警

原来「没有 `close()` 就返回」是**最容易藏 bug 的一行**。现在记 warning，
且 `Driver` 适配器保证驱动有 `close()`。

### 11. `DownloadHandle.path()` 没有超时——文档里的 `download` 超时是另一件事

实测引擎签名 `Download.path() -> Path`（自己会等到下载完成，不接受超时）。
因此 `Timeouts.download` 用在了「等下载**开始**」那一步
（`Context.expect(DownloadStarted, timeout=...)`），而不是 `path()`。
框架**没有伪造**一个引擎不支持的参数——这正是「空值/默认值语义不许猜」的同一条原则。

### 12. 真实录像依赖引擎自带的 ffmpeg，文档没提

`record_video_dir` 一开，`context.new_page()` 就会去找
`ms-playwright/ffmpeg-1010/ffmpeg-win64.exe`；本机没有（也不允许下载）。
因此「视频产物关闭后可读」在本环境**只能替身验证**，真实侧明确 `pytest.skip` 并打印原因。

### 13. CDP / WS 的真实连接在本机不可验证

* 当时的 `playwright==1.48` 需要的 `chromium-1140` 未安装；
* 也不允许为此下载浏览器或另起一个带 `--remote-debugging-port` 的 Chrome 进程。

因此本阶段的 CDP / WS 覆盖是**替身验证参数装配 + 所有权**（端点位置参数、`slow_mo`/`timeout`
换算、**不登记**别人的浏览器），真实连接两条用例标 `@pytest.mark.manual`
并要求 `UI_OPS_CDP_ENDPOINT` / `UI_OPS_WS_ENDPOINT` 才运行。
**替身不能替代真实连接验证**——这条上限写在这里，Phase 6 前需要补做。

### 14. 连接 API 的参数名与文档伪代码不同（实现细节，记一笔）

实测：`connect_over_cdp(endpoint_url, ...)` 与 `connect(ws_endpoint, ...)` **参数名不一样**。
因此本实现的端点是**位置参数**，`CONNECT_MAP` 只映射 `slow_mo_ms → slow_mo`，
白名单校验对两个 API 分别进行（`over_cdp=True/False`）。文档伪代码用的是位置传参，恰好躲过了这个坑。

---

## 三、测试口径：哪些是真跑、哪些是替身、哪些标了 manual

| 类别 | 数量 | 说明 |
|---|---:|---|
| **真实浏览器（系统 Chrome，真实执行）** | **24** | Phase 1 纵切文件里 16 条（`test_vertical_slice.py` 共 21 条，另 5 条是替身/纯数据结构用例）+ Phase 2 新增 8 条 |
| **替身单测（毫秒级、无浏览器）** | **81** | engine 的策略装配、所有权、资源栈、事件投递、能力包装、版本垫片，以及 Phase 1 的异常/严格模式/retry 等 |
| `@pytest.mark.manual`（默认 skip） | 2 | 真实 CDP / WebSocket 连接，需 `UI_OPS_CDP_ENDPOINT` / `UI_OPS_WS_ENDPOINT` |
| 真实浏览器用例但因环境缺失 skip | 1 | 真实录像产物（本机无 `ffmpeg-1010`），skip 消息里写明缺失的路径 |

Phase 2 新增的 9 条真实浏览器用例（8 条真跑 + 1 条因 ffmpeg skip）：
真实所有权标记、真实新标签事件（阻塞式 / 订阅式各一条）、真实请求失败事件、
真实下载事件 + 产物路径、真实对话框事件、真实 tracing + CDP 会话、真实录像产物（skip）。

**没有为了变绿而降低断言强度或删除测试**；唯一被修改的 Phase 1 断言有四处，
原因与等强度说明见第二节第 6 条（owner 改名）与第零节第 1 条（驱动释放）。

---

## 四、故意没实现的部分（明确推迟，不偷偷长出来）

| 层 | 未实现内容 | 计划阶段 / 理由 |
|---|---|---|
| `engine` | CDP / WS 的**真实连接**用例（只有替身验证 + manual 占位） | 本机无端点；Phase 6 前补做 |
| `engine` | 真实录像产物的验证（ffmpeg 缺失） | 在装齐依赖的环境补 |
| `engine` | `Context.off(event, handler)` | `on()` 已经返回 unsubscribe，再给一个 API 只是重复 |
| `engine` | 请求失败的 **context 级**订阅（当前只在 page 级挂，避免同一请求双投递） | 需要评审：跨页面的失败要不要一次性看到 |
| `engine` | 下载 / 对话框的 `expect_*` 便捷方法（`expect_download()` / `expect_dialog()`） | Phase 3 的 `scope` 语义（`scope.expect_download` 在任务表里） |
| `engine` | tracing 的「何时录、失败留不留」策略 | `evidence`（Phase 4）；本阶段只给能力 |
| `engine` | 多引擎抽象、async 双实现、通用操作管线、selector DSL | 04 篇第七节明确不做 |
| `engine` | persistent 模式下的多身份 | 引擎限制（第二节第 2 条），不可行 |
| `scope` | `settle` 与引擎事件的配合（第二节第零条） | Phase 3 需要先做决策 |
| `adapter` / `ui` / `verify` / `evidence` / `pytest_plugin` | 与 Phase 1 相同，未动 | Phase 3~5 |

---

## 五、建议回写到设计文档的位置（不改文档，只列清单）

| 文档 | 建议改动 |
|---|---|
| `doc/architecture/04-engine-layer.md` 决策 1 | 策略表加一列「能否多 context」；写明 `owns_browser` 的准确语义（第二节第 1 条） |
| 同上 决策 2 的 owner 表 | owner 统一写成 `engine#N` / `scope#N`，并说明层名与 owner 是两件事 |
| 同上 第二节「两处调整」 | 可再加一条实测事实：**同步 API 只在引擎调用里派发事件**（第零节） |
| 同上 决策 6 | 补 `Context.expect` 对页面级事件的「等哪一页」规则（第二节第 3 条）；补「处理器抛异常怎么办」 |
| 同上 第三节模块清单 | 补 `handles.py`；`capabilities.py` 与 `compat.py` 已在本阶段实现，可去掉「起」字 |
| 同上 决策 4 的 `Timeouts` 表 | 注明 `download` 用于「等下载开始」而非 `path()`；`shutdown_grace` 何时才需要 |
| `doc/tasks/phase-2-engine.md` 任务 2.7 | frame 链的表述改为「链的起点」 |
| 同上 任务 2.5 | 补一句「驱动只启动一次，不随重试重启」及其理由 |
| `doc/tasks/phase-3-*.md`（若已存在） | 需要新增一条：「`settle` 不能用来等引擎事件」的决策 |

---

## 六、附：复现方式（本阶段用过的探针）

三个探针脚本都在系统 Chrome 上真实跑过，结论已写进第零节；需要重新验证时按下面的做法重写即可
（**不属于仓库文件**，本次放在系统临时目录，未入库）：

1. **事件派发**：`page.on("console", ...)` + 页面 `setTimeout(console.log, 200)` + `time.sleep(2)`
   → 0 条；再 `page.wait_for_timeout(200)` → 1 条；
2. **新页面**：真实点击 `target=_blank` 链接后，(a) 纯 sleep 轮询 20s、(b) 轮询里夹
   `wait_for_timeout(3000)`、(c) 放进 `expect_page(...)`，三者对照；
3. **驱动释放方法**：`dir(Playwright)` 里只有 `stop`，没有 `close`。

第二条探针有个值得记下的细节：**「没有新页面」有两种完全不同的原因**——
「浏览器真的没开」与「客户端没派发事件所以 `context.pages` 是陈旧的」。
本次的实测证明这里是后者（`wait_for_timeout` 之后 `pages` 立刻变成 2），
排查时如果不区分这两者，会得到完全错误的结论。
