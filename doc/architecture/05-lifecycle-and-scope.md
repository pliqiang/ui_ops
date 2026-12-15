# 05 · 生命周期与作用域

**目的**: 定义「谁在什么时候创建什么、谁在什么时候释放什么」，以及 pytest 集成方式。这一层决定了资源是否会泄漏、失败现场能否被取到、用例是否会被无谓的启动开销拖慢。

**现状**: `application/.../conftest.py` 664 行，`context` fixture 为 `function` 作用域但内部创建整个浏览器；开关靠 6 个环境变量字符串；清理靠手工 `finally`；失败取证放在报告钩子里但取的是 `pages[-1]`。

---

## 一、作用域阶梯

核心原则：**隔离单元是 BrowserContext，不是 Browser。** Browser 进程应当跨用例复用。

| 作用域 | fixture | 生命周期 | 持有资源 | 释放者与动作（逆序） |
|---|---|---|---|---|
| **session** | `po_engine` | 整个 pytest 会话（每个 xdist worker 各一份） | Playwright 引擎 + Browser 进程 | `po_engine` 的 teardown：停 Playwright → 关 Browser（`owns_browser=True` 时） |
| **function** | `scope` | 一个用例 | BrowserContext + 1..N 个 Page + 录制/取证 | `Scope.__exit__`：停 trace → 落盘视频 → 采集并附加证据 → 关闭全部 page → 关闭 context |
| **用例内按需** | 显式调用 | 按需 | 额外 page（新标签）、额外 context（多身份强隔离） | 由 `Scope` 的登记表统一释放，用例不需要写 `finally`，也不需要遍历 `context.pages` 手工关 |

### 为什么 Browser 不该是 function 作用域

Chromium 冷启动 0.5~2 秒。当前每个用例起一次浏览器，35 个测试函数就是 **18~70 秒的纯启动开销**。而 Playwright 的 `BrowserContext` 本来就是隔离单元——cookies、localStorage、cache、权限都是 per-context 的。

| 方案 | 单用例开销 | 隔离强度 |
|---|---|---|
| 每用例一个 Browser（现状） | 500~2000 ms | 最强（进程级） |
| 每用例一个 Context（建议） | 50~100 ms | 足够（Playwright 官方推荐的隔离单元） |
| 每会话一个 Context | ~0 ms | 不足（用例间会互相污染） |

保留一个 `--po-isolated-browser` 开关，给确实需要进程级隔离的场景（例如某用例会装浏览器插件、改浏览器级别的设置）退回旧行为。

---

## 二、职责划分：框架插件 vs 项目 conftest

```mermaid
graph TB
  subgraph FW["框架侧 playwright_ops.pytest_plugin"]
    A1[CLI 参数与 ini 配置]
    A2[po_engine: session 级引擎与浏览器]
    A3[scope: function 级上下文]
    A4[失败取证钩子]
    A5[报告集成]
  end
  subgraph PJ["项目侧 conftest.py"]
    B1[环境变量与配置读取]
    B2[业务前置数据 fixture]
    B3[业务断言 helper]
  end
  A2 --> A3
  A3 --> A4
  B1 --> A3
  B2 --> CASE[用例]
  A3 --> CASE
```

### 框架侧提供什么

```python
# playwright_ops/pytest_plugin.py

def pytest_addoption(parser):
    g = parser.getgroup("playwright_ops")
    g.addoption("--po-headed", action="store_true", help="显示浏览器窗口")
    g.addoption("--po-trace", choices=["off", "on", "retain-on-failure"],
                default="retain-on-failure", help="trace 录制策略")
    g.addoption("--po-video", choices=["off", "on", "retain-on-failure"],
                default="off", help="视频录制策略")
    g.addoption("--po-screenshot", choices=["off", "on-failure", "always"],
                default="on-failure", help="截图策略")
    g.addoption("--po-slow-mo", type=int, default=0, help="每步延迟（毫秒）")
    g.addoption("--po-pause-on-failure", action="store_true", help="失败时进入 Inspector")
    g.addoption("--po-keep-browser", action="store_true", help="会话结束保留浏览器窗口")
    g.addoption("--po-isolated-browser", action="store_true", help="每用例独立浏览器进程")
    g.addoption("--po-close-extra-tabs", action="store_true", help="用例结束自动关闭多余标签")


@pytest.fixture(scope="session")
def po_engine(request):
    engine = Engine(EngineOptions.from_cli(request.config)).start()
    yield engine
    engine.shutdown()


@pytest.fixture
def scope(po_engine, request):
    # 工厂在 Scope 上（不是 Engine.new_scope）：engine 不认识 scope，依赖方向才是单向的
    with Scope.open(po_engine, test_id=request.node.nodeid) as s:   # 登记制，异常也保证释放
        yield s


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    rep = outcome.get_result()
    if rep.when == "call" and rep.failed:
        if (s := item.funcargs.get("scope")) is not None:
            s.capture(reason="test failed")     # 失败现场，此刻 context 仍存活
```

### 项目侧只剩什么

```python
# application/.../conftest.py
pytest_plugins = ["playwright_ops.pytest_plugin"]

@pytest.fixture(scope="session")
def env() -> Env:
    return Env.from_dotenv(CONFIG_DIR / ".env")

@pytest.fixture
def folder(api, request) -> "TestFolder":        # 前置数据 + 自动清理
    f = api.create_folder("企业空间", files=["a.docx", "b.xlsx"])
    yield f
    api.delete_folder(f)
```

**从 664 行降到几十行**：引擎、录制、取证、清理全部由插件负责，项目 conftest 只保留「环境」与「业务数据」。

---

## 三、失败取证时序

这是新设计里最容易做错、也最有价值的一处。**pytest 在 `when == "call"` 阶段生成报告时，fixture 的 teardown 还没跑**，所以那一刻 context 与所有 page 都还活着——这正是「失败当场取证」能成立的原因。

```mermaid
sequenceDiagram
  participant P as pytest
  participant E as po_engine（session）
  participant S as scope（function）
  participant R as Reporter

  P->>E: 会话开始：启动引擎与浏览器
  P->>S: setup：创建 context + 初始 page
  P->>S: call：执行用例体
  Note over S: 断言失败 → 异常向上传播<br/>此时 context 仍存活
  P->>R: makereport(when=call) 判定失败
  R->>S: scope.capture(reason=失败)
  S->>R: 截图 + DOM + 定位器解析结果 + 最近网络
  P->>S: teardown：Scope.__exit__
  S->>R: 停 trace → 落盘视频 → 附加证据
  S->>S: 关闭 pages → 关闭 context
  P->>E: 会话结束：shutdown
  E->>E: 逆序释放：close browser → stop playwright
```

### 两个关键差异

> **`PageInfo.active_index` 的语义（容易读错）**：它是「**取证时使用的那一页**」在 `tabs` 里的下标，**不是**「当前活动页的下标」。正常情况下两者一致——`check` 总是把**失败发生的那一页**显式交给采集器，而 Element 又总是解析作用域的当前页；只有在调用方显式指定了**非活动页**时（例如「后台标签上的失败」）才会不同，那时这个下标跟着**失败页**走，而这恰好是排查时想知道的那一页。写成「当前活动页下标」会让人误以为它维护着实时状态。

| 维度 | 现状 | 新设计 |
|---|---|---|
| 取证时机 | 测试**结束**时（fixture teardown 里的 RecordingManager） | 失败**当场**（报告钩子的 call 阶段） |
| 取证对象 | `context.pages[-1]`——多标签场景下可能不是失败发生的那一页 | `Scope` 记录「失败时哪个 page 是活动页」，证据精确到失败页 |

### EvidenceBundle 内容

| 内容 | 说明 |
|---|---|
| 失败页截图 | 全页截图 |
| DOM 快照 | 失败页的 HTML |
| 定位器解析结果 | 该定位器当时匹配到几个元素、各自的文本片段 |
| 活动页信息 | URL、标题、标签数量与各自 URL |
| 最近网络请求尾部 | 最近 N 条请求与失败请求 |
| 身份与作用域 | 当前 `identity`、`test_id` |
| 步骤栈 | 失败发生在哪个 View 意图方法的哪一步 |
| **版本事实** | 引擎版本、启动档位、**实际启动的浏览器构建**。为什么它在证据包里：反检测收益 100% 来自那个独立二进制，而它**会自己后台升版本**——失败现场若不知道「当时跑的是哪个构建」，事后就无法判断当初那些实测结论还成不成立（`base/ui_ops/CLOAKBROWSER_API_REVIEW.md` §12.7 / P11） |

---

## 四、配置来源与优先级

现状是 6 个环境变量 + 手写 `str2bool` 解析：无类型、无校验、`--help` 看不到、无法按用例覆盖。

| 来源 | 形态 | 优先级 | 用途 |
|---|---|---|---|
| 默认值 | dataclass 默认 | 最低 | 开箱可用 |
| 配置文件 | `pytest.ini` 的 `po_*` 段 | 低 | 项目级约定 |
| CLI 参数 | `--po-*` | 中 | 本次运行覆盖 |
| 用例标记 | `@pytest.mark.po(trace="on")` | 高 | 个别用例特殊需要 |
| 显式传参 | `scope.new_scope(video_dir=...)` | 最高 | 代码内明确指定 |

**统一用 `dataclasses.replace` 派生，不做原地修改**——替代当前 `managed_context` 临时改写 `self.video_config` 再于 `finally` 还原的做法（嵌套或并发调用时会串味）。

### 开关的组合语义要显式

现状藏在 `managed_context` 里的隐式规则（例如「开了视频就强制关浏览器」）必须变成文档化的组合矩阵：

| 场景 | `--po-headed` | `--po-keep-browser` | `--po-pause-on-failure` | 结果 |
|---|---|---|---|---|
| 常规 CI | ✗ | ✗ | ✗ | 无头，用例结束关 context，会话结束关浏览器 |
| 本地看效果 | ✓ | ✗ | ✗ | 有头，其余同上 |
| 调试连续性 | ✓ | ✓ | ✗ | 有头，用例结束只关 context，浏览器保留以便继续观察 |
| 断点式调试 | ✓ | ✓ | ✓ | 有头，失败时 `page.pause()` 进入 Inspector |

> ⚠️ **「有头」有两个来源**（2026-09-13 起）：`--po-headed`，**或**一个自带窗口的屏幕预设
> （`--po-screen=fullscreen` / `window`，见 [07-launch-profiles.md](07-launch-profiles.md) §十五）。
> 矩阵里「有头」那一列的语义因此是 **「引擎实际有头」**（`PluginOptions.effective_headed`）：
> 抬头、pause 前置条件、引擎配置三处读的是同一个判据 ——
> 否则会出现「抬头写着有头、告警却说无头下 pause 是空操作」这种自相矛盾的信息。

`--po-keep-browser` 的语义要写清楚：**只关闭 context，不关闭 browser**。释放责任仍按所有权分层——`Scope` 关自己的 context，`Engine` 在会话结束关浏览器。

---

## 五、多标签与多身份

### 多标签

| 场景 | 框架行为 |
|---|---|
| 点按钮开新标签 | `scope.expect_view(ViewCls, action=lambda: btn.click())`——新标签自动成为当前页，返回其 View |
| 想切回旧标签 | `scope.activate(0)` 或 `scope.activate(page_obj)` |
| 用例结束有残留标签 | `--po-close-extra-tabs` 自动关闭；或显式 `scope.close_others()` |

**替代当前的两种手工做法**：7 处 `with self.page.context.expect_page() as info:` 后手工 `return XxxPage(new_page)`；以及用例里手工遍历 `context.pages[:-1]` 逐个 `close()`。

### 多身份

| 需求 | 做法 | 隔离强度 |
|---|---|---|
| 两个身份共用一个 context（共享 cookies 会影响彼此） | `scope.new_page()` + 各自 `login()` | 弱（cookies 共享） |
| 两个身份完全隔离 | `scope.new_scope()` 开新 context | 强（cookies / storage 独立） |

`scope.identity` 记录当前身份，用于日志与证据标注——排查「到底是哪个账号看到的现象」时非常有用。

### 与 xdist 的关系

`po_engine` 是 session 作用域，pytest 语义保证**每个 worker 进程各创建一个**，因此天然并行安全。`Scope` 按 context 隔离，不跨进程共享任何状态。

**前提**：全包不允许模块级可变全局状态（当前 `logger.LOGGER` 与 `_global_recording_manager` 违反此约束），否则多 worker 会互相覆盖。

---

## 六、与现有 conftest 的逐项对照

| 现状问题 | 证据 | 新设计 |
|---|---|---|
| 每用例起一个浏览器 | `context` fixture 为 function 作用域，内部构造 `BrowserLauncher` | `po_engine` session 作用域复用浏览器，每用例只建 context |
| 6 个环境变量 + `str2bool` 手工解析 | `DEBUG` / `KEEP_BROWSER` / `PAUSE_BROWSER` / `PLAYWRIGHT_ENABLE_VIDEO` / `PLAYWRIGHT_ENABLE_TRACE` / `PLAYWRIGHT_SLOW_MO` / `IGNORE_HTTPS_ERRORS` | `--po-*` CLI 参数 + ini + 用例标记，类型安全、可 `--help` 发现 |
| 开关组合语义藏在代码里 | `managed_context` 内 `if effective_video: close_browser = True` 之类的隐式规则 | 组合矩阵写进文档（第四节） |
| 清理靠手工 `finally` | `close_browser=False` 且 `pause_browser=False` 时无人负责清理 | 登记制：谁开谁登记，`__exit__` 逆序释放，异常也保证执行 |
| 失败取证是事后补救 | 报告钩子里取 `context.pages[-1]` | call 阶段当场取证，`Scope` 记录活动页 |
| 每个用例自己 `new_page()` | 29 处重复 `self.playwright_page = context.new_page()` | `scope` fixture 已带初始页 |
| 手工关多余标签 | `test_25499`、`test_83507` 里遍历 `context.pages[:-1]` 逐个 close | `scope.close_others()` 或 `--po-close-extra-tabs` |
| 死代码 | 报告钩子里 `get_recording_manager()` 赋值后从未使用 | 自然消失——录制与取证都挂在 `Scope` 上，无模块级单例 |
| conftest 664 行 | 混入报告、统计、marker 逻辑 | 拆为框架插件 + 项目侧只留环境与数据 fixture |

---

## 七、验收标准

这一层完成后，以下断言应全部为真：

| # | 断言 | 验证方式 |
|---|---|---|
| 1 | 现有 35 个测试函数的浏览器冷启动只发生 1 次（xdist 下每 worker 1 次） | 统计 `launch` 调用次数 |
| 2 | 用例之间 cookies / storage 互不影响 | 一个用例登录，下一个用例断言未登录 |
| 3 | 用例抛异常时，context 与 page 仍被完整释放 | 检查无残留进程与目录 |
| 4 | 失败时采集到的证据来自**失败发生的那个标签页** | 构造多标签失败用例验证 |
| 5 | 有残留标签时按策略自动关闭，用例无需手工处理 | 运行两个改造前的用例 |
| 6 | `--po-headed` / `--po-keep-browser` / `--po-pause-on-failure` 的组合符合矩阵 | 逐格手测 |
| 7 | xdist 并行 4 worker 下无状态互相覆盖 | `-n 4` 运行全量 |
| 8 | 非 pytest 场景（CLI 脚本）可以只用 `engine` + `scope`，不安装 pytest | 独立脚本导入验证 |
