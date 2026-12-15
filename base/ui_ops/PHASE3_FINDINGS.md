# Phase 3 结论：adapter / scope 完整化的实测发现、文档矛盾与未实现清单

**范围**：`base/ui_ops` 的 Phase 3（adapter 原语完整化 + `scope` 补齐为页面与身份的完整权威 + `retry` / `pause` 定型）
**验收基线**：`base/ui_ops/tests` **185 passed, 3 skipped**；旧包 `base/playwright_ops/tests` **28 passed**（未碰）
**测试分布**：`test_adapter_primitives.py` 42 条、`test_scope_authority.py` 38 条（本阶段新增 80 条），其余 105 条为 Phase 0~2 的回归网，**一条未改**

> **为什么这份文件在这里而不是 `doc/architecture/notes/`**：本阶段硬约束是「新建/修改文件只允许在 `base/ui_ops/` 下」，
> 因此任务表里要求的文档修订**没有执行**，全部结论落在这里。文末附「建议回写到哪一段」。

---

## 零、最重的一条（先看这个）

### ★ `page.is_closed()` 不是引擎往返——`Scope._pump` 的第一版在真实浏览器上完全失效

`PHASE2_FINDINGS.md` 第零节给出的结论是「同步 API 只在引擎调用期间派发事件」，
并建议「给轮询夹一次引擎调用」。Phase 3 把这个结论落到了 `Scope._pump` 上，
**第一版用的是 `page.is_closed()`**——看起来是最廉价的「查询」，实际上：

| 调用 | 是否派发积压事件（真实 Chrome + 当时的 `playwright==1.48` 实测） |
|---|---|
| `page.title()` | ✅ 第 1 次调用即可（0.02s 内看到新标签） |
| `page.evaluate("1")` | ✅ 立即 |
| `page.wait_for_timeout(0)` | ✅ |
| `context.cookies()` | ✅（无页面时可用） |
| `context.storage_state()` | ✅ |
| **`page.url`（属性）** | ❌ 轮询 5 秒、245 次也看不到 |
| **`page.is_closed()`** | ❌ 同上 |
| **`context.pages`（属性）** | ❌ 同上 |
| 纯 `time.sleep` | ❌ 同上 |

原因是前三者（以及 `context.pages`）在 Playwright Python 里都是**本地属性读**，
不会走驱动协议，自然也不会驱动事件派发。

**后果（先说坏的）**：真实浏览器上的三个用例当场变红——
「点开新标签后只用 `alive_pages` 就能看到它」「`settle` 等到新页」「`expect_view` 不给 action」，
全部 5~30 秒超时；而**替身单测当时是全绿的**，因为我在 `_doubles.FakePage.is_closed()` 里
把它建模成了「顺带触发一次泵」——替身与现实不符，于是单测给了假绿。

**修复（三处）**：

1. 引擎层新增 `Context.pump() -> bool`：**「什么算一次往返」由引擎负责回答**
   （实现是 `page.title()`，没有任何已知页面时退化为 `context.cookies()`）；
   `Scope._pump` 只调用它，不再自己猜；
2. 替身改成与实测一致：`FakePage.title()` 触发泵，`FakePage.is_closed()` **不触发**
   （并在 docstring 里写明为什么）；
3. 回归用例同时覆盖两侧：替身侧 `test_alive_pages_pumps_world_before_reading` /
   `test_settle_pumps_before_evaluating_predicate`，真实侧
   `test_alive_pages_sees_new_tab_without_extra_engine_call` /
   `test_settle_accepts_cache_reading_predicate_real` / `test_expect_view_without_action_real`。

> **教训（与 Phase 2 第一条同源，但方向相反）**：Phase 2 的教训是「替身太弱 → 发现不了真缺陷」；
> 这一条是「**替身比现实更强 → 造出假绿**」。替身里每加一条「善意的副作用」，
> 都要有一次真实浏览器用例对照，否则它保护的是错误的世界观。

---

## 一、真实缺陷（已修，均有回归测试）

### 1. ★ `_wait_for_extra_page` 是纯 `time.sleep` 轮询，永远看不到新页面

`expect_view(ViewCls)`（不给 `action`）原来的实现是「sleep 0.25s → 读 `context.pages`」。
按第零节的机制，这条循环**在同步 API 下不可能成功**：读的是客户端缓存，而缓存只在引擎调用期间刷新。
它的存在同时违反了「`settle` 是唯一轮询出口」这条规则。

**修复**：改走 `scope.settle(...)`（于是自动获得每一次求值前的泵），并明确语义边界——
**本作用域已经知道的页面不算「新页面」**；那种情况用 `activate_by_url` 或 `expect_view(action=...)`。

### 2. ★ 「首次发现旧页面」被当成「新标签」并抢走当前页

`Scope._refresh` 原来把「本次 sync 新登记的页面」一律按 `activate_new_pages` 策略激活。
于是出现了这个场景：作用域先 `new_page()`（当前页 = page2），随后第一次 `scope.page`
把**早就存在的初始页 page1** 登记进来 → page1 被当成新标签 → 当前页被抢回 page1。

**修复**：登记表按**引擎给出的顺序**（= 打开顺序）重排，
只有**排在当前页之后**的新页面才会自动激活（浏览器新开的标签天然追加在末尾）。
这条规则同时解释了「作用域启动时的初始页不许抢当前页」与「点多标签后当前页要跟着走」。

### 3. 「当前活动页被关闭」被静默换掉，回退路径永远查不出是谁关的

`PageRegistry.add` 原来带一条 `or self._active.is_closed()`：只要活动页已关闭，
下一次登记就会**静默**改选当前页——于是 `current()` 里那条「回退 + warning」永远走不到。

**修复**：`add` 不再自动改选，回退统一交给 `current()`（回退是必要的兜底，但必须留下 warning）。
回归：`test_page_falls_back_and_warns`（`caplog` 断言 warning 内容）。

### 4. `close_other` 类操作没有返回值，`activate` 的越界错误类型含混

`close_others()` / `close_current()` 现在返回关闭数量（替代旧包「遍历 `context.pages[:-1]` 手工关」）；
`activate(int)` 越界抛 `IndexError`（索引操作的语义），
`activate(不属于本作用域的页面 / 不支持的类型)` 抛 `ScopeError`——两者是不同的失败，不能混成一个。

### 5. 引擎事件监听器不会摘除

`Context.close()` 原来只清框架侧的处理器表，**原生对象上的派发函数仍然挂着**：
每个事件都会白跑一趟，而且「谁还在监听」不可回答。

**修复**：`Context` 记录 `(目标对象, 引擎事件名, 派发函数)` 三元组，
关闭时逐个 `remove_listener`（引擎不提供该 API 时记 debug 而不是静默）；
并新增 `Context.listener_count` 供泄漏断言使用。回归：`test_event_listeners_cleaned_on_exit`。

### 6. 替身保真度：`FakeContext.expect_event` 的签名与真实 API 不符

真实的 `expect_event(event, predicate=None, *, timeout=None)` 里 `predicate` 是**位置参数**，
替身把它写成了仅限关键字——于是 `Scope.track` 走替身时直接 `TypeError`。
已修（顺带暴露出替身从未被 `track` 覆盖过，本阶段补上了 `test_track_captures_response`）。

---

## 二、派发窗口三条约束的处理（任务表明确要求决策的部分）

| 约束 | 选择 | 落地 |
|---|---|---|
| **`settle` 谓词必须包含引擎往返** | **框架自己泵**：每次谓词求值前 `poll_until` 先调 `pump`，因此「只读本地缓存的谓词」不会永远看到旧值；但仍推荐谓词本身读引擎（`rows.count == 3`） | `polling.poll_until(pump=...)` + `Scope.settle`；守护 `test_settle_pumps_before_evaluating_predicate`（替身）/ `test_settle_accepts_cache_reading_predicate_real`（真实） |
| **`alive_pages` 不能盲信缓存** | **读取前补一次廉价引擎往返**（选了任务表给的选项 a） | `Scope._refresh()` → `Context.pump()`；守护 `test_alive_pages_pumps_world_before_reading` / `test_alive_pages_sees_new_tab_without_extra_engine_call` |
| **「等新页面」用 `expect_view`，不是 `settle`** | 写进 `Scope.settle` 的 docstring 作为**反例提示**，并由 `test_settle_and_alive_pages_document_the_dispatch_window` 守护这段文档不被删 | `Scope.settle.__doc__` 第 3 条 |

**已知边界（写进 docstring，不藏）**：一个已知页面都没有、且 context 级兜底也失败时，
`Context.pump()` 返回 `False`，此时只读本地缓存的谓词仍然是陈旧的——那种场景用 `expect_view`。
真实场景里几乎不会遇到：要开新标签，总得先有一个页面可点。

**多页时的「等哪一页」**（PHASE2_FINDINGS 第二节第 2 条）：`Scope.expect_download` **总是显式点名**
`page=self.page`，绝不依赖引擎「只有一页时可以省略」的便利——
多标签下「省略 = 猜」，而猜错的表现是等到超时。

---

## 三、文档矛盾与设计缺陷

### 1. `Locator.filter()` 在当时的 `playwright==1.48` 里**没有** `visible=` 参数 ★

> **已过期（1.62 起）**：`filter()` 自 1.51 起有了 `visible`，本文这条结论只对 1.48 成立。
> 现况与取舍见 `doc/architecture/03-core-concepts.md` 第四节的 `where(visible=)` 订正说明。

`doc/architecture/03-core-concepts.md` 第四节把 `where(visible=...)` 列为 Element 的收窄能力
（Phase 1 在 `element.py` 里显式注明「留到 Phase 3」）。实测 1.48 的签名是：

```
filter(*, has_text=None, has_not_text=None, has=None, has_not=None)   # 没有 visible
```

`visible=` 是后续版本才加的。

**本阶段的处理**：`where(visible=...)` 用 **CSS 扩展伪类**实现——
给 CSS 基选择器追加 `:visible` / `:not(:visible)`（真实浏览器实测有效）。
非 CSS 基选择器（role / text / xpath）无法追加伪类，**直接抛 `ConfigError`**，
而不是静默忽略参数（那会让「只要可见的」变成「全都要」）。
将来引擎升级后可以改回 `filter(visible=)`，届时 `where` 的签名不用变。

### 2. `Scope.login(user, pwd, *, new_page, new_context) -> HomeView` 少了「登录页是谁」★

文档的签名把登录页当成框架已知的东西，但框架**不认识任何产品的登录页**，
而模块级可变全局（包括「默认 LoginView 注册表」）在全包是被禁的。

**本阶段新增的契约**（已在 docstring 与测试中固定）：

```python
scope.login(user, password, *, view_cls, home_view=None,
            new_page=False, new_context=False, timeout=None)
```

* `view_cls`：登录页 View，必须声明 `username` / `password` / `submit` 三个定位器
  （缺哪个报哪个，绝不静默跳过某一步）；
* `home_view`：可选，登录成功后按它的 `route` 静态前缀等 URL，再返回它的实例；
* `new_context=True` 时返回的仍然是 View，但**它的 `.scope` 就是新的作用域**——
  这样调用方既拿到首页、也没有丢掉新的页面权威（比「返回值类型随参数变化」好）；
* `new_page` 与 `new_context` 互斥；`new_page` 只开标签，**不隔离**（实测：第二个身份登录后，
  第一个标签重新加载看到的是第二个身份），真隔离必须 `new_context`。

### 3. 「`settle` 是框架内唯一允许轮询的地方」在 Phase 1/2 的代码里并不成立

`Verify.Check.eventually`（Phase 1）自己写了一份 `while True: ... sleep`。
两处轮询让「唯一出口」这句话只是一句注释。

**处理**：抽出中立叶子 `ui_ops/polling.py`（不认识引擎、也不认识异常层次），
`settle` 与 `eventually` 都调它；并用两条静态测试把它钉住：

* `test_settle_is_the_only_polling_loop`：全包里「同一函数内既有 `while` 又有 `sleep`」只允许 `poll_until`；
* `test_time_sleep_only_in_justified_places`：`time.sleep` 只允许出现在 `polling.py`、
  `engine/engine.py`（启动退避 / 关闭宽限期）、`scope/scope.py`（`pause`）——
  多一处就变红，逼新增者显式登记理由。

### 4. 任务 3.3 要求 waits 覆盖「响应与下载事件」——本实现把这两件事留在引擎事件层

`adapter/waits.py` 只提供**页面级等待**（`wait_for_url` / `wait_for_load_state`）与元素状态等待。
响应与下载走引擎的事件归一化（决策 6）：`Context.expect(DownloadStarted, ...)` /
`Context.response_waiter(...)`，上层入口是 `scope.track(...)` 与 `scope.expect_download(...)`。

**理由**：直接调 `page.expect_download()` / `expect_response()` 会绕开两件已经做好的事——
「等哪一页」的消歧规则、以及按事件语义选超时（`Timeouts.download` vs `Timeouts.event`）。
为了「文件里出现这两个名字」而把归一化打回原形，是纯损失。
（`waits.py` 的模块 docstring 已写明这一点。）

### 5. `retry` 的「返回匹配信息 / 证据」需要一个载体：新增 `MatchInfo`

任务 3.2 要求「每个原语返回匹配信息或抛已翻译异常」。文档没有定义这个类型，本阶段补上
`adapter.translate.MatchInfo`（`action` / `selector` / `url` / `frame_chain` / `elapsed` / 惰性 `matches`）。

**为什么 `matches` 是惰性的**：真实热路径（`el.click()` 只是要链式继续）不该为了一份诊断信息
多付一次引擎往返；访问 `.matches` 时才 `count()`。`Element` 仍然返回 `self`（链式不变），
`MatchInfo` 是给「直连 adapter 的人」与将来的证据层用的。

### 6. `RetryTrace` 缺「第几次才生效」

任务要求「成功时标注『第 N 次才生效』」，而 Phase 1 的 `RetryTrace` 只有 `executed`（执行了几次）。
本阶段加 `attempt: Optional[int]`，`summary()` 在 `attempt > 1` 时输出
「第 N 次才生效（动作执行 M 次，高频重试说明页面存在竞态）」——让偶发竞态在报告里可见。

### 7. 其它较小的偏差（都已写进对应 docstring）

| # | 事项 | 处理 |
|---|---|---|
| a | `scope.activate_last` / `activate_by_url` / `activate_by_title` 文档只写了 `activate(target)` | 补三个语义化入口；`by_title` 要读标题（真实往返），失败消息里列出全部标题 |
| b | `new_page(activate=...)` 在「登记表为空」时无法表达「不激活」 | `new_page` 先 `_refresh()` 一次再开标签 |
| c | `activate_new_pages` 策略（任务表验收里出现）文档没有正式条目 | 实现为 `Scope` 的构造参数 + 只读属性，覆盖「显式开标签」与「浏览器自开标签」两种情况；`expect_view(activate=...)` 优先于策略 |
| d | `scope_for(context)` 的「弱引用可行性」 | 实测：**框架 `Context` 与原生 `BrowserContext` 都支持弱引用**（探针用例会打印结论）。但本实现**不用**弱引用：模块级 `WeakKeyDictionary` 本身就是被架构测试禁止的「模块级可变容器」，而作用域生命周期本来就与 context 绑死。改为 `Context.bind_scope/unbind_scope` + `Context.scope`，`id()` 映射一并否决（id 复用陷阱，收益为零） |
| e | `Scope.on(...)` 文档 API 表里没有 | 新增：返回取消订阅的可调用对象，并在作用域关闭时自动退订（否则「用例结束后还在回调」无从清理） |
| f | `close_current()` / `close_others()` 的返回值文档未定义 | 都返回关闭数量（`close_current` 在无存活页时返回 0 而不是报错） |
| g | `Context` 缺少「泵」与「监听器计数」这两个诊断能力 | 新增 `Context.pump()` / `Context.listener_count`（前者是派发窗口的基础设施，后者是泄漏断言的基础设施） |

---

## 四、本阶段新增/修改的文件

| 文件 | 变化 | 行数 |
|---|---|---|
| `ui_ops/polling.py` | **新增**：全包唯一轮询实现（`poll_until`） | 54 |
| `ui_ops/scope/scope.py` | 重写：页面权威、导航、身份、等待出口、释放守卫 | 630 |
| `ui_ops/scope/registry.py` | 扩展：顺序化 sync、按序激活、回退 warning、`scope_for` / `to_scope` | 277 |
| `ui_ops/scope/retry.py` | `RetryTrace.attempt` + summary「第 N 次才生效」 | 247 |
| `ui_ops/adapter/actions.py` | 补 `press_sequentially` / `drag_to`；动作返回 `MatchInfo` | 250 |
| `ui_ops/adapter/translate.py` | `MatchInfo`；`TRANSLATED` / `FRAMEWORK_ORIGIN` 出口表；关闭类失败 → `EngineError` | 200 |
| `ui_ops/adapter/waits.py` | 补 `wait_for_url` / `wait_for_load_state`（秒制，鸭子类型页面） | 96 |
| `ui_ops/engine/context.py` | `bind_scope` / `scope` / `pump` / `listener_count`；关闭时摘监听器 | 510 |
| `ui_ops/engine/engine.py` | `new_scope` 传 owner 与 `activate_new_pages` | 334 |
| `ui_ops/ui/element.py` | `press_sequentially` / `drag_to` / `where(visible=)` | 454 |
| `ui_ops/verify/check.py` | `eventually` 改走 `poll_until` | 182 |
| `ui_ops/scope/__init__.py` | 导出 `scope_for` / `to_scope` | 11 |
| `tests/test_adapter_primitives.py` | **新增** 42 条 | 655 |
| `tests/test_scope_authority.py` | **新增** 38 条 | 710 |
| `tests/_doubles.py` | 保真度：`defer_page` / `pump` / `cookies` / `title()` 触发泵 / `is_closed()` **不**触发 / `remove_listener` / 页面级等待 / 新原语 | 1132 |
| `tests/conftest.py` | `make_scope` 工厂夹具、`FakeScopeBundle.context` | 250 |
| `tests/fixtures/phase3.html`(112) `frame.html`(11) `login.html`(32) `home.html`(16) `download.txt`(1) | **新增**夹具（本阶段验证用，不动 Phase 1 的 `slice*.html`） | — |

---

## 五、刻意未实现（缺口，不是遗漏）

| 项 | 为什么现在不做 |
|---|---|
| `scope.capture(reason=)` / `scope.reporter` | 证据包与报告是 Phase 4 的交付物；本阶段只预留挂载点（`retry_records` / `pauses` / `Context.listener_count`）。**已过时**：Phase 4 已交付 |
| 软断言 `check.soft` | ~~需要 pytest 汇总钩子（Phase 4/5），占位函数仍会明确抛 `NotImplementedError`~~ **已过时**：Phase 4 已实现真实语义（收集后继续、收尾汇总抛出） |
| `where(visible=)` 对非 CSS 基选择器 | 引擎不提供 self-visible 语义（`:visible` 只在 CSS 选择器上有效，`locator(sel)` 是后代语义），宁可变红也不静默降级 |
| `retry` 包住多步流程 | 七条不变量之外的第 7 条：只包单个动作，包流程会让失败点无法定位 |
| 动作级糖（`click_until`）与 `until` 进动作签名 | 任务表明确否决；`test_retry_does_not_wrap_implicitly` 断言 `Element` 上不存在这些名字 |
| `login` 的产品化封装（默认登录页、验证码、SSO） | 属于业务层（Phase 6）；本阶段只提供契约与执行 |
| `expect_download` 的「等文件落盘超时」 | 引擎的 `Download.path()` 不接受超时，框架不伪造引擎不支持的参数（Phase 2 已记） |

---

## 六、附：复现方式（本阶段用过的探针）

**探针 1（派发窗口，最关键）**——在真实 Chrome 上对照「哪种调用算一次引擎往返」：

```python
# 每个候选调用都用一个**全新作用域**，否则上一个探针遗留的标签会污染结论
sc = eng.new_scope(); page = sc.page.raw; page.goto(URL)
page.click("#newtab")                      # target=_blank
while time.monotonic() - started < 5:
    candidate(page, sc.context.raw)        # ← 替换成 page.title() / page.is_closed() / context.cookies() …
    if len(sc.context.raw.pages) > 1: break
    time.sleep(0.02)
```

结论见第零节的表（`title` / `evaluate` / `wait_for_timeout` / `cookies` / `storage_state` ✅；
`url` / `is_closed` / `pages` ❌）。

**探针 2（弱引用）**——`test_weakref_probe_for_scope_registry` 会在每次跑测试时打印结论
（本机：框架 `Context` = True，原生 context = True）。

**探针 3（`filter(visible=)` 不存在）**——`inspect.signature(playwright.sync_api.Locator.filter)`。

---

## 七、建议回写到文档（本阶段未执行，等评审）

| 目标 | 建议改动 |
|---|---|
| `doc/architecture/03-core-concepts.md` 第二节 `settle` 行 | 补一句：「每次谓词求值前框架会补一次真实引擎往返；『等新页面』仍应使用 `expect_view`」 |
| 同上、`alive_pages` 行 | 写明「读取前会补一次引擎往返，因此刚开的新标签可见」及其边界（没有任何已知页面时泵不到） |
| 同上、`Scope.login` 行 | 签名改为 `login(user, pwd, *, view_cls, home_view=None, new_page=False, new_context=False)` 并说明登录契约的三个定位器名 |
| 同上、Element 的 `where(visible=)` | 注明实现是 CSS `:visible` 伪类，且仅支持 CSS 基选择器（`filter(visible=)` 在 1.48 不存在） |
| 同上、`activate` 行 | 补 `activate_last` / `activate_by_url` / `activate_by_title` 与越界异常类型 |
| `doc/architecture/04-engine-layer.md` 决策 6 附近 | 补一条实测事实：「同步 API 里只有真实协议调用才会派发事件；`page.url` / `is_closed()` / `context.pages` 是本地属性读」 |
| `doc/tasks/phase-3-adapter-scope.md` 任务 3.3 | 「响应与下载事件」的归属改为引擎事件层（`Context.expect` / `Scope.track` / `Scope.expect_download`） |
| 同上 任务 3.10 | 补一条决策：「`settle` 与 `Check.eventually` 共用 `ui_ops.polling`，全包只有一份轮询实现」 |
| `doc/tasks/README.md` 第三节规则 | 可加第 4 条：「替身必须与实测行为一致——替身的每条『善意副作用』都要有真实浏览器用例对照，否则它会生产假绿」 |
