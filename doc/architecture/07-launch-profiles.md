# 07 · 启动档位与外部浏览器接入设计

**本文的定位**: 这一篇描述的是 **Browser Runtime 层** ——
「浏览器**从哪里来、是谁的、怎么连、谁销毁、worker 怎么隔离**」。

**它不是「Playwright Framework」那一层**。`04` 篇定义的 `engine/` 与 `adapter/`
从一开始就是这个定位，本文只是把它**第一次显式说清楚**，
并补上官方 `pytest-playwright` 没有提供的那部分能力（见 §十二）。

**目的**: 定义「浏览器**怎么起**」这件事的一等抽象。解决四类真实场景：Playwright 自带浏览器、本机安装的品牌浏览器、容器里的浏览器、反爬浏览器；以及「连接一个**已经开着**的浏览器」。

**现状**: `EngineOptions` 有一组**正交**字段（`strategy` / `channel` / `executable_path` / `args` / `endpoint` / `user_data_dir`），四种连接策略**全部实现且经过测试**，但 `pytest_plugin` 只把它们中的 5 个字段接到了 CLI。结果是「反爬浏览器」「容器浏览器」「已开着的浏览器」这三类场景**只能用 Python 写死**。

**本文补充** [04-engine-layer.md](04-engine-layer.md) 的决策 1（连接策略）与决策 3（参数装配），**不推翻它们**。

**适用范围**: `base/ui_ops/ui_ops/engine/`、`base/ui_ops/ui_ops/pytest_plugin/`（包；同名 `pytest_plugin.py` 只是兼容外观）

**最后更新**: 2026-09-13

**状态**: **已评审通过**（2026-09-12）。争议点已由决策者确认，见 §0。

---

## 零、已确认的决策（不得回退）

本文有以下**参考实现之间互相矛盾、或与参考实现相反**的取舍。
它们已单独提出并获得确认，**不再是待定项**：

| # | 决策 | 参考实现怎么做 | 我们怎么做 | 确认理由 |
|---|---|---|---|---|
| **C1** | `stealth` 走 **`launch`** 而非 CDP | `dsh-web-keyless` 走 CDP + 外部进程 | **`launch`，且启动者必须是我们的驱动** | 它走 CDP 是因为**零依赖**（Node 插件无 Playwright）。我们有 Playwright，可直接 launch。**实测已验证**（§2.7 / §3.1） |
| **C2** | `--fingerprint` seed **默认随机** | 固定 `52317`「便于复现」 | **默认真随机**；由 backend 提供，seed 进证据包 | 固定 seed 会让多 worker 指纹配置一致。**但注意：`--fingerprint` 在原始 Chromium 上完全无效**（§3.2 四组对照） |
| **C3** | `attached` 下**彻底跳过** context 清理 | 无对照物 | **整个跳过** | 清的是**用户正在用的浏览器**，会毁掉他的登录态（§4.4） |
| **C4** | **`docker` 禁止 `browser.contexts[0]`** | 无对照物 | **架构不变式，由测试守护** | 它被证明是**多条 CDP 连接共同写入的**，任何依赖都在竞态中（§5.3） |
| **C5** | **`args` 用三态**而非「覆盖」 | CodeceptJS 原样透传 | `None` 继承 / `()` 清空 / 非空追加 | 「覆盖」会让 `profile=stealth` 丢掉反爬语义（§2.6.1） |
| **C6** | **Policy 不由用户字段覆盖** | 无对照物 | Policy 是档位语义，**不参与 merge** | 否则 `attached` 可被配成可写，就不再是 `attached`（§2.6.2） |
| **C7** | **`ResourceTrust` 拆成两维** | `dsh-web-keyless` 无此概念 | `Ownership` + `Mutability` | 三值混了「谁拥有」与「能动多狠」两个维度（§2.3.1） |
| **C8** | **backend 是「启动输入提供者」，不是启动器** | CloakBrowser 提供自己的 `launch()` | **只用它的 `binary_info()` / `get_default_stealth_args()`，由我们的驱动 launch** | 它的 `launch()` 自己 `sync_playwright().start()`，与 `Engine` **抢同一个进程级驱动槽位**，五场景实测全败（§3.1） |
| **C9** | **禁用 `humanize`（拟人化交互层）** | CloakBrowser 的 `humanize=True` 是一等能力 | **显式非目标**；将来若必需，由**我们自己的 `adapter`** 实现 | 它会**改写 Playwright 的 `Locator` 类**，实测破坏四项契约，其中一项是**静默点错元素**（§3.3） |
| **C10** | **二进制是「会自己变」的外部资产：主动钉版本，而不是被动挨自动更新** | 它的 `ensure_binary()` 起后台线程查 PyPI 并可能下载新版，还会**改写版本标记** | **探测只用 `binary_info()`（纯读）；装配期比对 `CHROMIUM_VERSION`，不一致就下载「对应版本」**。并且「读」与「修」是**两个方法**（`binary_path` / `prepared_binary_path`） | 版本漂移会让实测前提（`146.0.7680.177.5`）静默失效；只读探测能**发现**却无法**修好**。详见 §3.4.3 与 §13.5 |
| **C11** | **反向铆钉：Playwright 必须**恰好**是实测那一版** | `cloakbrowser` 声明 `playwright>=1.40`（**上界敞开**）；而 `compat.py` 对超过已验证版本**只发 warning** | 上限从「warning」改为**硬失败**（含一条修复命令）；并把 **`(Playwright, Chromium)` 实测组合**记成一处可查的事实 | 被拖走后，「驱动 × 独立二进制」会在**无人报警**的情况下变成没验过的组合 —— 而回归不会自己跑（§13.6） |
| **C12** | **屏幕适应是「一次成对选择」，不是两个独立字段** | 旧包把窗口放在 `LaunchOptions.args`（`--start-maximized` 还被注释掉）、视口放在 `ContextConfig.viewport`，两边互不知情 | **预设 + 装配期互斥校验**：`fullscreen` / `window` / `fixed` / `native` 四个预设，每个都同时写出「窗口」与「视口」两半；默认组合 = **全屏 + 有头** | 实测：`viewport` + `--start-maximized` 同时给**不会报错**，只会得到 `inner=1920×960` 而 `outer=1011×1214` 的畸形窗口（**旧包那条「点击后占比变小又放大」就是这一行**）；`viewport` + `no_viewport` 同时给同理（§十五） |

**C1–C3 是初版确认的；C4–C7 来自后续两轮评审；C8–C10 来自第五轮评审。**
**C12 来自 R9（屏幕适应核对，2026-09-13）。**
共同点：**参考实现的做法在它的约束下是对的，直接照搬到我们的约束下会出错。**
C8/C9 更极端 —— **不是「照搬会出错」，而是「同一个进程里根本放不下」。**

**各轮评审的完整修订记录见 §十一** —— 其中包括**两处被实测推翻的错误论据**。

---

## 一、问题：为什么「再加几个字段」是错的

需求里有四类浏览器：

| 场景 | 想要的 |
|---|---|
| Playwright 自带 | 现状，不动 |
| 本机安装的 Chrome / Edge | 验真实品牌浏览器行为 |
| **容器里的浏览器** | **省资源**（一个容器跑多个用例，不必每个 worker 起一份） |
| **反爬浏览器** | 过 WAF / 指纹检测 |

如果按「加字段」的思路，会得到：

```
chromium_args / firefox_args / webkit_args / stealth_args / stealth_path /
stealth_seed / docker_endpoint / docker_port / attached_port / ...
```

**这条路的问题是**：这些字段**不正交**，且**互相约束**。
`docker_endpoint` 只在 `strategy="cdp"` 时有意义；`stealth_seed` 只在用反爬浏览器时有意义。
使用者要**同时记住 3~4 个字段的正确组合**才能配出一个能跑的档位——而组合错了，报错发生在**启动之后**。

**结论**：需要的不是更多字段，而是**一个能把「一组互相约束的字段」当成一个整体来选择的抽象**。

---

## 二、核心抽象：档位（Profile）

### 2.1 定义

> **档位（Profile）** = 一种「怎么获得浏览器」的**命名启动意图**。
> 它声明四件事：**怎么连**（strategy）、**给什么默认配置**（defaults）、
> **需要什么前置条件**（requires）、以及**这个资源有什么运行语义**（policy）。

```python
EngineOptions(
    ...
    profile: str = "playwright",     # ← 唯一新增字段
    # 下面这些既有字段全部保留，且可按 §2.6 的规则覆盖档位默认值
    strategy / channel / executable_path / args /
    endpoint / user_data_dir / ...
)
```

**「启动意图」这个词是关键**：档位不是「一堆默认值的打包」，
而是**使用者对「我要什么样的浏览器」的一次命名表达**。
`--po-profile=stealth` 比 `--po-executable-path=... --po-args="--fingerprint=..."` 更接近使用者真正想说的话。

### 2.2 四条铁律

| # | 铁律 | 理由 |
|---|---|---|
| 1 | **档位只提供默认语义；显式字段覆盖其「对应的」默认语义。但复合字段按自身 merge policy 解析，不得统一套用 scalar override 规则** | 见 §2.6 —— 「所有字段服从同一个 merge 算法」是错的 |
| 2 | **档位决定「怎么起」，不决定「起哪个页面」**（URL / Tab / 登录业务 / `storage_state` 业务语义 / 用例作用域都不归它） | 后者是 `Scope` / `View` 的事，与本层无关 |
| 3 | **档位与字段冲突时装配期报错，绝不静默** | 与 `Assembly` 现有纪律同源 |
| 4 | **未知档位 → 装配期 `ConfigError`** | 与 `strategy` 现有校验同源，不留到运行时 `KeyError` |

**铁律 1 的措辞是修订过的**：初版写的是「档位只给默认值，字段永远可覆盖」——
那句话对 scalar 成立，**对 `args` 是错的**（见 §2.6），
对 Policy 更是完全不适用（Policy 不是用户参数）。

### 2.3 `ProfilePolicy`：把运行语义建模成数据

**初版把 `attached` 的三条硬语义写在了散文里**（§4.4），没有说清「它们以什么形式存在」。
后果可以预见：实现时会散落成 `if profile.name == "attached": ...`，然后扩散。

**修正**：把运行语义提升为 `Profile` 的一等字段。

```python
@dataclass(frozen=True)
class ProfilePolicy:
    """档位的运行语义。与 defaults（配置值）严格分开。"""

    ownership: Ownership                 # 谁的资源 → 派生 owns_browser
    mutability: Mutability               # 我们能对它做多狠
    isolation: IsolationPolicy           # 隔离到什么粒度
    lifecycle: LifecyclePolicy           # 谁负责清理
```

**四条使用纪律**：

1. **Policy 不是用户参数** —— 使用者不通过 `EngineOptions` 字段覆盖它，
   它是档位语义的一部分；
2. **读取 Policy，而不是比较档位名**：
   ```python
   # ❌ 错：if profile.name == "attached": ...
   # ✅ 对：if policy.mutability is Mutability.READ_ONLY: ...
   ```
   这与本包既有纪律同源 —— `strategies.py` 的模块文档原话：
   「判据从代码里消失，而不是埋在一处容易被改坏的条件里」；
3. **声明与事实必须一致**（见 §2.3.1）；
4. **注册表放类属性**，不放模块级变量（见 §2.5）。

#### 2.3.1 `Ownership` 与 `Mutability` 是两个维度，不能合并

**这里有一个真实的设计陷阱**：`docker` 与 `attached` 都是
「不是我们起的浏览器」，很容易被合并成一个值。**但它们不是一回事。**

| 档位 | 是「谁的」 | 我们能做多狠 |
|---|---|---|
| `docker` | 不是我们的（基础设施的） | 可以关、可以清**我们建的** context |
| `attached` | 不是我们的 | **只读** —— 绝不关、绝不清 |

**所以必须两维**：

```python
class Ownership(Enum):
    """谁拥有这个浏览器资源？→ 决定谁负责调 close()。"""
    OURS = "ours"          # playwright / system / stealth
    EXTERNAL = "external"  # docker / grid / browserless / attached


class Mutability(Enum):
    """我们对它可以做多狠？→ 决定清理边界。"""
    FULL = "full"                  # 随便关、随便清
    CONTEXT_ONLY = "context_only"  # 只能动我们自己建的 context
    READ_ONLY = "read_only"        # 只读，绝不改
```

**两个维度都必要**（不是过度设计），反例都合理：

```
OURS + READ_ONLY      → 我们自己的浏览器，但这次不清理它（调试时保留现场）
EXTERNAL + FULL       → 不是我们起的，但可以关（一次性托管容器）
```

**这两种组合用任一单维度都表达不出来。**

**`owns_browser` 从 `Ownership` 派生**（保持单一事实源，不重复存储）：

```python
owns_browser = (policy.ownership is Ownership.OURS)
```

**三个问题各有其主**，不要混：

| 问题 | 由谁回答 |
|---|---|
| 谁负责调 `close()`？ | `owns_browser`（派生自 `Ownership`） |
| 关闭时清哪些 context？ | `Mutability` |
| 允许多少 worker？ | `IsolationPolicy` |

#### 2.3.2 声明与事实的一致性校验（**必须 fail-fast**）

`ResourceStack` 的「登记即拥有」依赖 `owns_browser`。
**若 Policy 声明与实际策略返回值不一致，会导致两类严重后果**：

* 声明 `OURS` 但实际 `owns_browser=False` → **漏登记 → 进程泄漏**
* 声明 `EXTERNAL` 但实际 `owns_browser=True` → **多登记 → 关掉用户的浏览器**

**因此必须在装配期校验**：

```python
# 在 Engine.open() 拿到 OpenResult 之后立即校验
if (policy.ownership is Ownership.OURS) != result.owns_browser:
    raise EngineError(
        f"档位 {profile.name} 声明 ownership={policy.ownership}，"
        f"但策略返回 owns_browser={result.owns_browser}；"
        f"这是框架实现缺陷，不是配置错误"
    )
```

**归为 `EngineError` 而非 `ConfigError`**：这是**框架 bug**，不是使用者写错了配置。

#### 2.3.3 `IsolationPolicy`：三层隔离单位

**三个层级的隔离是独立的问题**，不能用一个「隔离」二字带过：

```python
@dataclass(frozen=True)
class IsolationPolicy:
    browser: Literal["per_worker", "shared"]
    context: Literal["per_worker", "existing", "forbidden"]
    endpoint: Literal["per_worker", "shared", "none"]
```

| 档位 | browser | context | endpoint |
|---|---|---|---|
| `playwright` | `per_worker` | `per_worker` | `none` |
| `system` | `per_worker` | `per_worker` | `none` |
| `stealth` | `per_worker` | `per_worker` | `none` |
| `docker` | `shared` | **`per_worker`** | **`per_worker`** |
| `attached` | `shared` | **`existing`** | `shared` |

**`context` 为什么是三值而不是二值**：

* `per_worker` = **我们必须新建** —— 绝不用 default context；
* `existing` = **我们必须复用已有的那个** —— `attached` 要的就是用户正开着的浏览器；
* `forbidden` = 该档位下这个概念不适用。

**`docker` 与 `attached` 在这里恰好相反**，这是本设计最容易埋雷的地方：

```
docker:   default context 严禁碰   →  必须 new_context()
attached: default context 只能用   →  那正是用户要的浏览器
```

#### 2.3.4 `LifecyclePolicy`

```python
@dataclass(frozen=True)
class LifecyclePolicy:
    close_browser: bool       # 释放时是否调 browser.close()
    cleanup_context: bool     # 是否清理我们建的 context
    single_worker: bool       # 是否强制单 worker（attached 专用）
```

**注意 `cleanup_context` 与 `mutability` 的关系**：
`Mutability.READ_ONLY` **蕴含** `cleanup_context=False`。
**不要两处都写** —— 在 `__post_init__` 里校验一致性，让 `Mutability` 作源。

### 2.4 五个档位

| 档位 | 策略 | 默认二进制 | 默认参数 | 前置条件 | 场景 |
|---|---|---|---|---|---|
| `playwright` | `launch` | Playwright 自带 | 无 | 无 | **默认**，功能测试 |
| `system` | `launch` + `channel` | 系统 Chrome / Edge | 无 | 系统装了品牌浏览器 | 验真实浏览器行为 |
| `stealth` | **`launch`** + `executable_path` | CloakBrowser 二进制（由 `backend.binary_path()` 给出） | `--no-sandbox --fingerprint=<seed> --fingerprint-platform=windows` | **`binary_info()['installed']` 为真**（装配期校验，§3.4.6） | **反爬站** |
| `docker` | **`cdp`** | 容器里的 Chrome | 无 | `endpoint` 可达 | **将浏览器运行环境与 worker 解耦**（见 §5.6） |
| `attached` | **`cdp`** | **用户已开的浏览器** | 无 | `endpoint` 指向一个**带调试端口**的用户浏览器 | **接管手动打开的页面** |

### 2.5 注册表：必须是类属性或 tuple，不能是模块级 dict

```python
class Profiles:
    _TABLE: dict[str, Profile] = {...}      # ← 类属性，可变；只有 register 与测试快照碰它
    TABLE = MappingProxyType(_TABLE)        # ← 公开面：只读视图（赋值当场 TypeError）

    @classmethod
    def register(cls, item: Profile) -> Profile: ...   # ← 唯一扩展入口
```

> **实施约束（不遵守架构测试会红）**：
> `base/ui_ops/tests/test_architecture.py` 的 `_IMMUTABLE` 允许的模块级类型是
> `str / bytes / int / float / bool / complex / None / tuple / frozenset / range /
> ModuleType / FunctionType / BuiltinFunctionType / type`（**`MappingProxyType` 也在白名单里**）。
> **`dict` 不在其中** —— 模块级 `PROFILES = {...}` 会被判为「模块级可变容器」。
>
> 因此注册表**只能是**：类属性（推荐——`Profiles` / `Backends` / `Screens` / `EventBindings` /
> `Strategies` 五张表现在都是这个形状），或模块级 **tuple of frozen dataclass**
> （`tuple` 在允许清单内）。
>
> **公开面是只读视图**（2026-09-25 起）：对外 `TABLE` 是 `MappingProxyType`——
> 赋值 / 删除当场 `TypeError`；扩展一律走 `register()`（重名 `ConfigError`，
> 档位那套构造期自检在**登记那一刻**生效）。「可注册、不可改写」由类型保证，不靠自觉。

### 2.6 展开规则：**不是统一的 merge 算法**

**这是本设计最容易搞错的一处。** 「档位给默认值、字段覆盖」这句话
对 scalar 成立，**但套用到所有字段会出两类错误**。

**三类字段，三套规则**：

| 类别 | 字段 | 规则 |
|---|---|---|
| **scalar** | `channel` / `endpoint` / `executable_path` / `headless` / `slow_mo_ms` … | **覆盖**：显式值 > 档位默认值 |
| **`args`** | 仅此一个 | **三态**（见下表） |
| **Policy** | `ownership` / `mutability` / `isolation` / `lifecycle` | **不参与 merge** —— 不是用户参数，是档位语义 |

#### 2.6.1 `args` 的三态（唯一的复合字段）

| `args` 取值 | 语义 |
|---|---|
| `None`（默认） | **继承**档位 args |
| `()`（空元组） | **清空**档位 args |
| 非空元组 | **档位 args + 用户 args**（追加） |

> ⚠️ **落地时必须改一个字段默认值**：`EngineOptions.args` 原来是 `()`，
> 而 `()` 在三态里恰好是「清空」—— 于是 `EngineOptions(profile="stealth")`
> 会**清空**指纹参数，与本节的例子自相矛盾。已改为 `None`（§13.2 ②）。
> 「CLI 上如何表达清空」另有一套做法（`--po-clear-args`），见 §13.2 ③。

**为什么必须是三态而不是「覆盖」**：

```
profile="stealth"  → args = [--no-sandbox, --fingerprint=123, --fingerprint-platform=windows]
用户              → args = ["--window-size=1920,1080"]

若「覆盖」： resolved.args = ["--window-size=1920,1080"]     ← stealth 参数全没了
```

**那么 `profile="stealth"` 就不再具有 stealth 语义** ——
档位名义上生效、实际语义丢了。**这是最危险的一类静默失效。**

**为什么必须有「清空」态**：

只有追加的话，用户**无法去掉**档位给的参数（比如他想用同一个 CloakBrowser
二进制做功能测试，不想要 `--fingerprint`）。**「能追加但不能移除」是一半的能力。**

**`args=()` 是「清空档位参数」，不是「关闭档位」** —— 这条要写死：

```python
EngineOptions(profile="stealth", args=())
    ↓ 展开
strategy        = launch            ← 档位仍然生效
executable_path = <CloakBrowser>    ← 档位仍然生效
args            = ()                ← 只有这一项被清空
```

**这个三态与 `Assembly` 既有的「`None` = 不设置 / 空容器 = 显式传空」语义完全一致** ——
不是新发明的规则，是把既有纪律推广到档位。

#### 2.6.2 Policy 为什么「不参与 merge」

因为 **Policy 不是使用者配置的选项，而是档位自身的语义**。
`--po-profile=attached` 时，`Mutability.READ_ONLY` 不是「一个可覆盖的默认值」，
而是「attached 这个词的含义」。

**若把 Policy 也做成可覆盖字段，`attached` 就可以被配成「可写」——
那它就不再是 `attached` 了。**

### 2.7 关键决策：`stealth` 走 `launch` 而不是 `cdp`

**这是本设计与参考实现最大的分歧点，必须有实证。**

参考的 `dsh-web-keyless` 用 **CDP + 外部进程**接 CloakBrowser。但那是**它的约束**造成的，不是**唯一正确解**——它在设计文档里写明了非目标：

> 不引入 puppeteer / playwright 依赖，坚持**零依赖**（Node 全局 `WebSocket` + DevTools HTTP 端点）

**它是 Node 插件，没有 Playwright 可用**，所以只能自己拉进程 + 连 CDP。
我们**有** Playwright，因此可以直接 `launch`。

> ⚠️ **一处已修正的错误**：本节初版写「CloakBrowser 是**二进制管理器**，不是 server」，
> 依据是 `cloakbrowser --help` 只有 `install/info/update/clear-cache`。
> **这个结论是错的** —— 那只是 **CLI** 的表面；它的 **Python API** 有 20 个导出符号，
> 包含完整的 `launch()` / `launch_context()` / `launch_persistent_context()` 封装。
> 修正后的完整分析见 `base/ui_ops/CLOAKBROWSER_API_REVIEW.md`。
> **方法论教训：核实时不能只查一个入口**（CLI 与 Python API 是两套接口）。

**实测证据**（本机，Playwright 1.48.0 + CloakBrowser 146.0.7680.177.5）：

| 探针 | 结果 |
|---|---|
| `playwright.chromium.launch(executable_path=<cloak 二进制>, args=backend.default_args())` | **启动成功**（用**我们自己的驱动**） |
| 同一驱动下并发 2 个 CloakBrowser 实例 | **成功** |
| `navigator.webdriver` | **`False`**（原生 Playwright 是 `True`） |
| `typeof window.chrome` / `navigator.plugins.length` | `object` / `5`（原生 `undefined` / `0`） |
| UA 含 `HeadlessChrome` | **`False`** |
| 四组对照（§3.2） | 收益 **100% 来自二进制，0% 来自 args** |

⚠️ **但「走 `launch`」不等于「调它的 `launch()`」** ——
它的 `launch()` 会自己 `sync_playwright().start()`，与我们的驱动**抢同一个进程级槽位**
（五场景实测全败，见 §3.1）。**因此 `launch` 的施动者必须是我们**（C8）。

**因此 `stealth` 走 `launch`**，收益是：

1. **复用 `LocalLaunch` 策略 —— 零新增策略代码**；
2. **生命周期归 `ResourceStack` 管** —— 「谁开的谁关」自动成立，不需要发明新的所有权语义；
3. **避开 profile 单实例锁的坑**（见 §5.2）。

### 2.8 `Profile` 数据结构与展开算法

```python
@dataclass(frozen=True)
class Profile:
    """一个启动档位：命名启动意图。"""

    name: str
    strategy: str                      # launch | cdp | ws | persistent
    requires: frozenset[str]           # 必须由使用者提供或由环境发现的字段
    defaults: Mapping[str, Any]        # 只能覆盖 EngineOptions 的既有字段
    policy: ProfilePolicy              # ← 运行语义（§2.3）
```

**展开算法**（装配期，`EngineOptions` → 已解析的 `EngineOptions`）：

> ⚠️ **实施时的偏离**：本节原稿写的产出类型是 `ResolvedEngineOptions`，
> 落地时改为**仍返回 `EngineOptions`**、档位语义存在新增的 `EngineOptions.policy` 字段。
> 理由见 §13.2 ①。以下七步的**语义**不变。


```
1. 查档位；未知 → ConfigError
2. 校验使用者显式字段与档位 strategy 是否矛盾
   （profile=stealth 但 strategy="ws"） → ConfigError
   —— 判据是**原始值**：None（没写）放行、随档位；显式写了且与档位不同 → 报错
   —— 只有 strategy 不可覆盖，其余 scalar 全部可覆盖
3. 校验档位 requires 是否满足（如 docker 必须有 endpoint） → 否则 ConfigError
   —— **`stealth` 的「二进制在不在」也在这里**（§3.4.6）：
      用 binary_info()['installed'] 判断，**装配期一次报错**，
      不放启动期（否则 -n 4 下 4 个 worker 各失败一次）
4. 用 defaults 填充**使用者没给的**字段
5. args 按 §2.6.1 的三态规则解析
6. 校验 Policy 内部一致性（§2.3.4：Mutability.READ_ONLY 蕴含 cleanup_context=False）
   → 不一致 → ConfigError（映射表写错了，是框架 bug）
7. 产出已解析的 `EngineOptions`（完整、无歧义；字段 `policy` 非空，可作为「已展开」的守卫）
```

**第 2 步的判定要写死**：只有「**档位声称自己怎么起**」的那一个字段（`strategy`）
**不可覆盖**，其余 scalar 全部可覆盖。否则 `profile="stealth", strategy="ws"`
会展开成一个**自相矛盾**的配置——它名义上是反爬档位，实际走 WebSocket 连接。

**判据用的是「原始值」，不是默认值**（2026-09-25 修正）：`EngineOptions.strategy`
的默认值是 **`None`（三态哨兵）**——`None` = 使用者没提这件事 → 展开成档位声明的策略；
显式写了且与档位不同 → `ConfigError`。消费点一律读 `resolved_strategy`（`None` → `"launch"`）。

> **旧实现的失效模式**（哨兵化要消灭的正是它）：默认值是 `"launch"`，于是「没写」与
> 「显式写 `launch`」在配置里**无法区分**——带 cdp 档位（如 `docker`）时，使用者显式写的
> `launch` 被 `Profiles.expand` 静默覆盖成 `cdp`：名义上按使用者选的 launch，实际按 cdp 连。
> 现在这条路径报 `ConfigError` 并给出「不写 strategy（保持 None）即随档位」的提示。

**第 6 步之后还有一个运行时校验**（不在装配期，因为要等策略返回）：
`OpenResult.owns_browser` 必须与 `policy.ownership` 一致（§2.3.2）。

---

## 三、`stealth` 档位：路线 A、seed、`humanize`、外部资产

### 3.1 路线 A：**我们的驱动 + 它的二进制**（C8）

```
Driver(sync_playwright().start())        ← 我们拥有，全进程唯一
    └─ playwright.chromium.launch(
           executable_path = backend.binary_path(),
           args            = backend.default_args(),
           ignore_default_args = backend.ignore_default_args(),
       )
```

**为什么不能直接调 `cloakbrowser.launch()`** —— 它自己起第二个驱动：

```python
# cloakbrowser/browser.py:203
pw = sync_playwright().start()
browser = pw.chromium.launch(...)
browser.close = _close_with_cleanup    # 把 pw.stop() 绑在 browser.close 上
```

而我们的 `engine/engine.py` 已经持有那唯一的驱动。**五场景实测全败**（详见
`base/ui_ops/CLOAKBROWSER_API_REVIEW.md` §十一）：

| 场景 | 结果 |
|---|---|
| 我们的驱动先起 → `cloakbrowser.launch()` | ❌ `using Playwright Sync API inside the asyncio loop` |
| `cloakbrowser.launch()` 先起 → 我们的驱动 | ❌ 同上 |
| `launch()` → `close()` → `launch()`（串行） | ✅ |
| `launch()` 存活时再 `launch()`（并发） | ❌ 同上 |
| `cloakbrowser.launch()` → 我们的驱动 → 我们的 `chromium.launch()` | ❌ 同上 |

**这不是它的缺陷，是 Playwright sync API 的进程级约束** ——
而我们的 `engine.py` 早就把这个事实写进了注释。

#### 3.1.0 「封装」与「二进制」的分界：**哪些步骤会碰进程**

`cloakbrowser.launch()` 是十步流水线（`browser.py:187-237`）：

```python
binary_path            = ensure_binary(license_key=...)        # ① 公开纯函数
timezone, locale, exit_ip = maybe_resolve_geoip(...)           # ② 公开纯函数
proxy_kwargs, proxy_extra = _resolve_proxy_config(proxy)       # ③ 私有
args                   = _resolve_webrtc_args(args, proxy)     # ④ 私有
chrome_args            = build_args(...)                       # ⑤ 公开纯函数
pw = sync_playwright().start()                                 # ⑥ ★ 抢进程驱动槽位
browser = pw.chromium.launch(executable_path=..., args=..., ...)  # ⑦
browser.close          = _close_with_cleanup                   # ⑧ ★ 改 close 语义，绑死 pw.stop()
if not headless: _default_no_viewport(browser)                 # ⑨ ★ 改 new_page/new_context 默认
if humanize:     patch_browser(browser, cfg)                   # ⑩ ★ 改 Locator 类
```

**①②⑤ 是「算出该传什么」；⑥⑦⑧⑨⑩ 是「动进程和对象」。**
「封装」与「二进制」的分界，**恰好就是这条线**：

| | 封装路线（调 `launch()`） | 二进制路线（我们 launch） |
|---|---|---|
| ①②⑤ 参数计算 | 它做 | **调同样的公开函数**，等价 |
| ③④ 代理 / WebRTC 处理 | 它做（**私有函数**） | ❌ **拿不到**（见 §3.1.3） |
| ⑥ 驱动 | 它 `sync_playwright().start()` | ✅ **我们的**（全进程唯一） |
| ⑦ launch | 它调 `pw.chromium.launch` | ✅ 我们调，用我们的驱动 |
| ⑧ `close` 包装 | 把 `pw.stop()` 绑在 `browser.close` 上 | ✅ 归 `ResourceStack` |
| ⑨ 有头 viewport 默认 | 改 `new_page` / `new_context` | ✅ 我们自己用 `context_options` 控制 |
| ⑩ humanize patch | 改 `Locator` 类 | ✅ **禁用**，`Locator` 保持原生 |

> **封装路线 = 把「参数计算」和「进程控制权」打包给你，你不能只取一半。**
> 因为它第 ⑥ 步就是 `sync_playwright().start()` —— 一旦调 `launch()`，
> 驱动控制权就已交出，**后面 ⑧⑨⑩ 那三个副作用也一起收了**。

**这正是「只取参数、不交控制权」在封装路线上做不到的原因** ——
不是偏好问题，是那一行代码决定的。

#### 3.1.1 由此得到一条**架构不变式**

> **一个进程内只能有一个 Playwright sync 驱动，且它必须由 `Engine` 拥有。
> 任何 backend 都不得自己调用 `sync_playwright().start()`。**

判别方式：backend 只能接受 `Engine` 传入的 `playwright` 对象
（与 `strategies.py` 现有 `LaunchStrategy.open(playwright, ...)` 签名一致），
**不得 import 或调用任何第三方 `launch()` 包装**。

**这条不变式是可测试的**（见 §7 实施顺序第 7 步）：
`test_architecture.py` 断言 backend 模块不出现 `sync_playwright`，
且加载 backend 后 **`Locator.click.__module__` 仍必须是 `playwright.sync_api._generated`**。

#### 3.1.2 二进制路径发现：交给 backend，失败时给出修复命令

**不硬编码路径**（版本号会变：`chromium-146.0.7680.177.5`）。优先级：

```
1. 使用者显式给的 executable_path
2. 环境变量（便于 CI 指定）
3. backend.binary_path()   ← cloakbrowser backend 内部用 binary_info()
4. 失败 → ConfigError，消息里给出**修复命令**：
   "未找到 CloakBrowser 二进制；请执行：pip install cloakbrowser && cloakbrowser install"
```

**为什么第 4 步重要**：`executable_path` 指错时，Playwright 抛的是底层 launch 失败，
消息里只有 `ENOENT` 和一个路径。**使用者真正需要知道的是「怎么装」**。

⚠️ **一个版本脆弱点**：`IGNORE_DEFAULT_ARGS = ["--enable-automation",
"--enable-unsafe-swiftshader"]` 在 `cloakbrowser/config.py` 里，
**不在它的 `__all__`（20 个符号）里**。

**处理方式**：不 import 它的私有常量，**我们自己在 backend 里写死这两个值**，
并在启动后**断言生效** —— 因为据 §3.2 的实测，`--enable-unsafe-swiftshader` 的忽略
**真实决定 WebGL renderer 是不是 SwiftShader**，一旦静默丢失指纹立刻退化。
**这属于「静默失效」类，必须断言而不是注释。**

#### 3.1.3 ⚠️ 路线 A 的**已知功能缺口**：带凭据代理（**待处理**）

`launch()` 的 ③④ 两步是**私有函数**（名字带下划线，不在 `__all__` 里），
**路线 A 拿不到**：

```
③ _resolve_proxy_config(proxy)        → (proxy_kwargs, proxy_extra_args)
④ _resolve_webrtc_args(args, proxy)   → WebRTC 泄漏防护的 args
```

**其中 ③ 是功能性缺口，不是便利性缺口。** 它对**带凭据的 SOCKS5 / HTTP(S) 代理**
做了特殊处理：**绕过 Playwright 的代理路径**，改把凭据写进 Chrome 的
`--proxy-server` flag。源码注释给了两个具体理由：

* Playwright 的 CDP auth interceptor **在某些代理和 Google 域名上会坏**（issue #182）；
* Chromium 的 URL 解析器会**在 `=` 与特殊字符处把密码截断**（issue #157）。

而它的生效条件（`browser.py:1168-1169`）：

```python
_HTTP_PROXY_INLINE_AUTH_MIN_VERSION = "146.0.7680.177.5"
_HTTP_PROXY_INLINE_AUTH_PLATFORMS   = {"linux-x64", "windows-x64"}
```

⚠️ **本机正好是 `windows-x64` + `146.0.7680.177.5`** ——
**即：封装路线在本机会走这条特殊处理，路线 A 不会。**
若我们只把 `proxy=` 交给 `playwright.chromium.launch()`，
就落回了它**刻意绕开的那个已知会坏的路径**。

**处置建议（不需要现在决定）**：

| 场景 | 状态 |
|---|---|
| `stealth` + **无代理 / 明文代理** | ✅ 路线 A **完全等价**（这是主路径） |
| `stealth` + **带凭据代理** | ⚠️ <br>(a) 向上游提 issue，请它把 `_resolve_proxy_config` 提升为公开 API（它已是独立函数，只是名字带下划线）<br>(b) 我们自己实现 —— 本质是拼一个 `--proxy-server=<url>`，**但要复刻它的密码重编码细节**，属「容易写错、错了很隐蔽」那类 |
| **在 (a)/(b) 落地之前** | **明确报错，不要静默降级** —— 否则就是「看起来能用、实际在不该坏的代理上坏」，正是本包要消灭的静默失效 |

**这条缺口在 R5 初稿写 §12.1 时没被发现** —— 当时只列了
`binary_info()` / `get_default_stealth_args()` / `ensure_binary()` 三个公开函数，
没有回头核对 `launch()` 里还有**两个私有步骤**拿不到。
**教训同 §十一：列「公开 API 有哪些」不等于列清「封装做了什么」。**

#### 3.1.4 生命周期：换二进制对 **Playwright 的启动/关闭**有没有影响？——**没有**

> **本节回答的是一个更窄、也更基础的问题**：
> `executable_path` / `args` / `ignore_default_args` 这三件「启动参数」，
> 会不会改变 `playwright.chromium.launch()` **自己的** browser 启动/关闭语义？
>
> **答案：不会。而且有父进程级证据。**
>
> ⚠️ 与 §3.4「外部资产生命周期」是**两个不同的问题**：
> §3.4 讲的是**那个文件**（下载/版本/缓存），本节讲的是 **Playwright 的 browser 进程**。

**机制**：`executable_path` 只是 `browser_type.launch()` 的**一个普通参数** ——
Playwright 用它决定 spawn 哪个可执行文件，然后**自己持有那个子进程**
（CDP 连接 + 进程句柄）。**启动/关闭机制完全不感知那个文件是什么。**

**决定性证据：两组的浏览器根进程，父进程是同一个 Playwright 驱动**
（`_probe_launch_close.py`，同一个驱动下对照）：

| | A. Playwright 自带 chromium | B. CloakBrowser 二进制 |
|---|---|---|
| 根进程 | `headless_shell.exe` pid=25336 | `chrome.exe` pid=22288 |
| **根进程的父进程** | **`node.exe` pid=2376** | **`node.exe` pid=2376** ← **同一个** |
| 进程结构 | `node → headless_shell → 1 子` = 2 个 | `node → chrome → 3 子` = 4 个 |
| `browser.close()` 残留 | **0** | **0** |
| `is_connected()` | `False` | `False` |
| 同驱动串行再起 | ✅ | ✅ |

**两条结论**：

1. **两组浏览器根进程的父进程都是同一个 `node.exe`（Playwright 驱动）**
   ⇒ **拥有并杀掉它的是 Playwright，与换不换二进制无关**；
2. **`browser.close()` 的回收结果完全一致（都 0 残留）**。

进程数 **2 vs 4 只是二进制自身的进程模型差异**（`headless_shell` 是 Playwright 的精简
headless 壳，结构扁平；CloakBrowser 是**完整 chrome**，所以有正常的
GPU / renderer / utility 子进程）—— **不是生命周期语义差异**。

**零泄漏（`_probe_pid_leak_check.py`，按 exe 路径分桶，排除用户自己的 Chrome）**：

```
基线:             用户 Chrome 29   我们 0
启动 cloak 后:    用户 Chrome 29   我们 cloakbrowser 6
close + stop 后:  用户 Chrome 29   我们 0        ✅
```

> ⚠️ 第一版探针（`_probe_launch_close.py` 末尾）曾打出「`pw.stop()` 后残留 30 个」——
> **那是探针 bug**（没做基线差，把用户开着的 Chrome 算进了我们这边）。
> `_probe_pid_leak_check.py` 按 exe 路径分桶后证明：**我们的是 0，那 29~30 个是用户的 Chrome。**
> **教训：数进程必须做基线差并按路径分桶，否则会把「用户的环境」误判成「我们的泄漏」。**

**启动参数三件套逐件判定**：

| 参数 | 作用 | 对 Playwright 启动/关闭生命周期的影响 |
|---|---|---|
| `executable_path` | 换二进制 → **stealth 收益的唯一来源**（§3.2） | **无**（只是一个参数） |
| `args`（`--fingerprint=*`） | 激活那个二进制的源码补丁 | **无** |
| `ignore_default_args` | 去掉 `--enable-automation` / `--enable-unsafe-swiftshader` | **无** |

**⇒ 三件全是「启动参数」，交给同一次 `pw.chromium.launch()`；
Playwright 的生命周期机制不感知它们的区别。**

**唯一真实的前提条件**：

> 那个二进制必须**能被 Playwright 用它自己的方式拉起**（Chromium 系 + CDP 兼容）。
> CloakBrowser 满足 —— 它是 **Chromium 源码补丁版**，不是自研浏览器。
> **这既是它能走这条路的前提，也是唯一的前提。**

**对照：真正会改动启动/关闭生命周期的是它的封装，不是二进制**：

```python
# cloakbrowser/browser.py:213-222
_original_close = browser.close
def _close_with_cleanup():
    try:
        _original_close()
    finally:
        pw.stop()                 # ← 额外把驱动也停掉
browser.close = _close_with_cleanup
```

**⇒ 一句话：用二进制 = 对 Playwright 的启动/关闭零影响；
用它的封装 = 有影响（`close` 被加了一层 + 抢驱动）。**

**并且 —— 在 `ResourceStack` 层面，这条路线与 `LocalLaunch` 完全一致**：

因为浏览器是**我们的驱动**通过**我们的 `pw.chromium.launch()`** 起的，
`ResourceStack` 看到的对象类型与 `LocalLaunch` **完全一样**，
只有 `executable_path` 指向不同。登记进栈的顺序也不变：

```
Driver(engine) → Browser(engine) → Context(scope#n) → Page(scope#n)
```

**因此 `stealth` 档位在生命周期上与 `playwright` 档位是同一档**：

| | `playwright` 档位 | `stealth` 档位（路线 A） |
|---|---|---|
| 策略 | `LocalLaunch` | `LocalLaunch`（**同一个类**） |
| `OpenResult` | `browser=<Browser>, context=None, owns_browser=True` | **完全相同** |
| `Ownership` / `Mutability` | `OURS` / `FULL` | **完全相同** |
| `LifecyclePolicy` | `close_browser=True, cleanup_context=True, single_worker=False` | **完全相同** |
| `IsolationPolicy` | `per_worker` | **完全相同** |

⇒ **`LifecyclePolicy` / `IsolationPolicy` 一个字都不用改，也不加新维度。**

**实测确认（`_probe_lifecycle.py`，只用我们自己的驱动）**：

| 检查 | 结果 |
|---|---|
| `browser.close()` 后存活 chrome 进程 | **6 个 → 0 个** ✅ 真的回收了 |
| `browser.is_connected()` | `False` |
| 同一驱动**串行**再起一个 | ✅ OK |
| 同一驱动**并发** 2 个 | ✅ `True, True` |
| `pw.stop()` 第一次 / 第二次 | ✅ / ✅ **幂等** |
| 收尾后残留 chrome 进程 | **0** |

**第二条最关键**：「**关掉 browser 但保留驱动**」成立 ——
这是 worker 内换用户身份时**不必重启驱动**的前提。

**这也实测确认了 §5.1 已有的判断**（「`playwright` / `system` / `stealth` 三个档位
不需要任何并发改动」）—— 之前那是来自「三者都是进程内的」的**推断**，现在有实测。

#### 3.1.5 三条路线的生命周期对照

| 维度 | **路线 A（launch）** | 封装路线（它的 `launch()`） | `cloakserve`（CDP） |
|---|---|---|---|
| 浏览器进程的父进程 | **我们的驱动** | 它的驱动（第二个） | 容器 / 外部 |
| `OpenResult` | `browser=<Browser>, owns_browser=True` | 拿不到我们的驱动 | `browser=<Browser>, owns_browser=False` |
| `Ownership` | `OURS` | **我们的模型表达不了**（嵌套所有者） | `EXTERNAL` |
| `Mutability` | `FULL` | FULL 但不受我们控制 | `CONTEXT_ONLY` |
| 登记进栈 | ✅ `Browser` | ❌ | ❌（现有纪律：连上的不登记） |
| `browser.close()` | 杀浏览器进程 | **额外 `pw.stop()`** | **只断开**，浏览器继续活 |
| 谁杀进程 | 我们（栈逆序） | 它的闭包 | **没有人** → 需额外 HTTP |
| `LifecyclePolicy` 要改吗 | **不用** | 需要新维度 | 见 §3.1.6（**可能也不用**） |

> ⚠️ **一处我原本要下、但被实测否掉的判断**：
> 封装路线把 `pw.stop()` 塞进 `browser.close()`，而我们的栈是**逆序释放**
> （`Page → Context → Browser → Driver`），所以驱动会在 `Driver` 那一轮**之前**就死掉 ——
> **顺序颠倒这件事是真的**；但我原本要推出的「会导致双重 `stop` 报错」**被探针否掉了**
> （`pw.stop()` 实测**幂等**）。而且在当前单引擎布局下，`Browser` 与 `Driver` 之间
> **没有别的资源**，所以没有资源会撞上已死的驱动。
>
> **诚实结论：那是一个「潜伏风险」（若将来在 `Browser` 与 `Driver` 之间插入任何
> 需要协议往返的资源，它会立刻变成真故障），不是现成故障。**
> **封装路线出局的真正理由仍然是「抢驱动槽位」（§3.1），不是释放顺序。**

#### 3.1.6 `cloakserve` 的生命周期缝：**可能不需要加字段**

现有 `LifecyclePolicy(close_browser, cleanup_context, single_worker)` 三个字段
全部是「**我们自己怎么收尾**」。而 `cloakserve` 的语义是：

* `browser.close()` → **只断开连接**（与 `cdp` 一致）；
* 「关掉这个 seed 的 Chrome 进程」→ 需要 `POST /fingerprint/<seed>/close`，
  **不是 Playwright 能力**。

表面上这需要**第四个字段**（或 backend 的 `shutdown()` 缝）。
**但按现有纪律**（`strategies.py`：「只把**我们拥有**的资源交给资源栈；
`cdp` / `ws` 连上的 browser **不登记**」），
这个缝**只有在「我们主动杀进程」时才需要**。

⇒ **若接受「不主动杀，靠它的 `--idle-timeout` 自动回收」，`LifecyclePolicy` 仍然不用改。**

**所以这又变成一条实测题**（并入 §5.6 / §9 的 `cloakserve` 待验证项）：

> `--idle-timeout` 的回收语义**是否满足 xdist 的 worker 生命周期** ——
> 例如 worker 结束后、下一个 worker 复用同一端点时，
> 上一个 seed 的进程是否已按预期回收，以及**回收延迟**会不会让端点出现
> 「拿着旧身份」的状态。
>
> **这是生命周期问题，不只是隔离问题。**

### 3.2 seed 与「参数级伪装」：**四组对照实测**（C2 修订）

**先说结论：`--fingerprint=*` 在原始 Chromium 上完全无效，
stealth 收益 100% 来自打过源码补丁的二进制，0% 来自 args。**

初版只写了「固定 seed 便于复现 vs 随机 seed」的取舍，**但没有做对照实验**。
补做四组（全部走同一个驱动）：

| 探针 | C1 stock 默认 | C2 stock + ignore | C3 stock + ignore + `--fingerprint` | **C4 cloak 二进制** |
|---|---|---|---|---|
| `navigator.webdriver` | `True` | `True` | `True` | **`False`** |
| `typeof window.chrome` | `undefined` | `undefined` | `undefined` | **`object`** |
| `navigator.plugins.length` | `0` | `0` | `0` | **`5`** |
| `screen` | `1280x720` | `1280x720` | `1280x720` | **`1920x1080`** |
| `outer/innerWidth` | `1280/1280` | `1280/1280` | `1280/1280` | **`1296/1280`** |
| `hardwareConcurrency` | `20` | `20` | `20` | `8` |
| WebGL renderer | SwiftShader | SwiftShader | SwiftShader | **NVIDIA RTX 5070 Ti** |
| UA 含 `HeadlessChrome` | `True` | `True` | `True` | **`False`** |

**C1 = C2 = C3 逐项完全相同。** 三条结论：

1. **`ignore_default_args` 单独用，一个信号都改不了** ——
   `navigator.webdriver` 仍是 `True`（新 Chromium 的该信号由 **CDP 自动化会话**决定，
   不是 `--enable-automation` 一个 flag 决定的）；
2. **`--fingerprint=*` 在 stock 二进制上是惰性的** —— 它是给打过补丁的二进制读的；
   ⇒ **「给 stock Chromium 加几个参数就能隐身」这条路被实测排除**；
3. **收益全部来自那个二进制。**

⚠️ **这条同时否掉了我们 `C2` 初版的一个隐含前提**：
seed 随机化**不是**靠 args 生效的机制，**它是 backend 二进制的能力**。
我们只负责把 `backend.default_args()` 的输出转交 `chromium.launch(args=...)`。

**修正后的证据分级**：

```
【已验证】（本机实测，可复现，四组对照）
    - Playwright 可以用我们自己的驱动 launch CloakBrowser 二进制
    - 同一驱动下可并发 2 个 CloakBrowser 实例
    - 关闭 --enable-unsafe-swiftshader 忽略项会让 WebGL renderer 变成 SwiftShader
    - navigator.webdriver: 原生 True → cloak 二进制 False
    - typeof window.chrome: undefined → object；plugins 0 → 5
    - screen 1280x720 → 1920x1080；UA 去掉 HeadlessChrome
    - C1 == C2 == C3：ignore_default_args 与 --fingerprint 在 stock 上单独无效
    - cloakbrowser.launch() 与我们的驱动互斥（五场景）
    - humanize=True 会改写 Locator 类并破坏四项契约（§3.3）
    - humanize 单次 click 中位数 33ms → 4165ms（约 125×）

【假设】（合理但未验证）
    - 固定 seed 会让多 worker 产生高度一致的指纹特征
    - 随机 seed 更符合「多实例应当看起来不同」的直觉

【待验证】
    - 随机 seed 对真实反爬站的实际通过率（需 A/B 实测）
    - 「指纹一致性」是否真的是检测维度之一
    - 随机化是否可能反而产生更不自然的指纹组合
      （若 seed 影响相互关联的指纹字段，随机可能产生物理上不可能的组合）
    - cloakserve 的 seed 隔离能否替代自研 docker 档位（需 Docker 环境）
    - 免费版 1 并发会话与 xdist -n 4 的实际冲突形态（需 license 环境）
```

**结论表述（已按上表降级）**：

> 固定 seed 会导致多 worker **使用相同的 fingerprint 配置**，
> 因此存在**多实例特征一致的风险**；**实际反检测收益待 A/B 验证。**

⚠️ **不要写成「固定 = 一定被标记 / 随机 = 一定更安全」** ——
原文初版就是这么写的，属于把推论当事实。**最后一条待验证尤其重要**：
随机化本身可能是**负面**的。

**因此**：

```
默认：随机 seed（由 backend.default_args() 每次调用时生成）
可配：显式给 seed 时才固定（用于排查）
```

⚠️ **一个实测缺口**：`cloakbrowser.launch()` **不返回它实际用的 seed**。
但按 **C8（路线 A）**，我们**不调它的 `launch()`** ——
我们自己调 `get_default_stealth_args()` 并转交 `args`，
**因此 seed 天然可读、可记入证据包。**
**初稿在这里遇到的「可追溯 vs 用封装」两难，被路线 A 化解了。**

**记录在证据包里**：seed 进 `EngineOptions` 的可读描述，这样「不可复现」变成「可追溯」。
**这比固定 seed 更符合本包的取证纪律。**

#### 3.2.1 ⚠️ 新发现：随机 seed 与 `persistent` 档位**语义冲突**（待验证）

`get_default_stealth_args()` **每次调用**随机 seed（`cloakbrowser/config.py:59`），
而 `persistent` 档位的 `user_data_dir` 是**跨会话持久**的：

```
第 1 次： user_data_dir=D, seed=28456  → 浏览器按 seed 28456 写缓存/存储/字体配置
第 2 次： user_data_dir=D, seed=71310  → 指纹是 71310，但 D 里的持久状态是 28456 留下的
```

**可能产生「持久化状态与当前指纹不一致」** —— 而这类不一致正是可检测的一类。
注意 CloakBrowser 自己的注释只声明了「screen/window 来自真实显示器、**跨 seed 一致**」，
**没有覆盖持久化状态这一层**；所以这条**不能从它的注释推断，只能我们自己实测**。

**两条候选处置**（都不需要现在定）：

| 方案 | 做法 |
|---|---|
| **(a) 绑定** | `persistent` 档位下把 seed 与 `user_data_dir` 绑定（同目录同 seed），绑定关系写进证据包 |
| **(b) 接受但先量** | 接受不一致，先 A/B 实测它**是否真的可检测** |

**这正是 `C2`（随机 seed）与 `persistent` 策略交叉才会出现的问题** ——
单看任一都发现不了。**这也说明「按档位逐条评审」不够，
还需要「按维度交叉评审」（seed × 持久化、隔离 × 端点回收）。**

### 3.3 `humanize`：**显式非目标**（C9）

CloakBrowser 的 `humanize=True` 提供拟人鼠标曲线、键盘时序、滚动模式。
**它看起来是 `stealth` 档位的自然组成部分，但实测证明它不能要。**

#### 3.3.1 它改写的是 Playwright 的 `Locator` 类

`patch_page()` 的最后一行调用 `_patch_locator_class_sync()`，后者直接替换类方法：

```python
from playwright.sync_api._generated import Locator
Locator.click = _humanized_click      # ← 我们调的正是这个
Locator.fill / hover / press / check / uncheck / select_option / ...
```

而 `_humanized_click` 把 locator 调用**降级**成 `page.click(selector)`：

```python
def _humanized_click(self, **kwargs):
    if _is_humanized(self):
        self.page.click(self._get_selector(self), **_forward_kwargs(kwargs))
```

`_forward_kwargs` **只转发 `timeout` / `human_config` / `force`** —— 其余全部丢弃。

#### 3.3.2 四项契约的实测破坏

| # | 我们的契约 | `humanize=False` | `humanize=True` | 判决 |
|---|---|---|---|---|
| **H1** | 多匹配必须抛 `TargetAmbiguous` | `strict mode violation` → 可翻译 | **不报错，静默点了第 1 个** | ❌ **静默点错元素** |
| **H2** | `locator.click(**kwargs)` 完整透传 | — | `button="right"` → 变成左键；`position={x:5,y:5}` → 落点 (47,17) | ❌ **静默做错动作** |
| **H3** | 异常落在 Playwright 体系内 | `PlaywrightTimeoutError` | `ElementNotAttachedError`，`isinstance PlaywrightError = False`（MRO 到 `RuntimeError`） | ❌ `translate()` 捕获不到 |
| **H4** | 无进程级可变全局状态 | — | `Locator` 类被**全局永久**改写 | ❌ 隐藏全局状态 |

**H1 是致命的**，因为它同时制造**内部自相矛盾**：

```
count_matches() 用 Locator.count()（不走严格模式） → 证据包如实报「匹配到 2 个」
locator.click() 走 _humanized_click → .first      → 动作却点了第 1 个
```

**证据说「2 个候选」，动作点了 1 个，且不报错。**
这正是 `errors.py` 开篇要消灭的东西（「旧包靠 `.first` 把两种情况都退化成超时」），
**被 `humanize` 原样搬了回来** —— 它的 `ensure_actionable` / `scroll_to_element` /
`check_pointer_events` 内部**全部**是 `page.locator(selector).first`。

**H3 的连带损失**：§`05` 的失败取证链路依赖 `translate()` 从 Playwright 异常里取上下文，
**在该档位下整条链路不触发**。

#### 3.3.3 性能代价（实测）

同一元素连点 8 次、已 warm-up、headless：`humanize=False` 中位数 **33.4 ms**
→ `humanize=True` 中位数 **4165.3 ms**（**约 125×**）。
按「一个用例 20 次交互 × 100 用例」估算，单 worker 纯点击开销从 **≈67 秒**变成 **≈2.3 小时**。

> 这是行为拟人的**固有代价**，不是缺陷。但它意味着 `humanize` 只能是**少数反爬用例的专用档位**，
> 不能是「顺手打开的开关」。

#### 3.3.4 判决与将来路径

| 方案 | 判决 |
|---|---|
| 叠加到我们的 `adapter` 上 | ❌ H1/H2/H3 三条静默错误 |
| 全量切到 `page.*` | ❌ 放弃 locator 语义 = 放弃本包全部差异化 |
| 按档位分支选 API | ❌ 同一动作两套实现 |
| **不采用；将来若必需，由我们自己的 `adapter` 实现拟人化** | ✅ **本轮结论** |

**若拟人化最终被证明必需**，它应当是我们 `adapter` 的一层实现
（那样 H1/H2/H3 都在我们手里），**而不是**把一个会改写 `Locator` 类的第三方层塞进进程。

⚠️ **必须写进文档的一条**：若将来有人打开 `humanize`，
**第一件事是 `TargetAmbiguous` 会静默失效**（见 §八 非目标）。

### 3.4 外部资产生命周期：二进制不是「一个路径」，是一个**会自己变**的资产

> **本节回答一个此前被漏掉的类别。** 前文 §3.1.4–§3.1.6 讲的是
> **进程对象**的生命周期（`Driver` / `Browser` / `Context` / `Page`），那一环**已经明确且透明**。
> 但 CloakBrowser 的**二进制本身**是**文件系统上的外部资产** ——
> 它既不是策略、也不是资源栈里的对象、也不是任何 Policy 字段，
> **因此它在原来那份设计里根本没有位置。**

#### 3.4.1 两类生命周期必须分开

| | 进程对象生命周期 | **外部资产生命周期** |
|---|---|---|
| 对象 | `Driver` / `Browser` / `Context` / `Page` | `~/.cloakbrowser/chromium-<ver>/chrome.exe` |
| 归谁管 | `ResourceStack`（登记即拥有，逆序释放） | **原来无人管** |
| 何时校验 | 释放时 | **启动前**（装配期 / 首启） |
| 状态在哪 | 进程内存 | **文件系统 + 环境变量 + 缓存标记文件** |
| 会自己变吗 | 不会 | ⚠️ **会 —— 见 §3.4.2** |

#### 3.4.2 ⚠️ 决定性问题：**它会在后台自动下载新版本**

`ensure_binary()` 内部在三条分支上都调用 `_maybe_trigger_update_check()`
（`cloakbrowser/download.py:169 / 178 / 197`），而后者**起两个 daemon 线程**：

```python
def _maybe_trigger_update_check() -> None:
    if not _wrapper_update_checked:                      # 每进程一次
        threading.Thread(target=_check_wrapper_update, daemon=True).start()
        #   └─ httpx.get("https://pypi.org/pypi/cloakbrowser/json", timeout=5.0)
        #      → logger.warning("Update available: 0.4.3 → 0.5.10 ...")
    if not _should_check_for_update():                   # 限流 3600s
        return
    threading.Thread(target=_check_and_download_update, daemon=True).start()
    #   └─ 可能 _download_and_extract(version=latest)     ← ~536 MB 后台下载
```

**而 `binary_info()` 报告的版本是「漂移后」的版本**，不是我们验证过的版本：

```python
def get_effective_version(pro=False) -> str:
    base = get_chromium_version()                        # 硬编码 CHROMIUM_VERSION
    for name in (f"latest_version_{tag}", "latest_version"):
        if marker.exists():
            version = marker.read_text().strip()
            if version and _version_newer(version, base):    # ← 只要求「比 base 新」
                if get_binary_path(version).exists():
                    return version                            # ← 就采用它
    return base
```

`_write_version_marker()` 由那个后台下载线程写入。
**⇒ `binary_info()["version"]` 会随一次我们不知情的后台更新而变化。**

**这直接作废了 §9 原来的写法**（「用 backend 的 `binary_info()`；不硬编码」）：
**`binary_info()` 是「报告器」，不是「钉版器」** —— 它只如实告诉你现在漂到哪了。

**而我们的实测结论全部钉在 `146.0.7680.177.5` 上** ——
连 `_HTTP_PROXY_INLINE_AUTH_MIN_VERSION` 都正好是这个版本（§3.1.3）。
**一次后台自动更新之后，§3.2 的四组对照、§3.1.3 的代理结论都会静默失去前提。**

**实测（`_probe_asset_lifecycle.py`，patch 掉 `httpx.get` 与 `_download_and_extract`，
不发真实网络请求、不下真实载）**：

| 调用 | 触发的 update-check | 实际 httpx 请求 | stderr |
|---|---|---|---|
| `binary_info()` | **【无】** | **【无】** | 无 |
| `ensure_binary()` | `['wrapper(PyPI 查询)']` | `['https://pypi.org/pypi/cloakbrowser/json']` | ⚠️ `Update available: cloakbrowser 0.4.3 → 99.0.0. Run: pip install --upgrade cloakbrowser` |

**⇒ `binary_info()` 纯读、零副作用，已被实测确认**（不是从源码推断的）。

#### 3.4.2.1 风险分级：两个检查的**触发频率不同**（实测）

不要笼统说「会下载」—— 实测显示两者频率差一个量级：

| 检查 | 限流 | 触发时机 | 后果 |
|---|---|---|---|
| **wrapper 版本检查** | **无限流**（`_wrapper_update_checked` 每进程一次） | **每次进程首次调 `ensure_binary()` 必现** | PyPI 请求 + **stderr 警告污染输出/证据包** |
| **binary 后台下载** | **3600s 限流**（`.last_update_check` 标记） | 至多每小时一次 | **版本标记被改写 → 我们的实测前提静默失效** |

实测本机 `_should_check_for_update() = False` —— 因为 `.last_update_check` 已存在
（限流生效中）。**所以「版本漂移」不是每次都发生，但它是持续存在的风险**，
而「stderr 污染」是**必现**的。

⚠️ 那条警告是 **`logger.warning`**（`download.py:899`），走 `logging.lastResort` 打到 stderr。
**因此它可以用 logging 配置压掉**（如把 `cloakbrowser` logger 设为 `ERROR`），
但那是**进程级 logging 全局改动**；**主防线仍然是不调 `ensure_binary()`**。

#### 3.4.3 `binary_info()` 与 `ensure_binary()` 的分工（**必须只用前者**）

| | `binary_info()` | `ensure_binary()` |
|---|---|---|
| 返回值 | `dict`（`version` / `tier` / `bundled_version` / `platform` / `binary_path` / `installed` / `cache_dir` / `download_url`） | `str`（路径） |
| 文件系统读 | ✅ 只读 | ✅ 读 + **可能写**（解包） |
| **网络** | ❌ **无** | ⚠️ **会**（PyPI 查询 + 可能 536MB 下载） |
| **后台线程** | ❌ **无** | ⚠️ **会起 2 个 daemon 线程** |
| 日志副作用 | 无 | ⚠️ `logger.warning("Update available: ...")` |
| 我们的定位 | ✅ **唯一允许调用的入口** | ❌ **禁止调用** |

**`binary_info()` 已实测是纯文件系统读**（`download.py:763-792`，
只调 `get_effective_version` / `get_binary_path` / `_is_executable` / `get_download_url`，
**不碰 `_maybe_trigger_update_check`**；探针 `_probe_asset_lifecycle.py`
确认它产生的 **httpx 请求为 0**）。

**⇒ 设计结论（对 §12.4 的 `binary_path()` 的精确化）**：

```python
def binary_path(self) -> str | None:
    import cloakbrowser                      # 惰性，可选依赖
    info = cloakbrowser.binary_info()        # ← 只读，无网络，无线程
    if not info["installed"]:
        raise ConfigError(
            "未找到 CloakBrowser 二进制；请执行："
            "pip install cloakbrowser && cloakbrowser install\n"
            f"（期望位置：{info['binary_path']}）"
        )
    return info["binary_path"]
```

**不调 `ensure_binary()`** —— 那会把「可选依赖」变成「会自己下载 536MB 的依赖」。

#### 3.4.4 纵深防御：环境变量面（`07` 原来完全没提）

CloakBrowser 的资产生命周期有 **6 个环境变量开关**，我们至少要知道它们存在：

| 环境变量 | 作用 | 对我们要紧吗 |
|---|---|---|
| `CLOAKBROWSER_AUTO_UPDATE=false` | **关掉上面那两个后台线程** | ⚠️ **要紧** —— 纵深防御（见下） |
| `CLOAKBROWSER_BINARY_PATH` | 跳过下载，直接用本地构建 | ✅ CI / 离线环境的正解 |
| `CLOAKBROWSER_CACHE_DIR` | 缓存目录（默认 `~/.cloakbrowser`） | CI 里可指向临时目录 |
| `CLOAKBROWSER_DOWNLOAD_URL` | 自托管下载源 | 企业内网 |
| `CLOAKBROWSER_LICENSE_KEY` | Pro key | 免费额度不够时 |
| `CLOAKBROWSER_SKIP_CHECKSUM` | 跳过校验和（**仅对自托管源生效**） | 不建议 |

⚠️ **一个需要决策的点**：`CLOAKBROWSER_AUTO_UPDATE` 是**进程级环境变量**，
而本包架构测试**禁止模块级可变全局**。因此：

* **主防线**：**不调 `ensure_binary()`** → 那两个线程根本不会起（零全局副作用）；
* **副防线（可选）**：在 backend 加载时显式设 `CLOAKBROWSER_AUTO_UPDATE=false` ——
  好处是「将来有人误用 `ensure_binary()` 也不会下载」，代价是**一次进程级环境变量写入**。
  **它可接受的理由**：幂等、只关不升、且这是 CloakBrowser 自己提供的开关。

> **建议：主防线 + 一条 AST 断言**（见 §3.4.6），**暂不写环境变量** ——
> 因为「不调那个函数」比「调了但把它的副作用关掉」是更强的约束，
> 且不引入全局状态。

#### 3.4.5 版本校验：**必须记入证据包；不匹配时下载对应版本**

> ⚠️ **本节已被 R8 修订取代**（见 §13.5）。原稿的建议是「不匹配时**警告，不阻断**」，
> 需求方明确要求改为「**启动前检查版本，不匹配就下载对应版本**」。
> 下表保留原文以记录演进的理由，**实施以 §13.5 与决策 C10 为准**。

**原决策记录**（我的建议，当时标注「待确认」）：

```
1. 【必做】binary_info()["version"] / ["tier"] / ["bundled_version"]
   记入证据包 —— 零成本，且让「不可复现」变成「可追溯」
2. 【建议】Profile("stealth") 可声明期望版本；不匹配时
   →  警告一次（不阻断）
   理由：升级通常是好事；阻断会让用户升级后直接跑不起来
3. 【必做但不是框架行为】我们自己的 CI / 测试基线
   用 CLOAKBROWSER_BINARY_PATH 或固定 cache 钉住版本
```

**原「为什么不阻断」的理由**：版本不匹配是「前提变了」，不是「配置错了」——
把它当配置错误会惩罚正确的升级行为；但**必须出声**，不能静默。

**R8 修订后的立场**（第 1、3 条保留，第 2 条改为「修复」）：

```
2. 【已实施】装配期比对 CHROMIUM_VERSION 与 binary_info()["version"]
   →  不一致：下载**对应版本**（不是最新版），完成后用它的路径
   →  下载失败：报错（含手工修复命令）
```

**为什么「警告」不够**：漂移是**由别的进程的后台线程静默写入标记文件**造成的，
不是使用者的一次显式升级。把它只当「提示」等于把「前提已失效」交给运气。
**能自动修好的，就不该只报告。**

#### 3.4.6 校验时机：**装配期**（不是启动期）

「二进制在不在」必须在 **§2.8 展开算法的第 3 步**（校验档位 `requires`）
完成，**不是**等 `launch()` 失败。理由有两条且都是实测/结构性的：

1. **`-n 4` 的失败放大**：放启动期 → **4 个 worker 各失败一次**；
   放装配期 → controller 阶段**一次**报错；
2. **§7 第 1 步的判据本来就是「拼错在装配期报错」** ——
   二进制缺失属于同一类「配置不可满足」，混进启动期会让那条判据出现例外。

**⇒ §2.4 表格里 `stealth` 的「前置条件」应从「CloakBrowser 已安装」
精确为「`binary_info()['installed']` 为真」，并由装配期校验。**

#### 3.4.7 落地：一条 AST 断言（与「不得 `sync_playwright`」同型）

```python
# test_architecture.py
def test_backend_never_triggers_cloakbrowser_download():
    """我们的代码只能调 binary_info()，不得调 ensure_binary()。

    ensure_binary() 会起 2 个 daemon 线程：查 PyPI + 可能后台下载 ~536MB，
    并在版本标记文件里写入新版本 —— 那会让我们的实测前提静默失效。
    """
    # 断言 engine/backend.py 及其实现模块不出现 "ensure_binary"
```

**这与 §3.1.1 的「不得自己 `sync_playwright().start()`」是同一类纪律**：
把一条重要的架构约束**从文档纪律变成会让 CI 变红的断言**。

#### 3.4.8 仍然没有人负责的两件事（**已知缺口，先记着**）

| 缺口 | 现状 | 建议 |
|---|---|---|
| **多版本堆积** | `~/.cloakbrowser/chromium-<ver>/` 每个 ~536MB，旧版本**永久堆积**；`clear_cache()` 是公开 API 但无人调用 | 不在框架职责内；**在文档里写明**，由使用者/CI 自行清理 |
| **`user_data_dir` + `stealth`** | §2.4 表里 `stealth` 的默认策略是 `launch`，**那 `persistent` + `stealth` 是不是受支持组合？** 谁创建目录、谁清理、进不进 `evidence_dir`、worker 间如何隔离 —— **一律未表态** | **本轮不定**；与 §3.2.1 的 seed 冲突一并决策 |

---

## 四、`attached` 档位：接管一个已经开着的浏览器

### 4.1 场景

企业微信 / TIM / 邮件里的后台管理链接 → Windows 用默认浏览器打开（本机实测
`ProgId=ChromeHTML`）→ 那是**用户自己的 Chrome**，没有 `--remote-debugging-port`，连不上。

### 4.2 三个方案，只有一个是可行的

| 方案 | 做法 | 结论 |
|---|---|---|
| A. 连用户现有 Chrome | 需要它带调试端口启动 | **默认浏览器不会带，做不到** |
| B. 劫持默认浏览器关联 | 改注册表 | **侵入系统**，影响日常使用；且企业微信可能用内嵌容器绕过 |
| **C. 让用户自己的浏览器以「调试态」常驻** | 见下 | **可行，已实测** |

### 4.3 方案 C 的工作流

```
① 用户（开机后一次）：
     ui_ops attach-profile            # 用**用户自己的 profile** 起一个带调试端口的 Chrome
     ↓ 登录态、扩展、书签全在（就是日常那个浏览器）
② 企业微信点链接 → 默认浏览器打开 → 落到这个已经在跑的 Chrome 上（新标签页）
③ 自动化：
     EngineOptions(profile="attached", endpoint="http://127.0.0.1:9222")
     ↓ connect_over_cdp，接管那个标签页
```

**实测证据**（本机）：

| 步骤 | 结果 |
|---|---|
| 外部启动 + `--remote-debugging-port=9333` | 端点就绪：`Chrome/146.0.7680.177` |
| `chromium.connect_over_cdp("http://127.0.0.1:9333")` | **连接成功** |
| `browser.close()` | **只断开，未关闭外部浏览器**（`owns_browser=False` 语义正确） |

### 4.4 `attached` 的硬语义（与 `docker` 的区别）

| 维度 | `docker` | `attached` |
|---|---|---|
| `Ownership` | `EXTERNAL` | `EXTERNAL` |
| **`Mutability`** | **`CONTEXT_ONLY`** | **`READ_ONLY`** |
| `owns_browser`（派生） | `False` | `False` |
| 释放时 | 只断连 | 只断连，**绝不关用户的浏览器** |
| **context 清理** | 清（**我们建的** context） | **绝不清** —— 那是用户的标签页 |
| `pause()` | 允许 | **允许且推荐**（用户就在旁边，`pause` 正是给人看的） |
| **并发** | 可多 worker（各自端点） | **强制单 worker**（见 §5.4） |

**注意前两行**：两者的 `Ownership` **相同**，区别全在 `Mutability` ——
这正是 §2.3.1 说的「两个维度都必要」。**用任一单维度都表达不出这个差别。**

**第 5 行是最容易写错的地方**：现有的 `keepCookies` / `keepBrowserState` 清理逻辑
在 `attached` 下**必须整个跳过**。清掉的是**用户正在用的浏览器**的 cookie ——
这会毁掉他的登录态，是最严重的一类事故。

**实现上这由 Policy 驱动，不比较档位名**：

```python
# ❌ 错：if profile.name == "attached": skip_cleanup()
# ✅ 对：if policy.mutability is Mutability.READ_ONLY: skip_cleanup()
```

**并且要在 `__post_init__` 里校验 `READ_ONLY` 蕴含 `cleanup_context=False`**（§2.3.4）——
**同一个意思不要写两遍**。

### 4.5 一个必须现在说清的限制

**企业微信的「内置浏览器」（不跳默认浏览器）接不上。**

它在企业微信进程内，没有可连的调试端口。如果实际场景是内嵌打开，`attached` 档位**没有价值**，只能：

* 用 `stealth` 档位**另起一个**反爬浏览器，靠 `storage_state` 导入登录态；
* 或手动把链接复制出来，用 `attached` 浏览器打开。

**这个限制不能等实现完才发现** —— 它决定了 `attached` 档位对你的实际价值。

---

## 五、并发：档位引入的新约束

### 5.1 现状：xdist 支持已经完整

本包现有 **43 处** worker 相关代码，原则是「**每个 worker 是一个完整独立的会话**」：

| 机制 | 做法 |
|---|---|
| 引擎 | 会话级（xdist 下每 worker 一个） |
| 产物目录 | `<evidence_dir>/<worker>/<10位哈希>-<尾部>/` |
| worker 标识 | `gw0` / `gw1` … |
| 全局状态 | 架构测试**禁止**模块级可变全局 |

**因此 `playwright` / `system` / `stealth` 三个档位不需要任何并发改动** —— 它们都是进程内的，
每个 worker 各起各的浏览器，天然隔离。

### 5.2 `docker` / `attached` 打破了「无共享资源」前提

外部端点（`127.0.0.1:9222`）是**进程外的单一资源**。多个 worker 连同一端点，
意味着**共享同一个 Browser**，而共享 Browser 意味着**共享 Browser 级资源命名空间**。

#### 5.2.1 共享 namespace 的**实测证据**

> ⚠️ **本条初版的理由是错的**，已按实测重写。初版说：
> 「一个 worker 关闭会断掉所有 worker」——**错**。
> 官方对 connected browser 的 `browser.close()` 语义是
> 「clears **all created contexts belonging to this browser** and **disconnects
> from the browser server**」——它**只清自己建的 context + 断开自己**，不关远端浏览器。

**实测（本机，CloakBrowser 146 + Playwright 1.48，两条独立 `connect_over_cdp`）**：

```
基线        A: [0] pages=['first run page']
A 建 context（标题 FROM_A）
            A: [0] 'first run page'   [1] pages=['FROM_A']
B 连上（尚未建任何 context）
            B: [0] pages=['first run page', 'FROM_A']      ← B 一连上就看到 A 的页面
B 建 context（标题 FROM_B）
            B: [0] 'first run page', 'FROM_A'   [1] pages=['FROM_B']
            A: [0] 'first run page', 'FROM_B'   [1] pages=['FROM_A']   ← A 也看到了 B 的
```

**三条直接证据**：

1. **B 一连上就看到了 A 的页面** —— 无需推断；
2. **双向可见**；
3. **`FROM_A` 与 `FROM_B` 都出现在同一个 `contexts[0]` 里** ——
   那个 default context 是**被多条连接共同写入的**。

#### 5.2.2 因此 `per_worker` 端的真正理由是

```
共享 endpoint
    ↓
多条 CDP 连接指向同一个 Browser
    ↓
共享 Browser 级资源命名空间（已实测：BrowserContexts 互为可见）
    ↓
无法提供本项目定义的 worker 级资源隔离
    ↓
默认 per-worker endpoint
```

**措辞边界（不编造）**：已实测共享的是 **`BrowserContexts`**；
**其余 browser-level 资源（tracing / bind / CDP session）需逐项验证**，
不能从「contexts 共享」推出。

**关于 `cloud.close()` 的正确理解**：`owns_browser=False` **不等于**
「`browser.close()` 对外部资源没有副作用」——它仍会清掉**本连接创建的** context。

**设计：端点提升为 worker 级资源**

```
base_port（默认 9222）+ worker 序号  →  gw0=9222, gw1=9223, gw2=9224 ...
```

**profile 目录必须同样按端口隔离** —— 这是参考实现用血写下的教训：

> `user-data-dir` 不可多端口共用同一目录 —— Chromium 的 profile **单实例锁**
> 会把第二次启动移交给已有实例后自身退出，使 `-Port` 形同虚设

**因此**：`user_data_dir` 未显式给出时，**自动追加端口后缀**。这不是便利，是**正确性要求**。

### 5.3 **架构不变式**：`docker` 下严禁 `browser.contexts[0]`

**这不是普通实现建议，是必须由测试守护的不变式**：

> `docker`（以及任何 `context = per_worker` 的档位）**MUST NOT**
> 获取或操作 default browser context。

**两个理由**：

1. **default context 是基础设施的**，碰它就是污染共享资源；
2. **它已被证明是多条连接共同写入的**（§5.2.1 第 3 条）——
   任何依赖它的代码处在**不可预测的竞态**中，且**取了哪个取决于时序**。

**这条必须能机械检查**（因为违反它不会立刻报错，只会偶发地互相污染）。
建议作为架构测试的一条，与「只有 `engine/` + `adapter/` 能 import playwright」同级。

### 5.4 `attached` 是唯一例外：强制单 worker

用户的浏览器**只有一个**。四路并发接管它必然互相踩。**这是语义决定的，不是实现限制**：

```python
# 由 Policy 决定，不比较档位名
if policy.lifecycle.single_worker and worker_count > 1:
    raise ConfigError(...)
```

```
profile="attached" 且 xdist worker 数 > 1
    → ConfigError（装配期，不是运行时）
    → 消息说明：attached 档位的浏览器是共享的外部资源，无法多 worker 并发接管
```

**为什么报错而不自动降级为单 worker**：静默降级会让使用者以为自己在跑并发，
实际是串行——**这比报错更糟**。

### 5.5 `attached` 的 context resolver：`existing` 是语义，不是索引

**不要把 `browser.contexts[0]` 硬编码进 Engine 层逻辑。**

```python
IsolationPolicy.context = "existing"        # ← 语义：接进用户已有的那个
context = resolve_existing_context(browser)  # ← resolver 决定具体是哪个
# 当前默认实现取 contexts[0]，但这是一处实现，不是契约
```

**理由**：`existing` 表达的是「接进用户的浏览器」，
而 `contexts[0]` 是**一种实现**。用户的浏览器可能开着很久、有多个 context，
**`contexts[0]` 未必是他刚点开链接的那个**。

**未来可扩展的解析方式**（现在不做，但边界要留）：
`default` / `by page` / `by target` / `by context metadata`。

**注意 `attached` 与 §5.2.3 的不变式不冲突**：
`docker` 是「禁止碰 default context」，`attached` 是「只能用 default context」——
**两者语义相反，由 `IsolationPolicy.context` 的三值区分**。

### 5.6 `docker` 的存在理由：**尚未验证**

原文初版把 `docker` 的目标写成「省资源（一个容器跑多个用例，不必每个 worker 起一份）」。
**这与 §5.2 的 per-worker 端点设计矛盾** ——

```
gw0 → 9222 → Chrome 1
gw1 → 9223 → Chrome 2
gw2 → 9224 → Chrome 3
```

如果每个端点背后确实是一个 Chrome 进程，那它达到的**不是**「一个 Chrome 跑多个 worker」，
而是「**一个容器承载多个独立 Chrome 实例**」。

**修订后的表述**：

> `docker` = **将浏览器运行环境与测试 worker 解耦，并统一托管浏览器实例**

**但「解耦到底省不省资源」目前没有测量。**
§9 已如实记录这一点，**重新表述不能变成「换个说法当问题解决了」**。

**因此强制要求**：实施第 3 步时**必须补四组实测**：

| 组 | 配置 | 测量 |
|---|---|---|
| 1 | 1 worker × Windows Chrome | 启动耗时 / RSS / Working Set / CPU |
| 2 | 1 worker × Docker Chrome | 同上 |
| 3 | 4 worker × Windows Chrome | 同上 |
| 4 | 4 worker × Docker Chrome | 同上 |

**必须四组而非两组**：只看 4-worker 总量会把问题掩盖 ——
只有单实例对比才能区分「Docker 单实例更轻」/「多实例管理更方便」/「两者都没明显收益」。

**「一个 Chrome 多 worker」应当是未来的另一种显式档位**（如 `docker-shared-browser`），
**而不是让 `docker` 同时支持两种**。

---

## 六、与既有设计的关系（明确不动的东西）

| 既有设计 | 是否受影响 | 说明 |
|---|---|---|
| `Strategies` 注册表 | **出厂四种不变**；表改为只读视图 + `register()` 扩展入口（2026-09-25） | 档位**选择**策略，不新增出厂策略；自定义策略可登记，校验读活注册表 |
| `Assembly.LAUNCH_MAP` / `CONTEXT_MAP` | **不变** | 档位默认值走 `args` 等**既有字段** |
| `owns_browser` 建模 | **不变** | `stealth` → `True`；`docker`/`attached` → `False` |
| `ResourceStack` | **不变** | 复用现有登记/反序释放 |
| `--po-*` 二十二个选项 | **只增不改** | 新增 `--po-profile` / `--po-endpoint` / `--po-args` / `--po-clear-args` / `--po-no-sandbox`（§七）与 **`--po-screen`**（§十五） |
| xdist 产物分片 | **不变** | 端点隔离是**新增**的一层，不改原有 |

**`stealth` 走 `launch` 这个决定让改动面显著变小** —— 不碰策略层，只加一个展开步骤。

---

## 七、实施顺序

> **顺序已按评审意见调整**：`Profile + Policy` 必须**早于** CLI 与 `docker/attached`。
> 理由：若先做 CLI 再做 `attached`，`attached` 的生命周期语义会**逼着回头改 Engine 层** ——
> 而 Engine 层是「做错了会导致全包返工」的地方（`04` 篇开篇原话）。

| 步 | 内容 | 独立可验证的判据 | 状态 |
|---|---|---|---|
| **1** | `launch_options` / `context_options` 透传 + **引擎签名校验** | 长尾参数可达，拼错在装配期报错 | ✅ **已落地** |
| **2** | **`engine/policy.py`**：`Ownership` / `Mutability` / `IsolationPolicy` / `LifecyclePolicy` | 纯数据，无 playwright import；一致性校验生效 | ✅ **已落地** |
| **3** | **`engine/profile.py`**：档位注册表 + 展开规则（含 `args` 三态） | Policy 自检生效 | ✅ **已落地** |
| **4** | **`engine/backend.py`**：`BrowserBackend` 协议 + `cloakbrowser` 实现（**只提供 binary/args/ignore，不 launch**）；**资产探测只用 `binary_info()`，缺失时装配期 `ConfigError`**（§3.4.3 / §3.4.6） | 同一驱动下 `profile="stealth"` 能起 CloakBrowser；并发 2 实例成功；**卸载 cloakbrowser 后报 ConfigError 且给出修复命令**；**调 `binary_path()` 不产生任何网络活动** | ✅ **已落地**（真实路径：本机 `.venv` 没装 cloakbrowser，「未安装 → 装配期报错 + 修复命令」是**实测跑到**的；「已安装」用注入的假模块覆盖） |
| **5** | **架构不变式测试**（§3.1.1 / §3.4.7）：① backend 不得 `sync_playwright`；② 加载后 `Locator.click.__module__` 未被改写；③ **不得出现 `ensure_binary`** | 三条断言进 `test_architecture.py` | ✅ **已落地**，另加两条：④ 不得替换外部对象的属性；⑤ §5.3 不得触碰 default context。**五条都做过破坏性验证**（故意违反 → 恰好那几条变红） |
| **6** | CLI 出口（`--po-profile` / `--po-endpoint` / `--po-args` / `--po-no-sandbox`） | 命令行能配到档位 | ✅ **已落地**（多一个 `--po-clear-args`，理由见 §十三） |
| **7** | `docker` / `attached` + **worker 端口隔离** + `contexts[0]` 不变式测试 | `-n 4` 下四路不串；不变式有测试守护 | ✅ **已落地**：`contexts[0]` 不变式与单 worker 约束（§5.4）、`attached` 的「借用 context」模式（2026-09-14，见「§七.1」）、**worker 端口隔离**（2026-09-17，`engine/endpoint.py` + 14 条回归，见下） |
| **8** | `docker` 成本的**四组实测**（§5.6） | 拿到数据，否则档位存在理由未验证 | ⛔ **未做**（需要 Docker 环境） |
| **9** | **`engine/screen.py`**：屏幕适应预设（`fullscreen` / `window` / `fixed` / `native`）+ **装配期互斥校验**；CLI `--po-screen` | 每个预设写出的两半各有断言；四种冲突组合（窗口参数两个来源 / 固定视口 + 全屏开关 / 视口两个来源 / 预设要有头而配置无头）**全部在装配期报错** | ✅ **已落地**（§十五） |

### §七.1 借用 context 的落地形态（2026-09-14）

第 7 步里「`attached` 的借用 context 模式」的落地形态，记在这里以免下次重推。

**① 判据是 Policy，不是档位名。** `Engine.new_context()` 读 `IsolationPolicy.context`：
`"existing"` → `_attach_existing_context()`；`"per_worker"` → 照常新建；
`"forbidden"` → 明确报错。**没有一处比较 `profile.name`**（§2.3 那条纪律）。

**② 「借来」的实现是「什么都不登记」。** `Context(..., borrowed=True)` 之后，
`adopt()` 不把原生页面登记进资源栈，`close()` 不调 `close_own()`、也不调 `raw.close()`。
这与 `owns_browser=False` 的 browser 是同一条纪律——**「登记即拥有」，不登记就在类型层面
不可能被误关**，不依赖任何「关之前先判断一下」的运行时条件。

> **为什么不是「照常登记 + 关闭时判断是不是借来的」**：那需要两处判断互相对齐，而且
> 破坏性验证已经证明这种写法会**互相掩盖**——只断言「页面没被关」时，
> 「照常登记但跳过 `close_own`」也能通过（见 ③）。

**③ 不变式断言按 §5.3 自己的要求，从「零处」收紧为「只允许一个函数」。**
`test_default_browser_context_is_never_touched` 原先断言「任何地方都不得出现
`browser.contexts[...]`」，理由是 `existing` 尚未实现。现在它落地了，于是按该断言
**自己的 docstring 要求**改成「只允许 `Engine._attach_existing_context`」，并
**要求它确实出现**（否则断言会变成空转）。

判据同时覆盖三种形态：属性访问、下标访问、以及 `getattr(obj, "contexts")`。
最后一种是**实现时先写出来、随后被自己发现的绕过方式**——写进判据，是为了让下一个人
不必重新发现这个洞。四种绕过都做过破坏性验证（改坏 → 恰好变红 → 还原 → 全绿）。

**④ 「有多个 context」必须报错，绝不替使用者挑。** §5.3 记录过这个竞态：两个独立的
`connect_over_cdp` 连接共享同一个 namespace。因此 resolver **只在恰好一个 context 时成功**：
0 个报错并指向「端点没接到真正开着的浏览器」；多个报错并**逐个列出各自有几个页面**。
这与 `persistent` 策略对「只能有一个 context」的处置同型。

**⑤ 已知代价：我们自己开的标签页也不会被关。** 借来的 context 里**不登记任何页面**，
所以 `context.new_page()` 开的标签同样不在释放责任内。这是刻意的取舍——`attached` 是
`READ_ONLY`，「在别人的浏览器里留下一个我们开的标签页」比「顺手关掉一个可能是使用者的
标签页」安全得多；而接管已开启的浏览器这个真实场景里，框架也不需要开新标签。

### §七.2 worker 端口隔离的落地形态（2026-09-17）

第 7 步里「`docker` 的 worker 端口隔离」的落地形态（即 `REMAINING_WORK.md` 的 **G2**），
记在这里以免下次重推。

**① 分配器是 `engine/` 里的纯函数，不是插件里的方法。**
`engine/endpoint.py` 提供 `endpoint_for_worker(base, worker)` / `worker_index(worker)`。
**为什么不能写在插件里被引擎调用**：`engine/` 不得 import pytest（架构约束 1），
所以「哪个 worker 连哪个端口」必须由 pytest 层**算好之后**经 `EngineOptions.endpoint` 传进去——
引擎只看到一个已经确定的端点，对 pytest 保持无知。
这条由 `test_endpoint_module_does_not_import_pytest`（子进程查 `sys.modules`）守护。

**② 规格逐字取自 §5.5 的三行映射**，不是实现时自创的：

```
gw0 → 9222     gw1 → 9223     gw2 → 9224
```

即「基准端口 + worker 序号」。测试名就叫 `test_endpoint_matches_documented_mapping`，
将来若要改这个映射，改的必须是本节与那条测试**一起**。

**③ 判据是 Policy，不是档位名**（与 §七.1 ① 同一条纪律）。
`PluginOptions._allocate_endpoint` 读 `policy.isolation.endpoint`：
`"per_worker"` → 偏移；`"shared"` / `"none"` → **原样返回**。
因此 `attached`（`shared`）不会去连一个不存在的端口——它有专门的测试
（`test_plugin_leaves_shared_endpoint_profiles_alone`）。

**④ 0 号 worker 是恒等变换。** `endpoint_for_worker(base, "gw0") == base`（含路径与查询串）。
这保证**单 worker 场景零行为变化**，也让这个函数可以安全地在装配期被重复求值。

**⑤ 解析不出来就报错，绝不静默当 0。** 静默当 0 会让四个 worker 全连第一个端口——
那正是本功能要消灭的「四路串在一起」，而且它会**伪装成配置生效了**。
破坏性验证里专门有一条是把它改回 `return 0`，确认测试会红。

**⑥ 判据全是纯逻辑，回归网不依赖容器。** 19 条回归都在 `tests/test_endpoint_allocation.py`：
映射正确性（逐字对齐本节的三行规格）、scheme/host/路径保留、0 号恒等、端口越界、
解析失败报错、纯函数性质、不 import pytest、**4 条接线判据**（档位声明 `per_worker` 时
偏移、`shared` 时不动、无档位时透传、不传 worker 时按 0 号），以及**5 条可诊断性判据**（见 ⑦）。

**⑦ 端点是「偏移」来的，失败信息必须说清来历（2026-09-19 新增）。**
实测暴露的一个真缺口：`docker` 档位在 `-n 4` 下把
`--po-endpoint=http://127.0.0.1:9222` 偏移成 `…:9223` / `…:9224`，
而**某个 worker 的容器没起**时，原始报错只有
`ECONNREFUSED 127.0.0.1:9223` —— 使用者会困惑「我明明配的是 9222」。

解法：`EngineOptions.endpoint_base` 记下基准端点（**纯诊断元数据**，
已登记进 `test_engine_assembly.py` 的 `NON_ENGINE_FIELDS`，绝不传给引擎），
由 `CdpConnect._endpoint_origin()` 拼进失败信息：

```
CDP 连接失败：http://127.0.0.1:9223（…ECONNREFUSED…）；
注意该端口是 **per-worker 偏移**得来的：基准 http://127.0.0.1:9222 + worker 序号
（每个 worker 应各自有一个端点，请确认所有 worker 的浏览器端点都已启动）
```

三个边界：**0 号 worker 是恒等变换，不记基准**（否则会附上一段无意义的来历）；
`attached`（`shared`）不偏移，同样不记；没记基准时**不加**那段解释（不制造噪音）。

## §七.3 `docker` 档位的真实容器验证（2026-09-19）

**这次不是「HTTP 端点隔离」的近似验证，而是完整链路**：容器里跑真实 Chromium，
宿主机用**我们自己的 `Engine(strategy="cdp")`** 连上去。

### 环境

本机 `wslc`（WSL 2.9.4，不依赖发行版）+ `mcr.microsoft.com/playwright:v1.62.0-noble`
（内含 `chromium-1234`，与项目钉定的 `playwright==1.62.0` 对应）。

### 结果

| 验证项 | 结果 |
|---|---|
| 容器化 Chromium 起得来 | ✅ `Chrome/151.0.7922.34` |
| 宿主机跨容器访问 CDP | ✅（需下述代理） |
| `Engine(strategy="cdp")` 连接 | ✅ |
| `owns_browser is False`（别人的浏览器不该我们关） | ✅ |
| `Scope` 打开 / 导航 / 读元素 | ✅ `title='DOCKER-OK'`、`h1='hello'` |
| `shutdown` 后 `started is False` | ✅ |
| **四路各连各的容器化浏览器** | ✅ 各读到 `WORKER-0/1/2/3`，**互不串** |
| 某 worker 端点未起时的报错可诊断 | ✅ 点明「per-worker 偏移 + 基准端口」 |

**四路隔离**用四个独立容器（各发布一个宿主机端口、各带独立 `--user-data-dir`），
按 `endpoint_for_worker` 算出的端点逐个连、各写各的标识再读回——
这是 G2「`-n 4` 下四路不串」的**直接证据**。

### 三个必须知道的坑（都是实测踩出来的）

1. **Chromium 的 DevTools 端点拒绝非本机请求**：宿主机直连容器发布的端口会得到
   `ECONNRESET`，**即使显式带上 `Host: localhost` 也一样**（对照实验：同一容器里跑普通
   HTTP 服务，宿主机连得上）。解法是**在容器内加一层反向代理**，把 Host 改写成
   `127.0.0.1:<cdp>` 后转发。
2. **代理必须同时重写 HTTP 响应里的 `webSocketDebuggerUrl`**：`/json/version` 返回的是
   **容器内**地址（`ws://127.0.0.1:9222/...`），Playwright 会拿它从宿主机去连，必然
   404 / 连不上。代理要把该字段改写成宿主机端口，并**同时处理 WebSocket upgrade**
   （裸 socket 隧道）。少任何一半都连不上。
3. **容器内的 `.sh` 必须是 LF 行尾**：Windows 上 `write_text` 默认写 CRLF，
   容器里 `sh` 会把 `\r` 当参数，报
   `/work/start.sh: 2: set: Illegal option -`，**容器启动即退出而 `run` 仍返回 0**。
   写文件时用 `newline=""`。
   （前两条属于「CDP 安全设计 + 容器网络」，第三条与 `probes/README.md` 记的
   「子进程编码」是同一类跨平台坑。）

### 复现方式与「为什么不进回归网」

复现脚本放在 `base/ui_ops/probes/`（`_setup_docker_browser.py` 起单实例、
`_verify_docker_browser.py` 验连接、`_verify_docker_multiworker.py` 验四路隔离）。

**没有进回归网**，理由与本仓库的分工一致（`probes/README.md`：`tests/` 守护代码契约、
`probes/` 守护环境事实）：

* 它验证的是**容器环境的能力**，不是本包的契约——把 `endpoint_for_worker` 改坏时，
  那 19 条纯逻辑判据会立刻变红，容器用例红不红都一样；
* 它依赖一个 **2.4 GB 的镜像**与容器引擎，必须默认跳过，作为回归网**价值为零**，
  留着反而会让人以为回归网依赖容器。

> **教训（上一轮的错）**：第一次做这个验证时，我把一个**自己造成的 bug**
> （`finally` 里删掉挂载源目录 → 下次运行挂载失效 → 容器启动即退出）
> 误判成「环境偶发」，并用「相同代码路径重跑成功」支持那个判断。
> 重跑之所以「成功」，是因为上一批容器还占着端口、返回了**残留响应**。
> **「重跑一次就好了」不是根因，只是把两个错误叠加在了一起**；
> 真正的判据是看容器状态与日志（`wslc list` / `wslc logs`），那里直接写着 `Cannot find module`。

**第 2、3、4 步的依赖顺序**：Policy 是纯数据、无依赖；Profile 依赖 Policy；
backend 被 Profile 引用。**先做无依赖的那一半，可以独立测试。**

**第 4 步的形态是关键**（C8）：它是一个**返回 (binary, args, ignore) 三元组的提供者**，
**不是**一个 `launch()` 包装器。这一条如果做错（直接调 `cloakbrowser.launch()`），
会在第 5 步的断言里立刻暴露 —— **这就是第 5 步存在的意义**。

**第 1 步与档位无关但必须先做**：它是「透传」这条通用通道，
而 backend 的 `default_args()` 输出里有 `--fingerprint` 这类**不在 `LAUNCH_MAP` 里的参数**，
需要它兜底。

**第 5 步的可测试性**（这是 §3.1.1 不变式的落地形态）：

```python
# test_architecture.py
def test_no_backend_starts_its_own_driver():
    # engine/backend.py 及其实现模块不得出现 sync_playwright
    ...

def test_backend_does_not_patch_playwright_interaction_layer():
    from playwright.sync_api._generated import Locator
    assert Locator.click.__module__ == "playwright.sync_api._generated"
    assert Locator.fill.__module__ == "playwright.sync_api._generated"
```

**第二条断言是 C9 的守护者** —— 它把「不要用会改写交互层的 backend」
从一句文档纪律变成一条**会让 CI 变红**的约束。

---

## 八、本文明确不做什么

| 不做 | 理由 |
|---|---|
| 新增连接策略 | 四种已足够，档位是**选择器**不是**新策略** |
| 框架托管 CloakBrowser 的**安装** | `cloakbrowser install` 已有；探测失败时报出修复命令即可 |
| **触发 CloakBrowser 的自动下载 / 自动升级** | 只用 `binary_info()`（纯读），**禁用 `ensure_binary()`** —— 后者会起后台线程查 PyPI 并可能下载 536MB，还会写版本标记使我们的实测前提静默失效（§3.4） |
| **在框架内清理二进制缓存** | `clear_cache()` 存在但**不是框架职责**；多版本堆积由使用者 / CI 自行处理（§3.4.8） |
| 劫持系统默认浏览器关联 | 侵入用户环境，且企业微信可能绕过 |
| 自动降级 `attached` 为单 worker | 静默降级比报错更糟（使用者会误以为在并发） |
| 固定 `--fingerprint` seed | 多实例下特征一致；改为由 backend 默认真随机 + 记录进证据 |
| 支持企业微信**内嵌**浏览器 | 无调试端口可连，技术上不可达（§4.5） |
| **让 Policy 可被用户字段覆盖** | Policy 是档位语义，不是配置项（§2.6.2） |
| **把 `EndpointAllocator` 做成类** | 当前只有一个档位需要分配端点；**一个实现时它是一个函数**（§5.2） |
| **对 `args` 做参数级冲突解析** | `args` 是扁平字符串，无法可靠判断 `--k v` 是一个还是两个 token（§2.6.1） |
| **在 `docker` 档位里同时支持 shared browser** | 应当是未来的独立档位（如 `docker-shared-browser`），不是 `docker` 的选项（§5.6） |
| **`browser_backend` 提供 `launch()`** | 会与 `Engine` 抢进程级驱动槽位，五场景实测全败（C8 / §3.1） |
| **采用 `humanize`（拟人化交互层）** | **会改写 Playwright 的 `Locator` 类**，实测让 `TargetAmbiguous`、kwargs 透传、异常体系三项静默失效（C9 / §3.3） |
| **在 backend 里做「交互层增强」** | 交互层归 `adapter` 与 `ui/` 所有；backend 只回答「用什么二进制、带什么参数」（§12.4） |
| **运行时逐页纠正视口** | 页面自己进 HTML 全屏（`requestFullscreen`）是**站点行为**，框架只声明 + 校验 + 取证，不替站点做决定（§15.6） |

⚠️ **最后两条值得单独说明**：它们看起来是「少支持了一个功能」，
**实际上是我们在守一条边界** ——
本包的全部差异化（严格模式、声明式 locator、统一异常体系、失败取证）
都建立在**我们拥有交互层**这个前提上。
**任何改写 `Locator` / `Page` 交互方法的第三方层都会穿透 `engine/` 与 `ui/` 的边界。**
所以这不是「暂不支持」，而是**架构不允许**。

---

## 九、风险与未决

| 风险 / 未决 | 现状 | 处置 |
|---|---|---|
| **`docker` 的实际收益** | **未测量** —— 四组对比（1/worker × Win/Docker）都没做 | **实施第 8 步必须补**（§5.6） |
| **CloakBrowser 二进制会自己升级（版本漂移）** | **原先写成「版本路径变化」，是误判** —— 真正的问题是 `ensure_binary()` 会起后台线程下载新版本并写版本标记，`binary_info()` 随后**报告漂移后的版本** | **只用 `binary_info()`**（不调 `ensure_binary()`）+ 版本记入证据包 + 不匹配时**警告不阻断**（§3.4.2–§3.4.5） |
| **`binary_info()` 被误当成「钉版器」** | 它只报告不钉版；`get_effective_version()` 优先采用 auto-update 标记 | 版本校验规则见 §3.4.5；我们自己的 CI 基线用 `CLOAKBROWSER_BINARY_PATH` 钉住 |
| **`IGNORE_DEFAULT_ARGS` 不是公开 API** | 它在 `cloakbrowser/config.py`，**不在 `__all__`（20 符号）里** | **不 import 它的私有常量**，自己写死 + 启动后**断言**（§3.1.2）。丢了会让 WebGL 退化成 SwiftShader —— 属静默失效 |
| **本机实测基于 0.4.3，已有 0.5.10** | 更新提示：`0.4.3 → 0.5.10` | 换版本后**必须重跑** §3.2 四组对照 / §3.1 五场景 / §3.3 四项契约 |
| 反爬浏览器长期可用性 | 四组对照已证明收益来自二进制 | **仍需在真实反爬站上复测通过率** |
| **路线 A 拿不到带凭据代理的特殊处理** | `_resolve_proxy_config` 是**私有**函数；本机正好是 `windows-x64` + `146.0.7680.177.5`（**生效平台与版本**） | 无代理/明文代理等价；**带凭据代理必须显式报错**，不要静默降级（§3.1.3） |
| **`_resolve_webrtc_args` 同属私有** | WebRTC 泄漏防护的 args 拿不到 | 有真实需求时与代理缺口一并处置（§3.1.3） |
| seed 随机化的效果 | 未 A/B 验证；**且随机化本身可能是负面的**（§3.2） | 实施后 A/B 实测 |
| **随机 seed × `persistent` 的 `user_data_dir` 持久化** | **新发现，未验证** —— 持久状态可能停留在旧 seed 上，形成「持久状态 vs 当前指纹」不一致 | `persistent` 档位下把 seed 与目录**绑定**，或先 A/B 实测其可检测性（§3.2.1） |
| **`cloakserve` 能否替代自研 `docker` 档位** | **未实测**（需 Docker 环境）。已知它提供 per-seed 隔离 + `--idle-timeout`，**用 seed 而非端口**，比我们的端口方案更优雅 | 有 Docker 环境时实测（§5.6 的备选路线） |
| **免费版「1 并发会话」与 `-n 4`** | **未实测**（需 license 环境）。但 §3.1 已证明**并发在技术层面可行**（同驱动 2 实例成功） | **冲突是商业额度不是技术** ⇒ 启动失败时给**清晰报错**，**不要**往类型系统里加「并发上限」概念 |
| 共享 namespace 的完整边界 | **只实测了 `BrowserContexts`**；tracing / bind / CDP session 未验证 | 需要时逐项验证（§5.2.2） |
| `attached` 的 `-n 1` 强制 | 语义推导，未实测 | 实现时用 `ConfigError` 断言覆盖 |
| Playwright 1.48 → 1.60 的升级收益 | `no_defaults`(1.60) / `is_local`(1.58) / `artifacts_dir`(1.61) 等新能力**当前不可用** | **应作为独立议题评估升级**，不写进当前 Profile 默认值（§9.1） |

**「容器能省多少资源」目前只是预期，不是实测结论。** 见 `06-roadmap.md` 记账。

### 9.1 一项已知的升级收益（当前**不可用**）

**`connect_over_cdp(..., no_defaults=True)`** ——官方文档标注 **Added in: v1.60**：

> When true, Playwright will not apply its default overrides to the existing default
> browser context... **Useful when attaching to a user's daily-driver browser**
> where these overrides would interfere with existing browser state.

**这对 `attached` 档位是直接相关的能力**，但：

* 本机 Playwright 是 **1.48.0**，`connect_over_cdp` 签名只有
  `endpoint_url / timeout / slow_mo / headers` —— **`no_defaults` 不存在**；
* **实测确认**：把它写进 Profile defaults，`Assembly` 的签名校验会抛
  `ConfigError: ['no_defaults'] 不是 connect_over_cdp 支持的参数`。

**因此：不写进 Profile defaults。** 记为升级到 1.60+ 后的候选改进。

⚠️ **绝对不要为了让它通过而放宽 `Assembly` 的签名校验** ——
那会破坏刚在第 1 步建立的「兜底字典过签名校验」契约。

---

## 十、证据来源

| 证据 | 位置 |
|---|---|
| ~~CloakBrowser 是二进制管理器（无 serve）~~ **← R5 推翻** | ~~`cloakbrowser --help`~~ 只查了 CLI；Python API 有 20 个导出符号（见下） |
| **CloakBrowser 的完整 Python 导出面与 `launch()` 签名** | 本机 `cloakbrowser.__all__` / `inspect.signature`（0.4.3） |
| **`cloakbrowser.launch()` 与我们的驱动互斥（五场景）** | 本机探针 `_probe_coexist.py`（每场景独立进程） |
| **`humanize=True` 改写 `Locator` 类 + 破坏四项契约** | 本机探针 `_probe_humanize.py` + `_probe_humanize.html` |
| **`humanize` 单次 click 中位数 33ms → 4165ms** | 本机探针 `_probe_humanize_cost.py`（8 次，已 warm-up） |
| **路线 A（我们的驱动 + 它的二进制）可行且同驱动可并发** | 本机探针 `_probe_route_a.py` |
| **收益 100% 来自二进制、0% 来自 args（C1=C2=C3≠C4）** | 本机探针 `_probe_stealth_source.py`（四组对照） |
| Playwright 可直接 launch CloakBrowser 且反检测生效 | 同上四组对照：`navigator.webdriver` `True→False`、UA 无 `HeadlessChrome` |
| 外部启动 + CDP 连接可行，且 `close()` 不关外部浏览器 | 本机探针（端口 9333） |
| **共享 namespace：B 一连上就看到 A 的页面** | 本机探针（端口 9347，页面标题 `FROM_A`/`FROM_B` 做身份标识） |
| `browser.close()` 对 connected browser 的真实语义 | https://playwright.dev/python/docs/api/class-browser |
| `no_defaults` 需要 v1.60；本机为 1.48.0 | 官方 `class-browsertype` + 本机 `inspect.signature` 实测 |
| CDP 低保真 + curated args 警告 | 同上 `class-browsertype` |
| 默认浏览器关联 | 注册表 `HKCU:\...\UrlAssociations\http\UserChoice` = `ChromeHTML` |
| profile 单实例锁教训 | `dsh-web-keyless` 的 `docs/superpowers/specs/2026-09-10-cloak-cdp-fallback-design.md` §4.5 |
| 「零依赖所以我走 CDP」 | 同上，§3 非目标 |
| 进程管理骨架参考 | `D:\PyProject\tools\media-crawler\tools\browser_launcher.py`（端口探测 + 就绪等待 + `cleanup()`） |
| `cloakserve` 的 per-seed 隔离 / `--idle-timeout` / 免费版 1 并发 | CloakBrowser README（**待我们独立实测**） |
| **屏幕适应：视口是 page 级事实 + 六组窗口对照** | 本机探针 `probes/_probe_screen_adaptation.py`（无头）/ `_probe_screen_adaptation_headed.py`（有头，§十五） |
| Playwright 默认视口 1280×720、`screen` 默认取视口 | 同上探针（无头那一份的第 ⓪ 组） |

> **探针的运行环境**：`cloakbrowser` 0.4.3 装在 `D:\miniconda3`，
> **本项目的 `.venv` 刻意没装它** —— 因为我们不需要依赖 CloakBrowser 的 Python 包，
> 只需要它的**二进制**（`base/ui_ops` 侧对它的调用应当是可选依赖 / 惰性 import）。
> 探针脚本从 `base/ui_ops/probes/` 运行。

**一处必须澄清的参考误读**：
`media-crawler` **没有 CloakBrowser**（全仓搜 `cloakbrowser` 零命中）。
它的 `browser_launcher.py` 是**原生 Chrome + `--disable-blink-features=AutomationControlled`**，
属于较老的反检测手法。**可参考的是它的进程管理骨架，不是反爬配方** ——
反爬配方应参考 `dsh-web-keyless`。

---

## 十一、五轮评审的修订记录

本文经过五轮评审，**多数修订来自评审方提出的具体质疑**。记录在此，
因为**「结论正确」不等于「论据正确」，而错的论据会污染后续所有基于它的推理**：

| 轮次 | 原文的判断 | 修订 | 来源 |
|---|---|---|---|
| R1 | 只有 `owns_browser` 一个布尔 | 补 `Resource/Isolation/Lifecycle` 三层 Policy | 评审采纳 |
| R1 | 「`browser.close()` 会让一个 worker 关掉所有 worker」 | **错** —— 官方语义是「清自己建的 context + 断开自己」 | **评审指出，实测推翻** |
| R2 | 坚持 `ResourceTrust` 用 `SOMEONE_ELSES` 命名 | **分类错误** —— 三个值混了两个维度，拆成 `Ownership` + `Mutability` | **评审指出** |
| R2 | 「共享 namespace」是推断 | **已实证**，且发现 `contexts[0]` 被多条连接共同写入 | **评审要求补探针** |
| R2 | 「档位只给默认值，字段永远可覆盖」 | **不精确** —— `args` 需三态，Policy 不参与 merge | 评审指出 |
| R2 | `docker` = 「省资源」 | 与 per-worker 端点矛盾；改为「环境解耦」**且标注未测量** | 评审指出 |
| R3 | 初版没有说清这一层的定位 | 补 §十二：**Browser Runtime 层**，不是 Framework | 评审指出 |
| **R5** | 「CloakBrowser 是二进制管理器」（依据 `--help`） | **错** —— 它是有 20 个导出符号的完整 Playwright 封装；**只查了 CLI 一个入口** | **评审指出，重新核实后推翻** |
| **R5** | 计划用 `cloakbrowser.launch()` 作为启动器 | **不可行** —— 与 `Engine` 抢进程级驱动槽位，五场景实测全败 | **本轮实测推翻** |
| **R5** | 「`humanize` 对我们默认路径零生效」（走 `locator.*`） | **错** —— 它**改写了 `Locator` 类本身**，所以确实生效，且破坏四项契约 | **本轮实测推翻** |
| **R5** | 「stealth 靠 `executable_path` + 我们拼 args」 | **部分错** —— 收益 100% 来自二进制、**0% 来自 args**（四组对照） | **本轮对照实验** |
| **R5** | `C2`：seed 随机是**我们**要实现的能力 | **降级** —— 是 backend 二进制的能力，我们只转交 | 本轮实测 |

**R5 的两次自我推翻是同一个形状**：**只查一个入口就下结论**。
第一次是「只查 CLI，没查 Python API」；第二次是「只查 `patch_page`，没查它下面的
`_patch_locator_class_sync()`」。
⇒ **对本包依赖的第三方，必须查清「它到底改了哪些运行时对象」，并用对照实验证伪，
不能从名字或入口推断。**

**评审的完整记录**：
`base/ui_ops/PROFILE_POLICY_REVIEW.md`（R1 裁定）、
`base/ui_ops/PROFILE_POLICY_REVIEW_R2.md`（R2/R3 裁定）、
`base/ui_ops/ENGINE_LAYER_POSITIONING_REVIEW.md`（R4 定位裁定）、
`base/ui_ops/CLOAKBROWSER_API_REVIEW.md`（R5 裁定 + 全部探针原始输出）。

---

## 十二、这一层的定位：Browser Runtime，不是 Framework

### 12.1 为什么这件事要说清楚

我们前几轮反复找「Playwright 二次封装框架」来对标，**总是对不上**
（`PLAYWRIGHT_WRAPPER_COMPARISON.md` 的结论：那个类别在 GitHub 上极其稀疏，
唯一形态对应物是个 2021 年后未更新的早期草稿）。

**原因在生态分工**：

```
Playwright 官方 runner（pytest-playwright / @playwright/test）
    → 解决「测试怎么拿到 Browser / Context / Page」
第三方（Selenide 系 / CodeceptJS / Serenity）
    → 解决「怎么写业务用例」（POM / BDD / 断言 DSL）
```

**而「浏览器从哪里来、是谁的、怎么连、谁销毁、worker 怎么隔离」，
官方 runner 只给了 `--browser` / `--headed` 几个开关，第三方框架基本不碰。**

**这个位置在开源生态里是空的。** 我们做的是它，所以对标不上。

**本文与 `04` 篇的 `engine/` 一起，构成这一层。**

### 12.2 与 `pytest-playwright` 的关系：**对照基准，不是依赖**

**明确不引入 `pytest-playwright` 作为依赖**，理由（本机实测）：

| 项 | 我们已有 | `pytest-playwright` |
|---|---|---|
| pytest 集成 | **`pytest_plugin.py` 752 行** | ✅ |
| 会话级浏览器 | `po_engine`（会话级，xdist 每 worker 一个） | `browser`（session 级） |
| 用例级 context | `po_scope` | `context` / `page`（function 级） |
| CLI 选项 | **16 个 `--po-*`** | 10 个 |
| **产物按 worker 分片** | **`<worker>/<哈希>/`** | ❌ 不做 |
| **CI 安全阀 `--po-no-pause`** | ✅ | ❌ |
| 引擎配置（Profile/Policy） | **本文** | ❌ 只有 3 个 launch 参数 |

**引入它会多一层要适配的轮子**，而且会立刻造出**第二个「当前页」事实源**
（它的 `page` fixture vs 我们的 `Scope`）——
这正是 `01-current-state.md` 诊断的「门面状态分叉」。

**它的价值是作为行为基准**：核对我们的 CLI 覆盖面
（`BROWSER_CONTROL_AUDIT.md` §0.5 已做，结论是我们更全）。

### 12.3 为什么 `projects` 不能替代 Profile（硬证据）

Playwright Test 的 `projects` 每个条目最终都归约成一份 `use: {}` 配置。

**`projects` 的全部表达能力 = 「同一套用例跑 N 份不同配置」。**

而 `attached` 需要的六条语义：

```
Ownership    = EXTERNAL
Mutability   = READ_ONLY
close_browser    = false
cleanup_context  = false
Isolation.worker = single
context          = existing
```

**没有一条能写进 `use: {}`** —— 因为 `use` 是**给 Playwright 的启动参数**，
而这六条是**我们与那个浏览器之间的契约**。

**差别不是「更丰富」，是「不同维度」**：
`projects` 是**配置的笛卡尔积维度**，Profile 是**资源生命周期的状态**。

### 12.4 `BrowserBackend`：**一等概念，但形状是「启动输入提供者」**

> **本节在 R5 被从「留个接缝」升级为正式设计** —— 因为「现在就有三个 backend」
> （`playwright` / `cloakbrowser` / `patchright`），而且**它的形状被实测决定，不是猜想**。

**它不是启动器。** 它只回答三个问题，然后把启动权交回我们：

```python
class BrowserBackend(Protocol):
    """一个「启动输入提供者」。不接触 Playwright 驱动，不 launch。"""

    name: str
    engines: frozenset[str]                   # patchright 只支持 chromium
    launch_style: frozenset[str]              # {"launch", "persistent", "cdp"}

    def binary_path(self) -> str | None: ...   # None = 用 Playwright 自带浏览器
    def default_args(self) -> tuple[str, ...]: ...
    def ignore_default_args(self) -> tuple[str, ...]: ...
```

**为什么不是 `launch()`**（C8）：任何自己 `sync_playwright().start()` 的 backend
都只能与 `Engine` **争抢**那唯一的驱动槽位。
把它做成纯数据提供者，这个冲突**在类型层面就不可能出现**（§3.1）。

**显式的非目标**（是「违反即架构错误」，不是「默认 False 的开关」）：

```
    - 不得改写 Page / Locator / ElementHandle / Frame 的方法   （C9 / §3.3）
    - 不得自己调用 sync_playwright().start()                  （C8 / §3.1）
```

两者都由 `test_architecture.py` 守护（§7 第 5 步）。

**三个候选与它们的实测状态**：

| backend | 做法 | 实测状态 |
|---|---|---|
| `playwright` | 官方 Playwright 自带浏览器（`launch` / `cdp` / `ws` / `persistent`） | ✅ 现有四种策略 |
| **CloakBrowser**（当前选择） | 源码级补丁 Chromium + `--fingerprint` **主动伪造** | ✅ **四组对照已实测**：收益全部来自二进制（§3.2） |
| **Patchright**（候选） | 真实 Chrome + 持久化 profile + **不注入指纹**（让指纹自然为真） | ⚠️ 官方称通过 13 项检测，**我们未独立验证** |
| **`cloakserve`**（`docker` 档位的候选） | CDP server，`?fingerprint=N` 做 per-seed 隔离 | ⚠️ **走 CDP，不占进程内驱动槽位**，与 §3.1 不冲突；**未实测** |

**两条已实测的约束**（决定 backend 协议必须能表达什么）：

1. **Patchright 只支持 Chromium**（README 原文：
   「Patchright only patches **CHROMIUM** based browsers. Firefox and Webkit are **not supported**」）
   → `engines`；
2. **Patchright 的最佳实践是 `launch_persistent_context`**
   （README：「use the following configuration: `launch_persistent_context(user_data_dir=..., channel="chrome", headless=False, no_viewport=True)`」），
   而 `CloakBrowser` 走 `launch`
   → `launch_style`。

**两条思路相反，而它们对我们只是「换一个 backend」** ——
CloakBrowser 主动伪造指纹，Patchright 拒绝伪造（让真实 Chrome 的指纹自然为真）。
**这正是 backend 这个抽象存在的理由**：把「怎么弄到一个不被识别的浏览器」
从我们的 `Profile`/`Policy` 语义里隔离出去。

⚠️ **注意 `cloakserve` 是唯一不受 §3.1 驱动槽位约束的候选** ——
因为它走网络（CDP），不占进程内槽位。
**若 `docker` 档位最终采用它，`docker` 档位可能整个变成「backend + 少量配置」，
而不是我们自己管端口分配**（§5.6 待实测）。

### 12.5 公共面边界：只暴露 `Profile`，五个 Policy 类不暴露

`ui_ops/__init__.py` 的 `__all__` 现在是 **29 个符号**（有测试钉住）。

**结论**：

| 符号 | 是否进 `__all__` | 理由 |
|---|---|---|
| `Profile` | **✅ 暴露** | 使用者要写 `profile="stealth"`、要注册自定义档位 |
| `ProfilePolicy` | **❌ 不暴露** | Engine 内部语义 |
| `Ownership` / `Mutability` | **❌ 不暴露** | 同上 |
| `IsolationPolicy` / `LifecyclePolicy` | **❌ 不暴露** | 同上 |

**不写下来，实施时会顺手把六个类全加进 `__all__`** ——
那会把「实现细节」变成「公共契约」，以后再改就是破坏性变更。

### 12.6 目录落点

```
base/ui_ops/ui_ops/engine/
├── options.py       纯数据配置（既有）
├── profile.py       ← 新增：档位注册表 + 展开
├── policy.py        ← 新增：Ownership / Mutability / IsolationPolicy / LifecyclePolicy
├── backend.py       ← 新增：BrowserBackend 协议 + cloakbrowser 实现（只给 binary/args/ignore）
├── strategies.py    四种连接策略（既有，不变）
├── assembly.py      显式映射 + 签名校验（既有）
└── stack.py         资源栈（既有）
```

**`profile.py` / `policy.py` / `backend.py` 是纯数据，不 import playwright** ——
符合 `test_architecture.py` 的收口规则。

⚠️ **`backend.py` 的一个特例**：`cloakbrowser` backend 的**实现**要 `import cloakbrowser`
（惰性、在方法内），但**协议本身**不依赖任何东西。
**这仍然是可选依赖**：`profile="stealth"` 之外的使用者不需要安装 `cloakbrowser`，
未安装时报 `ConfigError` + 修复命令（§3.1.2）。

**明确不加 `workflows/` 目录**：业务编排属于 `business/` 与 `application/`；
且 `View` 的意图方法已经在表达「单页面内的业务动作」，
再加一层会造出「业务动作写在哪」的第二个答案。
（跨页面业务流当前由用例自己编排 —— 这在 `06-roadmap.md` 的迁移阶段会得到验证。）

### 12.7 暂不对外抽象成独立库

**`business/` 目前只有 1 处 `ui_ops` 引用**（实测：
`business/elbe_ui_testing_web_ops/web_ops/login_view.py`，
一个与旧 `login_page.py` 对照的**试点文件**）。

**在只有 1 个试点文件的框架上做对外抽象，等于在没有需求的情况下冻结 API。**

等 Phase 6 至少迁完一个**真实模块**，再评估。

---

## 十三、实施记录（第 1~6 步）

> 本节是**事后回写**：把落地过程中与设计稿不一致的地方记下来，
> 否则文档会与代码漂移 —— 而这份文档是设计的事实来源。

### 13.1 落地的文件与验证

| 文件 | 内容 | 测试 |
|---|---|---|
| `ui_ops/engine/options.py` | `profile` / `policy` / `launch_options` / `context_options` 四个字段；`args` 改为三态 | `test_engine_assembly.py`（+3） |
| `ui_ops/engine/assembly.py` | `_with_passthrough`：兜底字典过**目标 API 真实签名**，与具名字段**冲突即报错** | 同上 |
| `ui_ops/engine/policy.py` | `Ownership` / `Mutability` / `IsolationPolicy` / `LifecyclePolicy` / `ProfilePolicy` | `test_engine_policy.py`（5） |
| `ui_ops/engine/backend.py` | `BrowserBackend` 协议 + `PlaywrightBackend` + `CloakBrowserBackend` + `Backends` | `test_engine_backend.py`（9） |
| `ui_ops/engine/profile.py` | 五个档位 + `Profiles.expand()` 七步 | `test_engine_profile.py`（20） |
| `ui_ops/engine/engine.py` | §2.3.2 所有权一致性校验；`existing`/`forbidden` 明确报错 | `test_engine_profile_integration.py`（21） |
| `ui_ops/pytest_plugin.py` | 五个新 `--po-*`；`worker_count()`；单 worker 约束；**配置错误不再降级为 skip** | `test_pytest_plugin.py`（+5） |
| `tests/test_architecture.py` | 五条不变式 | 10 条架构测试 |

**合计验证：`base/ui_ops/tests` + `base/playwright_ops/tests` = 532 passed, 3 skipped**
（落地前基线 436 + 28 = 464 passed）。

### 13.2 与设计稿的偏离（四条，都有理由）

**① 没有引入 `ResolvedEngineOptions` 这个新类型**（§2.8 原本写的是它）。

改为：`Profiles.expand()` 返回**已解析的 `EngineOptions`**，档位语义存在
新增的 `EngineOptions.policy` 字段里。

*理由*：引入第二个 options 类型意味着它要穿过 `Engine` / 四个策略 / `Assembly` /
`pytest_plugin` 五处，改动面与「一个字段 + 一处查表」完全不成比例 ——
而设计要的**功能**（引擎能做所有权校验）用字段就够了。
另外 `policy` 字段顺带解决了**展开的幂等性**：见下条。

**② `EngineOptions.args` 的默认值从 `()` 改成 `None`**（这是三态的必要条件）。

三态要求区分「继承」与「清空」，而原来的默认值 `()` 恰好就是「清空」——
于是 `EngineOptions(profile="stealth")` 会**清空**指纹参数，
与 §2.6.1 自己的例子（`profile="stealth"` → 继承档位参数）矛盾。

改默认值的影响面已核查：全仓没有一处依赖 `EngineOptions().args == ()`，
显式传 `[]` / `()` 的两条既有断言行为不变。

**③ 多了一个 `--po-clear-args`**（§7 第 6 步只列了四个开关）。

三态的第三态（清空）在 CLI 上**表达不出来**：
`_coerce` 把空串当作「这一级没配置」（这是三级覆盖机制的地基），
所以 `--po-args=""` 只会退化成「继承」。因此清空必须是一个独立开关。

并且 `--po-args` 做成**可重复选项**而不是逗号分隔 ——
`--window-size=1920,1080` 自己就含逗号，逗号分隔会把它切成两个非法参数
（一个「看起来能用、实际传错」的静默失效）。

**④ `ignore_default_args` 沿用 `args` 的三态，而不是「使用者覆盖后端」**。

若允许覆盖，`launch_options={"ignore_default_args": ["--disable-gpu"]}`
会**静默丢掉** `--enable-unsafe-swiftshader`（实测：丢了它 WebGL 退化成
`SwiftShader`，一个显著的自动化特征）—— 与 `args` 被覆盖时丢掉指纹参数
是**同一个失效模式**，因此用同一套规则。

### 13.3 落地时发现的一个**假绿**

`po_engine` 原本把所有 `ConfigError` 都降级成 `skip`。于是
`--po-profile=stealth` 在一台没装 `cloakbrowser` 的机器上会变成
**「7 passed, 3 skipped」的全绿** —— 档位名义上生效、实际整个没用上。

**根因是两种 `ConfigError` 被合并处理**：

* `pick_channel` 报的「这台机器没有可用浏览器」是**环境**问题 → `skip` 是对的；
* `Profiles.expand` 报的「你让我用 stealth，但依赖没装」是**配置**问题 → 必须报错。

已拆开。**这条与 §11 的教训同类：能「跳过」的错误最容易被用来掩盖失败。**

### 13.4 尚未做（明确记下，不假装完成）

| 项 | 为什么没做 | 影响 |
|---|---|---|
| ~~**`attached` 的借用 context 模式**~~ | ✅ **已于 2026-09-14 落地**（`Context(borrowed=True)`） | — |
| ~~**`docker` 的 worker 端口隔离**~~（§5.5） | ✅ **已于 2026-09-17 落地**：`engine/endpoint.py` 的纯函数分配器（`gw0→9222` / `gw1→9223` …），由 pytest 层在装配期调用后经 `EngineOptions.endpoint` 传入。14 条纯逻辑回归 + 3 次破坏性验证；端到端曾用本机 `wslc` 实测四路互不串（**一次性证据，未进回归网**，理由见 §七.2 ⑥） | — |
| **C10 的「版本进证据包」** | 证据包目前**不记录引擎配置**，需要先决定一个新接缝 | 版本已可用 `CloakBrowserBackend.binary_version()` 读到，但还没进证据包 |
| **`docker` 成本四组实测**（§7 第 8 步） | 需要容器环境。**本机 `wslc` 已验证可起多容器**（2026-09-17），四组配置现在做得成，只差真的量一遍 | 档位的存在理由仍未验证（§5.6 原样保留） |

### 13.5 R8 修订：从「不匹配就警告」改为「**钉版本 + 自动修复**」

**需求方原话**：

> 启动前检查版本，版本不匹配尝试**通过命令**下载对应版本的二进制文件

#### 13.5.1 先核实：「通过命令下载」这条路**不存在**

这一条是**实测**结论，不是推测：

| 入口 | 能不能钉版本 |
|---|---|
| `cloakbrowser install`（CLI） | ❌ **不接受任何参数** —— `usage: cloakbrowser install [-h]` |
| `cloakbrowser update`（CLI） | ❌ 只会装**更新**的版本 |
| `ensure_binary(license_key=None)` | ❌ **没有 `version` 参数**，且它固定下载 `CHROMIUM_VERSION` |
| `CHROMIUM_VERSION`（公开符号） | ✅ 有，值是 `146.0.7680.177.5` —— **判据现成** |
| `binary_info()['bundled_version']` | ✅ 就是它；`['version']` 是**可能已被改写**的实际生效版本 |
| `download.get_binary_path(version=…)` | ⚠️ **私有** |
| `download._download_and_extract(version=…)` | ⚠️ **私有**，且是**唯一**能下载指定版本的入口 |

**结论**：「检查版本」可以完全用公开面做；「下载**对应**版本」只能走私有函数
（与 §3.1.3 的 `_resolve_proxy_config` 同一类依赖）。
已在 `backend.py` 里把这条依赖**集中到一处**并写明理由，
用 `getattr` 逐级取、缺失时抛带修复命令的 `ConfigError`（而不是 `AttributeError`）。

#### 13.5.2 落地形态：「读」与「修」分成两个方法

原设计只让 backend 提供一个 `binary_path()`，并且要求它**不产生网络活动**
（§7 第 4 步的判据）。但「检查 + 修复」必然产生网络活动，两者不能是同一个方法 ——
否则**任何做诊断的代码**（打印配置、写证据包、跑一次 `--help`）都可能顺手触发
一次 536MB 下载。因此拆成：

| 方法 | 网络活动 | 谁调它 |
|---|---|---|
| `binary_path()` | **无**（纯读） | 诊断、报告、证据 |
| `version_status()` | **无**（纯读，比对 `CHROMIUM_VERSION` vs `binary_info()['version']`） | 诊断、测试 |
| `prepared_binary_path()` | **可能下载** | **只在装配期**（`Profiles.expand` 的二进制解析步骤） |

优先级不变（§3.1.2）：**使用者显式给的 `executable_path` > 环境变量 > 缓存**。
其中「环境变量」这一档还会**跳过整个版本检查** —— 使用者已经自己钉住了，
我们再去下载一份他根本不会用的二进制是错的。

#### 13.5.3 与 C10 原文的关系

C10 的第一条（**绝不调用 `ensure_binary()`**）**保持不变**，理由不变：
它会起两个 daemon 线程查 PyPI / 可能下载新版 / 无条件改写版本标记，
并且必现 stderr 污染（实测）。

C10 的第二条**被本次修订取代**：

```
原：不匹配时**警告，不阻断**
新：不匹配时**下载对应版本**（装配期一次做完），失败才报错（含手工修复命令）
```

「警告不阻断」之所以不够：它把「前提已经失效」这件事交给了人去注意，
而漂移是**静默**发生的（由别的进程的后台线程写入标记文件）。
**能修的就不该只报告。**

#### 13.5.4 顺带确认的两件事

* **`CLOAKBROWSER_AUTO_UPDATE=false` 是公开的**，源码里两个后台线程的目标函数
  都会因它早退（`download.py:825` / `887`）⇒ 设了它就等于**从源头关掉自动更新**。
  我们没有替使用者设这个环境变量（改别人的 `os.environ` 是副作用），
  但它是「离线/CI 环境下想彻底根除漂移」的官方开关，记在这里备用；
* `binary_info()` 的 `binary_path` 报告的是**实际生效**版本那一份。
  因此漂移发生时，**只用它会拿到漂移后的二进制** ——
  这正是「钉版本」必须自己解析路径、而不能只信 `binary_info()` 的原因。

### 13.6 R8 反向铆钉：把 **Playwright** 那一端也钉住

**需求方原话**：

> 那就反向铆钉 playwright 版本

#### 13.6.1 为什么「反向」

§13.5 钉的是**第三方给我们的东西**（CloakBrowser 的二进制）。
但那条链上还有另一端**没有任何铆钉**，而且它是被一个**敞开的约束**拉着的：

```
pyproject.toml      playwright==1.62.0            ← 我们钉住了
cloakbrowser        playwright>=1.40              ← 上界敞开（实测它的 requires_dist）
CHROMIUM_VERSION    146.0.7680.177.5              ← 它自己钉的二进制
compat.py           REQUIRED_VERSION = "1.62.0"   ← **相等**语义：过高过低都硬失败（§14.7 落地）
```

**「反向」= 从我们这一端把 Playwright 也钉住。**
单独看任何一端都看不出「这个组合有没有验过」，
因为真正被约束的东西是 **Playwright 驱动 × 那个 Chromium 构建**：

* Playwright 自带的 Chromium 与 146 相差很远（当前钉定的 1.62.0 自带的是 Chrome 151 那一系，见 §14.7）；
* 「能用」是我们靠 `launch(executable_path=…)` **实测**出来的（§3.2 四组对照）；
* CDP 是有版本的协议，**「高版本通常向后兼容」这句话在这里不成立** ——
  它保证的是 Playwright 与**它自己那个 Chromium** 的兼容，不是与一个更新的外部构建的兼容。

#### 13.6.2 被取代的旧决定（必须写清楚，否则是静默改契约）

`compat.py` 原来的模块文档写着：

> **为什么只有 warning 而没有上限硬失败**：高版本通常向后兼容……
> 把上限做成硬失败会让「换个新环境」变成一件需要改框架的事。

那个理由**对官方浏览器路径仍然成立**，因此它没有被推翻 —— 
而是被**限定**了适用范围：一旦用上独立二进制，约束对象就从「Playwright 自己」
变成「驱动 × 外部构建」这一对，而这一对只能靠实测。
（`04-engine-layer.md` 的版本垫片决策也据此收窄。）

#### 13.6.3 落地形态

| 内容 | 位置 |
|---|---|
| `TESTED_PAIRS` —— **唯一**记录「我们验过哪些组合」的地方；每条都带**证据**字段（没证据的组合不许进表） | `engine/compat.py` |
| `repair_command()` —— 确切的一条修复命令（报错与 CI 提示**共用一份**，不各写一遍） | 同上 |
| `check_pinned()` —— 判据是**相等**，不是「在区间内」；过高过低都硬失败 | 同上 |
| `ensure_supported()` —— 引擎启动关卡，**改为走铆钉** | 同上；`Engine.start()` 不变 |
| `check()` —— **区间**语义保留（公共问答仍然有意义），测试继续覆盖它 | 同上 |
| `pairing_note()` —— 核对 Chromium 那一端，**纯读**、不下载 | `engine/backend.py` |

**报错必须能照着修**，因此消息里有四样东西（都有测试钉着）：

1. 已装版本 + 钉住版本 + **方向**（高/低是两种不同的排查方向）；
2. `pip install playwright==1.62.0`（来自 `repair_command()`，版本取自 `compat.REQUIRED_VERSION`）；
3. **实测组合**（否则使用者不知道被约束的到底是什么）；
4. 合法升级路径：跑一遍全量回归，然后把
   `REQUIRED_VERSION` / `TESTED_VERSION` / `TESTED_PAIRS` **一起**更新
   （三者都在 `compat.py` 一处）——**不是改代码逻辑，是更新记录的事实**。

#### 13.6.4 `pairing_note()` 为什么两端都要查

这是实施时发现的一个**容易只做一半**的地方：

| 漂移方式 | 只查 `effective` | 只查 `pinned` | 两端都查 |
|---|---|---|---|
| 自动更新改写标记 → 用上别的 Chromium | ✅ 抓到 | ❌ 漏 | ✅ |
| **包装器升级** → `CHROMIUM_VERSION` 变了 | ❌ **漏** | ✅ 抓到 | ✅ |

第二种尤其隐蔽：包装器升级后 `effective` 往往**还停在旧值**
（旧的缓存还在，标记也没被改写），于是「我们钉的目标已经换了」这件事
`effective` 完全看不出来。**而它恰恰是「组合已经变了」的信号。**

#### 13.6.5 根因不在我们这边（诚实记下）

`cloakbrowser` 的 `requires_dist` 是 `playwright>=1.40`，**上界敞开**。
这意味着：**它的每一次版本更新都自称兼容任意更新的 Playwright**，
而实际上「驱动 × 它的二进制」这一对只能由我们实测。

**为什么不能靠改元数据解决**（R8 落地时不成立的说法已删）：我们**没有**办法通过
改自己的声明来修好它 —— `playwright==1.62.0` 已经写在 `pyproject.toml` 里，
它只能约束**解析**（pip / uv 会照它选版本），**约束不了别人声明的 `>=`**；
而且 `04-engine-layer.md` 里**并没有**关于版本垫片的决策条目
（那里只有一行表格提及 `compat.py`），因此本节的依据只有以下两条：
`cloakbrowser` 的 `requires_dist` 实测值，和 `compat.py` 自己的模块文档。

这里的做法是**运行时**把它铆住（启动关卡），并把根因记在此处；
* 若将来它把上界收紧（或提供官方的「配套版本」声明），
  本节的 `TESTED_PAIRS` 就可以退化为「跟着它的声明走」。

**这也解释了为什么 §13.5 的 `pinned_version()` 要「跟着 `CHROMIUM_VERSION` 变」，
而 `TESTED_PAIRS` 必须手写**：前者是**路径解析**（必须用它的期望版本），
后者是**事实记录**（我们验过哪些组合）。两者混为一谈就会漏掉上面那张表的第二行。

### 13.6.6 ⚠️ 本轮修正的一个**事实错误**（必须留档）

R8 落地时我先写下的是**一个常量**：

```python
TESTED_PAIRING = ("1.48.0", "146.0.7680.177.5")   # ← 假的
```

**它是假的，而且假的方式很典型**：两个事实各自为真，拼成一对才是假的。

| 谁 | Playwright | 浏览器来源 | 验过什么 |
|---|---|---|---|
| 项目 `.venv` | **1.48.0** | Playwright **自带** | 框架 550 条测试 |
| 另一个解释器（探针都跑在这里） | **1.56.0** | **独立二进制** Chromium 146.0.7680.177.5 | 路线 A / 四组对照 / `humanize` / 生命周期 / 共存 |

原因很朴素：**`cloakbrowser` 只装在那一个解释器里**（项目 `.venv` 刻意不装它，
§3.4.6 的「装了才用」），所以**所有独立二进制的实测都跑在 Playwright 1.56.0 上**。
而「Playwright 1.48.0 × Chromium 146.0.7680.177.5」这一对**从来没有跑过**。

**假记录比没有记录更糟**：它会让 `pairing_gap()` 对那个从未验证的交叉组合
回答「已验证」，于是铆钉恰好把最需要拦的那一对放过去。

**修正后的形态**：改成一张**带证据的组合表**，而不是一个常量 ——
因为真实情况就是「不同的浏览器来源各自在各自的 Playwright 上验过」，
用一个常量表达必然要把其中一半说成假的。

```python
TESTED_PAIRS = (
    TestedPair("1.62.0", None, None, "全量回归通过（官方自带浏览器）"),
    TestedPair("1.62.0", "146.0.7680.177.5", "0.4.3", "probes/ 全部探针重跑"),
)
```

> **第四字段 `cloakbrowser` 是 2026-09-19 补的**（见 §14.7.1）：
> 它记录实测时的**包**版本，`None` = 这条路径没用到那个包。
> 理由与它的守护见 §14.7.1。

**新增的三条断言**（都用「破坏性验证」确认过会失败）：

1. 每条记录必须有非空 `evidence` —— 否则它是愿望不是事实；
2. 每对 Playwright 版本必须可解析且在支持区间内；自带浏览器那一对必须
   **恰好等于** `REQUIRED_VERSION` / `TESTED_VERSION`；
3. **交叉组合必须被判成缺口**：`pairing_gap("1.48.0", "146.0.7680.177.5")`
   必须返回非空 —— 这条就是为了让上面那种写法**再也通不过**。

#### 由此暴露的真实缺口 —— **已按 B 路线补齐（同日）**

> **项目 `.venv`（Playwright 1.48.0）从未真正拉起过 cloakbrowser 二进制。**
> 也就是说 `--po-profile=stealth` 在 `.venv` 里的实际可用性**当时没有证据**。

两条路径，需求方选了 **B**：

* A：把 `.venv` 的 Playwright 提到 1.56.0 —— 会让框架依赖跟着第三方包的兼容性走；
* **B（已执行）：把 `cloakbrowser` 装进 `.venv`，在 1.48.0 上重跑全部独立二进制探针**，
  通过后把 `(1.48.0, 146.0.7680.177.5)` 正式写进 `TESTED_PAIRS`。

##### 执行步骤与结果

```powershell
# ① 装进项目解释器；--no-deps 保证 playwright 绝不被碰（httpx / cryptography 已在）
uv pip install --python .venv\Scripts\python.exe --no-deps "cloakbrowser==0.4.3"
# ② 探针要用的进程级工具（原本只在另一个解释器里有）
uv pip install --python .venv\Scripts\python.exe psutil
# ③ 探针的控制组需要 Playwright 自带的 Chromium（.venv 里原本没有）
.venv\Scripts\python.exe -m playwright install chromium
```

安装后核对：`cloakbrowser 0.4.3` / **`playwright 1.48.0`（未被动过）** /
`CHROMIUM_VERSION = 146.0.7680.177.5`。

##### 九个探针在 1.48.0 上的重跑结果（**逐条复现**）

| 探针 | 1.56.0（原 R5 证据） | **1.48.0（本次）** | 一致 |
|---|---|---|---|
| `_probe_route_a.py` | 可行 + 并发 2 实例 | 可行 + 并发 2 实例；`webglRenderer=ANGLE (NVIDIA, RTX 5070 Ti)` 真 GPU | ✅ |
| `_probe_stealth_source.py` | C1=C2=C3 ≠ C4 | **C1=C2=C3 ≠ C4**，C4 独有 8 项指纹 | ✅ |
| `_probe_lifecycle.py` | 6→0；`pw.stop()` 幂等 | 6→0；驱动可复用；`pw.stop()` 幂等 | ✅ |
| `_probe_launch_close.py` | 两组父进程同为 `node.exe` | 两组父进程同为 `node.exe(pid=21604)`；两组残留均 0 | ✅ |
| `_probe_pid_leak_check.py` | 我们 6→0；用户 Chrome 29→29 | 我们 6→0；用户 Chrome 25→25 不受影响 | ✅ |
| `_probe_asset_lifecycle.py` | `binary_info()` 0 请求 | `binary_info()` 0 请求；`ensure_binary()` → PyPI + GitHub API | ✅ |
| `_probe_coexist.py` ×5 | 4 失败 + 串行 OK | **4 失败 + 串行 OK，且错误文本逐字相同** | ✅ |
| `_probe_humanize.py` | 四项契约被破坏 | 四项契约被破坏（多匹配静默点第 1 个 / `button='right'`→左键 / `position` 丢失 / MRO 脱离 Playwright） | ✅ |
| `_probe_humanize_cost.py` | 33.4 → 4165.3 ms | 33.6 → 4274.1 ms（≈ **127×**） | ✅ |

##### 顺带纠正的两处记录不准确

1. **`_probe_coexist.py` 的失败机制**原来被概括成「进程级驱动槽位被占」。
   实测错误文本是 `It looks like you are using Playwright Sync API inside the asyncio loop`
   —— 机制是 **`cloakbrowser` 0.4.3 内部留下了一个 asyncio 事件循环**，
   之后同线程的任何 sync API 调用都会失败。**两个 Playwright 版本上的错误文本逐字相同**，
   因此结论（不能共存）不变，但机制描述已按实测改写（`probes/README.md`）。
2. **`_probe_lifecycle.py` 在 `.venv` 里原本打不出进程数**（`psutil 可用: False`），
   补装后才拿到 6→0 的实测；这类「探针依赖缺失导致结论退化成定性」的情况
   已在 `probes/README.md` 写明。

##### 现在的状态

`stealth` 档位在**项目 `.venv` 里**也已是**有证据**的：
`TESTED_PAIRS` 同时记录了三对（自带浏览器×1.48.0、独立二进制×1.48.0、独立二进制×1.56.0），
`pairing_gap()` 会如实报出任何**不在表里**的组合。

##### 依赖声明债 —— **已闭合（同日）**

上一版记的债是：`cloakbrowser` 与 `psutil` 装进了 `.venv` 却**没有写在
`pyproject.toml` 的任何依赖组**，于是「在项目解释器上复现独立二进制探针」这一步
不可从仓库声明复现。已补上两个**可选组**：

```toml
[project.optional-dependencies]
stealth = ["cloakbrowser==0.4.3"]   # 用 stealth 档位
probes  = ["psutil>=5.9"]           # 复现 probes/ 的进程级证据
```

`cloakbrowser` 用 `==` 而不是 `>=`，与决策 C11 一致：
它的 `requires_dist` 是 `playwright>=1.40`（上界敞开），
而我们的证据恰好是 `0.4.3` 的 `CHROMIUM_VERSION`。

##### `uv lock` 重生成的结果（**逐包对照**，不是「看着没变」）

| | 基线 | 重生成后 |
|---|---|---|
| `[[package]]` 数 | 119 | **121** |
| 既有包**被改版本** | — | **无** |
| **被移除**的包 | — | **无** |
| 新增 | — | `cloakbrowser 0.4.3`、`psutil 7.2.2` |
| `playwright` | 1.48.0 | **1.48.0**（未被动） |
| `uv lock --check` | 0 | **0** |

（对照方式：用 `tomllib` 解析新旧锁文件的 `name → version` 映射并求差集，
而不是比对文本 —— 文本 diff 会把锁文件里无关的哈希重排也报成「变化」。）

##### ⚠️ 由此发现的一件事：**这个仓库里不能跑 `uv sync`**

重生成锁文件后顺手做了 `uv sync --dry-run`，结果是**破坏性**的：

```
Would uninstall 21 packages   (不带可选组)
Would uninstall 19 packages   (带 --extra stealth --extra probes)
  - pyside6 / pyside6-addons / pyside6-essentials / shiboken6   ← desktop/ 的 GUI
  - pyinstaller / pyinstaller-hooks-contrib / altgraph / pefile / pywin32-ctypes
  - matplotlib / contourpy / cycler / fonttools / kiwisolver / python-dateutil / six
  - setuptools
```

原因：本仓库的 `.venv` 是一个**超集**环境 —— 里面还装着 `desktop/` 的依赖
（见 `desktop/requirements-desktop.txt` / `requirements-build.txt`），
而它们**不在本项目的锁文件里**。`uv sync` 会把环境同步成「恰好等于锁文件」，
于是这些包会被卸掉。可选组**救不了**这一点：
带上 `--extra stealth --extra probes` 只是让那两个包不被卸（21 → 19），
`pyside6` 等照样在卸载清单里。

**因此本仓库的正确安装方式是 `uv pip install`**（本文档与
`base/ui_ops/probes/README.md` 都按这个写），
可选组的作用是**声明与锁定**，不是「用 `uv sync` 一键装」。

---

## 十四、第三方依赖升级：会发生什么、怎么升、怎么处理

> 起因：需求方问「cloakbrowser 会出现升级版本变更的情况吗？如何升级如何处理？」
> 本节把答案落成**可执行的 runbook**，因为这个问题会周期性重复出现
> （实测发布节奏见 §14.3）。

### 14.1 三条**互相独立**的版本通道

把这三条混在一起是误判的根源 —— 它们各自由不同的事情触发：

| 通道 | 什么会变 | 谁触发 | 会**自己**变吗 |
|---|---|---|---|
| **① Python 包装器**（`cloakbrowser` 0.4.3 → 0.5.10） | 代码、私有函数布局、公开 API；**可能**顺带改 `CHROMIUM_VERSION` | 只有 `pip install -U` / 我们改可选组 | **不会自动装**。但它的后台线程会往 **stderr** 打 `Update available: ...`（每进程必现） |
| **② 期望的二进制版本**（当前平台的 `get_chromium_version()`） | 五段式版本号 | 只在①升级时**才可能**变 | 只随①变 |
| **③ 实际生效的二进制**（`get_effective_version()`） | 缓存里最终用哪一份 | `ensure_binary()` 的后台下载会**改写版本标记文件** | ⚠️ **会**（前提是有人调用过 `ensure_binary()`） |

**关键**：③ 是唯一会**静默**变化的通道，而它恰好由我们明确禁用的入口触发（决策 C10）。
我们不调 `ensure_binary()`，所以 ③ 在我们这条路径上不会自己变 ——
但**别的进程**（使用者手敲 `cloakbrowser install`、其它项目、MCP server）可能改写它，
这正是 C10 修订里「体检 + 修复」要处理的场景。

### 14.2 实测：0.4.3 → 0.5.10 到底变了什么

用真导入（把 0.5.10 装到独立目录、`PYTHONPATH` 指过去，**不碰任何现有环境**）
逐项核对，结论是**升级到 0.5.10 对我们这条路径是低风险的**：

| 检查项 | 结果 |
|---|---|
| `CHROMIUM_VERSION` | **没变**（两版都是 `146.0.7680.177.5`）⇒ 期望的二进制不变 |
| `binary_info()` 的键 | 完全一致（含 `bundled_version` / `platform` / `download_url`） |
| `get_default_stealth_args()` | 同形态，仍是 `--no-sandbox` + 随机 `--fingerprint` + `--fingerprint-platform` |
| `DOWNLOAD_BASE_URL` / `GITHUB_DOWNLOAD_BASE_URL` / `UPDATE_CHECK_INTERVAL` | 均未变 |
| 我们依赖的符号 | **全部仍在**：`get_binary_path(version=)`、`get_download_url(version=)`、`_download_and_extract(version=)` |
| 我们的五个入口跑在 0.5.10 上 | `binary_path()` / `version_status()` / `default_args()` / `ignore_default_args()` / `pairing_note()` **全部正常**，且全程零下载 |
| ⚠️ 私有函数**挪了位置** | `get_binary_path` / `get_download_url` / `get_effective_version` 从 `download.py` **移到 `config.py`**；但 `download` 里仍然可访问（re-export），所以我们的 `getattr(download, ...)` 照旧工作 |
| ⚠️ `get_effective_version` 签名变了 | 新增 `release_channel` 参数（我们不调用它） |

**教训**：私有依赖**这次没坏，但它确实被移动过**。
所以那条 `getattr` 逐级取 + 缺失时抛带修复命令的 `ConfigError` 的写法不是过度防御 ——
它把「对方重排内部结构」从一次难懂的 `AttributeError` 变成一条可读的报错。

### 14.3 发布节奏（为什么必须铆钉）

| | |
|---|---|
| PyPI 上的版本数 | **73** 个（2026-02-22 → 2026-08-30） |
| 平均间隔 | **2.6 天一个版本** |
| 近 8 个版本 | 0.5.3 → 0.5.10，集中在 2026-07-30 ~ 2026-08-30 |
| 我们钉住的 | `0.4.3`（**落后 7 个版本**） |

一个平均 2.6 天发一版的依赖，**不可能靠人记得去跟**。
这就是 C10/C11 那套「体检 + 修复 + 记录实测组合」存在的理由。

### 14.4 升级 runbook

```powershell
# ── ① 装新版本。--no-deps 是关键：绝不能让它动 playwright ──────────────
#    （它的 requires_dist 是 playwright>=1.40，上界敞开 —— 见决策 C11）
uv pip install --python .venv\Scripts\python.exe --no-deps "cloakbrowser==<新版>"

# ── ② 立刻核对 playwright 没被拖走 ──────────────────────────────────
.venv\Scripts\python.exe -c "import importlib.metadata as m; print(m.version('playwright'))"
#    期望 1.62.0（= compat.REQUIRED_VERSION；改版本时这里也要跟着改）

# ── ③ 核对三条通道各自的值 ─────────────────────────────────────────
.venv\Scripts\python.exe -c "import cloakbrowser as c; from cloakbrowser import config as g; print('wrapper =', c.__version__); print('期望二进制(平台) =', g.get_chromium_version()); print('展示常量 =', c.CHROMIUM_VERSION); print('实际二进制 =', c.binary_info()['version'])"

# ── ④ 同步声明与锁文件 ────────────────────────────────────────────
#    改 pyproject.toml 的 stealth 可选组版本号，然后：
uv lock
uv lock --check          # 期望退出码 0

# ── ⑤ 重跑探针（结论会随版本变，必须重跑而不是沿用）────────────────
.venv\Scripts\python.exe base\ui_ops\probes\_probe_route_a.py
.venv\Scripts\python.exe base\ui_ops\probes\_probe_stealth_source.py
.venv\Scripts\python.exe base\ui_ops\probes\_probe_lifecycle.py
.venv\Scripts\python.exe base\ui_ops\probes\_probe_launch_close.py
.venv\Scripts\python.exe base\ui_ops\probes\_probe_pid_leak_check.py
.venv\Scripts\python.exe base\ui_ops\probes\_probe_asset_lifecycle.py
.venv\Scripts\python.exe base\ui_ops\probes\_probe_humanize.py
foreach ($s in @("1_own_first","2_cloak_first","3_relaunch","4_two_live","5_our_launch_after")) {
  .venv\Scripts\python.exe base\ui_ops\probes\_probe_coexist.py $s
}

# ── ⑥ 把新的实测组合写进 TESTED_PAIRS，并跑全量回归 ─────────────────
.venv\Scripts\python.exe -m pytest base/ui_ops/tests base/playwright_ops/tests -q
```

### 14.5 升级后：框架自动做什么 vs 人必须做什么

| | 内容 |
|---|---|
| **自动** | `pinned_version()` 跟着**平台**版本走；`version_status()` 报出一致/漂移；`prepared_binary_path()`（装配期）在钉住版本缺失时**下载对应版本**；`pairing_note()` 报出「这个组合没验过」 |
| **必须人工** | 重跑探针（§14.4 ⑤）；把新的 `(Playwright, Chromium)` 写进 `compat.TESTED_PAIRS`（§14.4 ⑥）；更新 `pyproject.toml` 的 `stealth` 可选组 + `uv lock` |
| **不需要做** | 改框架代码 —— 除非 §14.2 那种「私有函数被移动/改名」发生，那时会抛**带修复命令的** `ConfigError`，按提示处理 |

### 14.6 本轮顺带更正的两个事实

#### 14.6.1 下载体积：**536MB**，不是 146MB（我写错了）

我此前在代码与文档里 **20 处**写了「约 146MB」。
核查后：**厂商源码里根本没有任何字节数**（只有 GeoIP 的 ~70MB），
那个「146」是**我把 Chromium 主版本号 `146.0.7680.177.5` 当成了大小**。

实测口径（`HEAD get_download_url()` 的 `content-length`）：

```text
https://cloakbrowser.dev/chromium-v146.0.7680.177.5/cloakbrowser-windows-x64.zip
-> 200  content-length = 562,004,238  (536.0 MB)
```

与解压后目录占用（535.9 MB）吻合。已全部更正为 **536MB**，
并在 `probes/_probe_asset_lifecycle.py` 的头部留下更正说明。
**这 3.7 倍的差距是有实际后果的**：自动触发一次下载的代价比我此前描述的大得多。

#### 14.6.2 `pinned_version()` 用错了常量（非 Windows 上的真 bug）

`CHROMIUM_VERSION` 的语义是「**跨平台的最新值，仅供展示/参考**」
（0.5.10 `config.py` 注释原话），而**各平台的实际版本不同**：

| 平台 | 该版本的实际 Chromium |
|---|---|
| windows-x64 / linux-x64 | `146.0.7680.177.5` |
| linux-arm64 | `146.0.7680.177.3` |
| darwin-arm64 / darwin-x64 | **`145.0.7632.109.2`** |

我原来的 `pinned_version()` 读的是展示常量 ⇒ 在 macOS / linux-arm64 上**两个方向同时错**：

1. 按 x64 的版本算缓存路径 → 找不到 → 触发一次**该平台并不存在**的版本下载；
2. 把实际正常的平台版判成「漂移」→ 每次运行都报假警。

已改为走 `config.get_chromium_version()`（按平台查表、缺表项回落展示值），
并加了两条断言：**平台值优先于展示值**、**两者不同时不算漂移**。
`get_chromium_version` 不在 `__all__` 里，属于同一类已知私有依赖，
已记入 `backend.py` 模块文档的私有依赖表。

> ⚠️ 由此推出一个**尚未处理**的点：`TESTED_PAIRS` 记的 `(Playwright, Chromium)`
> 其实是**平台相关**的 —— 我们只在 **windows-x64** 上验过。
> 目前不需要改结构（平台修正后，非 Windows 上 `pairing_gap()` 会如实报「没验过」，
> 这正是想要的行为），但**不要**把这条记录当成跨平台结论。

### 14.7 升级的**动机**：0.5.10 把「钉版本」变成了公开能力

这是本次核查最重要的发现，它**推翻**了 §13.5 的一个结论。

§13.5 的结论是「公开面无法钉二进制版本，只能靠私有 `_download_and_extract(version=)`」——
**那对 0.4.3 成立，对 0.5.10 不成立**。0.5.10 新增了公开的版本钉定入口：

| 入口 | 0.4.3 | 0.5.10 |
|---|---|---|
| `CLOAKBROWSER_VERSION` 环境变量 | ❌ 不存在 | ✅ **公开** |
| `ensure_binary(browser_version=…)` | ❌ 只有 `license_key` | ✅ **公开参数** |
| `binary_info(browser_version=…)` | ❌ 无参数 | ✅ **公开参数**（纯读；实测钉到 `148.0.7778.215.2` 也不下载） |
| `CLOAKBROWSER_RELEASE_CHANNEL`（stable/preview） | ❌ | ✅ |
| `config.normalize_requested_version()` | ❌ | ✅ |

⇒ **升级到 ≥0.5.10 后，我们可以把两处私有依赖换成公开面**：

* **探测**（现在用私有 `download.get_binary_path(version=)`）
  → 可换成公开的 `binary_info(browser_version=PIN)`（同为纯读）；
* **下载对应版本**（现在用私有 `download._download_and_extract(version=)`）
  → 公开面只有 `ensure_binary(browser_version=PIN)`，而它会起自动更新线程 ——
  但那条线程是**公开开关** `CLOAKBROWSER_AUTO_UPDATE=false` 能关掉的（§13.5.4 已记）。

**这是一次真正的「用升级换掉私有依赖」的机会**，但涉及
「框架是否替使用者设环境变量」这个副作用决策，因此**没有擅自实施**，
作为升级的主要收益记在此处。

---

### 14.7 实际执行记录：**Playwright 1.48.0 → 1.62.0**（2026-09-14）

> 本节是上面那份 runbook 的**第一次真实执行**（此前只有 cloakbrowser 那一侧的经验）。
> 记下来的理由：runbook 只有在真跑过一次之后才知道哪一步会咬人。

**结果：全量回归 602 passed / 2 skipped —— 与升级前逐字相同，14 个版本零行为回归。**
（升级后 603 → 605 passed 是因为本轮为 P11-④ 新增了 3 条测试。）

| 步骤 | 实际发生的事 |
|---|---|
| 目标版本可装性 | 清华镜像有 `1.62.0`；连带 `pyee` 12.0.0 → 13.0.1 |
| 浏览器依赖 | **不需要下载**：`ms-playwright` 里早已有 1.62 要求的 `chromium-1234`（Chrome `151.0.7922.34`，与发行说明逐字一致）与 `ffmpeg-1011` |
| 依赖声明 | `uv lock --upgrade-package playwright` 只动了 playwright + pyee（27 行），其余 119 个包未动；`uv lock --check` exit 0 |
| 铆钉 | `test_engine_compat.py::test_compat_reads_installed_version_and_describes_it` 立刻报出「依赖漂移了，应当同步更新 compat 的声明」——**铆钉按设计工作** |
| `TESTED_PAIRS` | 两条轴各自挣到证据：自带浏览器轴 = 全量回归；独立二进制轴 = **10/10 探针复现记录的判定**（含 `_probe_coexist ×5` 的「4 失败 + 串行 OK、错误文本逐字相同」，见 `probes/README.md` 的跑法） |
| ⚠️ **咬人的地方** | `tests/test_pytest_plugin.py` 的 `_chrome_pids()` **把进程名硬编码成 `chrome.exe`**，而 1.57 起无头模式改用 `chrome-headless-shell.exe` → 残留检测**静默失效**。被 `test_our_browser_is_distinguishable_from_the_users`（正面对照）当场抓住 —— 那条测试的 docstring 早就预言了这一幕。已改为查一张显式映像名表 |
| ⚠️ 第二处 | `test_engine_compat.py` 里 **3 处硬编码 `1.48.0`**（含 `check("1.49.0")` 期望发 warning —— 在 `TESTED=1.62` 下它不再发）。已全部改成**从常量推导**，下次升级不用再动 |
| 未受影响（核对过） | `to_be_editable` 对非可编辑元素改为抛异常（1.50）——现有用例用的是真 `<input>`；`page.accessibility` 移除（1.57）、`_react`/`:vue`/`:light` 移除（1.58）、通配符 URL 语义变更（1.52）——**均未使用** |
| 顺带解锁 | `Locator.filter()` 自 **1.51** 起有 `visible` 参数 ⇒ `Element.where(visible=)` 那条「末端必须是非 CSS 就报错」**不再是引擎限制**（见 `ui/element.py` 的 note，列入待办） |

**runbook 要补的一条**：`TESTED_PAIRS` 的**自带浏览器轴只允许一条记录**（多了会让
「我们现在跑在哪一版上」不可回答，`test_tested_pairs_are_internally_consistent` 机械守护），
而**独立二进制轴允许留历史**。这个不对称是有意的，但此前没写在 `compat.py` 里。

#### 14.7.1 `TESTED_PAIRS` 补上第三轴：**cloakbrowser 包版本**（2026-09-19）

**起因**：`TESTED_PAIRS` 原本只有 `(Playwright, Chromium)` 两个维度，
**记不住实测时用的是哪个 `cloakbrowser` 包版本**。而 §14.7 已经证明这个包的版本**很要紧**：
它自己承认「0.4.3 与 0.5.10 的公开面不同」（0.5.10 才把版本钉定变成公开能力）。

更根本的理由：那个包**不只是下载器**——`engine/backend.py` 实测依赖它的多个**私有面**：

| 私有面 | 用在哪 |
|---|---|
| `config.get_chromium_version()` | 按平台取期望版本（`CHROMIUM_VERSION` 是展示值，不能当平台值用） |
| `download._download_and_extract(version=…)` | 唯一能下载**指定版本**的入口（公开面都没有 `version` 参数） |
| `binary_info()` 的字段形状 | 版本体检（`version` vs `bundled_version` vs 生效值） |

**包版本一变，这些面的形状就可能变** —— 而旧表上看不出「我验的是哪个包版本」，
于是 `REMAINING_WORK.md` §三 那条「0.4.3 → 0.5.10 换版本后必须重跑」
**只能靠人记着**。

**改了什么**：

| 项 | 位置 |
|---|---|
| `TestedPair` 新增第四字段 `cloakbrowser`（`None` = 该路径没用到那个包） | `engine/compat.py` |
| `installed_cloakbrowser_version()`（读**真实元数据**，未安装返回 `None`） | 同上 |
| `describe()` 输出带上包版本（自带浏览器那一对**不带**——它没碰那个包） | 同上 |
| **机械守护**：本机装的包版本 ≠ 表里记的 → 变红并说清要做什么 | `tests/test_version_pairing.py` |
| 进证据包：`EngineInfo.cloakbrowser` + `version_facts()` | `evidence/bundle.py` / `collector.py` / `engine/engine.py` |

**破坏性验证**（三轮，均「改坏 → 恰好变红 → 还原 → 全绿」）：

1. 把表里的 `0.4.3` 改成 `0.5.10`（**模拟「包升级了但表没更新」**）→ 那条守护红 ✅
   —— 这正是本项的目的：把时效性风险从「靠人记着」变成「机械可检」；
2. 独立二进制那一对不写包版本（回到老问题）→ 3 条红；
3. `describe()` 不再输出包版本 → 1 条红。

> ⚠️ **本项只做记录与守护，不关闭那条时效性风险。**
> `0.4.3 → 0.5.10` 之间的**重跑仍然必须做**——对照表保证的是
> 「下次有人换版本时立刻发现这一对没验过」，**不是**「验过了」。
> 升级与重跑单独立项（见 `REMAINING_WORK.md` §三）。

#### 14.7.2 **实际执行：`cloakbrowser` 0.4.3 → 0.5.10**（2026-09-19）

§14.7.1 那条守护落地后，**立刻用它做了第一次真实升级**。结果：**结论零漂移**。

| 步骤 | 实际发生的事 |
|---|---|
| ① 安装 | `uv pip install --python .venv\Scripts\python.exe --no-deps "cloakbrowser==0.5.10"`；**唯一改动就是这个包**（`Uninstalled 1 / Installed 1`） |
| ② 核对 playwright | **仍是 1.62.0** ✅（`--no-deps` 起作用；它的 `requires_dist` 是敞开的 `playwright>=1.40`） |
| ③ 三条通道 | `CHROMIUM_VERSION` = `get_chromium_version()` = `binary_info()['version']` = **`146.0.7680.177.5`** —— **二进制版本没变**（与 §14.2 的预判一致） |
| ④ 声明与锁 | `pyproject.toml` 的 `stealth` 组改 `0.5.10`；`uv lock` exit 0（只动 cloakbrowser）；`uv lock --check` exit 0 |
| ⑤ 重跑探针 | **七项逐个复现**（见下表） |
| ⑥ 收口 | 更新 `TESTED_PAIRS`（新增 0.5.10 那条，0.4.3 保留为历史） |

**探针逐项复现结果**（§14.4 ⑤ 的清单，一项不少）：

| 探针 | 0.4.3 基线 | 0.5.10 实测 | 一致 |
|---|---|---|---|
| `_probe_stealth_source` | C1=C2=C3≠C4，**8 项**独有指纹 | 同上，**八项逐字相同**（真 NVIDIA GPU / plugins=5 / webdriver gone / screen 1920×1080 …） | ✅ |
| `_probe_route_a` | 路线 A 可行 + 同驱动并发 2 实例 + 真 GPU | 同上 | ✅ |
| `_probe_coexist` ×5 | 1/2/4/5 失败、3 成功 | 同上，错误文本**逐字相同**（`It looks like you are using Playwright Sync API inside the asyncio loop`） | ✅ |
| `_probe_lifecycle` | 驱动可复用、`pw.stop()` 幂等 | 同上（进程回收按**基线差** 12→18→12 确认） | ✅ |
| `_probe_pid_leak_check` | 我们 6→0；用户 Chrome 不受影响 | 我们 **12→18→12**；用户 28→28→28 | ✅ |
| `_probe_launch_close` | 父进程是 `node.exe`（驱动）；`close()` 残留 0 | 同上 | ✅ |
| `_probe_asset_lifecycle` | `binary_info()` **零 httpx 请求**；`ensure_binary()` 请求 PyPI+GitHub | 同上 | ✅ |
| `_probe_humanize` | 四项契约全破（异常脱离 Playwright 体系 / `TargetAmbiguous` 不可达 / 进程级 monkey-patch / 耗时劣化） | 同上（672ms） | ✅ |
| 全量回归 | 665 passed / 2 skipped | **665 passed / 2 skipped**（唯一中途失败的是 §14.7.1 那条守护本身，更新表后转绿） | ✅ |

> **中途那条红是设计使然**：升级一完成、表还没更新时，
> `test_installed_cloakbrowser_matches_the_recorded_one` **立刻变红**并列出要做的事。
> 这正是 §14.7.1 想要的——**风险从「靠人记着」变成「机械指出」**。

**顺带发现两处探针的判据缺陷**（与升级无关，是它们**本来就有的**，只是这次基线不为零才暴露）：

* `_probe_lifecycle` 的 `[1]` 判「`browser.close()` 后进程是否回收」时走的是
  **绝对数量**（`if not after`），而本机当时有 **12 个历史残留** cloakbrowser 进程，
  于是它报 `进程仍在 ❌`。**这是假阳性**——`_probe_pid_leak_check`（做**基线差** + 按路径分桶）
  同时给出 `12 → 18 → 12`，证明**我们启动的那 6 个已全部回收**。
* `_probe_launch_close` 末尾的 `pw.stop() 后残留 40` 同理（没做基线差，把用户自己的 28 个 Chrome 算进来了）。

两条都印证 `probes/README.md` 早就写下的那条纪律：
**数进程必须做基线差并按路径分桶**。`_probe_lifecycle` 的第一项至今没跟上这条——
已在它的输出里显式标注，但**没有改它**（改判据要连带核对它给出的另外两个结论，
属于独立的一项工作，不该混在版本升级里做）。

#### 14.7.3 让对照表**驱动自主升级**：`_probe_upgrade_contract.py`（2026-09-19）

**问题**：§14.4 那份 runbook 是**给人读的清单**——升级时人得记着要跑哪些、跑完还得肉眼比对。
而那个包平均 **2.6 天发一版**（§14.3），靠人记着不现实。

**做法**：新增一个**契约探针**，把「升级前后必须保持不变」的结构性事实变成**机器可判**的
七项契约，用**退出码**回答「这一版能不能用」：

```powershell
# 升级前看基线（也应 exit 0）
.venv\Scripts\python.exe base\ui_ops\probes\_probe_upgrade_contract.py
# 装新版（--no-deps）→ 再跑
uv pip install --python .venv\Scripts\python.exe --no-deps "cloakbrowser==<新版>"
.venv\Scripts\python.exe base\ui_ops\probes\_probe_upgrade_contract.py
```

**七项契约**（每项对应 `backend.py` 的一处真实依赖，不是「看起来重要」）：

| # | 契约 | 破坏的后果 |
|---|---|---|
| 1 | 包可导入 + `binary_info()` 可调 | `backend` 每个入口都从这里开始 |
| 2 | 版本三通道可读（`CHROMIUM_VERSION` / `config.get_chromium_version()` / `binary_info`） | 取不到期望版本 → 无法钉版本 |
| 3 | `binary_info()` 的**键形状**不变（7 键） | `version_status()` 报出错误事实 |
| 4 | `binary_info()` **零网络活动**（patch httpx + `_download_and_extract` 后调用） | 纯读入口产生副作用（会触发 536MB 下载） |
| 5 | `download.get_binary_path(version=)` 仍在 | 钉住版本的期望路径解析失败 |
| 6 | `download._download_and_extract(version=)` 仍在 | **无法下载指定版本**（公开面无等价入口） |
| 7 | `get_default_stealth_args()` 形态不变 | 反检测参数丢失 |

**它不检查反检测效果**——那要跑 §14.7.2 那批重探针（分钟级、要真浏览器）。
它是**秒级的第一道闸**：回答「接口还在不在」，不回答「效果还好不好」。
这个边界写在探针自己的 docstring 与输出末尾的「下一步」里，
**避免被误当成「升级验证全部完成」**。

**破坏性验证**（四项，全部 RED）：

| 注入的破坏 | 结果 |
|---|---|
| `binary_info()` 去掉 `bundled_version` 键 | ❌ 第 3 项红（**恰好那一项**） |
| 删掉 `download.get_binary_path` | ❌ 第 5 项红（第 6/7 项仍绿 → **各项独立可诊断**） |
| `get_default_stealth_args()` 只返回 `--no-sandbox` | ❌ 第 7 项红 |
| 删掉 `config.get_chromium_version` | ❌ 第 2 项红 |

---

## 十五、屏幕适应：全屏 / 固定大小的**一次成对选择**（决策 C12）

> **起因（需求方原话）**：
>
> > 查看参数配置中，如何处理对屏幕的适应，一个是自动全屏，一个是固定大小；
> > 还有旧框架实现时总是出现缩放比 —— 页面点击操作后占比变小然后放大。
> > **不是 context，是 page。**
>
> 这一节是那次核对的结果，**全部结论都有本机实测**（探针
> `probes/_probe_screen_adaptation.py` 与 `probes/_probe_screen_adaptation_headed.py`）。

### 15.1 先说现状：本文此前**没有**处理它

本节之前，全文与屏幕 / 窗口 / 视口相关的只有四处，**没有一处是决策**：

| 位置 | 它其实在说什么 | 是否定义屏幕适应 |
|---|---|---|
| §2.6.1 | 拿 `--window-size=1920,1080` 当**用户 args 的例子**（论证三态） | ❌ 只是举例 |
| §3.1.0 ⑨ | cloakbrowser 的 `_default_no_viewport()` 会改写 `new_page` / `new_context` 默认值；我们走路线 A 不收这个副作用，顺带一句「✅ 我们自己用 `context_options` 控制」 | ❌ **一句没有兑现的断言**：`context_options` 只是兜底字典，我们并没有补上那个 page 级默认 |
| §12.4 | 引 Patchright README 的 `no_viewport=True`，用来说明 `launch_style` 这一维 | ❌ 引用第三方最佳实践 |
| §13.2 ③ | `--po-args` 为什么必须可重复（`--window-size=1920,1080` 自带逗号） | ❌ CLI 解析细节 |

`04-engine-layer.md` 同样没有：唯一一处（L230）是**旧包诊断**——
`viewport={}` 被静默丢弃后「退回 1280×720，与配置里写的 1920×960 不符」。

**结论：两种模式当时都能拼出来，但没有任何一条规则说它们该怎么配、配错会怎样、谁来守护。**

### 15.2 参数被拆在三个地方，而**只配一半不会报错**

| 层 | 参数 | 载体 | 本轮之前的 CLI 出口 |
|---|---|---|---|
| **窗口** | `--start-maximized` / `--window-size` / `--force-device-scale-factor` | `EngineOptions.args`、`launch_options` | 只有 `--po-args` |
| **视口（context）** | `viewport` / `no_viewport` / `screen` / `device_scale_factor` | `ContextOptions` + `Assembly.CONTEXT_MAP` | **0 个**（21 个 `--po-*` 里一个都没有） |
| **视口（page）** | `Browser.new_page(viewport=…)`、`page.set_viewport_size()` | **框架完全没有暴露** | 无 |

也就是说：「固定大小」是 context 级字段、「自动全屏」的窗口那一半是 launch 级 args、
而**运行时的真实事实是 page 级**（§15.3 ②③）——三者分属两个互不知情的配置对象。

**更要紧的是没有互斥校验**：`Assembly._with_passthrough` 只抓「具名字段 vs 兜底字典」重名，
**抓不住语义互斥** —— `ContextOptions(viewport={...}, no_viewport=True)` 会两个一起下传，不报错。

### 15.3 实测：七组配置的真实窗口

**环境**：项目 `.venv`，Playwright **1.48.0**，真实显示 **2048×1280 / DPR 1.25**
（即 2560×1600 物理屏 + 125% 缩放）。

| 组 | 配置（有头） | `viewport_size` | `innerW×H` | **`outerW×H`** | `window.screen` | **dpr** |
|---|---|---|---|---|---|---|
| **A** | `no_viewport=True` + `--start-maximized` | `None` | 2048×1146 | 2048×1232 | 2048×1280 | **1.25** ✅ |
| **B** | `viewport=1920×960` | 1920×960 | 1920×960 | **1938×1050** | **1920×960** | **1.0** ⚠️ |
| **C** | `viewport=1920×960` + `--start-maximized` | 1920×960 | 1920×960 | **1011×1214** ❌ | 1920×960 | 1.0 |
| **D** | `no_viewport=True` + `--window-size=1600,900` | `None` | 1587×807 | 1602×902 | 2048×1280 | **1.25** ✅ |
| **E** | `viewport=1920×960` + `--window-size=1600,900` | 1920×960 | 1920×960 | **1938×1050** | 1920×960 | 1.0 |
| — | 无头 + `no_viewport=True` | `None` | **800×600** | — | — | — |
| — | 默认（`new_context()` 什么都不给） | 1280×720 | 1280×720 | — | — | 1 |

**七条结论**（每条都对应 §15.5 的一条纪律）：

1. **A = 真正的「跟随窗口 / 全屏」**：inner / outer / screen 全部是真实值，DPR 保持系统真实的 1.25；
2. **B = 固定大小的真实代价**：Playwright 会把**真实窗口**调成视口大小，
   并且因为 `screen` 默认取视口，`window.screen` 一起被改成 1920×960；
   `device_scale_factor` 默认 1，于是 **DPR 从 1.25 被钉成 1.0** ——
   在 125% 缩放的机器上，页面与真人看到的**比例不一致**；
3. **C = 两个开关同时给，谁都不生效**：内层是模拟的 1920×960，真实窗口却是 **1011×1214**，
   而且**全程不报错**；
4. **E = 固定视口下 `--window-size` 被静默覆盖**（窗口仍被调成视口大小）——
   典型的「看起来配了、实际没生效」；
5. **无头 + `no_viewport` 只有 800×600**（Playwright 的无头默认窗口）：
   「自动全屏」在无头下**只是一句空话**；
6. **`viewport` 与 `no_viewport=True` 同时给不报错**：得到 `inner=1920×960` 而 `outer=800×600`
   的自相矛盾状态；
7. **默认（什么都不配）是 1280×720 / DPR 1**，不是旧包的 1920×960。

**再补三条 page 级的实测**（这正是需求方说的「不是 context，是 page」）：

| 探针 | 结果 |
|---|---|
| ② `target=_blank` 新开的标签 | **继承** context 的视口（1920×960）⇒ context 是每页创建时的**初值** |
| ③ `page.set_viewport_size({800,600})` | **只改调用它的那一页**（同 context 的弹窗仍是 1920×960）⇒ 视口在运行时是 **page 级事实** |
| ⑥ `device_scale_factor=2` | `dpr` 变 2，其余不变（**这是固定大小模式下唯一能保住真实缩放的手段**） |

### 15.4 旧包为什么会「点击后占比变小又放大」

旧包的两半（`base/playwright_ops/playwright_ops/browser_core/browser_config.py`）：

```python
class LaunchOptions:            # 窗口那一半
    args: List[str] = [...]     # L126:  # "--start-maximized",   ← 被注释掉
class ContextConfig:            # 视口那一半
    viewport = {"width": 1920, "height": 960}   # L163-165，恒定非 None
```

`browser_launcher.get_context_args()`（L252）用反射把所有非空字段喂给 `new_context`，
于是**每一次**都带着 1920×960 走。把 §15.3 的实测拼起来：

* **静态那半**：固定视口 ⇒ 真实窗口被调成视口大小、`window.screen` 变成 1920×960、
  **DPR 从 1.25 掉到 1**。页面在 125% 缩放的机器上按 1x 合成再放大显示 ——
  「缩放比」的来源，**它不需要点击就已经存在**；
* **动态那半**：视口在运行时是 **page 级事实**（实测 ③），context 只是每页的初值；
  而旧包的预览业务本身就是「**文件预览页（新标签页）**」
  （`business/.../file/preview_page.py:5-6`）。每点一次开一个新标签 / 窗口，
  就重演一次「先按真实 DPR 画一帧 → 模拟覆盖生效 / 窗口被重设」的过渡，
  两套 DPR 体系之间切换 —— 视觉上就是**先变小、再放大**；
* 若当年有人把 `--start-maximized` 的注释放开，就正好落进 **C 组**：
  inner 1920 / outer 1011 —— 页面按 1920 排版、窗口只有 1011 宽，比例必然乱，**且不报错**。

> ⚠️ **证据分级**：A–E 五组与 ②③⑥ 是**【已验证】**；
> 「点击 → 抖动」的**逐帧时序**是**【高置信推断，待逐帧探针】**——
> 已验的是它的两个前提（静态 DPR 不一致 + 视口是 page 级），不是时序本身。

### 15.5 决策 C12：预设 = **一次成对选择** + 装配期互斥

**新增一处注册表** `engine/screen.py`（纯数据，不 import playwright），
与 `Profiles.TABLE` / `Strategies.TABLE` 同一个约定：

| 预设 | 窗口那一半（args） | 视口那一半（context） | 适用 |
|---|---|---|---|
| **`fullscreen`**（默认） | `--start-maximized` | `no_viewport=True` | **有头**（实测 5：无头下无意义） |
| `window` | `--window-size=1600,900` | `no_viewport=True` | 有头 |
| `fixed` | 不碰 | `viewport={1920,960}` | 无头 / 有头都可以 |
| `native` | 不碰 | 不碰 | 两者皆可（= 这一层不干预） |

**四类装配期校验**（全部 `ConfigError`，**绝不静默**）：

| # | 冲突 | 依据 |
|---|---|---|
| 1 | 预设要写窗口参数，而 `args` 里已经有窗口几何参数 | 窗口参数只能有**一个来源**（实测 E：两个都给时其中一方静默失效） |
| 2 | `fixed`（固定视口）+ `args` 里有全屏类开关 | 实测 C：**这就是那条「占比变小又放大」** |
| 3 | 预设与 `ContextOptions.viewport` / `no_viewport` 同时表态 | 同一个引擎参数两个来源 = 第二个事实源 |
| 4 | 预设要有头，而配置是**无头** | 实测 5：无头下只会得到 800×600，报错好过给一个假全屏 |

**另有两条不在这四类里**：

* **重复展开**：两半都已在配置里 → 单独报「已经展开过」（判据是**两半都在**，
  只看一半会把「自己写了 `--start-maximized` 又选 `fullscreen`」误报成重复展开）；
* **`viewport` 与 `no_viewport=True` 互斥**：放在 `ContextOptions.__post_init__`
  （它不需要任何环境信息，构造当场就能判定）。选 `ConfigError` 而不是本文件其他自检用的
  `ValueError`，是因为插件层正是按这个类型区分「配置错了必须失败」与「环境不满足可以 skip」（§13.3）。

**默认组合 = 全屏 + 有头**（需求方选定）。两侧的分工写死如下：

```
引擎层   EngineOptions.screen = None        ← 低层默认：不干预
                                            （引擎默认替使用者全屏会让 CI 直接起不来）
插件层   PluginOptions.screen = fullscreen   ← 面向使用者的默认组合：全屏 + 有头
         headless = not (headed or 预设要求有头)
```

* 无头环境（CI）的**逃生通道**是显式换预设：`--po-screen=native`（或 ini `po_screen = native`）；
* 抬头与 `matrix_warnings()` **必须**把「这次的有头是预设推出来的」说出来 ——
  使用者并没有写 `--po-headed`，不说就变成「凭什么弹窗口」只能靠读源码解释；
* `screen` 进 `ENGINE_SHAPING`：它塑形的是 args 与 context **两半**，会话中途换不了。

**一条连带语义（必须一起改，否则两份信息互相打脸）**：
`05` 篇的 pause 矩阵里，「有头」这个前置条件的判据从 `--po-headed` 变成
**「引擎实际有头」**（`PluginOptions.effective_headed` = 开关 **或** 预设自带的有头）。
默认预设已经满足它，于是 `--po-pause-on-failure` 只差 `--po-keep-browser` 一步；
若仍按开关判断，就会出现「抬头写着**有头**、告警却说**无头下 pause 是空操作**」。

### 15.6 page 级的职责边界：框架**只声明 + 校验 + 取证**

需求方那句「不是 context，是 page」要点在这里。实测 ②③ 说明：
**context 的视口只是每页创建时的初值，运行时它是 page 级事实。** 那么框架该做到哪一步？

| 场景 | 框架做什么 | 为什么 |
|---|---|---|
| 框架自建 / 收养的每一页（含 `target=_blank`） | **不做额外动作**：实测 ② 证明 context 初值会被继承 | 多写一次就是第二个事实源，而且它迟早会与 context 漂移 |
| 使用者中途改视口 | **不提供** `page.set_viewport_size` 出口（旧包有，且全仓零调用） | 中途改 = 同一轮用例里两种屏幕事实，取证与截图都对不上 |
| 页面自己进 HTML 全屏（`requestFullscreen`） | **不阻止，只如实取证** | 那是**站点行为**；`07` 铁律 2 —— 档位/预设决定「怎么起」，不决定「页面里发生什么」 |

**唯一收口点是 `Context.adopt()`**（所有页面，包括浏览器自开的标签都必经），
而 `page.viewport_size` 是**零协议往返的本地属性**（源码 `_page.py:631-637`）——
因此**将来**若要在每页做一次一致性断言，它的成本是 0，接缝也已经现成。
本轮**不做**：先有真实需求（比如「必须证明每一页都拿到了 1920×960」）再加，
否则就是给一个还没出过问题的路径加常驻检查。

### 15.7 落地与验证

| 文件 | 内容 |
|---|---|
| `engine/screen.py` | `ScreenPreset`（构造期自检）+ `Screens.TABLE`（四个预设）+ `Screens.expand`（四类校验） |
| `engine/options.py` | `EngineOptions.screen` 新字段；`ContextOptions.__post_init__` 的互斥校验 |
| `pytest_plugin.py` | `--po-screen` / `po_screen`（choice，取值来自注册表）+ `PluginOptions.screen`（默认 `fullscreen`）+ `ENGINE_SHAPING` + 抬头与告警 |
| `tests/test_engine_screen.py` | 20 条（注册表自检 / 两种模式各写出哪两半 / 四类冲突 / 重复展开 / 与 `ContextOptions.screen` 的同名不同物） |
| `tests/test_pytest_plugin.py` | 新增 7 条（默认组合、无头两条路、headed 与预设不矛盾、装配期冲突、ENGINE_SHAPING、未知名、pause 前置条件） |
| `probes/_probe_screen_adaptation*.py` | 本节全部实测数据的来源（无头 7 组 + 有头 5 组） |

> ⚠️ **这是一次默认行为变更，必须记下来**：
> 插件默认组合从「无头 + 不加窗口参数」变成 **「全屏 + 有头」**。
> 影响面与回退方式：
>
> * 本仓库自己的**真浏览器 E2E** 在 `tests/_plugin_support.py` 的 `Session.run()`
>   里显式加 `--po-screen=native`（框架自测必须无头，CI 上没有屏幕）；
> * 任何 CI 命令都应显式写 `--po-screen=native`（或 ini `po_screen = native`），
>   否则会得到一条**装配期**报错（预设要有头 + 环境无头）——这是刻意的：
>   报错比「静默把 CI 变成有头」好，也比「静默降级成固定视口」好。

### 15.8 仍未验证的（诚实标注）

| 项 | 现状 |
|---|---|
| 「点击 → 占比抖动」的**逐帧时序** | **未做**：已验的是它的两个前提（静态 DPR 不一致 + 视口是 page 级），时序本身需要一个带录屏 / 逐帧采样的有头探针 |
| `--force-device-scale-factor` × `device_scale_factor` 的叠加 | **未实测**：固定大小模式下要保住真实缩放，这是候选手段（实测 ⑥ 只证明了 `device_scale_factor` 单独生效） |
| 非 Windows / 非 125% 缩放的行为 | **未验**：本节全部数据来自 **windows-x64 + 2048×1280 @1.25** 这一台机器（与 §13.6.6 的教训同类：`TESTED_PAIRS` 也是平台相关的） |
| 多显示器 / 窗口在副屏上的行为 | **未验**：`--start-maximized` 落在哪块屏由 OS 决定，本轮没有第二块屏 |





