# CodeceptJS 与 Serenity/JS 的设计实现

> 本文核对两个**真实存在、且都原生支持 Playwright**的成熟框架：
>
> * **CodeceptJS** —— 4,240★，JavaScript，默认分支 `4.x`，Playwright 是**一等 helper**
> * **Serenity/JS** —— 615★，TypeScript，**Screenplay Pattern**，
>   官方定位是「给 Playwright Test / WebdriverIO / Cucumber 套件补上架构」
>
> 二者都是用户点名的，且都**不是** Selenium 系、不是 Robot 系。
> 证据来自当场抓取的源码与官方文档（URL 见 §6）。

---

## 0. 一句话结论

**两个框架在「浏览器配置」上走的是完全相反的两条路，
而我们的 `ui_ops` 恰好卡在中间。**

| | CodeceptJS | Serenity/JS | **我们** |
|---|---|---|---|
| 配置形态 | **一个 helper 配置对象**，`chromium`/`firefox` 子对象**原样透传** | **Ability 对象**，`BrowseTheWebWithPlaywright.using(browser)` | **扁平 dataclass + 白名单** |
| 长尾参数 | `chromium: { args: [...] }` **直接给引擎** | 由使用方自己 `chromium.launch({...})` | **不可达** ← 缺口 |
| 跨引擎 | `chromium` / `firefox` / `electron` **分键** | 由使用方决定 | 单一 `args` 列表 |

---

## 1. CodeceptJS：**「引擎选项原样透传」**——直接印证我们的核心缺口

### 1.1 它怎么处理启动参数（源码实证）

`lib/helper/Playwright.js` 里，配置项直接以**浏览器名分键**：

```js
/**
 * @prop {object} [chromium] - pass additional chromium options
 * @prop {object} [firefox] - pass additional firefox options
 * @prop {object} [electron] - (pass additional electron options
 */
```

然后**原样展开给引擎**：

```js
_getOptionsForBrowser(config) {
  if (config[config.browser]) {
    return {
      ...config[config.browser],          // ← 用户写的任意键，原样透传
      wsEndpoint: config[config.browser].browserWSEndpoint,
    }
  }
  return {}
}

_setConfig(config) {
  this.options = this._validateConfig(config)
  this.playwrightOptions = {
    headless: !this.options.show,
    ...this._getOptionsForBrowser(config),   // ← 直接展开进 launch 参数
  }
  ...
}
```

**官方文档给的例子**（Example #5，测 Chrome 扩展）：

```js
chromium: {
  userDataDir: '/tmp/playwright-tmp',
  args: [
    `--disable-extensions-except=${pathToExtension}`,
    `--load-extension=${pathToExtension}`
  ]
}
```

### 1.2 这一个发现同时命中我们三个缺口

| 我们的缺口 | CodeceptJS 的对应做法 | 状态 |
|---|---|---|
| **`launch_options` 兜底通道** | `chromium: {...}` 任意键透传 | **有直接对照物** |
| **`args` CLI 出口** | `chromium.args` | 有 |
| **分引擎参数** | `chromium` / `firefox` / `electron` 分键 | 有（印证 SeleniumBase 的 `--chromium-arg`/`--firefox-arg` 不是孤例） |

**注意它的取舍**：`_validateConfig` 只校验**框架自己的**字段
（`browser` 必须是 `chromium/webkit/firefox/electron` 之一），
**`chromium` 子对象里的内容一个都不校验，原样交给 Playwright**。

**这正是我第三轮猜的那个方案的实证**：
「兜底字典只做引擎签名校验（甚至完全不校验），不做字段名映射」。
CodeceptJS 选了**更松的一端：完全不校验**。

### 1.3 其他值得记的设计

**`restart` 三档策略**（直接对应我们的 `Scope` 生命周期）：

```js
/**
 * @prop {string|boolean} [restart=false] - restart strategy between tests.
 *   * 'context' or false — restarts browser context but keeps running browser.
 *                            Recommended by Playwright team to keep tests isolated.
 *   * 'session' or 'keep' — keeps browser context and session, but cleans up
 *                            cookies and localStorage between tests. The fastest option.
 */
```

**这与我们的设计完全同构**：会话级浏览器 + 用例级 context，
`keepCookies` / `keepBrowserState` 对应我们由 `Scope` 保证的隔离。
**独立验证了我们 `po_engine`（会话级）+ `scope`（用例级）的分层是对的。**

**`strict` 模式**（对应我们的严格定位器）：

```js
const strict = (opts?.exact === false || opts?.strictMode === false) ? false
             : (this.options.strict || opts?.exact === true || opts?.strictMode === true)
if (strict) assertOnlyOneElement(els, locator, this)
element = els.length > 1 ? (await getVisibleElements(els))[0] : els[0]
```

**关键差异**：CodeceptJS 的 `strict` **默认为 `false`**，且
**关闭时多匹配取「第一个可见的」**（`getVisibleElements(els)[0]`）。
我们的 `ui_ops` 是**严格默认**，多匹配直接报 `TargetAmbiguous`。

→ **这是一个真实的分歧点，而且我们是更严的那一侧。**
CodeceptJS 的选择暴露了它的历史包袱（兼容大量旧用例）。
**不建议改**，但要记下来：**「严格默认」是我们相对主流框架的差异化。**

**`visibleLocator`（4.x 新增）** —— 值得注意：

```js
/**
 * @prop {boolean} [visibleLocator=false] - append visible() to locators,
 *   so only visible elements are matched.
 *   ... When enabled, a locator matching only hidden elements fails as
 *   "element not found" instead of timing out on actionability,
 *   strict mode ignores hidden duplicates, and elements hidden by CSS
 *   are no longer found.
 */
```

**它把「隐藏元素」的失败从「超时」变成「找不到」** —— 这正是我们 P2
刚做的事情的另一面。我们的做法是**保留超时类型但补上原因**
（`element is not visible` → 提示下一步），
CodeceptJS 是**换一个异常类型**。**两种都能接受，我们的保留了更多信息。**

### 1.4 一处**我们做得更好**的地方

CodeceptJS 的 `_beforeSuice` / `_before` 里有大量这种代码：

```js
try {
  const contexts = await Promise.race([this.browser.contexts(),
    new Promise((_, reject) => setTimeout(() => reject(new Error('Get contexts timeout')), 3000))])
  ...
} catch (e) {
  console.warn('Warning during context cleanup:', e.message)
}
```

以及 `hasCleanupError` / `testFailures` 这类「防止假阳性」的补丁字段
（注释原文：`// Add test failure tracking to prevent false positives`）。

**这是成熟的代价**：4,240★、十年演进、兼容大量旧行为之后，
清理逻辑里塞满了 `try/catch` + `console.warn` + 超时兜底。
**我们的 `ResourceStack`（登记即拥有、反序释放）在结构上避免了这类代码。**
这条要写下来，作为「不要为了兼容性把清理逻辑写成一堆 catch」的警示。

---

## 2. Serenity/JS：**Screenplay Pattern**——与我们同构但粒度不同

### 2.1 五个元素

| 元素 | 职责 | 我们的对应物 |
|---|---|---|
| **Actor** | 「谁」在操作 | `Scope`（身份标识 + `login`） |
| **Ability** | 薄包装底层集成库 | `Engine`（包装 Playwright） |
| **Interaction** | 低层活动（命令对象） | `Element` 的动作方法 |
| **Task** | 业务工作流（活动序列） | `View` 的意图方法 |
| **Question** | 从系统取信息 | `Check` / `Element.get_*` |

**结构上高度同构。** Serenity/JS 的核心主张：

> **Abilities** act as **thin wrappers** around any **integration libraries**
> required to communicate with the external interfaces of system under test

**这正是我们 `engine/` 的定位**，验证了分层选择。

### 2.2 最关键的一条：**Portable test code**（可移植性）

Serenity/JS 存在的**全部理由**就是这个：

> Playwright Test, WebdriverIO and Protractor test runners vary dramatically and
> have **completely different and incompatible APIs**. This would normally tie your
> test suite to a specific integration tool...
>
> To solve this problem... Serenity/JS test runner adapters configure the default cast
> of actors with an ability to `BrowseTheWeb` specific to the given test runner, so:
> `BrowseTheWebWithPlaywright`, `BrowseTheWebWithWebdriverIO`, or
> `BrowseTheWebWithProtractor`, but **exposing a consistent API across all test runners**.

**三层结构**：

```
BrowseTheWeb（抽象接口，测试代码只用这一层）
   ├─ BrowseTheWebWithPlaywright     ← 我们在这里
   ├─ BrowseTheWebWithWebdriverIO
   └─ BrowseTheWebWithProtractor
```

**对我们的直接含义**：
我们的 `ui_ops` **只支持 Playwright**，`ui/` 层直接依赖 Playwright 的 locator 语义。
Serenity/JS 花了一整个 `@serenity-js/web` 抽象层来做**引擎无关**。

**但这是个有意的取舍，不是缺陷**：
* 我们的架构测试**强制只有 `engine/` + `adapter/` 能 import Playwright**；
* 换成 Selenium 需要重写 `ui/` 层（因为 locator 语义根本不同）；
* **而我们并不需要跨引擎**（业务是 Playwright 项目）。

→ **明确不吸收**。Serenity/JS 的抽象层是为「一个测试套件跑多种驱动」付的代价；
我们没有这个需求，付这个代价只会让 `Locator` 变得又薄又绕。

### 2.3 值得吸收的一条：**默认能力自动注入**

> Serenity/JS provides your actors with the default abilities to
> `BrowseTheWeb`, `CallAnApi` and `TakeNotes` **without you having to modify
> any configuration** and **without writing any additional code**.
> All you need to do is to create/retrieve the `Actor` by calling `actorCalled(<name>)`.

**对照我们**：`scope` 夹具**已经**做到了这件事 ——
拿 `scope` 就有引擎、有 context、有页面，不需要配置。
**这条我们已经是达标的**，且实现方式更轻（fixture 而非 Cast 注册表）。

**但有一点我们没做**：Serenity/JS 的 **`TakeNotes`**
（「让 actor 记住取到的信息」，在测试步骤间传递状态）。
我们的 `Scope` 有 `local_storage` / `session_storage`，但**没有「测试级便签」**。
业务代码里通常靠 pytest fixture 或模块变量传递 —— 这是**值得评估的低优先级项**。

### 2.4 `Cast` 机制 —— 明确不吸收

```ts
test.use({
  actors: async ({ contextOptions, page }, use) => {
    const cast = Cast.where(actor => actor.whoCan(
      BrowseTheWebWithPlaywright.usingPage(page, contextOptions),
      TakeNotes.usingAnEmptyNotepad(),
    ))
    await use(cast)
  },
})
```

**它比我们的 `conftest` 覆盖更灵活**（可以按 actor 名逐个定制能力）。
**但它造出了第二个「谁是当前操作者」的事实源** ——
我们已经有 `Scope` 作为唯一权威，引入 Cast 会让同一件事有两个答案。

→ **明确拒绝**，与「拒绝 `projects` 分档」同一条理由。

---

## 3. 两个框架对「浏览器配置」的根本分歧

| | CodeceptJS | Serenity/JS |
|---|---|---|
| 谁负责 launch | **框架**（`_startBrowser`） | **使用方**（`chromium.launch()`） |
| 配置形态 | helper 配置对象 | 无（由使用方构造 ability） |
| 长尾参数 | `chromium: {...}` 透传 | 使用方自己 launch，天然任意 |
| 对使用方的要求 | 写配置 | **写代码** |

**Serenity/JS 根本不做浏览器配置** —— 它让使用方自己 `chromium.launch({...})`，
然后 `BrowseTheWebWithPlaywright.using(browser)` 接过去。

**这对我们的启示**：**「不做配置」也是一种正当设计**。
Serenity/JS 用「你把造好的 browser 给我」绕开了整个配置问题。

**但这条对我们不适用**：我们的 `engine/` 已经承担了生命周期
（`owns_browser`、`ResourceStack`、四种策略），**不能退回「你给我 browser」**——
那会把「谁关浏览器」这个我们好不容易建模清楚的问题重新推给使用方。

→ **CodeceptJS 的「透传」才是我们该吸收的形态**，不是 Serenity/JS 的「不做」。

---

## 4. 核对后的最终优先级（三轮证据汇聚）

| 优先级 | 项 | 证据来源（本轮新增） |
|---|---|---|
| **P0** | `launch_options` / `context_options` 兜底透传 | **CodeceptJS `chromium: {...}` 原样展开**（源码实证） |
| **P0** | 连远程浏览器可达 | CodeceptJS `browserWSEndpoint` + `cdpConnection` 配置项 |
| **P1** | 分引擎参数（`chromium`/`firefox` 分键） | CodeceptJS 分键 + SeleniumBase `--chromium-arg`/`--firefox-arg` |
| **P1** | `--po-args` CLI 出口 | CodeceptJS `chromium.args` |
| **P1** | `--po-device` 设备描述符 | CodeceptJS `emulate: devices['iPhone 6']` |
| **P2** | 测试级便签（`TakeNotes` 等价物） | Serenity/JS —— 需先确认业务是否真需要 |
| **不改** | 严格默认定位器 | CodeceptJS 默认 `strict: false` 且取第一个可见元素；**我们更严，是有意分化** |
| **不吸收** | 引擎无关抽象层（`BrowseTheWeb` 三实现） | Serenity/JS 为跨驱动付的代价，我们不需要 |
| **不吸收** | `Cast` 能力注册表 | 会造出第二个「当前操作者」事实源 |
| **不吸收** | `restart: 'session' \| 'context'` | **我们已有等价设计且更干净**（会话级引擎 + 用例级 context） |

---

## 5. 本轮结论对既有记录的影响

| 文档 | 影响 |
|---|---|
| `PLAYWRIGHT_ECOSYSTEM_SURVEY.md` | **需修订**：该文结论「Playwright 第三方测试框架基本不存在」**只对 Python 成立**。JS/TS 生态里 CodeceptJS（4,240★）与 Serenity/JS（615★）都是真实成熟的框架 |
| `THIRD_PARTY_BROWSER_CONFIG.md` | **加强**：吸收项 1（`--po-args`）与 4（分引擎 args）现在有 CodeceptJS 的**源码级**对照 |
| `PLAYWRIGHT_NATIVE_CONFIG.md` | **不变**：`launchOptions` 兜底通道的结论被 CodeceptJS 独立印证 |

**我上一轮的错误**：我把搜索限制在 `language:Python`，得出「这个类别是空的」，
然后**把它当成了通用结论**。实际上：
* **Python 生态**：Playwright 测试框架确实几乎不存在；
* **JS/TS 生态**：存在至少两个成熟框架（CodeceptJS、Serenity/JS）。

**正确表述应当是「按语言分别成立」**，而不是笼统的「不存在」。

---

## 6. 证据来源（可复读）

| 证据 | URL |
|---|---|
| CodeceptJS Playwright helper 源码 | https://raw.githubusercontent.com/codeceptjs/CodeceptJS/4.x/lib/helper/Playwright.js |
| CodeceptJS 仓库元数据 | https://api.github.com/repos/codeceptjs/CodeceptJS |
| Serenity/JS Screenplay Pattern | https://serenity-js.org/handbook/design/screenplay-pattern/ |
| Serenity/JS Web Testing Patterns | https://serenity-js.org/handbook/web-testing/ |
| Serenity/JS 仓库元数据 | https://api.github.com/repos/serenity-js/serenity-js |

**本轮未取到的证据（如实记录）**：
* Serenity/JS 的 `BrowseTheWeb` / `BrowseTheWebWithPlaywright` **源码未读到**
  （`raw.githubusercontent.com` 对 `packages/core/src/screenplay/abilities/` 路径返回 404，
  实际路径与仓库结构未确认）。本文关于 Serenity/JS 的结论**全部来自官方文档**，
  未做源码级验证。
* CodeceptJS 的 `lib/helper/Playwright.js` 有 111,602 字节，
  我读到的部分覆盖了配置、启动、定位、断言，**但未通读全文**。
