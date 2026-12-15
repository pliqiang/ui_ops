# 对「Profile Policy 优化方案」的评审意见

> 用户提交了一份针对 `07-launch-profiles.md` 的评审方案（5 项优化，自评 2 项为「架构层必须调整」）。
> 本文是**逐条裁定**：认可的吸收，不认可的给出否决理由与证据。
>
> **评审纪律**：评审方案里的事实性主张**逐条实测验证**，不因论证漂亮就接受。
> 结果：**5 项中 3 项认可吸收、1 项部分认可、1 项否决**，另有 **2 处事实错误必须纠正**。
>
> **本文件不改变任何实现** —— 仍处设计阶段。

---

## 零、总评

**方案质量高，主结论我完全同意。**

它最重要的一句：

> **Profile 不仅仅是 `defaults + strategy`，还应该声明 Resource / Isolation / Lifecycle Policy；
> 而 Strategy 只负责「怎么连接浏览器」。**

**这条我认可，而且它指出了我原文一个真实的建模缺陷**（§2）。

**但它有两处硬伤**：一处 API 版本错误（§6）、一处证据链错误（§6.2）。
两处都会导致**照抄就会写出跑不起来的代码或算错的容量**。

| # | 方案主张 | 裁定 |
|---|---|---|
| 1 | Profile 增加 `policy`（Resource/Isolation/Lifecycle） | **✅ 吸收** |
| 2 | `docker` ≠ 另一个 CDP，资源语义不同 | **✅ 吸收**（但结论要修正，见 §4） |
| 3 | `IsolationPolicy`（browser/context/endpoint scope） | **✅ 吸收** |
| 4 | 抽出 `EndpointAllocator` | **✅ 吸收**（但降级为「形式」，见 §5） |
| 5 | `--po-args` 危险，要定优先级 + 冲突检查 | **⚠️ 部分认可**（冲突检查**不可行**，见 §7） |
| — | `attached` 用 `no_defaults=True` | **❌ 否决（本版不可用）** |
| — | 「固定 seed = 一定被标记」结论强度 | **✅ 认可**，原文确实过强 |

---

## 一、认可的核心：Profile 应当声明「策略」而不只是「默认值」

### 1.1 原文的真实缺陷（我承认）

我在 `07-launch-profiles.md` §4.4 写了：

```
attached 的三条硬语义：不关浏览器 / 不清 context / 强制单 worker
```

**但没写「这三条以什么形式存在」。** 结果就是评审指出的：

> 未来实现时非常容易出现 `if profile == "attached":` 到处都是

**这是个真实的建模缺陷，不是风格问题。**

**更严重的是**：`owns_browser` 这个既有概念在原文里**归属不明**。
它在 `strategies.py` 的 `OpenResult` 上是**返回值**（运行时事实），
而 Profile 需要的是**声明**（配置期意图）。

**两者混用会立刻出问题**：如果 Profile 声明 `owns_browser=False`
但实际 `launch` 返回 `owns_browser=True`，**谁说了算？**
→ 必须写清：**Profile 声明的是「期望」，`OpenResult` 是「事实」，不一致要报错。**（§1.3）

### 1.2 采纳的方案

```python
@dataclass(frozen=True)
class ProfilePolicy:
    """Profile 的运行语义。与 defaults（配置值）严格分开。"""

    ownership: ResourceOwnership          # 谁拥有这个浏览器
    isolation: IsolationPolicy            # 隔离单位
    lifecycle: LifecyclePolicy            # 生命周期与清理
```

**关键设计决定：这三个都是「被读取的声明」，不是「被执行的分支」。**

```python
# ❌ 评审方案想避免的：
if profile.name == "attached": ...

# ✅ 采纳的：
if profile.policy.lifecycle.cleanup_context == Cleanup.PRESERVE: ...
```

**这与本包既有纪律一致**：`Strategies.TABLE` 也是把行为差异**写成数据**，
而不是散在各处的 `if`（`strategies.py` 的模块文档原话：
「判据从代码里消失，而不是埋在一处容易被改坏的条件里」）。

**评审方案这条与既有设计同源，属于正确的推广。**

### 1.3 但我要补一条评审方案没提的必要约束

**必须在 `__post_init__` 里校验「Profile 声明」与「实际策略返回值」的一致性**：

```
profile.policy.ownership == OWNED  且  OpenResult.owns_browser == False
    → EngineError（实现与声明不一致，这是框架 bug，不是配置错误）
```

**理由**：`ResourceStack`（登记即拥有）依赖 `owns_browser` 决定是否登记。
**声明与事实不一致会导致「登记了不该登记的」或「漏登记」**——
前者会关掉用户的浏览器，后者会泄漏进程。**这是必须 fail-fast 的地方。**

---

## 二、认可：`ResourceOwnership` 三值优于布尔

### 2.1 评审方案的条件是对的

> `docker` 是 `owns_browser=False`，`attached` 也是 `owns_browser=False`
> —— 但 Docker 浏览器是**你的测试基础设施**，而 `attached` 是**用户正在使用的资源**。

**这个区分是真实的，且我的原文没有表达它**（原文只用 `owns_browser` 一个布尔）。

### 2.2 采纳，但**改名**

评审方案给的是：

```python
OWNED / EXTERNAL_INFRA / USER_OWNED
```

**`OWNED` 这个名字有问题**：`owns_browser` 也用了 "own"，
两者并置会让人以为 `ResourceOwnership` 是 `owns_browser` 的枚举化 —— **它不是**。

**它回答的是「这个资源是谁的、我可以对它做多狠」**，与「谁负责调 `close()`」是两件事。

**建议改为**：

```python
class ResourceTrust(Enum):
    """资源归属的「信任级别」——决定我们对它做多重的手脚。"""

    OURS = "ours"               # playwright / system / stealth —— 可以随便关、随便清
    SHARED_INFRA = "shared"     # docker / grid / browserless —— 关之前要问，但 context 归我们
    SOMEONE_ELSES = "foreign"   # attached —— 只读，绝不改
```

**`SOMEONE_ELSES` 这个名字本身就是文档**：它把「不要动它」写进了类型里。

**并且 `owns_browser` 可以从它推导**（不重复存储）：

```
OURS          → owns_browser = True
SHARED_INFRA  → owns_browser = False
SOMEONE_ELSES → owns_browser = False
```

**单一事实源**：`ResourceTrust` 是源，`owns_browser` 是派生。
比我原文（只有 `owns_browser`）和评审方案（两者并列）**都更干净**。

---

## 三、认可：`IsolationPolicy` 是原文缺的一块

### 3.1 原文确实只覆盖了「隔离」的一半

我在 §5.2/§5.3 写了「worker 级端点隔离」与「`attached` 强制单 worker」，
**但没有说清三个不同层级的隔离单位**：

| 层级 | 含义 | 例子 |
|---|---|---|
| browser | 浏览器进程 | `playwright` 每 worker 一个；`docker` 共享一个 |
| context | 隔离单元 | 每 worker 一个（Playwright 官方模型）|
| endpoint | 连接地址 | `docker` 每 worker 一个端口；`attached` 共享 |

**评审方案把它显式建模，我认可。** 采纳：

```python
@dataclass(frozen=True)
class IsolationPolicy:
    browser: Literal["per_worker", "shared"]
    context: Literal["per_worker", "existing"]
    endpoint: Literal["per_worker", "shared", "none"]
```

### 3.2 但我要指出评审方案表格里的一处**内部矛盾**

评审方案 §8 给的：

```
docker:
    browser  = shared
    context  = per_worker
    endpoint = shared      ← 与它自己在 §9 矛盾
```

但它在 §9 又说：

```
gw0 → 9222, gw1 → 9223, gw2 → 9224 ...    ← endpoint 是 per_worker
```

**同一份方案里 `docker.endpoint` 既写了 `shared` 又写了 `per_worker`。**

**我的裁定**：`docker.endpoint = per_worker`。
理由：如果多个 worker 连**同一个端点**，它们共享**同一个 Browser**
（`connect_over_cdp` 返回的是同一个浏览器）。
虽然各自能建自己的 context，但**`browser.close()` 的语义会变得危险**——
一个 worker 关闭会断掉所有 worker。

**`per_worker` 端点（每个 worker 一个容器/端口）才是「省资源但不互相踩」的正解。**
`shared` 应当是**显式选择**（而且要在文档里写明代价），不是默认。

**这条必须定死，否则实现时会按 §8 的表格写成 `shared`。**

---

## 四、认可但**修正结论**：`docker` 的省资源逻辑

### 4.1 评审方案的核心警告是对的

> 「一个 Chrome + 多个 worker」并不自动等于「安全隔离 + 高并发」

**完全同意**，而且它引的两条官方文档我也实测确认了：

| 官方原文 | 位置 |
|---|---|
| 「This connection is **significantly lower fidelity** than the Playwright protocol connection」 | `connect_over_cdp` 文档 |
| 「Playwright maintains a **curated list of arguments** for launching the browser. If you launch the browser without Playwright and do not pass the exact same arguments, **some of Playwright functionality may be broken** upon connecting」 | 同上 |

**第二条是原文没有的，而且很重要** —— 它意味着：
**从容器里连过来的浏览器，Playwright 的功能可能不完整**，因为我们无法保证
容器启动时用了 Playwright 期望的那套参数。

### 4.2 但评审方案的结论**过头了**，必须修正

评审方案画的是：

```
Docker Chrome → Browser → CTX0 / CTX1 / CTX2 → worker
（每个 worker 一个 context，共享 browser）
```

**并主张这比「共享 default context」安全。**

**前半对，后半的前提错了**：它假设「一个 browser 多 context」就能保证隔离。
**但 `connect_over_cdp` 返回的 browser 里有一个「default context」**，
而官方文档明确说：

> The **default browser context** is accessible via `browser.contexts`

**这个 default context 是用户（或容器）真实在用的那个。**
如果我们在它上面操作，就是评审方案自己警告的污染场景。

**所以正确的契约是**（我采纳并写清）：

```
docker Profile 的隔离单位：
    在**我们新建的** context 里操作
    **绝不使用 browser.contexts[0]**（那是 default context）

    每个 worker：
        connect_over_cdp(endpoint_worker)
        ↓
        context = browser.new_context()      ← 我们建的，归我们
        ↓
        用完 context.close()                 ← 只关我们建的
```

**判据（可机械检查）**：
> **`docker` / `attached` 档位下，绝不允许出现 `browser.contexts[0]`。**

这条要写进文档，并应当成为一条**测试**（因为它是静默失效的——
用了 default context 不会报错，只会偶发地互相污染）。

### 4.3 而 `attached` 恰恰相反：它**必须**用 default context

**这暴露了一个真实的不对称**，评审方案没提到：

| | `docker` | `attached` |
|---|---|---|
| default context | **禁止碰** | **只能用这个** |
| 理由 | 容器里的 default context 是基础设施的 | 用户要的就是「我正开着的那个浏览器」 |
| `context_mode` | `per_worker`（新建） | `existing`（复用） |

**所以 `IsolationPolicy.context` 的取值不是 `per_worker`/`shared` 二元，
而是三值**：

```python
context: Literal["per_worker", "existing", "forbidden"]
# per_worker → 我们新建（docker / playwright / stealth）
# existing   → 复用 default context（attached）
# forbidden  → 不适用（system 没有这个概念时的兜底）
```

**评审方案给的是 `per_worker` / `existing` 二值**，已涵盖 `docker`/`attached` 的区分，
**我采纳它的取值，但把语义写清**：`per_worker` = **我们必须新建**，
不是「可以是每 worker 的」。

---

## 五、认可但**降级**：`EndpointAllocator`

### 5.1 方向对，但**现在抽出是过度设计**

评审方案说：

> 未来可能出现 docker / remote / browser-grid / browserless 都会涉及 endpoint 分配

**这个「未来」目前没有任何证据支持**：

* `business/` 目前 **0 处** `ui_ops` 引用；
* 我们**没有** remote / grid / browserless 的任何需求记录；
* 原文的五个档位里，只有 `docker` **需要**分配端点
  （`attached` 是用户给定的固定端点）。

**为一个档位抽一个 `Allocator` 抽象，是以「可能」为理由的提前抽象。**

### 5.2 裁定：**保留概念，不抽类**

采纳它的**职责划分**，但**不新增抽象类**：

```
Profile.policy.isolation.endpoint = "per_worker"
        ↓
EngineOptions 展开时：endpoint = f"{base}:{port}" if per_worker else base
        ↓
（就是一个模块级纯函数，不需要类）
```

**判据**：**当一个抽象只有一个实现时，它是一个函数。**
等到真有第二个需要分配端点的档位，再抽类**仍然来得及**，
而且那时我们才知道真正的共同点是什么。

**这与本包既有做法一致**：`Assembly` 也是「一个类 + 几张表」，
没有为「未来可能的装配方式」预留扩展点。

---

## 六、**否决**：`no_defaults=True`（本版不可用）

### 6.1 事实核查：参数**真实存在**，但**我们版本没有**

评审方案引官方文档说：

> Playwright 新版本的 CDP API 现在甚至提供了 `no_defaults`，
> 专门用于连接用户日常浏览器时避免修改现有 default context 的一些行为

**官方文档确有此参数**（我抓取了 `playwright.dev/python/docs/api/class-browsertype`）：

> `no_defaults` bool _(optional)_ **Added in: v1.60**
> When true, Playwright will not apply its default overrides to the existing default
> browser context... **Useful when attaching to a user's daily-driver browser**
> where these overrides would interfere with existing browser state.

**但**：

```powershell
$ .venv\Scripts\python.exe -c "inspect.signature(BrowserType.connect_over_cdp)"
  self: POSITIONAL_OR_KEYWORD
  endpoint_url: POSITIONAL_OR_KEYWORD
  timeout: KEYWORD_ONLY = None
  slow_mo: KEYWORD_ONLY = None
  headers: KEYWORD_ONLY = None

  'no_defaults' in signature → False
  本机 playwright 版本 = 1.48.0
  no_defaults 需要      = 1.60+
```

**本机是 1.48.0，`no_defaults` 不存在。**

### 6.2 裁定：**否决「写进 Profile 默认值」，但认可「作为已知的升级收益」**

评审方案的 `ATTACHED.defaults = {"no_defaults": True}` **不能采纳**，因为：

1. **它会直接崩** —— `Assembly._validate_extra` 用 `inspect.signature` 校验，
   在 1.48.0 上会抛 `ConfigError: {'no_defaults'} 不是 ... 支持的参数`；
2. **它会污染 `Assembly` 的契约** —— 我们刚刚（`07` §7 步骤 1）建立了
   「兜底字典过引擎签名校验」，而这个键**在当前版本 signature 里不存在**。

**正确的处理**：

```
不写进 Profile defaults。
写进文档的「已知升级收益」一节：

    升级到 Playwright 1.60+ 后，attached 档位可用 no_defaults=True，
    以避免 Playwright 的默认覆盖干扰用户的日常浏览器状态。
    在 1.48.0 上该参数不存在，Assembly 的签名校验会（正确地）拒绝它。

并作为「升级到 1.60 的理由」之一记账。
```

**同时 `06-roadmap.md` 应记一条**：Playwright 1.48 → 1.60 之间存在
`no_defaults` / `is_local`(v1.58) / `artifacts_dir`(v1.61) / `browser.screencast` 等新能力，
**升级本身应当作为一个独立议题评估**（我们是 `sync_api`，升级风险要单独看）。

### 6.3 顺带纠正评审方案的另一处引用问题

它给出的两条官方引用**本身是对的**，但它把 `browser-contexts` 那一页的用途说成
「官方也明确把 BrowserContext 作为隔离测试环境」——
**这是对的，但那一页的主旨是「隔离」，不是「CDP 多 context 可行」。**
两者不能互相支持（§4.2 已说明：CDP 下多 context 可行，但**default context 仍是雷区**）。

---

## 七、**部分认可**：`--po-args` 的优先级与冲突检查

### 7.1 认可的部分：优先级必须写死

评审方案提的：

```
Profile defaults → EngineOptions explicit fields → args append/override → validation
```

**我认可这个顺序**，而且它与我原文 §2.5 的展开规则**一致**（原文：
「显式值 > 档位默认值」）。**采纳为显式契约。**

### 7.2 但「对关键参数做冲突检查」**不可行** —— 这是本节的关键裁定

评审方案要求：

```
profile=stealth 的 defaults 有 --fingerprint=123
用户又传 --po-args="--fingerprint=999"
→ 不能出现 --fingerprint=123 --fingerprint=999
```

**这个要求方向正确，但它设想的检查方式做不到。**

**论据**：`args` 是**任意的字符串列表**，元素形如：

```
--no-sandbox
--fingerprint=52317
--disable-blink-features=AutomationControlled
--load-extension=/path/to/ext
```

**要检测「同一参数出现两次」，必须解析每个字符串的「键」**：

| 形态 | 键是什么 | 简单 split("=") 行吗 |
|---|---|---|
| `--fingerprint=123` | `--fingerprint` | ✅ |
| `--no-sandbox` | `--no-sandbox`（无值） | ✅ |
| `--disable-features=A,B` | `--disable-features` | ✅ |
| `--load-extension=/a b/c` | `--load-extension` | ✅ |
| `-no-sandbox`（单横线） | **也算** | ❌ 漏判 |
| `--user-data-dir /x`（空格分隔） | `--user-data-dir` | ❌ **误判**（会被当成两个独立参数） |
| `--fingerprint 123` | 同上 | ❌ |

**关键问题**：Chromium 同时接受 `--k=v` **和** `--k v` 两种写法，
而 `args` 是**扁平的字符串列表** —— **我们无法可靠地判断
相邻两个元素是「一个带空格的参数」还是「两个独立参数」。**

**结论**：

> **「对 `args` 做参数级冲突检查」在当前数据结构下不可靠，
> 而不可靠的检查比不检查更糟** —— 它会给出假阳性（拦截合法的
> `--user-data-dir /path`），也会漏判（`-no-sandbox`）。
> **这与本包「不编造、不猜」的纪律冲突。**

### 7.3 我建议的替代方案（更简单且可靠）

**不做参数级解析，改做「来源级互斥」**：

```
规则：同一个 Profile 里，若某字段已由 defaults 提供，
      则 args 中**不允许**再出现该字段的「前缀形式」。

实现：对 defaults 已提供的每个参数，取其「键前缀」，做**子串前缀检查**：

    defaults: ["--fingerprint=52317"]
    → 提取键: "--fingerprint"

    用户 args 里若有元素以 "--fingerprint" 开头（含 = 或空格或末尾）
    → ConfigError，消息给出两个来源与解法（改用 defaults 覆盖，而非叠加）

这是一次**前缀匹配**，不是参数解析：
    ✅ 能拦住 --fingerprint=999 / --fingerprint 999
    ❌ 拦不住 -no-sandbox vs --no-sandbox（但这是**不同写法**，本来就该拦不住）
```

**它承认自己的边界**（只做前缀，不做语义解析），
并且**误报率极低**（因为 defaults 里的键是我们自己写的，形态已知）。

**这是「够用的检查」，不是「完美的检查」—— 而后者做不到。**
文档里要写明这个边界，**不要假装做了完整的参数解析**。

---

## 八、认可：`stealth` 的结论强度要降级

评审方案这条**完全正确**，我原文确实过强：

> ~~固定指纹在多并发下等于把自己标记出来。~~

**改为证据分级**（采纳评审方案的三分法，并补上我们的实测）：

```
【已验证】（本机实测，可复现）
    - Playwright 可以 launch CloakBrowser 二进制
    - navigator.webdriver == False（原生 Playwright 是 True）
    - UA 不含 HeadlessChrome
    - 外部启动 + CDP 连接可行，close() 不关外部浏览器

【假设】（合理但未验证）
    - 随机 seed 比固定 seed 更符合「多实例应当看起来不同」的直觉
    - 固定 seed 会让多 worker 产生高度一致的指纹特征

【待验证】
    - 随机 seed 对真实反爬站的实际通过率
    - 「指纹一致性」是否真的是检测维度之一
    - 随机化是否可能反而产生**更**不自然的指纹组合
```

**最后一条是评审方案没提的**：**随机化本身有风险** ——
如果 seed 之间不独立（比如影响了某些相互关联的指纹字段），
**随机会产生物理上不可能的组合**，那比固定更容易被识别。

**所以「默认随机」这个决定，严格说也是待验证的。** 我会在文档里标出来。

---

## 九、认可但**不采纳**的一条：Profile 与 Scope/View 的边界

评审方案 §15 建议补：

```
Profile 不负责：URL / Page / Tab / 登录业务 / storage_state 业务语义 / testcase scope
```

**原则我完全同意**（原文 §2.2 铁律 2 已写了「档位不决定起哪个页面」）。
**但不需要单列一节**，因为：

* 它**已经在铁律里了**（「档位决定怎么起，不决定起哪个页面」）；
* 把它展开成六条禁令，会**制造出「Profile 曾经想管这些」的错觉** ——
  而它从来没有。**过度防御的文档会让读者怀疑一个不存在的问题。**

**采纳方式**：在铁律 2 后面**加一句括注**即可，不单列一节。

---

## 十、裁定汇总与修订后的模型

### 10.1 采纳清单

| # | 采纳内容 | 落点 |
|---|---|---|
| 1 | `ProfilePolicy`（ownership / isolation / lifecycle）作为 `Profile` 的一等字段 | `07` §2.5 改写 |
| 2 | `ResourceTrust` 三值（**改名自** `ResourceOwnership`） | `07` §2.5 新增 |
| 3 | `IsolationPolicy` 三层隔离单位 | `07` §5 改写 |
| 4 | `context` 三值（`per_worker` / `existing` / `forbidden`） | 同上 |
| 5 | **`docker` 严禁使用 `browser.contexts[0]`**（新增硬契约 + 测试） | `07` §5.4 新增 |
| 6 | `attached` **必须**用 default context（不对称） | `07` §4.4 补 |
| 7 | 声明与事实一致性校验（`ResourceTrust` vs `owns_browser`） | `07` §2.5 新增 |
| 8 | `--po-args` 优先级链写死 | `07` §3 补 |
| 9 | `args` 冲突检查改为**前缀级**（非参数级） | `07` §3 补 |
| 10 | `stealth` 证据分级（已验证/假设/待验证） | `07` §3.2 改写 |
| 11 | `docker` 的 CDP 低保真警告（官方原文） | `07` §5 补 |

### 10.2 否决/修正清单

| # | 方案主张 | 裁定 | 理由 |
|---|---|---|---|
| 1 | `ATTACHED.defaults = {"no_defaults": True}` | **❌ 否决** | 需要 Playwright 1.60+，本机 1.48.0，**会直接崩**（§6.1） |
| 2 | 抽出 `EndpointAllocator` 类 | **降级为函数** | 只有一个实现，现在抽类是提前抽象（§5.2） |
| 3 | `docker.endpoint = shared` | **❌ 修正为 `per_worker`** | 方案自身 §8 与 §9 矛盾；`shared` 会让 `close()` 语义危险（§3.2） |
| 4 | 「对关键参数做冲突检查」 | **部分否决** | `args` 是扁平字符串，**无法可靠做参数级解析**（§7.2） |
| 5 | `ResourceOwnership.OWNED` | **改名 `ResourceTrust.OURS`** | 与 `owns_browser` 并置会混淆两个不同问题（§2.2） |
| 6 | Profile/Scope 边界单列一节 | **降为一句括注** | 已在铁律里，单列会制造不存在的问题（§9） |

### 10.3 修订后的四层模型（采纳方案的主结构）

```
Profile
  ├── strategy          怎么连接（launch / cdp / ws / persistent）
  ├── defaults          配置值（可被 EngineOptions 字段覆盖）
  ├── requires          前置条件（如 endpoint）
  ├── trust             资源信任级别 → 派生 owns_browser
  ├── isolation         隔离单位（browser / context / endpoint）
  └── lifecycle         生命周期（close_browser / cleanup_context）
        ↓ resolve（含一致性校验）
ResolvedEngineOptions   完整、无歧义、已校验
        ↓
Strategy                四种已实现策略
        ↓
Assembly                显式映射 + 签名校验
        ↓
Playwright
```

**这与评审方案 §14 的四层图一致**，我只改了两处：
`ResourceOwnership` → `ResourceTrust`、抽出 `EndpointAllocator` 改为函数。

### 10.4 实施顺序：**认可方案的调整**

评审方案说：

> 先做 `ResolvedEngineOptions/Profile Policy`，再做 CLI，最后做 Docker/Attached。

**这个顺序比我的原文更好，采纳。**

理由（方案说的对）：**如果先做 CLI 再做 `attached`，
`attached` 的生命周期语义会逼迫回头改 Engine 层** ——
而 Engine 层是「做错了会导致全包返工」的地方（`04` 篇开篇原话）。

**修订后的顺序**：

| 步 | 内容 | 变化 |
|---|---|---|
| 1 | `launch_options`/`context_options` 透传 + 签名校验 | 不变 |
| 2 | **`Profile` + `ProfilePolicy` + 一致性校验** | **提前**（原为「档位展开」） |
| 3 | CLI 出口 | 不变 |
| 4 | `docker` / `attached` + worker 隔离 | 不变（但排在 CLI 之后） |

---

## 十一、净结论

**方案认可度：高。** 5 项优化里 **3 项完全吸收、1 项降级吸收、1 项部分否决**，
另有 **2 处事实错误**必须纠正才能实施。

**它最有价值的一条**（Resource/Isolation/Lifecycle 三层声明）**我会吸收进 `07` 篇**，
因为它修掉了我原文一个真实缺陷：**把运行语义写在了散文里，而不是数据里。**

**它最危险的一条**是 `no_defaults` —— **参数真实存在，但我们版本没有**。
如果直接写进 Profile 默认值，`Assembly` 的签名校验会**立刻拒绝**，
而如果为了让它通过而放宽校验，就会**破坏刚刚建立的「兜底字典过签名校验」契约**。
**这是本方案里唯一会导致返工的条目。**

**同时我要指出方案自身的一处内部矛盾**：`docker.endpoint` 在 §8 写 `shared`、
在 §9 写 `per_worker`。**实施时必须以 `per_worker` 为准。**

---

## 十二、证据来源

| 证据 | 位置 |
|---|---|
| `no_defaults` 官方文档（Added in v1.60） | https://playwright.dev/python/docs/api/class-browsertype |
| 本机 Playwright 版本与 `connect_over_cdp` 真实签名 | 本机实测：`importlib.metadata.version('playwright')` = 1.48.0；`inspect.signature` |
| CDP 低保真 + curated args 警告 | 同官方文档 `connect_over_cdp` 节 |
| default context 可通过 `browser.contexts` 访问 | 同官方文档（原文引用） |
| 原设计文档 | `doc/architecture/07-launch-profiles.md` |
| 本包既有纪律（判据从代码里消失 / 无模块级可变全局 / 四个 frozen dataclass） | `05` §一、`tests/test_architecture.py`、`engine/options.py` |
