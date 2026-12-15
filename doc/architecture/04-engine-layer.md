# 04 · 引擎适配层完整设计

**目的**: 定义 `engine/` 与 `adapter/` 两个包的完整设计。这一层是唯一「做错了会导致全包返工」的地方——它是所有其他层的依赖底座。

**现状**: `playwright.sync_api` 被 13 个文件导入；生命周期、参数装配、重试、录制、报告混在 635 行的 `BrowserLauncher` 与 698 行的 `RecordingManager` 里。

---

## 一、边界：什么**不该**在这一层

| 归属 | 内容 | 判据 |
|---|---|---|
| ✅ **属于** | 引擎/浏览器/上下文/页面的创建与销毁；连接方式（本地启动、CDP、WebSocket、持久化目录）；配置 → 引擎参数的装配与校验；引擎事件的归一化；引擎能力的挂载与回收；引擎异常的翻译；版本差异垫片 | 「与引擎对话」的机械动作，不含任何业务判断 |
| ❌ **不属于** | 何时录 trace、何时截图、截哪一页；等什么、等多久、重试几次；定位表达式怎么组合；断言什么；谁是「当前页」；报告输出 | 凡是「什么时候做」的问题都是策略，策略属于上层 |

### 一条可机械检查的规则

> `import playwright` 只允许出现在 `engine/` 与 `adapter/` 两个目录内。

**现状是 13 个文件违反这条规则。** 收口的价值不在于「少写代码」，而在于把 Playwright 升级的排查面从 4437 行缩减到可控的两个目录。

---

## 二、拆成两个包：engine 与 adapter

最初考虑合并为单一 `engine/`，但二者是**两种不同的变化原因，且被不同的模块依赖**：

| 维度 | `engine/` | `adapter/` |
|---|---|---|
| 职责 | 资源生命周期：谁在跑、怎么起、怎么停 | 交互适配：怎么点、怎么等、怎么断言 |
| 因为什么而变 | Playwright **大版本**；部署方式（本地 / CDP / 远程 / 持久化目录） | locator / expect 等**高频小改动**的 API 细节 |
| 变更频率 | 低 | 高（但通常向后兼容） |
| 影响面 | 高（起不来就全挂） | 低（单个原语失败） |
| 谁依赖它 | 只有 `scope` | `ui`、`verify`、`scope`（等待） |

**分开的实际收益**：Playwright 升级时，先看 `engine` 面判断能不能起来，再看 `adapter` 面判断交互是否兼容——两面分开排查，不必在同一个文件里同时处理两类问题。

```mermaid
graph TB
  subgraph E["engine/ — 生命周期"]
    EO[options 纯数据配置]
    EA[assembly 装配校验]
    ES[strategies 连接策略]
    EE[engine 门面]
    EC[context 句柄]
    EP[page 句柄]
    EEV[events 事件类型]
    EST[stack 资源栈]
  end
  subgraph A["adapter/ — 交互适配"]
    AL[locator 定位解析]
    AA[actions 操作原语]
    AW[waits 等待原语]
    AX[expectations 断言原语]
    AT[translate 异常翻译与计量]
  end
  SCOPE["scope"] --> E
  UI["ui"] --> A
  VERIFY["verify"] --> A
  EVI["evidence"] --> E
  E --> PW[("Playwright")]
  A --> PW
  U["units（中立叶子）"] 
  E --> U
  A --> U
```

### Phase 1 实测后的三处调整

**① `ms()` 提到中立叶子模块，engine 不再依赖 adapter。**

文档原先要求「`ms()` 是全包唯一的秒→毫秒换算点」，但 engine 也需要它（launch 超时、goto 超时要传毫秒），于是 engine 被逼依赖 adapter——而上面这张依赖图里两者是并列的终端，表里也没有这条边。

决定：把 `ms()` 放到 **`ui_ops/units.py`**（中立叶子，不依赖任何内部模块），engine 与 adapter 各自导入它。这样换算点仍然唯一，依赖图仍然是无环的，且两个层之间没有新增耦合。

**② 承认并约束「原生对象毛细管」。**

「engine 的公开 API 只接收与返回框架类型」与「adapter 必须拿到原生 `Page` / `Locator` 才能组合 frame 链」直接冲突，两者都无法让步（前者是可测性的基础，后者是可行性前提）。

决定：保留 **两个** 具名毛细管 `PageHandle.raw` 与 `Context.raw`，并在 docstring 里写明「仅供 `adapter` 使用，上层不得触碰」；`verify` 走鸭子协议 `_expect_target() -> (kind, raw, meta)`，因此不需要依赖 engine 或 ui 的具体类型。

规则改为可核查的形态：**原生对象只能通过 `raw` 这一个名字泄漏，且不允许出现第三个。**

**③ 补一条实测事实：同步 API 只在「引擎调用」期间派发事件。**

Phase 2 的实测（见 `base/ui_ops/PHASE2_FINDINGS.md` 第零节）推翻了「用 `time.sleep` 轮询就能看到新标签」的直觉：纯 Python 睡眠期间引擎事件**永远不会到达**——`page.url` / `page.is_closed()` / `context.pages` 都是客户端侧的**本地属性读**，不驱动事件派发。因此「泵一次」必须是一次真实的协议往返（`page.title()` / `page.evaluate()` / `page.wait_for_timeout(0)` / `context.cookies()`）。

这条事实是 `Scope._pump()` 与 `Context.pump()` 存在的理由，也解释了为什么 `settle` 的谓词求值前**框架要自己补一次往返**（见 [03-core-concepts.md](03-core-concepts.md) 第二节的「派发窗口」）。

---

## 三、模块清单

### engine/

| 模块 | 职责 | 预估规模 |
|---|---:|---:|
| `options.py` | 纯数据配置：`EngineOptions`、`ContextOptions`、`Timeouts`（全部 frozen dataclass，支持 `fork(**overrides)`） | ~150 |
| `assembly.py` | 配置 → 引擎参数：显式映射 + `inspect.signature` 白名单校验 + 空值语义 | ~120 |
| `stack.py` | `ResourceStack`：登记即拥有，按 owner 分层释放，逆序、幂等、异常隔离 | ~60 |
| `strategies.py` | 四种连接策略：`LocalLaunch` / `CdpConnect` / `WsConnect` / `PersistentLaunch`，带 `owns_browser` 所有权标记 | ~150 |
| `engine.py` | `Engine` 门面：策略选择、启动重试、版本检查、浏览器生命周期 | ~170 |
| `context.py` | `Context` 句柄：创建/关闭、能力挂载点、事件源、视频产物读取 | ~130 |
| `page.py` | `PageHandle`：创建/关闭/激活、frame 作用域链、截图原语 | ~130 |
| `events.py` | 框架事件类型：`PageOpened` / `DownloadStarted` / `DialogOpened` / `RequestFailed` | ~90 |
| `compat.py` | 验证过的版本区间 + 差异垫片（默认为空，遇到才加） | ~20 起 |
| **小计** | | **~1020** |

### adapter/

| 模块 | 职责 | 预估规模 |
|---|---:|---:|
| `locator.py` | 定位表达式 → 引擎 Locator：strict 策略、frame 链解析、元数据 | ~140 |
| `actions.py` | 操作原语：全包唯一调用 `click` / `fill` / `press` / … 的地方 | ~250 |
| `waits.py` | 等待原语：唯一调用 `wait_for_*` / `expect_*` 的地方 | ~150 |
| `expectations.py` | 断言原语：唯一调用 Playwright `expect()` 的地方 | ~120 |
| `translate.py` | 异常翻译、上下文富化、耗时计量、`ms()` 唯一换算点 | ~130 |
| **小计** | | **~790** |

> **上表是设计期的划分与规模预估。落地后的实测（2026-09）：**
>
> | | 设计预估 | 实际 |
> |---|---:|---:|
> | `engine/` | ~1020 行 / 9 个模块 | **4827 行 / 16 个模块** |
> | `adapter/` | ~790 行 / 5 个模块 | **1368 行 / 5 个模块** |
> | **合计** | ~1810 行 | **6195 行** |
>
> 差异来自三处，**都不是当初能预见的**：
>
> 1. **启动与反检测（+1600 行）**：`profile` / `policy` / `backend` / `screen` / `probe`。来自 09-13 / 09-14 两轮调研，完整论证见 [07-launch-profiles.md](07-launch-profiles.md)（决策 C1–C12）——写本文时这部分**还不存在**。
> 2. **能力与句柄（+332 行）**：`capabilities` / `handles`。
> 3. **原模块比预估大得多**：`context.py` 预估 ~130 → 实际 **728**；`compat.py` 预估 ~20 → 实际 **300**。当初按「薄包装」估的，落地时才发现事件源、能力挂载、CDP 兜底、视频产物都归在 context 里。
>
> **权威模块清单以 [02-target-architecture.md](02-target-architecture.md) 第四节为准**；本节保留设计期的划分与预估，用于对照当初的判断。

> **关于规模的诚实说明（设计期原文 + 落地修正）**：当初预计这一层约 1900 行，比旧包的 `browser_config`(179) + `browser_launcher`(635) = 814 行更大。**因为现在有 13 个文件在绕过引擎层直接碰 Playwright，那些代码本来就存在，只是散落着。** 收口不是减少代码，是让代码集中且各归其位。
>
> 落地后实际是 **6195 行**——上面那句判断仍然成立（收口≠更少），但「约 1900」低估了 3 倍多，主因是第 1 条那批当时还不存在的需求。

---

## 四、八个关键设计决策

### 决策 1：连接策略必须显式建模，因为它有真实的不对称

当前只有 `browser_type.launch()` 一种模式。实际会需要四种，而它们**返回的对象结构不同**：

```python
class OpenResult(NamedTuple):
    """统一开启结果：持久化模式下拿不到独立的 browser，这个不对称必须显式建模"""
    browser: Optional[PWBrowser]
    context: Optional[PWContext]
    owns_browser: bool          # 谁开的谁关：连上去的浏览器不该由我们关


class LaunchStrategy(Protocol):
    def open(self, pw, opts: EngineOptions, stack: ResourceStack) -> OpenResult: ...


class LocalLaunch:
    """本地启动：browser + 可选 context，我们拥有 browser"""
    def open(self, pw, opts, stack):
        browser = stack.open(lambda: pw[opts.browser].launch(**Assembly.launch(opts)),
                             owner="engine")
        return OpenResult(browser, None, owns_browser=True)


class CdpConnect:
    """连到已运行的浏览器（调试 / 复用登录态）：browser 不是我们起的，不该我们关"""
    def open(self, pw, opts, stack):
        browser = stack.open(lambda: pw.chromium.connect_over_cdp(opts.endpoint),
                             owner="engine")
        return OpenResult(browser, None, owns_browser=False)


class PersistentLaunch:
    """持久化用户目录：返回的是 context，browser 不可达（Playwright 既定行为）"""
    def open(self, pw, opts, stack):
        ctx = stack.open(
            lambda: pw[opts.browser].launch_persistent_context(
                opts.user_data_dir, **Assembly.context(opts)),
            owner="engine")
        return OpenResult(browser=None, context=ctx, owns_browser=False)


STRATEGIES = {
    "launch":     LocalLaunch,
    "cdp":        CdpConnect,
    "ws":         WsConnect,
    "persistent": PersistentLaunch,
}
```

**`owns_browser` 是当前设计完全没有的概念**：`stop()` 无条件关浏览器，如果用 CDP 连到用户自己开的浏览器，会把用户的浏览器一起关掉。

这也解释了为什么当初那个 `IsolationConfig` 接不上——**它想表达的「持久化用户目录」是一种连接策略，不是一组配置字段**。策略没被建模，字段自然无处安放。

**四种策略的能力矩阵**（Phase 2 实测补齐——原设计缺这一列）：

| 策略 | `browser` | `context` | `owns_browser` | 一个 Engine 下能否挂多个 Scope |
|---|---|---|---|---|
| `launch` | 有 | 无（自建） | `True` | ✅ 可以，每个 Scope 一个 context |
| `cdp` | 有（连上的） | 无（自建） | `False` | ✅ 可以 |
| `ws` | 有（连上的） | 无（自建） | `False` | ✅ 可以 |
| `persistent` | **不可达** | 有（且**唯一**） | `False` | ❌ **不行**——引擎限制 |

**`owns_browser` 的准确语义**（原文档没写完整，容易被读反）：

> 它表达的是「**是否存在一个我们拥有的 `browser` 对象**」，**不是**「浏览器进程是不是我们启动的」。

`persistent` 模式最容易读错：`browser=None` 且 `owns_browser=False`，但**浏览器进程确实是我们启动的**。所有权由 context 承担——`context.close()` 会连浏览器进程一起收掉。若按「不拥有就不关」的字面意思执行，持久化模式会**留下一个孤儿浏览器进程**。`Engine.shutdown()` 对「我们启动过进程」的判定**包含**持久化模式，因此宽限期照等。

**`persistent` 与「多 Scope」直接冲突**：`launch_persistent_context` 只能产出一个 context（持久化上下文就是浏览器本身）。本实现让第二次 `new_context()` **明确报错**（而不是让两个 scope 悄悄共享一个 context——那会静默丢掉隔离），带覆盖参数调用也报错（context 已建好，改配置等于假装生效）。

### 决策 2：释放责任按所有权分层，绝不跨层代管

当前 `BrowserLauncher.stop()` 会关掉所有 context **再**关 browser，而 `managed_context.__exit__` 又自己关一次 context——**同一个资源被两个 owner 管**。这正是探针测到「无 id 连续 `create_context()` 会产生无人持有的 context」的根源。

```python
class ResourceStack:
    """登记即拥有；每个资源只有一个 owner；按 owner 分层释放"""

    def __init__(self):
        self._items: List[Tuple[str, Any]] = []

    def open(self, factory, *, owner: str):
        obj = factory()
        self._items.append((owner, obj))
        return obj

    def close_own(self, owner: str) -> None:
        """只释放 owner 名下全部资源，逆序，不碰别人的

        注意：这里**不能**写成「只弹出栈顶连续属于该 owner 的那一段」。
        那样在嵌套场景下成立，但在**交错**场景下会静默什么都不做——
        [ctxA(engine), pageA(scope#1), ctxB(engine), pageB(scope#2)] 里
        关 scope#1 时栈顶是 scope#2 的资源，while 一次都不进。
        而「一个 Engine 下有两个 Scope」（多身份 / 多 context）是常态。
        """
        targets = [(o, x) for o, x in self._items if o == owner]
        if not targets:
            return
        self._items = [(o, x) for o, x in self._items if o != owner]
        for _, obj in reversed(targets):
            self._release(obj)          # 异常隔离：单个失败不中断其余

    def close_all(self) -> None:
        while self._items:
            _, obj = self._items.pop()
            self._release(obj)

    def _release(self, obj) -> None:
        try:
            obj.close()
        except Exception as e:
            log.warning(f"释放 {obj!r} 失败（已忽略）: {e}")
```

**层次与 owner 划分**（**owner 必须实例唯一**——Phase 2 实测修正）：

| owner | 持有资源 | 释放者 |
|---|---|---|
| `engine#N` | Playwright 引擎（Driver）、Browser | `Engine.shutdown()` |
| `scope#N` | BrowserContext、Page、额外 page | `Scope.__exit__` |
| `capability` | tracing、CDP session | 各自的 `with` 块 |

> **「层名」与「owner」是两件事**（Phase 2 实测）：`Engine.LAYER = "engine"` 是**层名**，只用于日志与告警文案；`Engine.owner == "engine#1"` 才是 owner（类属性计数器生成，**实例唯一**）。
>
> 为什么不能图省事写 `owner="scope"`：一个 Engine 下可以有多个 Scope（多身份 / 多 context），那样一次 `close_own` 会关掉**所有** scope 的资源。每个 Context 拿到的必须是 `owner=f"scope#{n}"`。

谁都不会替对方关东西，也就不会出现「关两次」或「漏关」。

### 决策 3：参数装配 = 显式映射 + 白名单校验 + 空值语义

当前 `get_launch_args()` 用 `dataclasses.fields()` 反射，把所有非空字段直接展开为 kwargs。后果有两个：加一个非 Playwright 字段会在**运行时**抛 `TypeError`；空 list/dict 被静默丢弃（`viewport={}` 会退回浏览器默认的 1280×720，与配置里写的 1920×960 不符，且无任何提示）。

```python
class Assembly:
    """显式映射：配置字段名 ≠ Playwright 参数名的地方必须写出来"""

    _LAUNCH = {"headless": "headless", "slow_mo": "slow_mo", "args": "args",
               "channel": "channel", "downloads_path": "downloads_path",
               "executable_path": "executable_path", "proxy": "proxy",
               "chromium_sandbox": "chromium_sandbox", "env": "env"}

    _CONTEXT = {"viewport": "viewport", "locale": "locale", "timezone_id": "timezone_id",
                "user_agent": "user_agent", "is_mobile": "is_mobile", "has_touch": "has_touch",
                "ignore_https_errors": "ignore_https_errors", "bypass_csp": "bypass_csp",
                "permissions": "permissions", "extra_http_headers": "extra_http_headers",
                "accept_downloads": "accept_downloads", "offline": "offline"}

    @classmethod
    def launch(cls, o: EngineOptions) -> dict:
        return cls._validated(cls._LAUNCH, o, BrowserType.launch)

    @classmethod
    def context(cls, o: EngineOptions) -> dict:
        return cls._validated(cls._CONTEXT, o, Browser.new_context)

    @staticmethod
    def _validated(mapping, opts, engine_api) -> dict:
        raw = {pw: getattr(opts, attr) for pw, attr in mapping.items()}
        allowed = set(inspect.signature(engine_api).parameters)
        if unknown := set(raw) - allowed:
            raise ConfigError(f"{sorted(unknown)} 不是 {engine_api.__qualname__} 支持的参数")
        # 空值语义显式：None = 不设置（用引擎默认）；空容器 = 显式传空，不丢弃
        return {k: v for k, v in raw.items() if v is not None}
```

### 决策 4：超时与单位必须有单一事实源

当前包里**秒和毫秒是混用的**，这是真实存在的陷阱：

| 位置 | 单位 | 默认值 |
|---|---|---|
| `ElementAction.rtime(timeout=15)` | 秒 → 毫秒 | 15 |
| `PageWait.rtime(timeout=15)` | 秒 → 毫秒 | 15 |
| `PageOps.rtime(timeout=15)` | 秒 → 毫秒 | 15 |
| `PageApi.rtime(timeout=15)` | 秒 → 毫秒 | 15 |
| `PageIframe.wait_for_frame(timeout=30000)` | **直接是毫秒** | 30000 |

同一个包、同一个语义、两种单位。调用方按秒传 `page.iframe.wait_for_frame(sel, timeout=15)` 会得到 **15 毫秒**。

```python
@dataclass(frozen=True)
class Timeouts:
    """全框架唯一的时间事实源，单位统一为秒；只在 adapter 边界换算一次"""
    launch: float = 30.0
    connect: float = 30.0
    context: float = 30.0
    navigation: float = 30.0
    action: float = 15.0          # 替代现在四处重复的 rtime 默认值 15
    expectation: float = 15.0
    event: float = 120.0          # 业务事件（等一个接口返回）
    download: float = 30.0
    shutdown_grace: float = 2.0   # 现在硬编码在 stop() 里的 sleep

# adapter/translate.py —— 唯一换算点
def ms(seconds: float) -> int:
    return int(seconds * 1000)
```

> **落地时的四处界定（Phase 2 实测）**：
>
> * **`download` 是「等下载开始」的超时**（`Context.expect(DownloadStarted, timeout=...)`），**不是** `DownloadHandle.path()` 的超时——实测引擎签名 `Download.path() -> Path` 自己会等到下载完成、**不接受超时参数**。框架**没有伪造**一个引擎不支持的参数，这正是「空值与默认值语义不许猜」的同一条原则。
> * **`shutdown_grace` 默认 2 秒是每一轮 `shutdown()` 都要付的税**。本实现的界定：**只有「我们真的启动过浏览器进程」时才等**（连别人的浏览器白等没意义）。单测场景应 `fork` 成 0（Phase 5 的 pytest 插件已处理）。
> * 实际落地是 **10 项**，比上表多一项 `poll`——它是 `settle` 的**轮询间隔**，**是间隔不是超时**，所以单独列出。
> * `Timeouts.__post_init__` **在装配期拒绝负值**：负超时到引擎层会变成「立刻超时」，排查成本极高。

**配置不可变**：所有 options 用 `frozen=True` + `dataclasses.replace` 派生，替代当前 `managed_context` 临时改写 `self.video_config` 再于 `finally` 还原的做法（同一 launcher 嵌套或并发调用时配置会串味）。

```python
@dataclass(frozen=True)
class EngineOptions:
    timeouts: Timeouts = Timeouts()
    ...
    def fork(self, **overrides) -> "EngineOptions":
        return replace(self, **overrides)
```

### 决策 5：异常层次要能区分「没找到」和「找到多个」

这是相较当前最大的语义升级。当前所有失败都表现为「Playwright 超时」，因为 `.first` 把「匹配到多个」这个信息**主动丢掉了**。

```python
class FrameworkError(Exception): ...
class ConfigError(FrameworkError): ...                       # 装配 / 配置错误
class EngineError(FrameworkError): ...                       # 启动 / 连接失败
class ScopeError(FrameworkError): ...                        # 无存活页面等

class TargetError(FrameworkError):
    def __init__(self, msg, *, selector, matches, url, frame_chain):
        super().__init__(msg)
        self.selector, self.matches = selector, matches
        self.url, self.frame_chain = url, frame_chain

class TargetNotMatched(TargetError): ...                     # 匹配到 0 个
class TargetAmbiguous(TargetError): ...                      # ★ 匹配到多个，strict 失败

class ActionError(FrameworkError): ...
class TargetNotActionable(ActionError): ...                  # 被遮挡 / 不可见 / 不可点
class TimeoutExceeded(FrameworkError): ...
class ExpectationError(FrameworkError):
    evidence = None                                          # 断言失败可携带证据包
```

翻译实现——**保留原始异常（`__cause__`），不用 `type(e)(msg)` 重建**（当前 `handle_element_error` 的重建手法会丢掉 Playwright 异常的子类属性）：

```python
def translate(err: Exception, ctx: OpContext) -> FrameworkError:
    if isinstance(err, PWTimeout):
        if ctx.matches == 0:
            return TargetNotMatched(f"未匹配到元素: {ctx.selector}", **ctx.as_dict()) from err
        return TimeoutExceeded(f"超时 {ctx.timeout}s: {ctx.action} on {ctx.selector}",
                               **ctx.as_dict()) from err
    if isinstance(err, PWError):
        if "intercepts pointer events" in str(err):
            return TargetNotActionable(f"元素被遮挡: {ctx.selector}", **ctx.as_dict()) from err
        return ActionError(str(err), **ctx.as_dict()) from err
    return err
```

### 决策 6：引擎事件归一化，上层不必认识 Playwright 的类型

`新标签`、`下载`、`弹窗` 这些事件，现在业务层只能直接用 `context.on("page", ...)` / `expect_page`，于是业务代码必须懂 Playwright。engine 把它们归一化：

```python
@dataclass(frozen=True)
class PageOpened:      page: PageHandle
@dataclass(frozen=True)
class DownloadStarted: download: DownloadHandle
@dataclass(frozen=True)
class DialogOpened:    dialog: DialogHandle
@dataclass(frozen=True)
class RequestFailed:   url: str; method: str; failure: str

# Context.on(PageOpened, handler) / Context.expect(PageOpened, action=lambda: ...)
```

**归一化的边界**：事件**类型**归一化，事件的**策略**不归一化。例如「新标签出现后是否自动成为当前页」是 `scope` 的策略，engine 只负责把 `PageOpened` 事件交付出去。

**两条落地时补的规则（Phase 2 实测，原文档没定义）**：

* **`Context.expect` 对「页面级」事件必须知道等哪一页。** `PageOpened` 是 context 级事件，不需要页面；但 `DownloadStarted` / `DialogOpened` / `RequestFailed` 是**页面级**的，必须有一页作为监听对象——而第七节又明确「引擎层不许引入『当前页』概念」。本实现的取舍（**需要评审**）：只有一个存活页面时可以省略 `page`；**有多个存活页面时必须显式指定**，否则报 `EngineError`（消息里写明理由）；一个页面都没有时是另一种明确的失败。「只有一个就自动用它」不维护状态、只是消歧；若评审认为连这个都不该有，改成「永远必须显式指定」只有一行代码的距离。
* **事件处理器抛异常时：记 warning（带完整堆栈）并继续投递给其余处理器。** 理由是处理器运行在引擎的**事件派发路径**上，让异常穿出去会打断派发——后续事件全部丢失，而且报错点离真正原因很远。另一种设计是「缓存起来，在下一次引擎调用时抛出」，本阶段选了前者。回归见 `test_context_event_handler_exception_does_not_break_engine`。

### 决策 7：frame 是作用域链的一段，不是一种「元素类型」

当前 `PageIframe` 与 `PageElement` 的类型标注是矛盾的（`Page.element(iframe: Optional[PageIframe])` 传下去的却是 `FrameLocator`）。在 adapter 层把 frame 建模为 resolver 链上的可组合片段：

```python
FrameChain = Sequence[str]        # ["#ibm-iframe", "iframe[src*='file_release']"]

# adapter/locator.py
def resolve(page: PWPage, chain: FrameChain, selector: str) -> PWLocator:
    root = page
    for sel in chain:
        root = root.frame_locator(sel)
    return root.locator(selector)
```

`ui` 层的 `el.frame(sel)` 就是往链上追加一段——**一条链，一个概念，类型自然一致**。

### 决策 8：录制三件套的归属各不相同

当前 `RecordingManager` 698 行把三件生命周期完全不同的事揉在一起：

| 能力 | 本质 | 引擎层提供什么 | 谁决定何时用 |
|---|---|---|---|
| **Trace** | context 上的一个开/关**能力** | `Context.tracing.start()` / `.stop(path)` 的薄包装 | `evidence`：按 `retain-on-failure` 等策略决定 |
| **Video** | context 的创建**选项** + 关闭后可读的**产物** | `ContextOptions.record_video_dir`；`Context.video_artifacts()` 返回关闭后的文件路径 | `evidence`：决定是否附加到报告 |
| **Screenshot** | page 上的一个**操作** | `PageHandle.screenshot()` 原语 | `evidence`：失败时在**失败的那一页**采集 |

**698 行里有约 500 行属于证据层而不是引擎层**——目录管理、文件锁等待、线程池重命名、Base64 内嵌 HTML、报告附件。这些全部迁到 `evidence/`。

---

## 五、接口契约：谁用谁

| 上层模块 | 只用 engine 的 | 只用 adapter 的 | 绝不允许 |
|---|---|---|---|
| `scope` | `Engine.start` / `shutdown`、`Context.new_page` / `close` / `on` / `expect`、`PageHandle.activate` | — | 碰 Playwright 类型；决定录制策略 |
| `ui` | `Context` 的当前页解析 | `locator.resolve`、`actions.*` | 直接 import playwright；自己抓异常 |
| `verify` | — | `expectations.*`、`translate`、`ms()` | 把断言逻辑放进引擎层 |
| `evidence` | `Context.tracing`、`Context.video_artifacts`、`PageHandle.screenshot` | — | 在引擎层决定何时录 |

**engine 的公开 API 只接收与返回框架类型**（`EngineOptions`、`ContextOptions`、`ScopeHandle`、`PageHandle`、`Timeouts`），Playwright 对象只在 engine 内部流转。这条约束带来一个直接好处：**引擎层可以在没有真实浏览器的情况下被单元测试**——用测试替身替换 Playwright 对象，验证装配逻辑、释放顺序、重试行为。

---

## 六、如何验证这一层是对的

边界写在文档里 100% 会腐烂，必须变成可执行的测试：

```python
# tests/test_architecture.py

def test_only_engine_and_adapter_touch_playwright():
    """收口规则：其他任何模块都不许直接 import playwright"""
    allowed = {"engine", "adapter"}
    offenders = [
        str(f.relative_to(PKG)) for f in PKG.rglob("*.py")
        if f.parts[1] not in allowed and "playwright" in f.read_text(encoding="utf-8")
    ]
    assert not offenders, f"这些文件绕过了引擎层: {offenders}"


def test_no_module_level_mutable_state():
    """全包不许有模块级可变全局（现在 logger.LOGGER 与 _global_recording_manager 都是）"""
    ...


def test_engine_public_api_is_mockable():
    """Engine / Context / PageHandle 的公开方法只接收与返回框架类型，便于无浏览器单测"""
    ...


def test_resource_close_order_is_reverse_of_open():
    """资源释放顺序必须是创建顺序的逆序，且单个失败不影响其余"""
    ...
```

**第一条测试现在跑必然失败**（13 个文件违反）——这正是它有价值的地方：**它把「重构进度」变成了可度量的数字**，而不是靠人判断「感觉收口得差不多了」。

---

## 七、这一层明确不做什么

| # | 不做 | 理由 |
|---|---|---|
| 1 | **多引擎抽象**（`IEngine` 接口，为将来换 Selenium / async 做准备） | 当前只有一个引擎，抽象成本立刻付、收益是想象的。收口已足够：真要换，改动面限定在约 1900 行内 |
| 2 | **async 双实现** | 同步一份足够。双实现意味着每个原语维护两套语义，而 UI 自动化的并发收益远小于进程级并行（xdist） |
| 3 | **通用操作管线 / 中间件链** | `translate.py` 是薄的翻译+计量函数集，不是可插拔策略引擎。管线会隐藏控制流、加深调用栈，收益可用更简单的方式获得 |
| 4 | **无后置条件的盲目重试** | 「点了没反应就再点一次」等于 sleep 的变体，只会让失败变慢并掩盖真实问题。**但「带后置条件的动作重试」必须做**（见下方修正说明），因为业务层已手写 8 处 |
| 4b | 自己实现「动作前可点性」重试 | Playwright 的 actionability 检查已覆盖「元素能不能点」，重复实现没有收益。我们要补的是它**不覆盖**的那一半：「点了有没有生效」 |
| 5 | **把录制、报告、目录管理放进这层** | 那是 `evidence` 的职责，也是当前 698 行 `RecordingManager` 的病根 |
| 6 | **在引擎层引入「当前页」概念** | 谁是当前页是 `scope` 的语义。引擎只提供「创建页 / 关闭页 / 激活页」三个原语。很多框架就是在此处混淆，被迫在引擎层维护一份全局状态 |
| 7 | **selector 表达式 DSL** | 定位器用 Playwright 原生选择器即可；额外 DSL 会增加学习成本与转换层，且失去官方文档的可迁移性 |

### 修正说明：第 4 条曾经是错的

本文档早期版本写的是「**元素操作不做自动重试**，因为 Playwright 的 actionability 与自动等待已覆盖」。**这个前提不成立**，实测证据：

**证据一：业务层已手写 8 处重试，3 种写法，散落在 4 个 POM 文件里**

| 位置 | 写法 | 在做什么 |
|---|---|---|
| `exchange_dialog_page.py:156` | `for _ in range(6)` + 条件 break | 点「确定」直到弹窗关闭 |
| `create_link_dialog_page.py:340` | `for _ in range(3)` + try/except | 点引导弹窗直到不可见 |
| `create_link_dialog_page.py:654` | `for _ in range(10)` | 重复动作直到状态达成 |
| `mixshare_page.py:289` | `for _ in range(3)` | 同上 |
| `exchange_dialog_page.py:95` / `:134` | `while time.time()-start < 15` | 填接收者直到输入框值生效 |
| `file_space.py:916` | `while time.time()-start <= timeout` | 轮询直到条件成立 |
| `file_space.py:758` | `for attempt in range(3)` + try/except + finally | 整段 5 步搜索流程重试 |

**证据二：`wait.timeout` 中约 40%（139/348）的下一行就是另一个交互动作**，其中 `点击 → sleep → 点击` 组合 94 处（27%）。这些 sleep 的作用是**保护紧接着的那次点击不落空**——简单删掉会让用例从「慢但偶尔能过」变成「快但经常失败」。

**证据三：Playwright 覆盖的是另一半问题**

| | Playwright actionability | 我们缺的 |
|---|---|---|
| 失败形态 | 元素不可见/被遮挡/未启用/移动中 → **抛异常** | 元素可见可点、点击成功派发 → **应用静默无反应** |
| 时机 | **动作前**的检查 | **动作后**的验证 |
| 根因 | 元素未就绪 | JS 尚未就绪 / 节点被前端重渲染替换 / loading mask 吞掉事件 / 异步未返回 |
| 能否自动检测 | 能 | **不能**（Playwright 认为点击成功了） |

**结论**：这两者互补，不能互相替代。框架必须提供**带后置条件的动作重试**，否则迁移 `wait.timeout` 时会失去现有的稳定性保障。

```python
# 现在：4 个文件各写各的，共 8 处
for _ in range(6):
    if dialog.is_visible():
        confirm.click()
        self.wait.timeout(0.5)
    else:
        break

# 新框架
scope.retry(confirm.click, until=dialog.is_hidden, attempts=6)
```

**六个必须显式处理的设计点**（完整签名、形态取舍与反例清单见 [03-core-concepts.md](03-core-concepts.md) 第二节「重试与 click 如何配合」）：

| # | 设计点 | 要求 |
|---|---|---|
| 1 | **后置条件必填** | 没有 `until` 的重试是盲目重试，API 上不允许省略。`until` 可直接接收 Element 的瞬时判定方法（`dialog.is_hidden`），不必包 lambda |
| 2 | **幂等性由调用方声明** | 展开菜单 / 切换 tab / 勾选框 / 排序 → 可重试；**提交 / 删除 / 发送 / 创建 → 重试等于重复提交**。因此**不设隐式自动重试**，必须显式调用 |
| 3 | **先判后做** | 条件已成立时动作执行 0 次，与那 8 处手写循环一致，且不会多执行一次动作 |
| 4 | **异常白名单要窄** | 只重试 `TargetDetached` / `TargetNotActionable` 这类瞬时异常。**`TimeoutExceeded` 立即抛出**（动作超时说明元素真的不可点，再试 5 次只是把 15 秒变成 90 秒）；**`TypeError` 之类也立即抛出**（否则参数写错的 bug 被掩盖 3 秒才暴露）。扩大范围用 `on_error=` 显式声明 |
| 5 | **记录尝试轨迹** | 每次尝试的后置条件结果进证据包，失败时能看出「点了 6 次，弹窗始终可见」——这是手写循环给不出的诊断；成功时标注「第 N 次才生效」，让高频重试暴露出来 |
| 6 | **与既有出口分工清晰** | `check` 只断言不重试；`settle` 只等不做动作；`retry` 做动作+验结果+没结果再做；`pause` 是最后手段 |
| 7 | **只包单个动作，不包流程** | 包住多步流程时失败点无法定位（`file_space.py:758` 的 `except Exception` 就是反例） |

**不做动作级糖**：不为 `click` / `fill` / `press` 各配一个 `*_until` 变体，也不把 `until` 做成动作方法的参数。理由是那 8 处手写重试的条件**引用的是别的元素**（「点确定」的条件是「弹窗消失」），所以重试的载体天然是**动作**而非元素；配糖会让 API 数量翻倍，还会把「加个重试」变成零成本的下意识动作——而实际有一半场景（提交类）根本不该加。

**`desc` 可选，而 `pause`/`settle` 的说明必填**：后两者是「坏味道」，需要使用者交代理由；`retry` 是鼓励的用法，给好路径加摩擦只会把人推回 `wait.timeout`。`desc` 省略时尽量从 action / until 的 Element 元数据自动推导，推导不出则退化为主调用的 `file:line`。

**与四个等待出口的关系**：

| sleep 的原始形态 | 实测数量 | 替换方式 |
|---|---:|---|
| `点击 → sleep → 点击` | 94 | `retry(action, until=...)`，或把第二次点击改成「等第一个动作的可见结果」 |
| `点击 → sleep → 报告` | 44 | 报告描述常已写出意图，改成 `check(...)` |
| `点击 → sleep → 读取/判定` | 24 | `check(...)` 或 `settle(...)` |
| 其余 | 186 | 逐处判断 |

---

## 八、设计原则总结

> **收口**：只有两个目录能碰引擎，其余全部通过原语。
> **所有权**：每个资源只有一个 owner，释放按层逆序，不代管别人的东西。
> **只做机械动作**：任何「什么时候做」的问题都不在这层。
