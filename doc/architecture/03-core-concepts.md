# 03 · 核心概念与用法

**目的**: 使用方（写用例与 View 的人）需要掌握的全部内容。本文是手册，不是设计论证——设计理由见 [02-target-architecture.md](02-target-architecture.md) 与 [04-engine-layer.md](04-engine-layer.md)。

**对使用方的全部心智负担是四个概念**：`Scope`、`View`、`Element` / `ElementList`、`Check`。

---

## 一、四个概念

| 概念 | 谁创建 | 一句话职责 | 典型用法 |
|---|---|---|---|
| **Scope** | 框架（每个 BrowserContext 一个） | 页面与身份的唯一权威；导航与业务事件等待的入口 | `scope.login(...)`、`scope.new_page()`、`scope.track(...)` |
| **View** | **使用方** | 一个页面/区域的契约：route + 定位器声明 + 意图方法 | `class FileListView(View): ...` |
| **Element / ElementList** | 框架（由 View 的声明解析） | 可交互、可取值、可收窄、可遍历的页面对象 | `view.upload_btn.click()` |
| **Check** | 使用方调用 | 断言；语义与 Playwright `expect` 一致，失败自动取证 | `check(rows).to_have_count(3)` |

**为什么是四个而不是两个**：当前的 `Page` + `element()` 表面上只有两个概念，但其下压着 596 个方法、五套不成文惯例（`do_xxx` 惯例、`attach_allure` 惯例、`return XxxPage` 惯例等），复杂度没有消失，只是藏进了业务代码。四个概念是把复杂度**显式化**。

---

## 二、Scope：页面与身份的唯一权威

### 职责

1. 决定「当前页是谁」（唯一权威，其余对象只读解析）
2. 管理页面生命周期：创建、激活、关闭
3. 管理身份：登录、多身份、多上下文
4. 提供导航入口：`goto` / `expect_view`
5. 提供业务事件等待：`track` / `settle` / `idle` / `expect_download`
6. 持有证据采集与报告的挂载点

### API

| 分类 | 方法 | 说明 |
|---|---|---|
| **身份** | `login(user, password, *, view_cls, home_view=None, new_page=False, new_context=False, timeout=None)` | 登录并返回首页 View；`new_page` 用于多身份。**`view_cls` 是登录页的 View 类**（Phase 3 修正：原签名没说「登录页是谁」，而模块级注册表被架构测试禁止，显式传入是唯一无副作用方案）。该类必须声明 `username` / `password` / `submit` 三个定位器，缺哪个报哪个 |
| | `identity` | 当前身份标识，用于日志与证据标注 |
| **页面** | `new_page(*, activate=True) -> Scope` | 同一身份开新标签 |
| | `new_scope(**context_kwargs) -> Scope` | 开全新 context（彻底隔离 / 并发多身份） |
| | `activate(target: int \| Page, *, bring_to_front=True) -> Scope` | 切换当前页；下标（含负数）或页面句柄均可。`IndexError` = 下标越界；`ScopeError` = 页面不属于本作用域 / 类型不支持 / 没有存活页 |
| | `activate_last(*, bring_to_front=True) -> Scope` | 切到最后一个存活页（浏览器开的新标签通常在末尾） |
| | `activate_by_url(fragment, *, bring_to_front=True) -> Scope` | 按 URL 片段切；找不到时 `ScopeError`，**消息里列出全部存活 URL** |
| | `activate_by_title(fragment, *, bring_to_front=True) -> Scope` | 按标题片段切（读标题是一次真实引擎往返）；找不到时 `ScopeError`，消息里列出全部标题 |
| | `page` | 当前活动页；无存活页时抛 `ScopeError` |
| | `alive_pages` | 存活页面列表（过滤已关闭）。**读取前补一次廉价引擎往返**，因此刚打开的新标签可见（代价是每次访问多一次 `is_closed()` 往返，毫秒级）。边界：作用域内一个页面都没有、引擎侧也发不起 context 级往返时泵不到——那种场景用 `expect_view` |
| | `close_current()` / `close_others()` | 关闭当前页 / 关闭其余全部页 |
| **导航** | `goto(view_cls, **params) -> View` | 按 `view_cls.route` 格式化后导航，返回绑定好的 View |
| | `expect_view(view_cls, *, action=None, activate=True, timeout=None) -> View` | 等待新页面出现（如点击后开新标签）并返回其 View |
| | `view(view_cls) -> View` | 在当前页上取一个 View 实例，不做导航 |
| **事件** | `track(method, url_fragment) -> ContextManager[Response]` | 捕获一次业务请求（替代「先挂路由再 sleep」） |
| | `settle(predicate, *, desc, timeout=None)` | 流程收敛：轮询直到条件成立（唯一允许轮询的出口，`desc` 必填）。**框架在每次求值前补一次真实往返**，谓词无需自己操心。但**「等一个新页面出现」不要用 `settle`**——那不是普通条件，用 `expect_view`（它还要处理激活策略与超时） |
| | `idle(timeout=None)` | 等待网络空闲 |
| | `pause(seconds, *, reason)` | **显式固定延迟**（唯一允许 sleep 的出口，`reason` 必填）；用于确无状态可查的场景，见下方说明 |
| | `retry(action, *, until, attempts=3, interval=0.5, desc)` | **带后置条件的动作重试**：做动作 → 验结果 → 没生效再做。`until` 必填；用于「点击已发出但未生效」的场景 |
| | `expect_download(*, action) -> DownloadHandle` | 等待下载完成 |
| | `expect_dialog(*, action) -> DialogHandle` | 执行动作并接住它触发的**模态对话框**。**调用方必须 `accept()` / `dismiss()`**——一旦有监听者，引擎「无人监听则自动关闭对话框」的语义就失效了。相对常驻的 `on(DialogOpened, ...)` 的关键差异：本方法走**一次性**等待，监听随动作结束消失，因此**下一个**没人处理的对话框仍会被引擎自动关闭、不会把页面挂住（实测：换成常驻监听后页面直接挂死） |
| **时间控制** | `clock` → `Clock` 能力对象 | 控制**页面里的时间**：`set_fixed_time` / `install` / `fast_forward` / `pause_at` / `run_for` / `resume`。倒计时、令牌过期、定时刷新用它**确定性推进**，而不是 `pause(1800, reason=...)`。⚠️ **反检测档位（`stealth`）下抛 `ConfigError`**——实测它会让 `Date` / `setTimeout` / `requestAnimationFrame` / `performance.now` 等**六个时间 API 不再是原生实现**，而那正是反爬指纹的检查项（`probes/_probe_clock_stealth.py`） |
| **存储** | `local_storage(key=None, value=None)` | 读写当前页的 `localStorage`。三态：不给 `key` 读整个字典；给 `key` 不给 `value` 读值（不存在则 `None`）；给 `value` 写入。**页面停在 `about:blank` 时抛 `ScopeError`，不静默返回 `None`**——把「没有存储」与「键不存在」混为一谈会让用例假绿 |
| | `session_storage(key=None, value=None)` | 同上，语义完全一致，作用于 `sessionStorage` |
| | `clear_storage(kind="local")` | 清空指定存储，返回 `self` 以便链式 |
| **全局键盘** | `press(key)` | 在**页面级**按一次键（不针对元素）：`press("Control+s")` / `press("Escape")`。组合键用 `+` 连接；键名沿用引擎词汇，框架不重新定义 |
| | `press_keys(keys)` | 依次按下多个键（**焦点随按键移动**）：`press_keys(["Tab", "Tab"])` 走 Tab 顺序。传字符串时按单键处理 |
| | `hold(key)` / `release(key)` | 按住 / 松开修饰键（如 `Shift` + 点击做范围选择）。**必须配对**——引擎没有自动松开，忘记松开会让后续所有操作都带着它，且**不报错** |
| **证据** | `capture(reason="manual") -> EvidenceBundle` | 手动采集现场 |
| | `console_messages() -> tuple[ConsoleMessage, ...]` | 当前页自导航以来的**全部**控制台消息（`playwright >= 1.56`）。**读取式**：无需订阅，因此不用管监听器生命周期，也拿得到动作之前发生的事 |
| | `page_errors() -> tuple[PageError, ...]` | 当前页自导航以来**未被捕获的 JS 异常**。⚠️ 与上一条**不是一回事**：`console_messages` 里的 `type="error"` 包含主动打印的东西（第三方库告警走这条），噪声大得多 |
| | `reporter` | 当前报告适配器 |

### 示例

```python
# 多标签：点按钮开新标签，新标签自动成为当前页
link_view = scope.expect_view(LinkView, action=lambda: share_btn.click())

# 多身份：管理员与访客各占一个标签
admin = scope.login(env.admin_user, env.admin_pwd)
guest = scope.new_page().login(env.sub_user, env.sub_pwd)

# 需要彻底隔离（不同 storage、不同代理）时开新 context
isolated = scope.new_scope(storage_state=None, proxy=None)

# 业务事件等待：替代「先挂钩子再 sleep」
with scope.track("POST", "/api/files/upload") as resp:
    upload_btn.click()
assert resp.json()["code"] == 0

# 流程收敛：唯一允许轮询的出口，超时与轮询间隔全局可调
scope.settle(lambda: rows.count == 3, desc="列表出现 3 行")
```

### 关于等待：四个出口、一个例外，以及「点了没生效」怎么办

旧包用 `wait.timeout(N)` 当万能同步手段（实测 348 处）。新框架把等待分成四类，各有明确出口，再加一个**必须自证理由**的例外：

| 在等什么 | 用什么 | 说明 |
|---|---|---|
| 元素出现 / 可交互 | **不用写** | Playwright 的 actionability 检查 + auto-wait 已覆盖 |
| 接口返回 | `scope.track(...)` | 拿到响应对象可直接断言 |
| 业务状态收敛 | `scope.settle(predicate, desc=...)` | 唯一允许轮询的出口，`desc` 必填——逼迫你说明在等什么 |
| 导航 / 加载完成 | `scope.goto(...)` 自带等待、`scope.idle()` | |
| **真的需要固定延迟**（等动画、等第三方异步，前端无状态可查） | `scope.pause(N, reason=...)` | **唯一允许 sleep 的出口**，`reason` 必填 |

`pause` 的 `reason` 必填带来三个可操作的收益：

1. 每个残留睡眠都在代码里留下「为什么必须睡」的说明，而不是一个孤零零的数字
2. 可以 grep 统计数量，作为可审计的技术债清单
3. 可以加 `--po-fail-on-pause` 开关，在 CI 中禁止使用（或预警）

#### 派发窗口：同步 API 只在引擎往返期间刷新世界

这条不搞清楚，`settle` 会写出看起来对、实际永远等不到的代码。**结论经过两轮实测修正，以本节为准。**

**事实**：Playwright 同步 API 的事件派发与本地状态刷新，**只发生在真正的引擎往返期间**。纯 `time.sleep()` 不泵事件循环。

独立探针实测（本地 HTTP 站点，点击一个 `target="_blank"` 链接）：

| 阶段 | 操作 | `len(context.pages)` |
|---|---|---|
| 初始 | 打开首页 | 1 |
| 点击后**立刻** | `click()` —— 一次引擎调用 | **1** |
| A：纯 `time.sleep` 轮询 3 秒（30 次） | 只读 `len(context.pages)` | **恒为 1** |
| B：插入一次真实引擎调用 | `page.title()` 后再读 | **2** |

服务端日志显示 `two.html` 早就返回了 200——但客户端在纯 Python 轮询期间看到的是一个**冻结的世界**。

**但「看起来像引擎调用」不等于「真的往返」**（Phase 3 实测，`playwright==1.48`）：

| 调用 | 是否泵事件 / 刷新世界 |
|---|---|
| `page.title()` / `page.evaluate(...)` / `page.wait_for_timeout(0)` / `context.cookies()` / `context.storage_state()` | ✅ 是 |
| `page.url`（属性）/ `page.is_closed()` / `context.pages`（属性）/ 纯 `time.sleep` | ❌ **否**，全是本地读 |

`page.is_closed()` 和 `page.url` 是最阴的两个——它们长得像引擎调用，实际是本地属性读，拿它们当「泵」会得到一个**永远不刷新**的循环。

**由此推出三条约束（框架已经把前两条吃掉，见括号）**：

| # | 约束 | 落实 |
|---|---|---|
| 1 | **`settle` 每次求值谓词前必须补一次真实往返** | ✅ **框架负责**：`poll_until(pump=...)` 统一补泵，因此连 `lambda: len(scope.alive_pages) == 2` 这种「只读缓存」的谓词也能正确收敛。使用者**不需要**自己操心 |
| 2 | **`alive_pages` 读取前补一次廉价往返** | ✅ **已采用这条路**：`Scope._refresh()` → `Context.pump()`。反面做法（「仅在引擎调用后可见」）被否决——它把陷阱留给使用者 |
| 3 | **「等一个新页面出现」的正确原语是 `expect_view` / `Context.expect_page`，不是 `settle`** | 前者阻塞式等事件（实测 0.06 秒拿到新页），后者是轮询。已写进 `settle` 的 docstring 作为反例提示 |

**「什么算一次往返」收进引擎层**：新增 `Context.pump()`（实现为 `page.title()`，无页面时退化为 `context.cookies()`），`scope` 只调它，不自己挑 API。这样「哪些调用是本地读」这个易错知识只有一处。

> **一条方法论教训**：Phase 3 第一版用 `page.is_closed()` 当泵，**替身把它建模成了往返，于是单测全绿而真实浏览器上永远超时**。Phase 2 的教训是「替身太弱发现不了缺陷」，这条正好相反——**替身比现实更强会生产假绿**。替身必须与实测表格严格对齐。

`pause(N)` 因此还有一个副产品结论：**睡眠期间什么都不会被派发**。这不是 bug，但意味着「睡一会儿再看看」在同步 API 下看不到任何进展——这正是 `pause` 不能当同步手段用的另一层原因。

#### 「点击已发出但没生效」需要一个动作原语，而不只是一个等待出口

实测：348 处 `wait.timeout` 中 **139 处（40%）的下一行就是另一个交互动作**，其中 `点击 → sleep → 点击` 组合 **94 处（27%）**。这些 sleep 的真实作用是**保护紧接着的那次点击不落空**。

为什么会落空？页面有 JS 加载动画/遮罩时，会出现一种 Playwright **检测不到**的失败：

| | Playwright actionability 覆盖 | 它不覆盖的 |
|---|---|---|
| 失败形态 | 元素不可见、被遮挡、未启用、移动中 → **抛异常** | 元素可见可点、点击成功派发 → **应用静默无反应** |
| 时机 | **动作前**的检查 | **动作后**的验证 |
| 根因 | 元素未就绪 | JS 尚未就绪 / 节点被前端重渲染替换 / loading mask 吞事件 / 异步未返回 |
| 能否自动检测 | 能 | **不能**（Playwright 认为点击成功了） |

所以需要的是**「做动作 + 验证结果 + 没结果再做」**，即带后置条件的动作重试：

```python
# 旧包的写法：每个 POM 各写各的（实测 8 处、3 种写法）
for _ in range(6):
    if dialog.is_visible():
        confirm.click()
        self.wait.timeout(0.5)
    else:
        break

# 新框架
scope.retry(confirm.click, until=dialog.is_hidden, attempts=6)
```

#### 签名

```python
scope.retry(
    action,                   # 绑定方法或零参可调用；推荐直接传 confirm.click
    *,
    until,                    # 必填：Element 的判定方法（如 dialog.is_hidden）或返回 bool 的可调用
    attempts=3,
    interval=0.5,
    desc=None,                # 可省略；能从 action / until 的元素元数据推导时自动推导
    on_error=None,            # 额外可重试的异常类型（默认只用框架的瞬时白名单）
)
```

**语义**：**先判 `until`，不成立才执行 `action`**；最多 `attempts` 次；用尽仍不成立抛 `RetryExhausted`。

「先判后做」与那 8 处手写循环完全一致（`if dialog.is_visible(): click(); else: break`），带来两个好处：条件已成立时**不会多执行一次动作**（对接近幂等边界的动作更安全），以及重试次数与「动作实际执行次数」的关系是清晰的。条件是「进入时已成立」时动作执行 0 次，这一事实会记入证据，不会静默。

**最短形态**：

```python
scope.retry(confirm.click, until=dialog.is_hidden, attempts=6)
```

#### 相比初版省掉了什么

初版写法有两个「仪式性 lambda」和一个必填 desc。逐项去掉：

| 初版 | 改进后 | 依据 |
|---|---|---|
| `lambda: confirm.click()` | `confirm.click` | 绑定方法本身就是零参可调用；Element 持有 Locator，每次动作都会重新查询 DOM |
| `lambda: not dialog.exists()` | `dialog.is_hidden` | `is_hidden()` **已经包含「元素不存在」**（Playwright 语义：未挂载即隐藏）；`exists` / `is_visible` / `is_enabled` / `is_checked` 同理都可直接传 |
| `desc="..."`（必填） | 可省略 | 见下方说明 |
| `attempts=6, interval=0.5` | 常可省 | 默认值本就是最常见取值 |

**`desc` 为什么从必填改为可选**：`pause(reason=)` 与 `settle(desc=)` 设必填是对的——它们是「坏味道」，需要使用者交代理由。但 `retry` 是**鼓励的用法**，给好路径加摩擦只会把人推回 `wait.timeout`。因此改为可选，且尽量自动推导：

```python
scope.retry(confirm.click, until=dialog.is_hidden, attempts=6)
# 自动推导 desc = "重试「确定按钮」的 click，直到「摆渡弹窗」is_hidden"
```

推导方式：`action.__self__` 与 `until.__self__` 若是 Element，取其 `desc` 元数据。推导不出时（如传了 `lambda:`），退化为主调用的 `file:line`——仍然可定位，只是可读性差些。想写得更清楚时再显式传 `desc=`。

#### 形态取舍：为什么是 scope 级回调

| 形态 | 写法 | 结论 |
|---|---|---|
| **A. scope 级回调** | `scope.retry(confirm.click, until=dialog.is_hidden, attempts=6)` | ✅ **采用**：通用、可包多步、不增加方法数 |
| B. 动作级糖 `click_until` | `confirm.click_until(dialog.is_hidden, attempts=6)` | ❌ 每加一个动作方法就要长一个孪生兄弟（`fill_until` / `press_until` / `hover_until` / `select_until`…），API 数量翻倍且新动作容易漏配 |
| C. 代理式 `until(...).click()` | `confirm.until(c, attempts=6).click()` | ❌ **忘写结尾的 `.click()` 会静默什么都不做**，且不报错——这种「看起来做完了其实没做」正是本项目最想消除的失效模式 |
| D. 参数化到动作方法 | `confirm.click(until=dialog.is_hidden, attempts=6)` | ❌ 把重试语义揉进每个动作方法的签名；`click(until=...)` 还会被误读为「点击直到元素出现」 |

A 相对 B 的关键理由：那 8 处手写重试的条件**引用的是别的元素**（「点确定」的条件是「弹窗消失」）。所以重试的载体天然是**动作**，元素只是动作的接收者。而 A 在去掉两个 lambda 之后，已经不比 B / D 长多少了。

**另一个被否决的设计：`*args` 透传**。

```python
scope.retry(receiver.fill, email, until=...)   # ❌ 不提供
```

看起来能省掉带参动作的 lambda，但会引入一个**静默且危险的参数误绑**：

```python
scope.retry(confirm.click, 5)     # 意图「重试 5 次」→ 实际变成 click(5)，即 force=5 强制点击
```

`click(force=False, timeout=15, **kwargs)` 的第一个位置参数是 `force`。这类误绑不报错、行为还变了。所以**带参动作继续用 lambda**，代价只在少数场景出现：

```python
scope.retry(lambda: receiver.fill(email), until=lambda: receiver.input_value() == email, attempts=7, interval=2.0)
```

#### bound method 与 thunk 的选择（Phase 1 实测修正）

```python
# ✅ 推荐：绑定方法，简短
scope.retry(confirm.click, until=dialog.is_hidden, attempts=6)

# 等价，只是更长；没有语义优势
scope.retry(lambda: view.confirm.click(), until=lambda: view.dialog.is_hidden, attempts=6)
```

**本文档早期版本声称「绑定方法在写这一行时解析一次就被钉住，跨页会失效」——Phase 1 实测证明这是错的。**

`test_locator_needs_no_thunk_across_pages` 把 `bound_click = view.newtab.click` 存成变量，跨页后依然操作到正确的页面。原因是 **Element 持有的是 `scope`（页面权威），不是 page 快照**；每次操作都重新问 `scope.page`。所以绑定方法与 thunk 在跨页场景下**没有差别**，用哪个都行。

附带结论（写测试时会踩到）：`view.btn` **每次访问都是新的 Element 对象**，所以不能用 `is` 断言两个访问拿到同一个对象——要断言 `desc` 或行为。

#### 安全边界：`retry` 还是「点一次 + 等」

这是最重要的一条。判据只有一句：

> **这个动作「生效」与「没生效」的可见差异，是否在 `interval` 内出现？**

| 动作类型 | 生效延迟 | 正确写法 | 理由 |
|---|---|---|---|
| **UI 状态切换**：展开菜单 / 切 tab / 勾选框 / 弹窗开关 / 排序 / 点「返回」 | 同步或极短 | `scope.retry(action, until=...)` | 没反应 = 这次点击丢了 → 重做安全 |
| **触发异步**：提交 / 保存 / 发送 / 创建 / 上传 | 有中间态（loading） | **点一次 + 等结果**（见下） | 没反应 = 正在处理 → 重做 = **重复提交** |

第二类的正确写法本来就更短：

```python
# ❌ 危险：submit 可能被点 6 次
scope.retry(confirm.click, until=dialog.is_hidden, attempts=6)

# ✅ 点一次，然后等接口 + 等 UI 收敛
with scope.track("POST", "/api/exchange") as resp:
    confirm.click()
check(resp).to_have_status(200)
check(dialog).not_to_be_visible(timeout=15)     # check 自带等待，不需要 retry
```

**所以框架绝不默认给 `click()` 套重试**。`retry` 必须显式调用——幂等性只有写代码的人知道，框架猜不出来。

这条判据也解释了为什么形态 B 的糖是危险的：它让「给它加个重试」变成零成本的下意识动作，而实际有一半场景不该加。

#### `until` 必须是瞬时判定，里面不许等待

```python
# ❌ 谓词里塞了会等待的东西，与 interval 语义打架
scope.retry(action, until=lambda: check(dialog).not_to_be_visible())

# ✅ 直接传判定方法（推荐，最短）
scope.retry(action, until=dialog.is_hidden)

# ✅ 需要组合条件时才用 lambda
scope.retry(action, until=lambda: not dialog.exists() and menu.is_visible())
```

布尔查询方法（`exists()` / `is_visible()` / `is_hidden()` / `is_enabled()` / `is_checked()`）的契约就是**不等待、立即返回**——这正是它们能直接当 `until` 用的原因；等待由 `interval` 负责，验证由 `until` 负责。另外 `check()` 抛异常而非返回 bool，本来也不能做谓词。

#### 异常白名单：不重试代码 bug

```python
TRANSIENT = (TargetDetached, TargetNotActionable)   # 元素被重渲染替换 / 暂时不可点

if until():                        # ← 先判后做，与 8 处手写循环一致
    return SKIPPED                 # 条件已成立：动作执行 0 次，记入证据

for attempt in range(attempts):
    try:
        result = action()
    except TRANSIENT as e:         # 只吞瞬时类
        last_error = e
    except BaseException:          # TypeError / 断言 / 超时 → 立即抛出
        raise
    if until():
        return result              # ← 返回 action 的结果，保住链式
    if attempt < attempts - 1:
        sleep(interval)
raise RetryExhausted(desc, attempt_trace)
```

三个要点：

1. **`TimeoutExceeded` 不重试**。动作超时说明元素真的不可点，再试 5 次只是把 15 秒变成 90 秒。瞬时问题已由 Playwright 自己的 actionability 重试处理过。
2. **`TypeError` 之类绝不重试**。否则一个参数写错的 bug 会被掩盖 3 秒才暴露。
3. **先判后做**。条件已成立时动作执行 0 次——这既避免了多余动作，也让重试次数与实际执行次数的关系清晰。这个事实会记入证据，不会静默。

想扩大范围用 `on_error=` 显式声明，不靠猜。

#### 返回值与链式

`retry` 返回**最后一次成功尝试中 `action()` 的返回值**。因为交互方法 `return self`，链式自然延续：

```python
scope.retry(search_btn.click, until=search_panel.is_visible) \
     .fill("季度报表") \
     .press("Enter")
```

**条件在进入时已成立（动作 0 次）时返回什么**——Phase 1 发现本文档原先没定义这一点，而它与「返回 `action()` 的结果」在字面上无法同时成立。约定如下：

| `action` 形态 | 返回值 | 理由 |
|---|---|---|
| **绑定方法**（推荐形态，如 `confirm.click`） | 返回其接收者（那个 `Element`） | 保住链式，且与「执行了一次」的返回形态一致，调用方无需区分 |
| **lambda / 普通可调用** | 返回模块级哨兵 `SKIPPED` | 无法推断该返回什么；哨兵让调用方**能显式判断**「这次没执行动作」，而不是拿到误导性的 `None` |

两种情况都置 `trace.skipped = True`，事实进证据包，不会静默。

#### 五条必须遵守的约束

| # | 约束 | 理由 |
|---|---|---|
| 1 | **`until` 必填** | 没有后置条件的重试是盲目重试，等于 sleep 换皮 |
| 2 | **不设隐式自动重试，必须显式调用** | 幂等性只有调用方知道：切换 tab / 展开菜单 / 排序可重试；**提交、删除、发送、创建重试等于重复提交**，会造成脏数据 |
| 3 | **先判后做** | 条件已成立时动作执行 0 次，与那 8 处手写循环一致，且不会多执行一次动作 |
| 4 | **记录尝试轨迹** | 每次尝试的后置条件结果进证据包，失败时给出「点了 6 次，弹窗始终可见」——这是手写循环给不出的诊断；重试成功时报告标注「第 N 次才生效」，让高频重试暴露出来 |
| 5 | **只包单个动作，不包流程** | 包住多步流程时，失败点无法定位（见下方 `file_space.py:758` 的例子） |

#### 八处手写循环的映射

| 原位置 | 现状 | 新写法 |
|---|---|---|
| `exchange_dialog_page.py:156` | `for _ in range(6)` 点确定直到弹窗关 | `scope.retry(confirm.click, until=dialog.is_hidden, attempts=6)` |
| `create_link_dialog_page.py:340` | `for _ in range(3)` 点引导弹窗直到不可见 | `scope.retry(guide_btn.click, until=guide.is_hidden, attempts=3, interval=1.0)` |
| `exchange_dialog_page.py:95` / `:134` | `while <15s` 填值直到生效 | `scope.retry(lambda: receiver.fill(email), until=lambda: receiver.input_value() == email, attempts=7, interval=2.0)`（带参动作仍需 lambda） |
| `file_space.py:916` | `while` 轮询 | **需先确认它是否只等不做动作**——若是，它其实该是 `scope.settle`，不是 `retry` |
| `file_space.py:758` | 整段 5 步流程重试 | **不整体包**，拆成单步条件（见下） |
| `create_link_dialog_page.py:654` / `mixshare_page.py:289` | `for _ in range(10)` / `range(3)` | 逐个读条件后映射 |

**为什么 `file_space.py:758` 不整体包**：

```python
for attempt in range(3):
    try:
        input_search.click()          # 5 步交互
        ...8 个 sleep...
        text_search_first_row_by_name(file_name).wait_for_visible()
        return
    except Exception as exc:          # ← 吞掉所有异常
        last_exc = exc
    finally:
        button_search_back.click()    # 清理
raise AssertionError(f"搜索文件 '{file_name}' 失败（3次重试）: {last_exc}")
```

`except Exception` 吞掉了一切——包括元素不存在、参数错误、页面结构变了。重试 3 次后只报 `AssertionError`，**看不出是哪一步失败的**。拆开写：

```python
scope.retry(input_search.click, until=search_panel.is_visible)
scope.retry(search_all_dirs_btn.click, until=lambda: scope_dir_checked())
input_search.fill(file_name)
scope.retry(search_btn.click, until=first_row(file_name).is_visible)
```

三步各自的失败信息独立可见：是面板没展开、全目录没勾上，还是搜索结果没出现。

#### 反例清单

| 反例 | 问题 | 正解 |
|---|---|---|
| `scope.retry(confirm.click, 5)` | 意图「重试 5 次」，实际 `5` 绑到 `click` 的第一个位置参数 `force` → **静默强制点击** | 不提供 `*args` 透传；次数用 `attempts=5` |
| `scope.retry(action, until=lambda: True)` | 空转条件 = 盲点重试 | `until` 必须语义可判定 |
| 省略 `until` | 同上 | API 层面拒绝（`TypeError`） |
| `until` 里调用 `check(...)` | 等待塞进谓词，与 `interval` 打架 | 用瞬时布尔查询（`is_hidden` / `exists`） |
| 跨页重试仍传 `view.confirm.click` | 页面绑定停在写这行时的那个页 | 跨页时改传 `lambda: view.confirm.click()` |
| `scope.retry` 包住 5 步流程 | 失败点无法定位 | 拆成单步条件 |
| 用 `retry` 替代 `settle` | `settle` 只需等待、不做动作 | `settle(predicate, desc=)` |
| 不断加大 `attempts` 让用例过 | 掩盖真实缺陷 | 报告标注「第 N 次才生效」，让高频重试可见 |

**四个出口 + 重试的分工**：

| 原语 | 做什么 | 不做什么 |
|---|---|---|
| `check(...)` | 断言并等待条件成立 | 不重试动作 |
| `settle(predicate)` | 只等 | 不做动作 |
| `retry(action, until=...)` | 做动作 + 验结果 + 没结果再做 | 不用于不可重复的动作；不包流程 |
| `pause(N, reason=...)` | 确无状态可查时的显式延迟 | 不是同步手段 |
| `track(...)` | 等一次业务请求 | — |

**`pause` 不是「给 sleep 换个名字」**：实测 348 处中有 40% 的下一行就是另一个交互动作——那部分的正确解法是 `retry` 或 `check`，而不是 `pause`。`pause` 只服务于真正无法表达条件的那一小部分，而且要求使用者为此签字。

---

## 三、View：定位器是数据，方法是意图

### 契约

| 成员 | 类型 | 说明 |
|---|---|---|
| `route` | `str \| None` | 路由模板，可含 `{param}` 占位符；只声明一次 |
| 定位器属性 | `Locator` 描述符 | 类属性，由 `L.css()` / `L.role()` 等构造（`L` 是 DSL 入口 `_TargetBuilder`，**与 `Locator` 是两个东西**；`Locator` 只负责持有与派生，不负责构造） |
| `scope` | `Scope` | 实例属性，由框架注入 |
| `__locators__` | `dict[str, Locator]` | 由 `__init_subclass__` 自动收集，供契约校验与文档生成 |
| 意图方法 | 普通方法 | 只做业务动作，不放断言、不放定位器细节 |

### 声明示例

```python
from ui_ops import L, View

class FileListView(View):
    """企业空间文件列表"""

    route = "/v/list/{space}"                       # 路由只声明一次

    # ── 定位器：声明式；溯源信息是结构化字段，不占 docstring ──
    upload_btn   = L.css("button.upload").desc("上传按钮").source("MCP 2026-02-10")
    search_input = L.role("textbox", name="搜索").desc("搜索框")
    file_rows    = L.css(".file-row").many().desc("文件行")
    row_name     = L.css(".file-name")
    ctx_menu     = L.css("ul.ctx > li").many()
    toast_ok     = L.css(".ant-message-success")

    # ── 意图方法：只有业务动作 ──
    def row(self, name: str) -> "Element":
        return self.file_rows.where(text=name)

    def select(self, *files: str) -> "FileListView":
        for f in files:
            self.row(f).click(modifiers="Control")
        return self

    def context_menu(self, name: str, item: str) -> "Element":
        self.row(name).right_click()
        return self.ctx_menu.where(text=item)

    def create_mixshare(self, files, *, download=True, password=None) -> "MixshareLink":
        self.select(*files)
        self.row(files[0]).right_click()
        self.context_menu(files[0], "创建 Mixshare").click()
        page = self.scope.expect_view(MixshareView)   # 新标签自动成为当前页
        return page.create(files, download=download, password=password)
```

### 为什么用描述符而不是 `__getattr__`

`L.css(...)` 返回的是**描述符对象**，类的 `__init_subclass__` 在创建时把它收集进 `__locators__`。于是每个定位器都是**真实的类属性**：

| 能力 | 描述符 | `__getattr__` 动态解析 |
|---|---|---|
| IDE 补全 | ✅ 敲点号即列出 | ❌ |
| 静态类型推断（pyright） | ✅ | ❌ |
| 枚举校验（重复 key、未使用定位器、路由冲突） | ✅ | ❌ |
| 文档自动生成 | ✅ 从 `__locators__` 生成 | ❌ |

### 关键机制：每次访问重新解析

```python
class Locator:
    def __get__(self, view, owner):
        if view is None:
            return self
        # ★ 每次访问都重新构造：重新解析 scope 的「当前页」+ 重新组合选择器
        return Element(view.scope, self._resolve(view), self._meta)
```

因此：`view.upload_btn` **不会缓存过期对象**，切换标签页之后链式访问自动落在新页上。

> **硬性禁令**：实现时绝不能在 `View.__init__` 里把 Element 缓存成实例属性。那等于把「page 快照」问题原样搬进来。
> 注意区分：**缓存 locator 是安全的**（locator 本身惰性、每次操作重新查询 DOM），**缓存 page 才是致命的**。

### 定位器名与意图方法名：两个命名空间，必须区分

`View` 的类体里，定位器与意图方法**落在同一个类命名空间**（两者都是类属性）。因此「同名」不是风格问题，而是会改变行为的问题。本节把规则与**检测能力的真实边界**一次说清——表格为 2026-09-14 对真实 `ui_ops` 的探针实测，其中「跨层遮蔽」一项已于 2026-09-17 补上检测（`ui_ops/ui/view.py` 的 `contract_problems`）。

**约定（人工防线）**：

| 成员 | 命名习惯 | 例 |
|---|---|---|
| 定位器 | **名词短语 + 控件类型** | `upload_btn` / `search_input` / `file_rows` / `ctx_menu` |
| 意图方法 | **动词开头** | `upload` / `select` / `create_mixshare` / `row` |
| 路由与元数据 | 固定名 | `route` |

**同名时 Python 的实际行为**：类体里**后定义者胜**；被覆盖的那个如果原本是描述符，它在类创建时**已被丢弃**——`__set_name__` 根本不会被调用（实测：`vars(cls)` 里没有一丝残留）。

**契约自检的能力边界（重要：先看清它兜住了哪些、没兜住哪些）**：

| 冲突形态 | `contract_problems()` 能否发现 | 判据 / 实测结果 |
|---|---|---|
| 定位器 vs 定位器（子类覆盖基类同名定位器） | ✅ 能，报「定位器 key 重复」 | 已有测试守护（`tests/test_view.py`） |
| **方法**遮蔽**基类**定位器 | ✅ 能，报「定位器被遮蔽」（2026-09-17 新增） | 判据是**身份**：`getattr(cls, name) is locator` 不成立即说明该名字被盖住。此前这一形态只报一条**误导性**的「未使用」，现已改为报遮蔽、且不再重复报未使用 |
| **方法**遮蔽**同层**定位器 | ❌ **完全静默**：`__locators__` 直接少一条，`contract_problems()` 返回 `()` | 定位器在类创建时就被 Python 丢弃——`__set_name__` 都不会被调用，无处可查 |

这两类冲突的**使用处**失败是响亮的，不会静默产出错误结果：要么 `AttributeError: 'function' object has no attribute 'click'`，要么 `TypeError: 'Locator' object is not callable`。代价在于**错误信息里没有定位器上下文**——排查时不容易一眼看出「是我把方法名写成了定位器名」。

**结论**：

1. **跨层遮蔽已由契约自检兜住**（`contract_problems()` 报「定位器被遮蔽」）；剩下的**同层遮蔽**靠**命名约定 + review** 守住（上表第一行的习惯）；
2. 同层遮蔽为什么不做机制化：唯一干净的做法是把定位器收进内嵌命名空间（`class Loc:` ＋ 类创建时注入并校验），使两类成员**物理隔离**；代价是每个 View 多一层缩进、且全部使用方要一次机械迁移。而它的失败是**响亮的**（`AttributeError` / `TypeError`），不是静默产出错误结果。**先靠约定守住，等它真的咬到人再机制化**——判据与 `02` 篇「不做清单」一致；
3. 回归测试：`test_contract_check_detects_locator_shadowed_by_method`（跨层被检出）与 `test_contract_check_cannot_detect_same_class_shadowing`（把已知边界钉成测试，避免下次被误以为已覆盖）。

### 职责切分：`L` / `_to_locator` / `Locator` 各自不知道什么

这三个东西都在 `ui/locator.py`，但知识边界是明确的。写成「各自**不**知道什么」比写「知道什么」更好核查：

| 对象 | 负责 | **不知道** |
|---|---|---|
| `L`（`_TargetBuilder`，绑定**类本身**） | `css / xpath / text / role / placeholder / label / test_id / or_` → `Locator` | 不知道描述符协议怎么工作；不知道 Element 是什么 |
| `_to_locator(spec)` | 把 `TargetSpec` 包成 `Locator`（**全包唯一的 Locator 构造点**） | 不知道 selector 的 schema（`kind="css"` 那套词汇）；不知道有哪些构造器 |
| `Locator` | 持有 `TargetSpec`、修饰器派生（`with_`）、`__get__` 变身 | **不构造 `TargetSpec`**（类体里没有一处 `TargetSpec(...)` / `SelectorSpec(...)`） |

为什么 `L` 不做成 `Locator` 的类方法：那 8 个方法知道的是 `SelectorSpec` 与 `kind="css"` 这一整套**定位表达式词汇表**，属于 *spec 的 schema*；而 `Locator` 的职责是「持有并解释一份方案」。二者混在一个类里，等于让描述符类同时承担「造 spec」与「用 spec」——**加第 9 种定位方式要去改描述符类，方向是反的**。

拆开之后有两个可核查的收益：**加新定位方式只改 `_TargetBuilder`**；**「Spec → Locator」成为有名字的唯一出口**（与 `ms()` 是唯一换算点、`settle` 是唯一轮询出口同一套做法）。

> **边界必须说清**：拆分消除的是「`Locator` 知道 spec 长什么样」，**不是**「`Locator` 不碰 spec」。后者做不到——描述符必须有状态（得持有 spec），链式必须有派生（修饰器要调 `spec.with_(...)`）。这两件事不是耦合，是描述符协议与链式 API 的固有要求。

**为什么 `L` 不能是 `Locator` 的别名**：`login_btn = L.css("...")` 出现在 View 类体里，这个表达式的值**必须是描述符**（要有 `__get__`），否则 `view.login_btn.click()` 无从谈起。任何「让 `L.css()` 先返回半成品、再由外层包一层」的设计都会把这个类属性变成静默的中间产物——类定义看着正常，访问时才炸。

**为什么 `L` 绑定类而不是实例**：8 个构造器全是 `@staticmethod`，实例不携带任何状态；而「禁止模块级可变全局」的架构测试会拒绝模块级**实例**（它是可变对象）。绑定类同时保持了与之前 `L = Locator` 完全相同的形态，**守卫强度不降**（不为它开白名单）。

### 值、派生与共享：为什么 `TargetSpec` 是 frozen

上一节讲「谁拥有什么知识」，这一节讲另一半——**`Locator` 承载的每一样东西都必须是值**，因为它是类属性。

**三样东西的位置，以及为什么不能挪**

| 东西 | 在哪 | 为什么不放别处 |
|---|---|---|
| 解析方案（`selector` / `frames` / `steps` / `many` / `desc` / `source` / `attr`） | `TargetSpec`，**frozen 值** | 它是「要找什么」的事实；内容相同就必须行为一致 |
| 构造（字符串 → spec → `Locator`） | `L` + `_to_locator`，**模块级** | 写法出现在**类体**里，而类体没有调用点——**没有地方能传参数进来** |
| 持有 / 派生 / 变身 | `Locator`，**类属性描述符** | 描述符必须是类属性；每次访问都要重新解析 |

**为什么 frozen：前两条是理由，第三条是决定性的**

1. **它是值**。内容相同 → 行为必须一致，不存在「改了一半」的中间态。字段也本来就没有半个更新的语义（`steps` 与 `frames` 都是 `tuple`）。
2. **全包一致性**。所有描述性数据都是 frozen：`SelectorSpec` / `FrameSpec` / 四个步骤类型 / `Timeouts` / `EngineOptions` / `ContextOptions` / 事件类型。可变会让它成为唯一的例外。
3. **决定性的一条**：`Locator` 是**类属性**，同一份 spec 被所有实例、所有用例共享；而派生是这套 DSL 的**常态**——`desc` / `source` / `many` / `nth` / `first` / `last` / `frame` 七个修饰器与 `Frame._inside` 全都在派生。可变意味着**某处派生一次就污染到类上**：这与「禁止模块级可变全局」是同一个病，只是作用域从模块换成了类。

具体到「一行的距离」：

```python
class BaseCard(View):
    panel = L.css("#panel")

class DerivedCard(BaseCard):
    panel_bold = BaseCard.panel.desc("加粗")   # 若原地改，BaseCard.panel 也被改了
```

`__locators__` 在继承时**共享同一批 Locator 对象**（`test_view.py` 有断言），所以这类污染会顺着继承树扩散。

> **诚实的边界**：今天的代码**还没真正利用这个差别**。修饰器几乎只在类体求值那一刻被调用（那时 `L.css(...)` 刚造出新鲜对象）；运行时 `view.account` 拿到的是 `Element` 而非 `Locator`，派生不了。所以把 `with_` 改成原地改，现有测试很可能全绿——frozen 买到的是**一致性**与「一行的距离之外」那类用法，而不是现有代码的可观测行为。

**派生状态跟着值走：`attr` 的教训**

重构前 `attr` 有**两个家**：

```python
def __init__(self, spec): self._spec = spec; self._attr = None     # 家 1：对象上
def __set_name__(self, owner, name):
    self._attr = name                                              # 两处同时写
    self._spec = self._spec.with_(attr=name)                       # 家 2：spec 里
def _derive(self, spec):
    derived = Locator(spec); derived._attr = self._attr            # 还得手工搬运
```

而那一行搬运**是冗余的**——`_derive` 收到的 `spec` 都是 `self._spec.with_(...)` 的产物，`with_` 已经把 `attr` 带过去了。两份状态就有「不同步」的可能，而这个值恰好要进异常消息与证据包。

现在：

```python
def __init__(self, spec): self._spec = spec
@property
def attr(self): return self._spec.attr            # 单一来源
def __set_name__(self, owner, name): self._spec = self._spec.with_(attr=name)
def _derive(self, spec): return _to_locator(spec)
```

> **规则**：元数据一旦进了 spec，就**只**由 spec 承载，对象上不再留第二份副本。
>
> **同一个规则，两种结论**——判据是「是不是唯一来源」：`Frame._attr` **保留**，因为 `FrameSpec` 没有 `attr` 字段，那份不是重复，而是唯一来源。

**一条通用判据**

| 手上的状态 | 放哪 |
|---|---|
| 描述「要找什么」、且随派生一起变的 | 进 spec（frozen 值） |
| 与「要找什么」无关、不随派生走的 | 留在对象上 |
| 全局唯一且无状态的 | 模块级名字，且**绑类不绑实例**（架构测试拒绝模块级实例） |

---

## 四、Element 与 ElementList

### 一个 Target，两种视图

```
Target（共享 resolver 与元数据）
├── Element      单个：交互 + 取值 + 判定 + 收窄
└── ElementList  集合：计数 + 批量取值 + 遍历 + 收窄
```

三条规则定死全部语义：

| 规则 | 内容 | 解决什么 |
|---|---|---|
| **R1 默认严格** | 单元素视图在多匹配时**报错**（`TargetAmbiguous`），并告知匹配到几个；要第一个必须显式 `.first` | 消灭「静默取第一个」这个静默错误源 |
| **R2 显式转换** | `el.all` → ElementList；`list.first / last / nth(i)` → Element | 单个与集合可互相升级 |
| **R3 下钻即组合 resolver** | `el.find(sel)` / `el.frame(sel)` 都是 resolver 的复合 | 无需 `__new__` 绕过构造，iframe 一并纳入 |

### 声明定位器的形态

| 构造器 | 用途 |
|---|---|
| `L.css(selector)` | CSS 选择器 |
| `L.xpath(expr)` | XPath |
| `L.text(text)` | 按文本 |
| `L.role(role, name=...)` | 按 ARIA 角色（推荐，最稳定） |
| `L.placeholder(...)` / `L.label(...)` / `L.test_id(...)` | 语义定位 |
| `L.or_(a, b, c)` | 多选择器取并集（任一命中即可） |
| `.many()` | 声明为集合（返回 ElementList） |
| `.desc(text)` / `.source(text)` | 人类可读描述 / 溯源信息，进日志与报告 |
| `.first()` / `.nth(i)` | 声明式收窄（定位器层面，而非运行时） |
| `.frame(sel)` | 声明该定位器位于 iframe 内 |

### Element API

| 分类 | 成员 | 返回 | 是否等待 |
|---|---|---|---|
| **交互** | `click` / `dblclick` / `right_click` / `hover` / `fill` / `clear` / `press` / `check` / `uncheck` / `select_option` / `upload` / `drop` / `drag_to` / `scroll_into_view` / `focus` / `blur` | `self` | 引擎 auto-wait |
| **等待** | `wait_until_visible` / `wait_until_hidden` / `wait_until_enabled` / `wait_until_attached` / `wait_until_detached` | `self` | 是 |
| **取值** | `text` / `value` / `html` / `attrs` / `box` | 值 | 是（读取即等待） |
| **判定** | `exists()` / `is_visible()` / `is_hidden()` / `is_enabled()` / `is_checked()` | `bool` | **否**（立即返回） |
| **收窄** | `where(*, text=, has=, not_text=, index=, visible=)` / `find(sel)` / `find_all(sel)` / `frame(sel)` | `Element` 或 `ElementList` | 否 |

> **`where(visible=)` 的实现现状（2026-09-14 订正，原文基于 `playwright==1.48`）**：
> 当初走伪类路线，是因为 **1.48 的 `Locator.filter()` 确实没有 `visible` 参数**（只有 `has_text` / `has_not_text` / `has` / `has_not`）。**升级到 1.62 后这条不再成立**——1.62 的 `filter()` 已有 `visible`（实测签名五项齐全）。
>
> 因此现在的准确描述是：`where(visible=)` 由框架用 CSS `:visible` / `:not(:visible)` 伪类实现，伪类**追加到解析链末端的选择器**上；**末端不是 CSS 基选择器（例如已 `find(role=...)`）时抛 `ConfigError`，绝不静默忽略该参数**——静默忽略会造出「加了过滤但没生效」的假绿。
>
> **但这条 `raises` 已不再是引擎限制，而是一个取舍**：伪类路线一次查询、只吃 CSS 末端；`filter(visible=)` 路线多一道过滤、任何末端都能用。改哪条需要连带调整上述 `raises` 与用例，**列入待办，当前不改**（`base/ui_ops/REMAINING_WORK.md` §八 E5；代码侧的过期提示见 `ui_ops/ui/element.py` 的 `Element.where` docstring）。
>
> **`where(has=)` 的引擎语义（Phase 4 实测）**：传给它的元素会被 Playwright **相对当前元素**重新查询（`filter(has=)` 的约定）。因此要用**页面级声明**的元素（`L.css(".cell")`），传一条**已经下钻过**的链会静默匹配 0 个。也接受 `Locator`（写法与 `Frame.filter` 对齐：`row.where(has=L.css(".cell"))`），其余类型在**调用点**抛 `ConfigError`，不拖到解析或取证时才炸。
| **转换** | `.all` / `.first` / `.last` / `nth(i)` | `ElementList` 或 `Element` | 否 |

### ElementList API

| 分类 | 成员 | 返回 |
|---|---|---|
| 计数 | `count` | `int`（属性，不等待） |
| 批量取值 | `texts` / `values` | `List`，**一次引擎往返**（`all_inner_texts` / `all_input_values`） |
| 逐项取值 | `attrs(name)` | `List`，**N 次往返**（Playwright 没有批量 `get_attribute`）。**不要把它当批量用**——Phase 4 实测：`texts` 是 1 次，`attrs(name)` 是 N 次 |
| 遍历 | `__iter__` / `__getitem__` / `each(fn)` / `map(fn)` | `Element` / `List` |
| 收窄 | `where(...)` / `nth(i)` / `first` / `last` | `ElementList` / `Element` |
| 断言配合 | 交给 `check(list)` | — |

**ElementList 不提供 `click` / `fill`**：集合语义与单元素语义不同，混在一起会导致「到底点了哪个」的歧义。批量操作请用 `each()` 显式表达：

```python
view.file_rows.each(lambda r: r.click(modifiers="Control"))
```

### 属性即取值，方法即问状态 —— 以及集合视图的例外

这是刻意设计的约定，写进契约。**完整的判定表是 2×2，不是一个维度**（本文早期版本把它写成单维度，并拿 `rows.count` 当「属性会等待」的例子，与同节 ElementList 表里「`count`：不等待」自相矛盾——现已按代码实测订正）：

| 视图 | 属性 | 方法 |
|---|---|---|
| **Element**（单个） | **会等待**：`text` / `value` / `html` / `attrs` / `box` | **不等待**：`exists()` / `is_visible()` / `is_hidden()` / `is_enabled()` / `is_checked()` |
| **ElementList**（集合） | **不等待**：`count` / `texts` / `values` | —（集合不提供单个元素的动作方法） |

两条规则：

1. **单元素视图的取值会等待**——「我要的那个东西」必须存在，读不到就该失败；等待让「元素还没渲染」这类瞬时问题自动消失。
2. **集合视图的一切都不等待**——「现在有几个」是一个**瞬时事实**，空集合是合法状态。这与引擎语义一致：`locator.count()` 与 `locator.all_inner_texts()` 本身都不等待（`adapter/actions.py` 的 `count` / `all_texts` 直接转发引擎调用，不套 `expect`）。

> ⚠️ **最容易踩的陷阱：`rows.texts` / `rows.values` / `rows.count` 都不会等元素出现。**
> 列表尚未渲染时 `rows.texts` 立刻返回 `[]`，而用例可能因此**静默通过**（例如断言写成 `assert rows.texts == []`，或对一个空列表求 `all(...)`）。
>
> 要「等到有 3 行再取值」，必须用**会等待的原语**，而不是先取值再比：
>
> ```python
> check(rows).to_have_count(3)                                  # ✅ 断言自带等待（推荐）
> scope.settle(lambda: rows.count == 3, desc="列表出现 3 行")     # ✅ 显式收敛
>
> assert rows.count == 3                                        # ❌ 不等待，可能假绿
> ```
>
> 集合没有 `wait_until_count`：集合视图的方法面刻意只留「瞬时查询」，等待一律由 `check` / `settle` 承担——否则「等」这件事就会同时存在于两个地方。

判定方法与集合取值的「不等待」是**同一个设计意图**：它们都回答「**此刻**是什么」，而不是「最终会是什么」。当 `retry` 的 `until` 用时，要的正是这个语义。

> **`upload` 与 `drop` 是两种不同的上传形态**（2026-09-19 补 `drop`）：
> `upload()` 给 `<input type=file>` **设值**，**不触发**拖放事件；
> `drop()` 派发原生 `dragenter`/`dragover`/`drop` + 合成 `DataTransfer`，
> 用于拖放区（`<div>`）与现代上传组件。对监听 `drop` 的前端，
> `set_input_files` **完全无效**——两者不是「哪个更好」，是「目标长什么样」。
>
> ```python
> view.dropzone.drop(files=["D:/a.png"])                  # 拖放文件
> view.dropzone.drop(data={"text/plain": "粘贴的文字"})   # 类剪贴板数据（upload 没有的能力）
> ```
>
> ⚠️ **目标必须接受投放**：若它的 `dragover` 监听器没有 `preventDefault()`，
> 引擎判定「拒绝投放」并**抛异常**。框架**不吞、不重试**——
> 吞掉会变成「用例以为拖上去了、其实什么都没发生」。

### element / elements 的统一：迁移对照

| 场景 | 当前写法 | 新设计 | 变化 |
|---|---|---|---|
| 单个元素 | `page.element(sel)` | `view.btn` | 由「静默取 first」改为「默认严格」 |
| 显式取第一个 | 无（只能靠隐式 first） | `view.rows.first` | 新增，语义显式 |
| 集合 | `page.elements(sel)` | `view.rows`（声明 `.many()`）或 `view.btn.all` | 单个可升级为集合 |
| 计数 | `page.elements(sel).count()` | `view.rows.count` | 方法 → 属性 |
| 批量取文本 | `all_text_contents()` | `view.rows.texts` | 命名统一 |
| 批量操作 | 手写 for | `view.rows.each(lambda r: r.click())` | 新增显式批量语义 |
| 按语义收窄 | 每个参数写一个 getter 方法 | `view.rows.where(text="a.docx")` | 从「写方法」变成「表达条件」 |
| 子元素下钻 | `el.element(sel)` | `el.find(sel)` | resolver 组合 |
| 子元素集合 | `el.elements(sel)` | `el.find_all(sel)` 或 `el.find(sel).all` | 同上 |
| iframe | `page.iframe.get_iframe(sel)`（类型标注矛盾） | `el.frame(sel)` | 纳入同一条 resolver 链 |
| 数量断言 | 无（POM 里裸 assert） | `check(view.rows).to_have_count(3)` | 断言一等公民 |

> **关于「默认严格」的提醒**：这会让一些现在「能跑」的代码开始报错——那些定位器写得偏松、一直靠 `.first` 侥幸命中的地方。这正是价值所在：报错会明确告诉你「匹配到 N 个元素」，你才知道定位器需要收窄。反之，静默取第一个的代价是——定位器悄悄匹配错元素，测试却绿灯，这类 bug 要等到线上才暴露。

---

## 五、链式契约

使用方最关心的能力。**链式是一等设计目标**，由两条规则保证：① 描述符每次访问重新解析；② 交互与等待方法一律 `return self`。

| 方法类别 | 返回 | 链式示例 | 与当前 `ElementAction` 的对应 |
|---|---|---|---|
| 交互类 | `self` | `view.btn.click().press("Enter")` | 完全一致（当前就是全部 `return self`） |
| 等待类 | `self` | `view.btn.wait_until_enabled().click()` | 对应 `wait_for_visible()` 等，同样 `return self` |
| 下钻类 | `Element` / `ElementList` | `view.panel.find(".row").nth(1).find("a").click()` | 对应 `.element()` / `.elements()` 嵌套 |
| 集合类 | `Element` / `ElementList` | `for row in view.file_rows: row.click()` | 对应 `PageElements` 的索引与迭代 |
| 取值类 | 值（`str` / `dict` / `float`） | `name = view.row.name.text` | 对应 `text_content()` / `inner_text()`，链在此终止 |
| 判定类 | `bool`（不等待） | `if view.btn.exists(): ...` | 对应 `is_visible()` 等，链在此终止 |

### 逐条对照

```python
# ── 当前写法 ──────────────────────────────
parent = page.element(selector='//div[@class="container"]')
child  = parent.element(selector='//span[@class="title"]')
child.click()

rows = page.elements(locator=".file-row", description="文件行")
rows[0].click()
rows[-1].click()
for row in rows:
    row.click()
rows.all_text_contents()

btn.wait_for_visible(timeout=5).click()          # 等待后继续链
input.fill("x").press("Enter")                   # 交互链


# ── 新设计 ──────────────────────────────
view.panel.find('span.title').click()             # 下钻链，一行到底

view.file_rows[0].click()                          # 索引
view.file_rows.last.click()                        # 末尾
for row in view.file_rows:                         # 迭代
    row.click()
view.file_rows.texts                               # 批量取值

view.btn.wait_until_visible(timeout=5).click()     # 等待后继续链
view.input.fill("x").press("Enter")                # 交互链，语义完全一致
```

### 参数化定位器：唯一的风格变化

属性访问不能带参数，所以「带参数的定位器」必须保留为方法——但**从 13 行变成 1 行**：

```python
# ── 当前 ──
def link_by_name(self, link_name: str):
    """
    根据链接名称获取链接元素
    :param link_name: 链接名称
    :param iframe: ...
    :return: PageElement
    """
    return self.element(locator=f"li:has-text('{link_name}')", description=f"链接-{link_name}")

# ── 新设计 ──
link_items = L.css("ul.links > li").many()

def link(self, name: str) -> "Element":        # 参数化收窄，一行
    return self.link_items.where(text=name).first   # ← .first 不能省，见下方说明
```

用法仍是 `view.link("我的外链").click()`——调用式手感与链式都保留。设计上更清晰：**声明里只放「这个元素怎么找」，方法里只放「这次要找哪一个」。**

> **`.first` 不能省（Phase 4 实测修正）**：`.many()` 声明的是**集合**，`where(...)` 收窄之后**仍然是集合**（`ElementList`），而集合**没有 `click()`**（这是刻意的设计——集合语义不与单元元素重叠）。因此返回类型标注为 `Element` 时必须显式 `.first`，否则 `view.link("x").click()` 会报错。本文档早期版本把它写成 `-> Element` 却没加 `.first`，示例是链不起来的。

### 刻意不提供的兼容垫片

新框架的 `Element` **不实现** `__call__`，因此 `view.upload_btn()` 这种「属性当函数调用」的写法是明确错误——属性访问就是属性访问。

这是有意为之：新框架与旧框架是两个彼此独立的包（见 [06-roadmap.md](06-roadmap.md)），不存在需要在同一套 API 上兼容两种调用形态的场景。省略这层垫片，可以让「属性即取值、方法即动作、调用即传参」这条约定保持纯净，不被「不传参数的调用」污染。

---

## 六、Check：断言

### 设计取向：不发明新词汇

| 框架提供 | Playwright 原生 |
|---|---|
| `check(el).to_be_visible()` | `expect(locator).to_be_visible()` |
| `check(el).to_have_text("上传")` | `expect(locator).to_have_text("上传")` |
| `check(rows).to_have_count(3)` | `expect(locator).to_have_count(3)` |
| `check.soft(el).to_be_visible()` | `expect.soft(...)` |

**学习成本为零，官方文档可直接迁移。** 增量价值在三个地方：

1. **失败自动取证**：断言失败时采集截图 + DOM + 定位器解析结果 + 最近网络请求 + 版本事实
2. **业务描述进报告**：`check(el, desc="上传按钮可见").to_be_visible()`
3. **不写断言就真的没有断言**：不会像 `wait_for_visible()` 那样把「超时」伪装成「验证通过」

### API

| 方法 | 说明 |
|---|---|
| `to_be_visible()` / `to_be_hidden()` / `to_be_attached()` / `not_to_be_attached()` | 存在与可见性 |
| `not_to_be_visible()` / `not_to_be_hidden()` | 上面那组的否定形 |
| `to_be_focused()` / `not_to_be_focused()` / `to_be_in_viewport()` / `not_to_be_in_viewport()` | 焦点与视口 |
| `to_be_empty()` / `not_to_be_empty()` | 空 / 非空 |
| `to_have_text(s)` / `to_contain_text(s)` / `to_have_value(s)` | 文本与值 |
| `not_to_have_text(s)` / `not_to_contain_text(s)` / `not_to_have_value(s)` | 上面那组的否定形 |
| `to_have_values(s)` / `not_to_have_values(s)` | 多选控件的全部值 |
| `to_have_count(n)` / `not_to_have_count(n)` | 集合数量（对 ElementList） |
| `to_have_attribute(name, value)` / `to_have_class(s)` | 属性 |
| `not_to_have_attribute` / `not_to_have_class` / `to_contain_class` / `not_to_contain_class` | 属性与类名的否定形／包含形 |
| `to_have_js_property(name, value)` / `not_to_have_js_property(...)` | **JS property**（与 HTML attribute 常不同） |
| `to_have_css(name, value)` / `not_to_have_css(...)` / `to_have_id(s)` / `not_to_have_id(s)` | 计算样式与 id |
| `to_have_role(s)` / `not_to_have_role(s)` | ARIA 角色 |
| `to_be_enabled()` / `to_be_disabled()` / `to_be_checked()` / `to_be_editable()` | 状态 |
| `not_to_be_enabled()` / `not_to_be_disabled()` / `not_to_be_checked()` / `not_to_be_editable()` | 上面那组的否定形 |
| `to_have_accessible_name(s)` / `to_have_accessible_description(s)` / `to_have_accessible_error_message(s)` | 无障碍（各带否定形） |
| `to_have_url(expected)` | 当前页 URL。**`expected` 是正则**（传字符串时是完全相等匹配），**不是 glob**——`wait_for_url` 才支持 glob。Phase 4 实测踩过这个坑 |
| `eventually(predicate, *, desc, timeout)` | 轮询式断言（用于最终一致的业务状态） |
| `check.soft(...)` | 软断言：失败不中断，结束时汇总 |
| **`check_no_page_errors(target, *, desc, allow=(), soft=False)`** | **页面级**独立入口（不挂在 `Check` 上，因为那些方法全是元素级的）：断言到此刻为止没有未被捕获的 JS 异常。`target` 可以是 Scope / Element / View（共用同一套作用域反查）。`allow` 是**写在用例里**的容许子串清单——全局忽略表只会让缺口重新隐形。⚠️ 它读的是「到目前为止」，JS 异常异步到达，所以**先让页面收敛再断言** |

> **2026-09-19 补齐否定形**：`Check` 从 20 个方法扩到 **54 个**。
> 此前否定式只有 2 个（`not_to_be_attached` / `not_to_have_url` / `not_to_have_title`），
> 于是「断言某东西**不存在** / **不包含**」只能绕道 `to_be_hidden()` 或写裸 `assert`。
> 实测 Playwright 1.62 有 **56** 个断言（52 Locator 级 + 6 Page 级），现覆盖 54 + 登记 2 个不收
> （ARIA 快照，理由见 `adapter/expectations.py` 的 `NOT_YET_SUPPORTED`）。
>
> **一条使用提醒**：`not_to_be_hidden()` **不能**用于「元素不存在」——
> Playwright 的语义是「不存在即 hidden」，所以对不存在的元素断言「不隐藏」必然失败。
> 要断言「不在」用 `not_to_be_visible()` 或 `not_to_be_attached()`。

### 完整用例示例

```python
def test_mixshare_外链无下载权限(scope, api, env, folder):
    home  = scope.login(env.username, env.password)
    space = home.enter_space("企业空间", folder)

    link = space.create_mixshare(folder.files, download=False)

    guest = scope.new_page().goto(LinkView, url=link.url)     # 访客视角 = 新标签
    for f in folder.files:
        # 断言写在用例里：语义与 Playwright expect 一致，失败自动取证
        check(guest.context_menu(f, "下载"), desc=f"{f} 无下载入口").to_be_hidden()

    check(guest.rows).to_have_count(len(folder.files))
```

对照当前写法，同一场景有四处结构差异：

| 维度 | 当前 | 新设计 |
|---|---|---|
| 状态搬运 | `self._folder_neid`、`self._docx_name`… 散落实例属性 | 局部变量 + fixture 提供的 `folder` 数据对象 |
| 步骤记录 | 手工 `with step("步骤1")` + 手工 `attach_allure` | 框架按 View 意图方法自动记步骤 |
| 断言位置 | 藏在 POM 的 `do_verify_*` 里，用例层 0 断言 | 写在用例里，失败时自动带证据 |
| 多标签 | 手工 `expect_page` + 造新 POM + 手工关多余标签 | `scope.new_page()` / `scope.expect_view()` |

---

## 七、反例：不要这样做

| 反例 | 为什么 | 正确做法 |
|---|---|---|
| 在 `View.__init__` 里缓存 Element 或 page | 页面快照会过期，切页后静默失效 | 直接访问声明属性，每次都重新解析 |
| 在意图方法里写断言 | 断言该由用例表达；藏在 POM 里会让用例变成「永远绿灯」 | 断言写在用例层，POM 只做动作 |
| 在 View 里调 `attach_allure` | 页面契约层不该知道报告系统 | 由框架自动记步骤；需要额外附件时用 `scope.capture()` |
| 用 `wait.timeout(...)` 代替断言 | 「没报错」不等于「验证通过」 | 用 `check(...)` 显式断言 |
| 在一个用例里到处 `scope.new_scope()` | 作用域爆炸，页面归属混乱 | `new_page()` 开新标签；只在需要彻底隔离 storage/proxy 时才开新 context |
| 把定位器细节写进意图方法 | 会让「改版修复」变成改逻辑 | 定位器全部走类属性声明，方法只写条件 |
| 用 `settle(lambda: True)` 之类空转 | 等于 `sleep` 且更贵，还伪装成「有条件的等待」 | 明确条件；确无状态可查时用 `scope.pause(N, reason="...")` 坦白承认 |

---

## 八、旧习惯对照

新框架与旧框架无兼容关系，两者是各自独立的包。下表是**为熟悉旧代码的人准备的差异对照**，不是迁移步骤（迁移计划见 [../tasks/README.md](../tasks/README.md)）。

| 旧习惯 | 新框架 | 实测改动面 |
|---|---|---|
| `self.element(...)` 取元素 | `view.xxx` 声明式定位器 | 426 处（即那批一行 getter） |
| `page.elements(...)` 取集合 | `.many()` 声明或 `.all` | 4 处 |
| `def x(self): return self.element(...)` | `x = L.css(...)` | 同上 426 处 |
| `do_xxx` 方法做动作 | View 的意图方法 | 命名去掉 `do_` 前缀 |
| `return XxxPage(...)` 切页 | `scope.expect_view(XxxView)` / `scope.goto(XxxView)` | 60 处继承/导入 + 3 处 iframe |
| `with step(...)` + `attach_allure` | 框架自动记步骤 | `attach_allure` 387 处可批量删除 |
| `page.ops.xxx(...)` | `scope.goto(...)` / `scope.reload()` | 61 处 |
| `wait.timeout(N)` 当同步手段 | `check(...)` / `scope.settle(...)` / `scope.track(...)` | **348 处需逐处重判语义** |
| `wait.network_idle()` | `scope.idle()` | 52 处 |
| `wait.api_route(...)` | `scope.track(...)` | 5 处 |
| `self._xxx` 搬状态 | 局部变量 + fixture 数据对象 | 每个用例的 setup 可大幅收缩 |
