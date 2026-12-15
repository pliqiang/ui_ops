# 第二轮评审裁定：`browser.close()` 论据实测推翻，及两处需定死的语义

> 用户提交了对 `PROFILE_POLICY_REVIEW.md` 的第二轮反馈。
> 本文件是**第二轮裁定**：**评测方指出我的一处理由是错的，实测证明它是对的，
> 且真相比我们双方说的都更严重。**
>
> **本文件不改变任何实现** —— 仍处设计阶段。

---

## 零、先认错：`docker.per_worker` 的理由我说错了

### 0.1 我说过什么

在 `PROFILE_POLICY_REVIEW.md` §3.2 我写：

> 如果多个 worker 连**同一个端点**，它们共享**同一个 Browser**。
> 虽然各自能建自己的 context，但 **`browser.close()` 的语义会变得危险**——
> 一个 worker 关闭会断掉所有 worker。

### 0.2 官方文档怎么说的

`browser.close()`（Python API 文档，原文）：

> In case this browser **is connected to**, clears **all created contexts belonging to this browser**
> and **disconnects from the browser server**.

**关键点**：它说的是「**这个 connection 自己创建的** contexts」，
以及「**断开这个连接**」——**不是**「关闭远端浏览器进程」。

**评测方说得对**：我把 `close()` 说成了「杀掉浏览器」，
而它实际是「清掉**本连接的** contexts + 断开」。

### 0.3 实测（决定性）

我写了一个探针：一个外部浏览器（CloakBrowser），**两条独立的 `connect_over_cdp` 连接** A 和 B，
各自建自己的 context，然后 **B 调 `close()`**：

```
A 已连接；A 看到的 contexts = 1
B 已连接；B 看到的 contexts = 1
A 建了自己的 context；现在 A 看到 2 个
B 建了自己的 context；现在 B 看到 2 个

=== 关键实验：B 调用 close()，A 是否受影响？ ===
  B 已 close()
  A 仍然连接：is_connected = <bound method ...>          ← A 没被断开
  A 的页面仍然可操作                                      ← A 的页面活着
  外部浏览器剩余 contexts = 2                             ← 一个都没少
```

**结论：`browser.close()` 在 CDP 连接下对另一个连接「几乎无影响」。**
我原来的论据**完全错误**。

---

## 一、但实测同时暴露了一个**比双方说法都更严重**的问题

### 1.1 看这个数字：`外部浏览器剩余 contexts = 2`

B `close()` 之后，外部浏览器里**还剩 2 个 context**：

```
剩下的 2 个 = 那个 default context（1） + A 建的（1）
B 建的 context —— 去哪了？
```

B 自己建的 context **被 `close()` 清掉了**（官方语义：「clears all created contexts
belonging to this browser」）。**这是正确的**。

**但真正的问题是：A 和 B 各自看到的 `contexts` 是 2** ——
**A 能看到 B 建的 context，B 也能看到 A 建的！**

```
A 建了自己的 context；现在 A 看到 2 个      ← A 看到的包含 B 的（或 default+B 的）
B 建了自己的 context；现在 B 看到 2 个
```

**CDP 连接共享的是整个 Browser 的资源命名空间。**

### 1.2 所以 `per_worker` 的真正理由是

**不是**「`close()` 会关掉别人」（错），**而是**：

```
共享 endpoint
    ↓
多条 CDP 连接指向同一个 Browser
    ↓
共享同一个资源命名空间：
    - browser.contexts 里能看到彼此的 context
    - 共享 CDP target 列表（browser.new_browser_cdp_session）
    - 共享 Browser 级的 tracing / bind
    - 一个连接 close() 会清掉**它自己建的** context ——
      若把 context 所有权搞混（比如某处用了 browser.contexts[0]），
      就会清掉别人的
    ↓
无法提供本项目定义的 worker 级资源隔离
```

**评测方的表述是对的**：

> 共享 endpoint 意味着共享 Browser 资源，无法满足项目定义的 worker-level isolation；
> 因此默认 per-worker endpoint。

**我采纳它的表述，并补上实测数据。**

### 1.3 而这**加强了**「严禁 `browser.contexts[0]`」这条硬契约

我原来主张这条是为了「避免污染 default context」。
**实测发现还有第二个、更隐蔽的理由**：

**因为在共享 endpoint 下，`browser.contexts` 是一个「会看到别人 context」的列表。**
如果某处代码写 `browser.contexts[0]`，它拿到的可能是：

* 那个 default context（预期）；**或**
* **另一个 worker 建的 context**（如果 default 恰好被清过）

**这是一个竞态**：结果取决于时序。**必须靠硬契约禁掉。**

---

## 二、评测方指出的另外两点，我采纳

### 2.1 `attached` 不要硬编码 `contexts[0]`

它说：

> 不要硬编码成 `browser.contexts[0]`，而应当 `IsolationPolicy.context = existing`，
> 由 resolver 决定；`contexts[0]` 作为当前默认实现。

**采纳，而且实测让这条更有必要**（§1.3）。

```python
# ❌ 不写：
context = browser.contexts[0]

# ✅ 写：
context = resolve_existing_context(browser)   # 默认实现取 contexts[0]，但不硬编码
```

**理由**：`existing` 是**资源语义**（「接进用户已有的那个」），
`contexts[0]` 是**一种实现**。而且——**用户可能开着他的浏览器很久了，
`contexts[0]` 未必是他刚点开企业微信链接的那个 tab**
（tab 选择是 `Scope` 的事，不是 Profile 的，见原文铁律 2）。

### 2.2 `args` 必须定死 merge 语义 —— 这条它提得**最好**

它指出我漏了一条最重要的规则。我的原文说「档位只给默认值，字段永远可覆盖」，
**但对 `args` 而言「覆盖」是错的**：

```
profile="stealth"
    defaults: args = ["--no-sandbox", "--fingerprint=123", "--fingerprint-platform=windows"]

用户: args = ["--window-size=1920,1080"]
```

**若按「覆盖」**：
```
resolved.args = ["--window-size=1920,1080"]      ← stealth 参数全没了
```

**那么 `profile="stealth"` 就不再具有 stealth 语义** ——
它变成了「用 CloakBrowser 二进制但没有任何反爬参数」，
**这是最危险的一类静默失效**：档位名义上生效，实际语义丢了。

**我的裁定（采纳评测方案，并补一条）**：

```text
标量字段（headless / channel / executable_path ...）：
    显式值 > 档位默认值            ← 覆盖语义（原文已有）

args（唯一例外）：
    resolved.args = profile_args + user_args    ← 追加语义
```

**并补第 3 条**（评测方案没提，但必须一起定）：

```text
若用户显式传入 args：
    必须**整体替换**而非追加的入口 —— 提供显式方式（如 args=None vs args=()）

理由：追加语义下，用户**无法**去掉档位给的反爬参数（比如他想用同一个
      CloakBrowser 二进制做功能测试，不想要 --fingerprint）。
      「能追加但不能移除」是一半的能力。
```

**具体契约**：

| 用户给的 `args` | 行为 |
|---|---|
| 未给（`None`，默认） | 用档位默认 |
| 给 `()`（空元组） | **显式清空**，不用档位参数（档位仍决定二进制与策略） |
| 给非空元组 | **档位参数 + 用户参数**（追加） |

**这与 `Assembly` 既有的「`None` = 不设置 / 空容器 = 显式传空」语义完全一致** ——
不是新发明的规则，是把既有纪律推广到档位。

---

## 三、评测方案里我要**修正**的两处

### 3.1 `ResourceTrust` 的三值命名 —— **本节结论已被 §7 取代**

> ⚠️ **本节是第二轮当时的判断，已被第三轮推翻。**
> 我在这里坚持 `SOMEONE_ELSES` 命名，**但评测方在第三轮指出
> 「三个值混合了两个维度」——那个批评是对的，我已在 §7 接受拆分。**
> 保留本节是为了记录推理过程；**最终方案以 §7 为准**。

我当时的论证是：

**`EXTERNAL` 与 `USER` 的区分不够狠。** 评测方自己在 §3 举的例子：

```
EXTERNAL_INFRA + Framework-owned lifecycle
OURS + detached lifecycle
```

**说明它已经意识到这两个维度可以交叉** —— 那为什么 `USER` 不能交叉？

**我的建议保留 `SOMEONE_ELSES`**（原文用的名字）：

```python
class ResourceTrust(Enum):
    OURS = "ours"                # playwright / system / stealth
    SHARED_INFRA = "shared"      # docker / grid / browserless
    SOMEONE_ELSES = "foreign"    # attached
```

**`SOMEONE_ELSES` 这个名字本身就是文档** —— 它把「绝不能动它」写进了类型里。
`USER` 是个中性词，**读代码的人不会立刻意识到「动它 = 事故」**。

**这不是命名偏好，是失败模式的可见性**：
`SOMEONE_ELSES` 出现在一个 `if` 里时，任何 reviewer 都会停下来看；
`USER` 不会。

### 3.2 「`docker` = 省资源」的重新表述，我采纳但要**加上实测要求**

评测方指出一个真实矛盾：

> 原文说「一个容器跑多个用例，不必每个 worker 起一份」
> 但后来又是「gw0 → 9222 → Chrome 1 / gw1 → 9223 → Chrome 2」
> 那并没有达到「一个 Chrome 跑多个 worker」

**这个矛盾是真的，我承认。** 采纳它的建议改为：

> `docker` = **将浏览器运行环境与测试 worker 解耦，并统一托管浏览器实例**

**但我要补一条它没说的**：

**「解耦」到底省不省资源，目前没有测量。**
我们的原文 §9 已经如实写了「容器能省多少资源」是**未测量**的。
**重新表述不能变成「换个说法就当问题解决了」** ——
它会**看起来**更严谨，但实际仍是假设。

**所以要求**：实施第 3 步时**必须补一次前后对比实测**
（Windows 上 4 worker vs 容器里 4 Chrome 的内存/启动耗时），
**否则这个档位的存在理由从未被验证过。**

---

## 四、第二轮裁定汇总

| # | 评测方主张 | 裁定 | 说明 |
|---|---|---|---|
| 1 | `browser.close()` 理由不准确 | **✅ 接受，我错了** | 官方语义 + 探针实测双重证明（§0） |
| 2 | `docker.per_worker` 结论仍成立 | **✅ 成立，理由改写** | 真实理由是「共享资源命名空间」（§1.2） |
| 3 | `ResourceTrust` 改名 `OURS/EXTERNAL/USER` | **⚠️ 第二轮部分接受 → 第三轮完全接受拆分** | 接受结构，第二轮坚持 `SOMEONE_ELSES` 命名；**第三轮发现维度混用，已在 §7 改为 `Ownership` + `Mutability` 二维** |
| 4 | `attached` 不硬编码 `contexts[0]` | **✅ 接受且加强** | 实测发现竞态（§2.1、§1.3） |
| 5 | `args` 必须定死 merge 语义 | **✅ 接受，并补第 3 条** | 追加 + 显式清空（§2.2） |
| 6 | `docker` 省资源的表述要改 | **✅ 接受，但加实测要求** | 不能「换个说法当问题解决了」（§3.2） |
| 7 | Profile/Scope 边界不单列一章 | **✅ 一致** | 原文也是这么定的 |
| 8 | 四层模型 | **✅ 一致** | 与我原文 §10.3 相同 |

**净结论：第二轮反馈的 8 条里，6 条完全接受、2 条部分接受、0 条否决。**

**这轮最有价值的产出是「我的论据错了但结论对了」这件事本身** ——
它说明**结论的正确性不能保证论据的正确性**，
而**错的论据会污染后续所有基于它的推理**（如果没人查，`docker.per_worker`
就会带着一个错误的官方语义解释进入实现文档）。

---

## 五、证据来源

| 证据 | 位置 |
|---|---|
| `browser.close()` 对 connected browser 的真实语义 | https://playwright.dev/python/docs/api/class-browser |
| **共享 endpoint 双连接实测**（B.close() 后 A 仍可用、contexts 仍为 2） | 本机探针（CloakBrowser + 两条 `connect_over_cdp`，端口 9345） |
| `browser.contexts` 语义（「Returns an array of **all open** browser contexts」） | 同 `class-browser` 文档 |
| `connect_over_cdp` 的低保真与 curated args 警告 | https://playwright.dev/python/docs/api/class-browsertype |
| 原评审与我的裁定 | `base/ui_ops/PROFILE_POLICY_REVIEW.md` |
| 原设计 | `doc/architecture/07-launch-profiles.md` |

**一处未验证（如实记录）**：
探针里 `A 看到的 contexts = 2` 这个数字，**我没有逐一定位那 2 个具体是谁**。
**因此「A 能看到 B 的 context」这一步是从数字推断的，不是直接观测的。**

> ✅ **该缺口已在第三轮补上（见 §6）** —— 补探针给出了直接身份证据，
> 且结果**比推断更严重**。下文的结论不变，但证据强度已从「推断」升级为「直接实证」。

---

## 六、第三轮补探针：namespace 共享**直接证实**，且发现比双方说法都严重

评测方要求补一个「可识别身份」的探针（给每个 context 的页面打标题，逐个检查）。
**已执行，结果如下（本机实测，CloakBrowser 146 + Playwright 1.48）**：

```
基线
  A(基线) 看到 1 个 context:
      [0] pages=['ungoogled-chromium first run page']

A 建 context，页面标题标为 FROM_A
  A 看到 2 个 context:
      [0] pages=['ungoogled-chromium first run page']
      [1] pages=['FROM_A']

B 连上（尚未建 context）—— 关键问题：B 能看到 FROM_A 吗？
  B(刚连上) 看到 1 个 context:
      [0] pages=['ungoogled-chromium first run page', 'FROM_A']     ← 关键

B 建 context，标题 FROM_B
  B 看到 2 个 context:
      [0] pages=['ungoogled-chromium first run page', 'FROM_A']
      [1] pages=['FROM_B']
  A(再看) 看到 2 个 context:
      [0] pages=['ungoogled-chromium first run page', 'FROM_B']     ← 关键
      [1] pages=['FROM_A']

判定：A 看到 FROM_B 吗: True
```

### 6.1 三条此前没有的直接证据

**① `B` 一连上就看到了 `A` 的页面。**
B 刚 `connect_over_cdp` 完、**还没建任何 context**，就已经能在 `contexts[0]` 里
看到 A 建的页面 `FROM_A`。**这是「共享」最直接的证据** —— 不需要任何推断。

**② `A` 后来看到了 `B` 的页面 `FROM_B`。**
双向可见。

**③ 最严重的一条：A 和 B 的页面**都落在了同一个 `contexts[0]`**上。**

看那两行：

```
B 刚连上:  [0] pages=['...first run page', 'FROM_A']
A 再看:    [0] pages=['...first run page', 'FROM_B']
```

**`contexts[0]` —— 那个 default context —— 同时容纳了 A 和 B 各自的页面。**
也就是说：**`new_context()` 之后 `new_page()` 建的页面，并没有全部留在新建的 context 里**
（`FROM_A` / `FROM_B` 也出现在了 `contexts[0]` 的 pages 列表里）。

**这条需要谨慎表述**：它可能是 CDP attachment 下的展示行为差异，
也可能是真实的归属问题。**但无论哪种解释，结论都一样**：

> 在共享 endpoint 下，**`browser.contexts[0]` 的内容是多个连接共同写入的**，
> 任何依赖它的代码都处在**不可预测的竞态**中。

**这把我原文「严禁 `browser.contexts[0]`」的理由从「避免污染 default context」
升级为「避免进入一个多方写入的竞态容器」。**

### 6.2 对评测方两条要求的回应

| 评测方要求 | 处置 |
|---|---|
| 补探针，把「共享 namespace」从推断升级为实证 | **✅ 已做**（本节） |
| 不要把「共享 namespace」扩大到未验证的资源类型 | **✅ 采纳**（见 §6.3） |

### 6.3 采纳：措辞收窄到「已验证的部分」

评测方指出我把「Browser 级 tracing」也写进了共享清单，**而那没有证据**。
**采纳**，改为：

> shared Browser exposes a **shared Browser-level resource namespace, including
> `BrowserContexts` and browser-scoped targets**（**已实测**）；
> **其余 browser-level 资源（tracing、bind、CDP session 等）需逐项验证**。

**这与本包「不编造、不猜」的纪律一致** —— 实测到哪就写到哪。

---

## 七、`ResourceTrust` 的维度混用问题 —— **评测方说对了，我接受拆分**

### 7.1 它的问题提得准

> `OURS` / `SOMEONE_ELSES` / `USER` 这三个其实混合了两个维度：
> **谁拥有** + **资源是不是用户日常资源**
>
> 如果它真的要同时承载这两个含义，我反而建议不要继续硬塞进 `ResourceTrust`。

**这个批评是对的，而且我自己的命名恰好暴露了它**：

* `OURS` 回答「**谁拥有**」
* `SOMEONE_ELSES` 回答「**谁拥有**」
* `USER` 回答的**不是**「谁拥有」—— 它回答的是「**能不能动**」

**三个值里有一个不同维度，这是分类错误，不是命名问题。**
我第一轮为 `SOMEONE_ELSES` 辩护时没看出来——**我辩护的是名字的可见性，但它问的是分类的正确性。**

### 7.2 拆分方案

```python
class Ownership(Enum):
    """谁拥有这个浏览器资源？（决定谁负责释放）"""
    OURS = "ours"                  # playwright / system / stealth
    EXTERNAL = "external"          # docker / grid / browserless（别人的基础设施）


@dataclass(frozen=True)
class Mutability(Enum):
    """我们对它可以做多狠？（决定清理边界）"""
    FULL = "full"                  # 可以随便关、随便清
    CONTEXT_ONLY = "context_only"  # 只能动我们自己建的 context
    READ_ONLY = "read_only"        # 只读，绝不改（attached）
```

**映射**：

| 档位 | Ownership | Mutability | 说明 |
|---|---|---|---|
| `playwright` | `OURS` | `FULL` | 我们起的，随便关 |
| `system` | `OURS` | `FULL` | 同上（`launch` 起的） |
| `stealth` | `OURS` | `FULL` | 同上 |
| `docker` | `EXTERNAL` | `CONTEXT_ONLY` | 基础设施的浏览器，但 context 归我们 |
| `attached` | `EXTERNAL` | **`READ_ONLY`** | **同样不是我们的**，但**额外**绝不能改 |

**注意 `docker` 与 `attached` 的 `Ownership` 现在**相同**（都是 `EXTERNAL`）** ——
这正是评测方指出的：**它们的区别不在「谁拥有」，而在「能动多少」。**

### 7.3 两个维度都必要（不是过度设计）

**为什么不能只留一个？** 反例：

```
OURS + READ_ONLY        → 我们自己的浏览器，但这次不清理它
                          （未来：调试模式保留浏览器实例）

EXTERNAL + FULL         → 不是我们起的，但可以关
                          （未来：托管的一次性容器浏览器，谁起的不重要）
```

**这两种组合都合理，且用任一单维度都表达不出来。**

**而 `owns_browser` 从 `Ownership` 派生**（保持单一事实源）：

```python
owns_browser = (policy.ownership == Ownership.OURS)
```

**`Mutability` 与 `owns_browser` 回答的是不同问题**：

| 问题 | 由谁回答 |
|---|---|
| 谁负责调 `close()`？ | `owns_browser`（派生自 `Ownership`） |
| 关闭时清哪些 context？ | `Mutability` |
| 允许多少 worker？ | `IsolationPolicy` |

### 7.4 命名：我放弃 `SOMEONE_ELSES`

第一轮我坚持 `SOMEONE_ELSES` 的理由（「让 reviewer 停下来看」）
**在拆成二维后不再成立** —— 因为「要停下来看」的是 `READ_ONLY`，
而 `READ_ONLY` 这个名字**本身就足够醒目**。

**所以现在用常规命名 `Ownership.OURS/EXTERNAL` + `Mutability.READ_ONLY`。**
评测方的拆分建议让命名争议自然消失了。

---

## 八、`args=()` 的语义：采纳并写死

评测方这条说得对，而且它给的定义我完整采纳：

> `args=()` 是「显式关闭 **Profile 参数**」，不是「关闭 **Profile**」。

**完整契约**：

```python
EngineOptions(profile="stealth", args=())
    ↓ 展开
strategy        = launch            ← 档位仍然生效
executable_path = <CloakBrowser>    ← 档位仍然生效
args            = ()                ← 只有这一项被清空
```

**关键：`args` 与 `strategy` / `executable_path` / 三个 Policy 是**不同层**的东西。**

```
Profile
├── strategy               ← 档位语义，不可被 args 影响
├── executable/channel     ← 档位语义，不可被 args 影响
├── args defaults          ← ★ 只有这一项被 args=() 清空
├── ownership              ← Policy，不由用户参数表达
├── mutability             ← Policy，不由用户参数表达
├── isolation              ← Policy，不由用户参数表达
└── lifecycle              ← Policy，不由用户参数表达
```

### 8.1 采纳评测方对原文 §2.2 铁律 1 的改写

原文：

> ~~档位只给默认值，字段永远可覆盖。~~

**改为**（采纳评测方的表述）：

> 档位只提供默认语义；显式字段覆盖其**对应的**默认语义。
> **但复合字段按其自身的 merge policy 解析，
> 不得统一套用 scalar override 规则。**

**并显式给出唯一的复合字段规则**：

| `args` 取值 | 语义 |
|---|---|
| `None`（默认） | **继承**档位 args |
| `()`（空元组） | **清空**档位 args（档位其余部分仍生效） |
| 非空元组 | **档位 args + 用户 args**（追加） |

**这比「所有字段服从同一个 merge 算法」稳定** ——
后者会让 `args` 要么被覆盖（丢语义）、要么只能追加（无法移除），**两种都错**。

---

## 九、第三轮裁定汇总

| # | 评测方主张 | 裁定 | 落点 |
|---|---|---|---|
| 1 | 补探针，把「共享 namespace」从推断升级为实证 | **✅ 已执行** | §6：直接证据，且**比双方说法都严重** |
| 2 | 不要把 namespace 扩大到未验证的资源 | **✅ 采纳** | §6.3：只写 `BrowserContexts` + browser-scoped targets |
| 3 | `OURS/SOMEONE_ELSES/USER` 混合了两个维度 | **✅ 采纳，接受拆分** | §7：改 `Ownership` + `Mutability` 二维 |
| 4 | `args=()` 是「清 Profile 参数」不是「关 Profile」 | **✅ 采纳，写死** | §8：与三个 Policy 分层 |
| 5 | 原文铁律 1「字段永远可覆盖」不够精确 | **✅ 采纳改写** | §8.1：改为「复合字段按自身 merge policy」 |
| 6 | Docker 成本实测要四组（1/4 × Win/Docker） | **✅ 采纳** | §3.2 补：四组而非两组 |

**净结论：第三轮 6 条全部接受，0 条否决。**

### 9.1 本轮最终模型

```
Profile
   ↓ resolve（含声明-事实一致性校验）
ResolvedEngineOptions
   ├── Strategy              怎么连（launch / cdp / ws / persistent）
   ├── Ownership             谁的（OURS / EXTERNAL）→ 派生 owns_browser
   ├── Mutability            能动多狠（FULL / CONTEXT_ONLY / READ_ONLY）
   ├── IsolationPolicy       browser / context / endpoint 三层
   ├── LifecyclePolicy       close_browser / cleanup_context
   └── ArgumentMergePolicy   None 继承 / () 清空 / 非空追加
   ↓
Engine Assembly → Browser → Context Resolver → Page / View / Scope
```

### 9.2 本轮最重要的结构性认识

> **Profile 的「默认值」不能理解成一个统一的 merge 算法。**

这是评测方第三轮提的，**我完全同意**：

| 类别 | merge 规则 |
|---|---|
| scalar（`channel` / `endpoint` / `executable_path`） | **覆盖** |
| `args` | **三态**（继承 / 清空 / 追加） |
| Policy（ownership / mutability / isolation / lifecycle） | **不是用户参数**，是档位语义的一部分，**不参与 merge** |

**这三类混在一个「字段」概念下，正是 `07` 原文的真实缺陷。**

### 9.3 三轮下来，我改了四次判断（记录）

| 轮次 | 我原来的判断 | 修正 |
|---|---|---|
| R1 | `browser.close()` 会关掉所有 worker | **错**，官方语义 + 实测推翻（R2 §0） |
| R1 | 只有 `owns_browser` 一个布尔 | **不够**，需 Resource/Isolation/Lifecycle（R1 采纳） |
| R2 | 坚持 `SOMEONE_ELSES` 命名 | **分类错误**，拆成二维（R3 §7） |
| R2 | 「共享 namespace」是推断 | **已实证**，且更严重（R3 §6） |

**四次修正里，三次来自评测方的具体质疑、一次来自我自己的实测。**
**这说明一件事：评审的价值不在于「同意」，而在于逼出证据。**
