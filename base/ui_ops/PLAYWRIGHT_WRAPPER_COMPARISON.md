# Playwright 二次封装框架的架构对照

> 用户问：初版架构已定，参考 GitHub 上 **Playwright 二次封装**类框架，能否设计得更好？
>
> 本文核对**同抽象形状**的框架 —— 即**「二次封装」**，不是测试运行器、不是爬虫、不是 Agent。
> 结论先说：**找到一个真正的同类（`automician/playright`），它验证了我们两个核心决策，
> 也暴露了我们一个尚未处理的结构性弱点。**

---

## 0. 结论速览

| 维度 | 结论 |
|---|---|
| **同类是否存在** | **存在**，但极少：`automician/playright`（54★）是唯一形态完全对应的 |
| **它验证了我们什么** | ①「惰性元素」模型正确 ②「自有等待循环 + 条件对象」正确 |
| **它暴露了我们什么** | **它把「谁持有页面」显式建模成了 `UserPage`，而我们的 `Element` 是靠 `Scope` 隐式解析的** —— 这个差异值得复核 |
| **它的明显缺陷** | 无严格模式、超时硬编码散落各处、`Configuration` 是可变 interface |
| **净结论** | **架构不必改**；但有 **1 条值得吸收的设计问题**（§4） |

---

## 1. 找到了什么：`automician/playright`

**这是唯一形态对应的同类。** 它的自述：

> test- and user-oriented **selenide style wrapper for Playwright**
> It is also a port of Selenide, Selene, NSelene, SelenideJs from selenium webdriver world.

**它的目录结构与我们的对应关系（实测源码树）**：

| playright | 我们的 `ui_ops` | 是否同构 |
|---|---|---|
| `lib/element.ts`（8.3KB） | `ui/element.py` | ✅ |
| `lib/elements.ts`（4.8KB） | `ui/element.py` 的 `ElementList` | ✅ |
| `lib/conditions.ts`（4.8KB） | `verify/check.py` + `adapter/polling.py` 的 `Predicate` | ✅ |
| `lib/wait.ts`（3.4KB） | `scope/waits.py` | ✅ |
| `lib/page.ts`（3.2KB）`UserPage` | `scope/scope.py` + `ui/view.py` | ⚠️ **见 §4** |
| `lib/errors/`（`TimeoutError` / `ConditionNotMatchedError`） | `errors.py` | ✅ |
| `lib/configuraton.ts`（含拼写错误） | `engine/options.py` | ⚠️ **见 §3.2** |
| `lib/callables.ts` / `queries.ts` / `commands.ts` | 无直接对应（我们内联） | — |

**注意 `lib/configuraton.ts` 的拼写错误**（少一个 `i`）—— 一个 2020 年的早期草稿项目，
README 里到处是 `TBD`，自述「very early draft version」。

**★ 数：54，最后推送 2021-12-18**（近 5 年未更新）。

**这意味着什么**：它是**思路来源**（Selenide 系），不是**成熟参照物**。
它的价值在于**独立地想到了同样的结构** —— 这比「它做得比我们好」更有意义。

---

## 2. 它验证了我们的两个核心决策

### 2.1 「惰性元素」模型 —— 它的设计文档级论证

`lib/page.ts` 的类注释（原文）：

> The original `playwright.Page` is more like a **"page driver"**.
> The idea of this class is to reflect the Page from the **real user perspective**.
> Real user implicitely waits for all happening on the page (see `UserPage#wait`)
> Real user thinks about elements on page **not as snapshots in some exact time,
> but as dynamic "lazy" objects that can be re-found on the page
> at any time when user wants to interact with them.**

**这与我们 `View` + 声明式 locator + `Element` 的设计意图完全一致** ——
并且它把理由说得比我们更直白：**「元素不是某一时刻的快照，而是随时可重新找到的惰性对象」**。

我们的 `ui_ops` 用的是同一模型（`TargetSpec` 是声明式数据，每次动作重新解析），
但**我们的文档里没有这句话**。**值得引用进 `03-core-concepts.md`。**

### 2.2 「自有等待循环 + 条件对象」—— 与我们的四出口/`Predicate` 同构

`lib/wait.ts` 的核心：

```typescript
async for<R>(callable: Callable<T, R>): Promise<R> {
  const finishTime = new Date().getTime() + this.timeout;
  while (true) {
    try {
      return await callable.call(this.entity);       // ← 重试直到成功
    } catch (reason) {
      if (new Date().getTime() > finishTime) {
        const error = new TimeoutError(`Timed out after ${this.timeout}ms, while waiting for:\n${this.entity}.${callable}\nReason: ${reason.message}`);
        error.stack = syncStack;                     // ← 见下
        throw await this.handleFailure(error);
      }
    }
  }
}
```

三个值得注意的点：

**① `atMost(timeout)` / `orFailWith(handler)` 是派生而非改写**

```typescript
atMost(timeout: number): Wait<T> { return new Wait<T>(this.entity, timeout, this.handleFailure); }
```

**与我们 `Timeouts.fork()` 是同一条纪律**（不可变配置，只能派生）。
它独立地做出了同样的选择。

**② `syncStack` —— 把栈裁剪到调用方**

```typescript
// make assertions stack point to failed client code, omit playright path
const syncStack = new Error().stack.split('\n').slice(3).join('\n');
```

**这是一个我们没做的细节**：它把错误栈裁掉框架自身的帧，
让失败栈**直接指向使用者的代码行**。

**对照我们**：`retry(desc=...)` 的 docstring 里写了「desc 可选，否则退化为 `file:line`」，
**说明我们已经意识到了这个问题**，但用的是「元数据推导」而非「栈裁剪」。
两种都可行 —— 但**栈裁剪更通用**（不需要每个原语都提供元数据）。

**③ `until()` 是 `for()` 的布尔包装**

```typescript
async until<R>(callable: Callable<T, R>): Promise<boolean> {
  return this.for(callable).then(() => true, () => false);
}
```

**这正是我们 `retry(action, until=...)` 的语义基础**，且它明确区分了
「等待某条件成立」（`for`，失败即抛）与「探测某条件」（`until`，失败即 false）。
**独立验证了我们 `scope.on(...)` 与 `check(...)` 的分工。**

---

## 3. 它的三处明显缺陷（我们不要学）

### 3.1 无严格模式：多匹配静默取第一个（**已确证**）

全源码树**没有任何**「匹配到多个就报错」的逻辑。`$()` 走的是
Playwright `ElementHandle.$()`，**天然取第一个**。
`lib/index.ts` 的全部导出里没有与匹配数相关的任何符号。

**这正是我们 `TargetAmbiguous` 要解决的问题**，也是本包最核心的差异化：
**默认严格，多匹配报错并要求显式 `.first` / `.nth(i)`。**

**它没有解决这个问题，而我们有。** 这条要记下来：
**当有人质疑「为什么要严格模式」时，这是一个真实的同类对照物 —— 它没做，而这是它的缺陷。**

### 3.1b 补读发现：它的 `Condition` 与我们的 `Predicate` 是同构的

`lib/callables.ts` 的 `Condition`：

```
toString()            → 描述（用于错误消息）
call(entity)          → 通过返回 void；失败抛 ConditionNotMatchedError
matches(entity)       → call 的布尔包装（then(() => true, () => false)）
not / and / or        → 组合子
predicate()           → 转成 (entity) => boolean
asPredicate(...)      → 把 AND 组合的 Condition 转成谓词
```

**与我们的 `Predicate`（`adapter/polling.py`）几乎逐条对应**：

| playright | `ui_ops` |
|---|---|
| `toString()` 作描述 | **自动组合 `desc`** |
| `call` 抛错 / `matches` 返回 bool | **`Predicate` 可直接调用** |
| `not` / `and` / `or` | **`~` / `&` / `\|`** |
| `Condition.failIfNot(desc, pred)` | **`condition(predicate, desc)`** |

**它独立地做出了同样的抽象**（描述 + 可调用 + 组合子 + 布尔包装）。
这是对我们 `Predicate` 设计的**第三方验证** —— 且它的注释把语义讲得很清楚：

> Condition is like classic Matcher, like Predicate
> but gives **(passed | throws Error)** instead of **(true | false)**
> or in other words **(matched | failed)**

**这个「两种语义要能互转」的区分我们也有**（`until` 探测 vs `check` 断言），
但它把它写成了**显式的转换方法**（`matches()` / `predicate()` / `asPredicate()`）。
**我们的设计是「一个对象两种用法」，它的是「显式转换」。**
两种都可以，但**显式转换在类型系统弱（Python）的语言里反而更清楚** —— 值得记账。

### 3.2 `Configuration` 是可变 interface 且职责混杂

```typescript
// TODO: consider breaking down into different Options classes, like ElementOptions, ElementsOptions, etc.
// then it will be
// * consistent with Playwright
// * more granular, structural and so easier to understand, to not be lost in a big heap of different options
export interface Configuration {
  timeout: number;
  baseUrl?: string;
}
```

**它自己的 TODO 就承认了这个设计问题**（「以免迷失在一大堆不同的 options 里」）。

**对照我们**：`EngineOptions` / `ContextOptions` / `Timeouts` **三个分开的 frozen dataclass**，
且 `Assembly` 用显式映射表逐字段对应引擎参数。
**我们在这条上明显更好，且它自己指出的方向正是我们已经在做的。**

### 3.3 超时硬编码散落（最严重）

```typescript
type(text, ...)  → its.type(text, { ...options, timeout: 5000 })   // ← 硬编码 5000
fill(value)      → handle.fill(value, { noWaitAfter, timeout: 1000 })  // ← 硬编码 1000
press(key)       → its.press(key, { delay, noWaitAfter, timeout: 1000 })  // ← 1000
click(...)       → its.click({ ..., timeout: 1000 })               // ← 1000
doubleClick(...) → its.dblclick({ ..., timeout: 1000 })            // ← 1000
hover(...)       → its.hover({ ..., timeout: 1000 })               // ← 1000
```

**同一个文件里 5000 与 1000 混用，且注释自己都在问**：

> `@param options should be like ElementHandleTypeOptions from playwright
> but without timeout becuase we have our own waiting logic and timeout`
>
> `TODO: but should we actually have it?`
> `TODO: shouldn't we reuse playwright's waiting logic where possible?`

**这是「两层等待互相打架」的典型症状**：外层 `Wait.for()` 有自己的超时，
内层 Playwright 操作又传了一个硬编码超时 —— **外层控制在 `timeout:1000` 面前形同虚设**。

**对照我们**：`Timeouts` 是**唯一事实源**，`ms()` 是**唯一换算点**，
且架构测试**禁止**其他地方出现 `* 1000`，
`assembly._with_timeout` 是唯一注入点。

**我们在这条上是结构性地更好，不是细节更好。** 这条也值得引用 ——
它展示了「不做超时收口」会退化到什么样子。

---

## 4. 它暴露的**唯一**值得复核的问题

### 4.1 `UserPage` 显式持有页面；我们的 `Element` 隐式解析

**它**：

```typescript
export class UserPage {
  readonly page: playwright.Page;     // ← 显式持有

  $(selector: string) {
    return new Element(
      { toString: () => `$(${selector})`, call: () => this.page.$(selector) },  // ← 闭包捕获 page
      this.options,
    );
  }
}
```

**元素由 `UserPage` 产出，闭包里捕获了具体的 `page`。**

**我们**：

```python
class Locator:                     # 声明式数据，不含 page
    def __get__(self, scope, ...): # 访问属性时才解析成 Element
        ...
```

**元素是声明式 locator + 运行时 `Scope` 解析出来的**，`Locator` 本身**不持有页面**。

### 4.2 这个差异为什么重要

| | playright（显式持有） | ui_ops（隐式解析） |
|---|---|---|
| 元素跨页有效吗 | **否** —— 闭包锁死当时的 page | **是** —— 每次解析用当前页 |
| 切页后旧元素 | **静默失效** | 自动跟随 |
| 「当前页」几个事实源 | **两个**（`UserPage.page` + `Director`） | **一个**（`Scope`） |
| 认知负担 | 低（`page.$()` 直白） | 略高（需理解 `__get__` 解析） |

**我们的设计更好**，理由与我们文档里「门面状态分叉」那条诊断**完全一致**：

> 旧包 `pom.ops.switch_to_page(1)` 后，`pom.page` 仍指向旧页 ——
> **同一个对象里存在两个「当前页」**

**playright 的 `UserPage` 正是那种「两个当前页」的结构**。

### 4.3 但有一个**我们没有的**能力

**它的 `director.newContext()` / `newBrowser()` / `newPage()` 是一等 API**，
且示例测试直接演示了「不同 context 不共享 todos」：

```typescript
const another = await director.newContext();
await another.page.goto('http://todomvc.com/examples/emberjs');
await another.elements('#todo-list li').should(have.count(0));
```

**对照我们**：多 context / 多浏览器场景，
我们的 `Engine.new_context()` 存在（`engine.py:226`），但**没有「两个作用域并存」的用例模型**。

**值得复核的问题**：

> **我们是否需要「同时活在两个 Scope 里」的能力？**
> 典型场景：用户端与管理员端同时操作、A/B 两账号对照。
>
> * 现在：需要使用者自己建两个 `Engine`/`Scope`，框架不提供协作模型
> * playright：`director.newContext()` 直接给一个新的 `UserPage`
>
> **这是一个真实的能力缺口，还是「不该由框架解决」的场景？**

这条**不能凭感觉答**：`business/` 目前 0 处 `ui_ops` 引用，
**没有真实用例可以判断**。建议**记账不做**，等有第一个真实需求再评估。

---

## 5. 其他框架的旁证（都不同构，仅记）

同一批检索里还有这些，**都不是二次封装**，列出来是为了说明**为什么只有 playright 可用**：

| 仓库 | ★ | 为什么不是同类 |
|---|---|---|
| `browser-use/browser-use` | 114k | AI Agent，无断言/无 POM |
| `D4Vinci/Scrapling` | 80k | 爬虫框架 |
| `pfeodrippe/wally` | 124 | Clojure wrapper（语言无关性太高，无参照价值） |
| `Blockether/spel` | 65 | Clojure + Allure，同上 |
| `Jobflow-io/effect-playwright` | 45 | effect-ts 适配，抽象在别处 |
| `CustomEnv/dyatel-wrapper` | 1 | **已归档**，且目标是「Selenium/Appium/Playwright 单项目切换」 |
| `tatsuya-midorikawa/Dramatist` | 1 | F# wrapper，4KB，空壳 |

**结论**：「Playwright 二次封装」这个类别在 GitHub 上**极其稀疏** ——
比 Python 侧的「测试框架」还稀。**playright 是唯一的形态对应物**，
而它是一个**近 5 年未更新的早期草稿**。

---

## 6. 净结论：架构不必改

| 我们的决策 | playright 的对照 | 判定 |
|---|---|---|
| 惰性元素（每次重新解析） | **同构**（它明确论证过） | ✅ 保持，**补文档**（§2.1） |
| 自有等待循环 + 条件对象 | **同构**（`for`/`until` 分工） | ✅ 保持 |
| 不可变配置 + `fork` 派生 | **同构**（`atMost`/`orFailWith`） | ✅ 保持 |
| **严格模式（多匹配报错）** | **它没有** | ✅ **我们的差异化，保持** |
| **超时唯一事实源** | **它硬编码 1000/5000 混用** | ✅ **我们结构性更好** |
| **配置分层（三个 dataclass）** | **它一个可变 interface，自己 TODO 承认** | ✅ **我们更好** |
| **作用域唯一权威** | **它 `UserPage` 显式持有 page**（两个事实源） | ✅ **我们更好** |
| 多 context 一等 API | **它有 `director.newContext()`，我们没有** | ⚠️ **记账，待真实需求** |

### 可吸收的三条（都是**文档级**或**低风险**）

| # | 吸收项 | 来自 | 强度 |
|---|---|---|---|
| 1 | 「元素不是快照，是随时可重新找到的惰性对象」这句话进 `03-core-concepts.md` | `page.ts` 类注释 | 强（表述比我们现有文档更清晰） |
| 2 | **错误栈裁剪到调用方**（`stack.split('\n').slice(3)`） | `wait.ts` | 中（我们已用元数据推导解决，栈裁剪更通用） |
| 3 | `Predicate` 的**显式语义转换**（`matches()` 布尔 vs `call()` 抛错） | `callables.ts` | 中（Python 类型弱，显式转换更清楚） |
| 4 | 多 context 协作模型 | `director.newContext()` | 弱（**无真实用例，记账不做**） |

**四条都不涉及架构改动。** 1 是文档，2/3 是可选增强，4 是待观察项。

---

## 7. 证据来源（可复读）

| 证据 | URL |
|---|---|
| playright README（自述为 Selenide 系二次封装） | https://raw.githubusercontent.com/automician/playright/master/README.md |
| `element.ts`（元素模型、硬编码超时） | https://raw.githubusercontent.com/automician/playright/master/lib/element.ts |
| `page.ts`（`UserPage` 类注释与显式持有 page） | https://raw.githubusercontent.com/automician/playright/master/lib/page.ts |
| `wait.ts`（等待循环、栈裁剪、`for`/`until`） | https://raw.githubusercontent.com/automician/playright/master/lib/wait.ts |
| `configuraton.ts`（可变 interface + 自身 TODO） | https://raw.githubusercontent.com/automician/playright/master/lib/configuraton.ts |
| 完整源码树（确认无严格模式实现） | https://api.github.com/repos/automician/playright/git/trees/master?recursive=1 |

**未取到的证据（如实记录）**：
`lib/conditions.ts` / `lib/queries.ts` / `lib/utils.ts` / `lib/commands.ts`
**未逐一通读**（`elements.ts` / `callables.ts` / `index.ts` 已补读，见下）。

**补读后「无严格模式」的判断已加强为确证**：

* `lib/index.ts` 的**全部导出**只有 `perform / have / be / Element / Elements / UserPage`
  —— **没有任何与「匹配数」相关的导出**；
* `lib/elements.ts` 的收窄手段只有 `$(index)` / `first` / `firstBy(condition)` / `by(condition)`
  —— **全部是「按索引或条件挑」，没有「多了就报错」**；
* `lib/callables.ts` 的 `Condition` 是**断言/匹配器**语义
  （注释原文：`gives (passed | throws Error) instead of (true | false)`），
  **与「定位到几个」完全是两件事**。

**因此结论确证**：playright **没有**任何形如 `TargetAmbiguous` 的机制。
单元素定位在多匹配时**静默取第一个**。
