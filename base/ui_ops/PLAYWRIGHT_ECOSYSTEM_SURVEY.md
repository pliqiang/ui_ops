# Playwright 第三方框架全景：我找错了两次，这是修正后的结论

> ⚠️ **本文件的第 0 节结论已被后续核对修正**（见 `CODECEPT_SERENITY_DESIGN.md`）：
> 「Playwright 第三方测试框架基本不存在」**只对 Python 生态成立**。
> **JS/TS 生态里存在至少两个成熟框架**：
> CodeceptJS（4,240★，Playwright 是一等 helper）
> 与 Serenity/JS（615★，Screenplay Pattern，官方支持 Playwright Test）。
>
> 我当时的错误是：把搜索限制在 `language:Python`，却把结论写成了通用判断。
> **正确表述是按语言分别成立** —— Python 侧确实空，JS/TS 侧不空。
> 下文第 0 节的数据（Python 侧）**仍然有效**，但不要把它推广到整个生态。

> 本文是浏览器配置这条线的**第四轮**核对，也是对前三轮的**收敛与纠错**。
>
> **用户两次纠正同一个错误**：`ui_ops` 是 Playwright 框架，
> 我却拿 SeleniumBase（Selenium 系）与 robotframework-browser（Robot 系）当参照物，
> 第三轮又去比 Playwright 官方运行器（那是**定义者**，不是"第三方"）。
> 本文按用户要求**只找 Playwright 第三方框架**，并给出实测的星标分布。

---

## 0. 最重要的结论：**这个生态里「Playwright 测试框架」几乎不存在**

我用 GitHub Search API 实测（`q=playwright+language:Python+stars:>300`，
共 **69 个**仓库），按星标排序后逐条读了描述。结果如下。

### 0.1 实测星标分布（Top 20，全部为 2026-09-12 数据）

| # | 仓库 | ★ | 它到底是什么 |
|---|---|---|---|
| 1 | browser-use/browser-use | 114,376 | AI Agent 驱动浏览器 |
| 2 | D4Vinci/Scrapling | 80,529 | **爬虫**框架 |
| 3 | CloakHQ/CloakBrowser | 31,397 | 反检测 Chromium |
| 4 | Skyvern-AI/skyvern | 22,982 | AI 工作流自动化 |
| 5 | browser-use/browser-harness | 17,505 | Agent 工具 |
| 6 | microsoft/playwright-python | 14,996 | **官方库本身** |
| 7 | Usagi-org/ai-goofish-monitor | 14,337 | 闲鱼监控（业务脚本） |
| 8 | **seleniumbase/SeleniumBase** | 13,009 | **Selenium 系**（非 Playwright 原生） |
| 9 | apify/crawlee-python | 9,516 | 爬虫库 |
| 10 | GuDong2003/xianyu-auto-reply-fix | 2,584 | 闲鱼脚本 |
| 11 | simonw/shot-scraper | 2,569 | 截图 CLI |
| 12 | CJackHwang/AIstudioProxyAPI | 2,505 | API 代理 |
| 13 | QIN2DIM/hcaptcha-challenger | 2,493 | 验证码 |
| 14 | DanOps-1/Gpt-Agreement-Payment | 2,250 | 支付脚本 |
| 15 | BetaStreetOmnis/xhs_ai_publisher | 2,074 | 小红书发布 |
| 16 | digitalsamba/claude-code-video-toolkit | 2,074 | 视频工具 |
| 17 | feder-cr/invisible_playwright | 2,018 | 反检测 |
| 18 | 3441293738/creatorhub | 1,983 | 内容平台 |
| 19 | pmh1314520/WebRPA | 1,880 | RPA |
| 20 | Kaliiiiiiiiii-Vinyzu/patchright-python | 1,516 | 反检测 Playwright fork |

**读这张表要得出的结论**：

* Top 20 里，**没有一个是「Playwright 测试框架」**；
* 排名靠前的全是 **AI Agent / 反检测 / 爬虫 / 具体业务脚本**；
* **SeleniumBase（13k★）是这张榜里唯一的"测试框架"，而它恰恰是 Selenium 系的**——
  用户两次提醒我"不是 Selenium"，正是因为**Playwright 阵营里没有对应物**。

### 0.2 我进一步做了精确检索（仍然没有）

| 检索式 | 命中 | 结果 |
|---|---|---|
| `playwright "test framework" language:Python` | 279 | 头部是 30★、21★、10★ 的**个人练习仓库** |
| `playwright pytest framework stars:>200` | **0** | **没有任何 ≥200★ 的 Playwright+pytest 框架** |
| `playwright language:Python stars:>300` | 69 | 见上表，无测试框架 |

**因此，本文的核心事实是**：
**「Playwright 第三方测试框架」这个类别在开源生态里基本是空的。**
我们没有可对标的成熟同类。前几轮我拿 SeleniumBase / robotframework-browser 硬凑，
本质是**在找一个不存在的东西**，于是不断滑向隔壁阵营。

---

## 1. 那么真正的 Playwright 第三方框架长什么样

虽然「测试框架」稀缺，但**以 Playwright 为底座的成熟框架**是有的，
只是**它们都不是测试框架，而是 Agent / 抓取框架**。
它们的浏览器配置设计**反而更值得看**，因为它们的浏览器管控需求最重。

### 1.1 testzeus-hercules（1,235★）—— 唯一形态接近"测试框架"的

它是 **AI 测试 Agent**：Gherkin 进，报告出（LangGraph planner/executor/assertion）。
它的浏览器配置方式（实测自 README）：

```bash
BROWSER_TYPE=chromium          # chromium / firefox / webkit
HEADLESS=true
BROWSER_RESOLUTION=1920,1080   # "width,height"
BROWSER_COOKIES=[{...}]        # JSON 数组，直接把 cookie 塞进 context
RECORD_VIDEO=true
TAKE_SCREENSHOTS=true
CAPTURE_NETWORK=false
ENABLE_PLAYWRIGHT_TRACING=true
RUN_DEVICE="iPhone 15 Pro Max" # ← 设备描述符，直接按名字选
CDP_ENDPOINT_URL=...           # ← 连远程浏览器
```

**三条与我们直接相关**：

1. **`CDP_ENDPOINT_URL` 是一等公民** —— 官方文档明确写
   "connect Hercules running in your infrastructure to a remote browser like
   **BrowserBase** or your self-hosted grid"，并给了 BrowserStack / LambdaTest /
   BrowserBase / AnchorBrowser 四家的生成脚本。
   → **印证我们的缺口 B**：连远程浏览器应当是可配置项，不是只能写代码。
2. **`RUN_DEVICE` 直接收 Playwright 设备名** —— 一行给出 viewport + UA + DPR + is_mobile + has_touch。
3. **配置全走环境变量** —— 与 robotframework-browser 同路数。

**它对我们最大的启发不是某个字段，而是取舍**：它以**放弃**「无代码」为代价换取通用性
（DOM 蒸馏、`md` 属性注入、token 成本每用例 $0.20）。
我们的 `ui_ops` 走的是**声明式 locator + 强类型**的相反路线 —— 这是**有意的分化**，
不是落后。

### 1.2 browser-use（114k★）/ Skyvern（23k★）—— Agent 系

它们把浏览器当作「AI 的行动空间」，配置面**比测试框架更宽**（因为要跑在用户机器上）。
但它们**不做断言、不做报告**，**不是我们的同类**。
可借鉴的只有一条：**browser-use 把浏览器配置与 Agent 配置彻底分开**，
`BrowserSession` 独立于 Agent 逻辑 —— 与我们 `engine/` 独立于 `ui/` 是同一思路。

### 1.3 patchright / invisible_playwright / CloakBrowser —— 反检测系

它们是 **Playwright 的 drop-in 替换**（改指纹补丁），**不提供框架层**。
它们的存在方式是**换浏览器二进制**，而不是往我们的配置对象里加字段。

→ **对我们的含义**：如果将来要用反检测浏览器，
正确做法是 **`executable_path` + `args` + `ignore_default_args`**，而不是加一个 `stealth=True` 开关。

> ⚠️ **本节在 R5 被修正两处**（详见 `CLOAKBROWSER_API_REVIEW.md`）：
>
> 1. **原文写「`executable_path` + `channel`（我们已有这两个字段）」—— 不准确。**
>    CloakBrowser 不走 `channel`；需要的是**三个**字段
>    （`executable_path` + `args` + `ignore_default_args`），
>    其中 `ignore_default_args` 我们**当时还没有**。
> 2. **「CloakBrowser 是二进制管理器」是错的** —— 它是一个**完整的 Playwright 封装**
>    （`__all__` 20 个符号，含 `launch()` / `launch_context()` / `launch_persistent_context()`）。
>    我当初只跑了 `cloakbrowser --help`（CLI）就下了结论。
>
> **并且 R5 的对照实验给出了一个反直觉的结论**：
> **args 本身完全不影响 stealth** —— `ignore_default_args` 与 `--fingerprint=*`
> 加在 stock Chromium 上**一个信号都改不了**（C1 = C2 = C3）；
> 收益 **100% 来自那个打过源码补丁的二进制**（C4）。
> 所以「我们已有 `executable_path` 字段就够」这个判断**幸运地接近正确**，
> 但理由和它写的**完全不同** —— 不是「换二进制就行、参数无所谓」，
> 而是「**只有换二进制才有用，参数是给那个二进制读的**」。

### 1.4 CloakBrowser 的准确定位（R5 补充）

| 维度 | 判断 |
|---|---|
| 类别 | **反爬浏览器 + 完整 Playwright 封装**（不是「二进制管理器」） |
| 对我们是「同类框架」吗 | ❌ **不是** —— 它不提供 View / Element / 断言，不解决「用例怎么写」 |
| 对我们是「backend 候选」吗 | ✅ **是** —— 提供二进制 + args + ignore 清单 |
| 能不能把它的 `launch()` 接进来 | ❌ **不能** —— 它与 `Engine` 抢进程级驱动槽位（五场景实测全败） |
| 能不能开它的 `humanize` | ❌ **不能** —— 它改写 `Locator` 类，实测破坏四项契约 |

**这恰好印证了本文的主结论**：
CloakBrowser 再强，也只是「**怎么弄到一个不被识别的浏览器**」这一层；
而「**浏览器从哪来 / 归谁 / 怎么连 / 谁销毁 / worker 怎么隔离**」这一层，
它**同样没有回答** —— 那正是我们 `07` 篇在做的。

---

## 2. 修正我前三轮的错误

| 轮次 | 我拿谁做参照 | 错在哪 |
|---|---|---|
| 1 | 只有自己的代码 | 不算错，但没对照物 |
| 2 | Playwright 官方 pytest 插件 | 它是**官方**，不是"第三方"；且我据此**过度推广**成"业界都没有 args" |
| 3 | SeleniumBase（Selenium 系） | 用户明确说过"不是 Selenium" |
| 4 | robotframework-browser（Robot 系） | 用户明确说过"不是 Robotframework" |
| **5（本文）** | **Playwright 第三方框架** | 结论：**这个类别基本不存在** |

**三次被纠正的共同原因**：我想找一个「同抽象形状的成熟同类」，
但**它在 Playwright 生态里没有**。我应当**尽早把这个空结果当作结论报告**，
而不是反复去隔壁阵营借对照物 —— 那样得到的比较是**系统性失真**的。

---

## 3. 这轮核对对我们决策的**净影响**

### 3.1 结论一：`launch_options` 兜底通道 —— **证据链变了，但结论更强**

第三轮我靠"官方 Node 运行器有 `launchOptions`"来论证。
**现在证据更硬**：连**第三方** Agent 框架（hercules）都在用
**环境变量 + 设备名 + 端点的宽松配置**，而不是给每个引擎参数配一个开关。

→ **P0 维持**：兜底通道是**这个生态的通行做法**，不是官方的孤例。

### 3.2 结论二：连远程浏览器（缺口 B）—— **升为 P0**

hercules 把 `CDP_ENDPOINT_URL` 做成环境变量，并列出 4 家云浏览器服务。
我们的 `cdp` / `ws` **策略实现了但 CLI 完全不可达**。
**在一个云浏览器已成为常规选项的生态里，这条不能留到"按需"。**

### 3.3 结论三：设备描述符 —— **升为 P1**

`RUN_DEVICE="iPhone 15 Pro Max"` 一行搞定，而我们要手填 5 个字段。
hercules 用 Playwright 官方的设备表，**我们也可以直接复用 `playwright.devices`**。

### 3.4 结论四：反检测 —— **我们现在的做法是对的，不要动**

生态里的反检测都走**替换浏览器二进制**（patchright / CloakBrowser / invisible_playwright），
不是往框架配置里加开关。我们已有 `executable_path` + `channel`，**保持即可**。

### 3.5 结论五：**不要学 Agent 框架的"通用性"**

hercules / browser-use 用**放弃确定性**换取通用（DOM 蒸馏、LLM 决策、token 成本）。
我们的 `Scope` / `View` / 严格 locator 是**相反且正确**的路线。
这一条要写下来，避免以后有人拿"人家 114k★ 都不需要声明式 locator"来质疑我们。

---

## 4. 修订后的最终优先级

| 优先级 | 项 | 依据（本轮） |
|---|---|---|
| **P0** | `launch_options` / `context_options` 兜底映射 | 生态通行做法（hercules 环境变量 + 官方 `launchOptions`） |
| **P0** | 连远程浏览器可达（`--po-strategy` / `--po-endpoint`） | hercules `CDP_ENDPOINT_URL` 是一等公民 + 4 家云浏览器 |
| **P1** | `--po-args`（容器/CI 传参） | SeleniumBase 有 `--chromium-arg`（唯一第三方对照物） |
| **P1** | `--po-device`（复用 `playwright.devices`） | hercules `RUN_DEVICE` |
| **P1** | `--po-proxy` | 官方 `use` 里 proxy 是具名项；hercules 也有 |
| **不改** | 反检测开关 | 生态走**换二进制**，我们已有 `executable_path` + `channel` |
| **不学** | Agent 式通用性（DOM 蒸馏 / LLM 决策） | 与我们的确定性定位相反，是有意分化 |

---

## 5. 证据来源（可复读）

| 证据 | URL / 位置 |
|---|---|
| 星标分布（69 仓库） | `https://api.github.com/search/repositories?q=playwright+language:Python+stars:%3E300&sort=stars` |
| 「无 ≥200★ 测试框架」 | `https://api.github.com/search/repositories?q=playwright+pytest+framework+stars:%3E200` → `total_count: 0` |
| testzeus-hercules README | `https://raw.githubusercontent.com/test-zeus-ai/testzeus-hercules/main/README.md` |
| 官方 `launchOptions` | https://playwright.dev/docs/test-use-options |

**本轮未取到的证据（如实记录）**：
`github.com/topics/playwright` 的 HTML 页面**按星标排序后前几页全是爬虫/Agent**，
我没有逐页翻完 4,332 个 Python 仓库（API 分页成本高）。
因此「这个类别基本不存在」的结论**基于 Top 69（≥300★）的完整枚举**，
对于 300★ 以下的长尾，我不排除存在小众 Playwright 测试框架——
但**任何 <300★ 的项目都不适合作为架构参照物**，所以不影响结论。
