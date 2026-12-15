# 01 · 现状诊断

**目的**: 用可复现的实测数据说明当前 `playwright_ops` 的结构性问题，为后续设计提供依据。本文不做设计，只陈述事实。

**测量方式**:
- **AST 审计**：遍历包内全部 `.py`，统计文件行数、类/函数数量、导入关系、docstring 占比
- **运行时探针**：用测试替身（fake page / fake browser）驱动真实代码路径，观察实际行为
- **外部调用面扫描**：在 `business/` 与 `application/` 中检索每个待改造 API 的真实调用者

所有数字均为实测值，非估计。

---

## 一、包规模与分布

19 个文件、4437 行（含空行）。

| 文件 | 行数 | 主要类 | 函数数 |
|---|---:|---|---:|
| `playwright_utils/recording_manager.py` | 698 | RecordingManager | 18 |
| `element_core/element_action.py` | 645 | ElementAction、FilePayload | 41 |
| `browser_core/browser_launcher.py` | 635 | BrowserLauncher | 21 |
| `element_core/page_ops.py` | 576 | PageOps | 35 |
| `element_core/context_managers.py` | 394 | ApiRouteContext、DownloadMonitor | 11 |
| `element_core/page_elements.py` | 294 | PageElement、PageElements | 19 |
| `element_core/page_api.py` | 229 | PageApi | 8 |
| `browser_core/browser_config.py` | 179 | 8 个配置 dataclass | 0 |
| `playwright_utils/allure_tools.py` | 157 | — | 10 |
| `element_core/page_wait.py` | 103 | PageWait | 9 |
| `playwright_utils/auth_cleaner.py` | 97 | — | 3 |
| `playwright_utils/logger.py` | 89 | DefaultLog、LogMixin | 10 |
| `element_core/page_iframe.py` | 84 | PageIframe | 5 |
| `element_core/locator_builder.py` | 70 | LocatorBuilder | 2 |
| `__init__.py` / 各子包 `__init__.py`（4 个） | 127 | — | — |
| `element_core/page.py` | 60 | Page | 9 |
| **合计** | **4437** | | |

**观察**：`recording_manager` + `element_action` + `browser_launcher` + `page_ops` 四个文件占 **57.6%**。这恰好是四个「上帝对象」——每一个都同时承担了多种变化原因不同的职责。

---

## 二、依赖关系实测

### 2.1 引擎依赖散布

`playwright.sync_api` 被 **13 个文件**导入：

```
browser_core/browser_launcher.py      element_core/page_ops.py
element_core/context_managers.py      element_core/page_wait.py
element_core/element_action.py        playwright_utils/allure_tools.py
element_core/locator_builder.py       playwright_utils/auth_cleaner.py
element_core/page.py                  playwright_utils/recording_manager.py
element_core/page_api.py
element_core/page_elements.py
element_core/page_iframe.py
```

**后果**：Playwright 的任何 API 变更，排查面是整包 4437 行，而不是某个可控的适配层。

### 2.2 循环依赖

`element_core/page.py` 顶层导入 `playwright_utils.allure_tools`，而 `allure_tools.py` 又需要在 `_png_body()` **函数体内**延迟导入 `element_core.page` 来打破循环：

```python
# allure_tools.py 内部
def _png_body(content):
    if isinstance(content, (bytes, bytearray)):
        return bytes(content)
    from ..element_core.page import Page as ElementPage   # ← 为破环而写进函数体
```

**判断**：一个需要靠「把 import 写进函数体」才能成立的依赖关系，说明依赖方向本身画错了——不是 Page 需要 allure，是 Page 被塞进了一个报告职责。

### 2.3 测试框架侵入

| 文件 | 顶层依赖 | 问题 |
|---|---|---|
| `playwright_utils/allure_tools.py` | `import pytest`、`from allure import ...` | 一个「与业务无关的 Playwright 封装」，导入时就要求测试框架存在 |
| `playwright_utils/recording_manager.py` | `import allure` | 录制管理器硬绑报告后端 |

**后果**：`desktop/` 桌面壳、CLI 工具、或其他非 pytest 场景想复用这个包时，会被迫安装 pytest 与 allure。

### 2.4 公共 API 面参差

| 子包 | `__init__.py` 导出的符号数 |
|---|---|
| `browser_core` | 9 |
| `playwright_utils` | 5 |
| `element_core` | **1**（只有 `Page`） |

**后果**：上层想用元素、等待、接口上下文管理器，必须写深路径（例如 `from playwright_ops.element_core.page_elements import PageElement`），包的**公共契约不清晰**，内部重构会被外部导入路径绑住手脚。

---

## 三、四项实测行为缺陷

用测试替身驱动真实代码路径得到的可复现结果。

### 3.1 门面状态分叉（会产生错误结果）

```
切换前  pom.page.url      = https://app/page-1
切换前  pom.ops.page.url  = https://app/page-1
切换后  pom.page.url      = https://app/page-1   ← 门面仍指向旧页
切换后  pom.ops.page.url  = https://app/page-2
切换后  pom.wait 用的页面 = https://app/page-1
切换后  pom.api  用的页面 = https://app/page-1
```

**根因**：`PageOps` 自持一份 `page` 快照并在 `switch_to_page` 中就地改写，而 `Page` 门面、`PageWait`、`PageApi` 各自持有另一份快照。

**后果**：同一个 POM 对象里同时存在两个「当前页」。多标签场景下，`pom.element(...)` 仍在旧页上操作，且不会报错——**静默给出错误结果**。

**补充**：`Page.ops` 被缓存（`self._ops`），而 `wait` / `api` / `iframe` 每次访问都新建。缓存的那个恰恰是持有可变 page 状态的那个。

### 3.2 资源所有权模糊（会泄漏）

```
browser 实际创建的 context 数 : 2
launcher._contexts 记录数     : 0
launcher.default_context      : c1
c2 是否被任何引用持有         : False
```

**根因**：`_contexts` 字典池与 `_default_context` 单例两套语义并存。

```python
if context_id:
    self._contexts[context_id] = context
else:
    if not self._default_context:      # 已存在时，新建的 context 既不登记也不成为默认
        self._default_context = context
```

**后果**：第二个 context 无人持有，只能靠 `browser.close()` 兜底回收；而 `stop()` 对默认 context 只做 `_default_context = None`，并不 `close()`。回收责任是一次隐式契约。

### 3.3 单位混用（会静默算错时间）

| 位置 | 单位 | 默认值 |
|---|---|---|
| `element_core/element_action.py:86` `rtime(timeout=15)` | 秒 → 毫秒 | 15 |
| `element_core/page_wait.py:39` `rtime(timeout=15)` | 秒 → 毫秒 | 15 |
| `element_core/page_ops.py:26` `rtime(timeout=15)` | 秒 → 毫秒 | 15 |
| `element_core/page_api.py:13` `rtime(timeout=15)` | 秒 → 毫秒 | 15 |
| `element_core/page_iframe.py:36` `wait_for_frame(timeout=30000)` | **直接是毫秒** | 30000 |

前四处各自重复实现了同一个转换，第五处直接暴露毫秒。调用方按秒传 `page.iframe.wait_for_frame(sel, timeout=15)` 会得到 **15 毫秒**。

### 3.4 单元素静默取 `.first`

`LocatorBuilder` 组合多选择器后，`PageElement` 无条件取 `.first`：

```python
self.combined_locator = builder.get_combined_locator(page, self.selectors, iframe)
self.locator = self.combined_locator.first
```

**后果**：定位器匹配到多个元素时静默操作第一个。定位器写得偏松时，测试会「通过」但操作的是错误元素——这类 bug 要等到线上才暴露。

---

## 四、问题清单（12 项）

按性质分为四类。每一项都对应后续设计中的具体机制。

### A. 结构类：模块划分轴错位

| # | 问题 | 证据 | 后果 |
|---|---|---|---|
| A1 | `element_core` 的 8 个文件按「类」切分，而非按变化原因 | 交互职责被 `page_ops`(576 行) 与 `element_action`(645 行) 各实现一遍；截图、Cookie、JS 求值两处都有且参数语义不一致 | 改一个交互行为要同时想清楚两个文件；新人无法按问题定位文件 |
| A2 | `element_core` ↔ `playwright_utils` 循环依赖 | 见 2.2，靠函数体内 import 破环 | 依赖方向错误被掩盖 |
| A3 | 公共 API 面参差 | 见 2.4，`element_core` 只导出 1 个符号 | 内部重构被外部深路径导入绑住 |

### B. 状态类：共享可变状态无归属

| # | 问题 | 证据 | 后果 |
|---|---|---|---|
| B1 | current page 无权威 | 见 3.1 | 多标签下静默出错 |
| B2 | context 资源所有权模糊 | 见 3.2 | 资源泄漏，回收依赖隐式契约 |
| B3 | 模块级全局可变状态 | `logger.py:11` 的 `LOGGER: Optional[logging.Logger] = None`；`logger.py:16` 的 `DEBUG = str2bool(os.getenv('DEBUG','False'))`（**导入期**读取环境变量）；`recording_manager.py:688` 的 `_global_recording_manager` + 单例工厂 `get_recording_manager()` | 多配置共存与并发场景互相覆盖；`get_recording_manager()` 返回的实例无 context，`conftest.py:398` 取到后赋值即弃用（死调用） |
| B4 | 生命周期管理器临时改写实例状态 | `managed_context` 中 `self.video_config = replace(...)` 后于 `finally` 还原 | 同一 launcher 嵌套或并发调用时配置串味 |

### C. 依赖类：依赖倒置缺失

| # | 问题 | 证据 | 后果 |
|---|---|---|---|
| C1 | 顶层依赖 pytest 与 allure | 见 2.3 | 非 pytest 场景无法复用 |
| C2 | 页面对象知道报告系统 | `Page` 门面上挂 `attach_allure()` 方法 | 职责错位，且是 A2 循环依赖的直接成因 |
| C3 | 引擎依赖未收口 | 见 2.1，13 个文件 | Playwright 升级排查面为整包 |
| C4 | 配置反射盲喂，无校验 | `get_launch_args()` 用 `dataclasses.fields()` 反射后直接展开为 kwargs；空 list/dict 静默丢弃 | 加一个非 Playwright 字段会在运行时抛 `TypeError`；`viewport={}` 会静默退回浏览器默认 |

### D. 能力类：缺统一抽象

| # | 问题 | 证据 | 后果 |
|---|---|---|---|
| D1 | 无执行钩子 | 全包唯一的横切点是 `handle_element_error`，且只做异常文案拼接 | 失败取证只能事后补救（放在 `RecordingManager.__exit__`）；无单步耗时、无软断言收集 |
| D2 | 等待未分类 | 元素状态、导航、业务事件、流程收敛四类等待无区分；`ApiRouteContext` 是唯一的事件等待设施 | 使用者只能靠 `wait.timeout()` 当同步手段（实测 `wait.timeout(` 348 处、`wait.network_idle(` 52 处、`wait.api_route(` 5 处） |
| D3 | 录制三件套归属混淆 | `RecordingManager` 698 行同时负责：目录管理、页面事件监听、trace 启停、视频落盘（含文件锁等待与线程池重命名）、截图、Allure 附件（含 Base64 内嵌 HTML）、全局单例 | trace/video/screenshot 三者的生命周期与触发时机完全不同，被揉成一个类 |
| D4 | 元素模型只有一种形态 | `element_core/page_elements.py:40` 单元素无条件 `.first`（见 3.4）；单个与集合是两个平行类且命名不对称；`:108` `from_locator` 用 `cls.__new__(cls)` 绕过 `__init__`；`:130` `__elements` 惰性缓存且 `:173` 用 `if not self.__elements` 判断（空集合会反复重查） | 静默错误 + API 需记两套规则 + 缓存不刷新 |
| D5 | **框架无重试原语，「点击未生效」只能靠 sleep 规避** | `element_action.py:108` 的 `click()` 只是 `self.ele.click(...)`；`handle_element_error`（`:28-56`）仅格式化错误信息后 `raise type(e)(msg) from e`，**不重试**。框架层唯一的重试是浏览器启动（`browser_launcher.py:287`，3 次）与视频文件移动（`recording_manager.py:255`）。业务层因此**手写了 8 处重试**，3 种写法、4 个 POM 文件（`exchange_dialog_page.py:156`/`:95`/`:134`、`create_link_dialog_page.py:340`/`:654`、`mixshare_page.py:289`、`file_space.py:758`/`:916`） | Playwright 的 actionability 只管**动作前能不能点**，管不了**动作后有没有生效**（JS 未就绪 / 节点被重渲染替换 / loading mask 吞事件时点击会**静默失败**）。于是每个 POM 各自发明重试循环，并在前后堆 sleep 兜底：实测 348 处 `wait.timeout` 中 **40%（139 处）的下一行就是另一个交互动作**，`点击 → sleep → 点击` 组合达 94 处 |

> **D5 是一个重要的修正**：本文档与 04 篇早期版本曾把「元素操作不做自动重试」列为设计决策，理由是「Playwright 的 actionability 与自动等待已覆盖」。**这个前提不成立**——它覆盖的是动作前的可点性检查，而实际缺的是动作后的生效验证。详见 [04-engine-layer.md](04-engine-layer.md#修正说明第-4-条曾经是错的)。

---

## 五、已经完成的修复（本设计的前置状态）

在进入架构设计之前，已修复 10 项明确的实现偏差，并新增 `base/playwright_ops/tests/test_playwright_ops_regressions.py`（28 个测试，全绿）。

| # | 已修复项 |
|---|---|
| 1 | `switch_to_page` 同名定义互相覆盖 → 合并为单一定义，同时支持索引与 Page 对象 |
| 2 | `contain_text` 把文本当成了 `expect` 的 message 参数 → 改为真正的文本断言 |
| 3 | `recording_manager` 误留 `from tkinter import N` → 删除 |
| 4 | `TimeoutConfig` 未实例化就当类属性使用 → 接入 `BrowserLauncher`，并清理无效字段 |
| 5 | `IsolationConfig` 定义后全仓零引用 → 删除（非持久化 BrowserContext 本身就是隔离单元） |
| 6 | `managed_page` 在录制开启时 yield 错误对象 → 统一 yield page |
| 7 | `page_wait` 的 glob→正则转换中 `**` 被二次替换 → 抽出 `glob_to_url_regex()` |
| 8 | 浏览器类型硬编码 chromium → 新增 `browser_type` 参数 + 校验 |
| 9 | `stop()` 固定 sleep 2.0s → 参数化为 `stop_grace_seconds` |
| 10 | `__init__` 占位作者与许可元数据 → 清理，元数据统一由 `pyproject.toml` 维护 |

**这些修复解决的是「明确的 bug」，本文档其余部分解决的是「结构问题」。** 两者不重叠。

---

## 六、诊断结论

把 12 项问题归因，只剩两条根因：

> **根因一：模块的划分轴是「这个类放哪个文件」，而不是「什么变化原因」。**
> 于是「定位 / 交互 / 等待 / 取证 / 生命周期」这五种变化频率完全不同的东西，被摊平在 19 个文件里。交互被切成两份（A1），报告侵入页面对象（C1/C2），引擎依赖散布 13 处（C3）。

> **根因二：共享可变状态没有唯一归属。**
> 「当前页」由谁说了算没有定义，于是四个对象各存一份快照（B1）；context 由谁拥有没有定义，于是两套语义并存（B2）；配置归谁没有定义，于是生命周期管理器临时改写实例状态（B4）。

**能力本身是齐备的**——浏览器管理、元素操作、等待、录制、报告、iframe、多标签、接口等待、下载监控都有实现。问题不在「缺什么」，而在「东西放错了位置，且状态不知道归谁」。

这两条根因，正是 [02-target-architecture.md](02-target-architecture.md) 中六条设计原则要直接回答的问题。

---

## 附录：复核命令

本文的关键数字均可复现。在仓库根执行：

```powershell
# 1) 收口违反数（应为 13）
Select-String -Path "base\playwright_ops\playwright_ops\*.py","base\playwright_ops\playwright_ops\**\*.py" `
  -Pattern '^\s*(from|import)\s+playwright' | ForEach-Object { $_.Path } | Sort-Object -Unique

# 2) 重复的时间换算点（应为 4 处 rtime）
Select-String -Path "base\playwright_ops\playwright_ops\**\*.py" -Pattern 'def rtime'

# 3) 毫秒语义的例外（PageIframe）
Select-String -Path "base\playwright_ops\playwright_ops\element_core\page_iframe.py" -Pattern 'timeout'

# 4) 单元素静默取 first、from_locator 的 __new__、集合缓存
Select-String -Path "base\playwright_ops\playwright_ops\element_core\page_elements.py" `
  -Pattern '__new__|from_locator|__elements|\.first'

# 5) 模块级全局状态
Select-String -Path "base\playwright_ops\playwright_ops\playwright_utils\logger.py" -Pattern '^[A-Za-z_]'
Select-String -Path "base\playwright_ops\playwright_ops\playwright_utils\recording_manager.py" -Pattern '_global_recording_manager'

# 6) conftest 行数（应为 664）与报告钩子中的死调用（应在 398 行附近）
$c = "application\elbe_ui_testing_cases\elbe_ui_testing_cases\conftest.py"
(Get-Content $c).Count
Select-String -Path $c -Pattern 'recording_manager'
```

**复核记录**：上述六项已于 2026-09-10 全部实测核对，本文数字与实测一致。

**已知修正**：`conftest.py` 的行数在此前草稿中记为 557，实测为 **664**，已修正。

